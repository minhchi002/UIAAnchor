"""Real-time UIA-verified macro replayer with drift relocation and pause/resume."""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from typing import Any

from uia_anchor.data_table import TableError, load_table
from uia_anchor.engine import (
    WorkflowEngine,
    deserialize_variables,
    has_control_flow_or_data,
)
from uia_anchor.input_driver import InputDriver, PynputInputDriver
from uia_anchor.models import (
    _EDITABLE_ROLES,
    BBox,
    MacroStep,
    ReplayResult,
    UIAElementAnchor,
    UIElement,
    UserMacro,
    compute_macro_revision,
    compute_step_fingerprint,
    is_web_root_document,
    normalize_text,
)
from uia_anchor.pre_click import ClickCircuitBreaker, verify_and_adjust_click_point
from uia_anchor.self_heal import attempt_self_heal
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import (
    _INTERACTIVE_BLOCKER_ROLES,
    UIABackend,
    WindowsUIABackend,
    anchor_matches_element,
    element_pressed_state,
    is_ambiguous_resolution,
    normalize_role,
    resolve_anchor_live,
    safe_click_point,
    score_candidates_with_ordinals,
    wait_for_element,
)
from uia_anchor.verify import (
    is_nested_editable_focus,
    is_sensitive_context,
    redact_accidental_secrets,
    verify_post_condition,
)
from uia_anchor.vlm_backend import VLMConfig, get_default_vlm_backend

logger = logging.getLogger(__name__)

_NON_EDITABLE_FOCUS_ROLES = frozenset(
    {
        "button",
        "splitbutton",
        "menuitem",
        "tabitem",
        "checkbox",
        "radiobutton",
        "hyperlink",
        "toolbar",
        "menubar",
        "titlebar",
        "scrollbar",
    }
)
_TERMINAL_APPS = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "windowsterminal",
        "windowsterminal.exe",
        "conhost",
        "conhost.exe",
        "wt",
        "wt.exe",
        "mintty",
        "mintty.exe",
        "consolewindowclass",
        "cascadia_hosting_window_class",
    }
)


def _sanitize_inflight_step_dict(step: MacroStep) -> dict[str, Any]:
    raw = step.to_dict()
    if raw.get("sensitive"):
        if raw.get("text"):
            raw["text"] = ""
    elif str(raw.get("action") or "").strip().casefold() == "type_text" and raw.get("text"):
        raw["text"] = redact_accidental_secrets(str(raw["text"]))
    return raw


def _live_window_bbox(backend: UIABackend) -> BBox:
    getter = getattr(backend, "foreground_window_bbox", None)
    if not callable(getter):
        return BBox()
    try:
        raw = getter()
        return BBox.from_dict(raw.to_dict()) if isinstance(raw, BBox) else BBox()
    except Exception:
        return BBox()


def _live_window_context(backend: UIABackend) -> tuple[str, str]:
    getter = getattr(backend, "foreground_window_context", None)
    if not callable(getter):
        return "", ""
    try:
        raw = getter()
        if isinstance(raw, (tuple, list)) and len(raw) >= 2:
            return str(raw[0] or ""), str(raw[1] or "")
    except Exception:
        pass
    return "", ""


def _is_terminal_target(
    backend: UIABackend | None,
    step: MacroStep,
    resolved: UIElement | None,
) -> bool:
    tokens: list[str] = []
    if resolved is not None:
        tokens.extend((resolved.app_name, resolved.class_name))
    if step.anchor is not None:
        tokens.extend((step.anchor.app_name, step.anchor.class_name))
    if backend is not None:
        fg_app, _ = _live_window_context(backend)
        if fg_app:
            tokens.append(fg_app)
    for token in tokens:
        if (token or "").strip().casefold() in _TERMINAL_APPS:
            return True
    return False


class MacroReplayer:
    """Replays recorded macros while re-grounding every step on the live UIA tree."""

    def __init__(
        self,
        *,
        backend: UIABackend | None = None,
        driver: InputDriver | None = None,
        store: MacroStore | None = None,
        ocr_backend: Any = None,
        ocr_fallback: bool = True,
        image_backend: Any = None,
        image_fallback: bool = True,
        vlm_backend: Any = None,
        vlm_fallback: bool = False,
        vlm_config: VLMConfig | None = None,
    ) -> None:
        self.backend = backend
        self.driver = driver
        self.store = store or MacroStore()
        self.ocr_backend = ocr_backend
        self.ocr_fallback = bool(ocr_fallback)
        self._ocr_checked = ocr_backend is not None
        self.image_backend = image_backend
        self.image_fallback = bool(image_fallback)
        self._image_checked = image_backend is not None
        self.vlm_backend = vlm_backend
        self.vlm_config = vlm_config
        self.vlm_fallback = bool(vlm_fallback or (vlm_config is not None and vlm_config.enabled))
        self._vlm_checked = vlm_backend is not None
        self._paused: dict[str, Any] | None = None
        self._pause_gate = threading.Event()
        self._pause_gate.set()
        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self._active_run_lock = threading.Lock()

    # ------------------------------------------------------------------ public controls
    @property
    def paused_state(self) -> dict[str, Any] | None:
        with self._state_lock:
            return dict(self._paused) if self._paused is not None else None

    def clear_paused(self) -> None:
        with self._state_lock:
            self._paused = None
        try:
            self.store.clear_paused_state()
        except Exception:
            pass

    def request_pause(self) -> None:
        """Pause before the next step (manual pause; does not abort current step)."""
        self._pause_gate.clear()

    def resume_manual(self) -> None:
        self._pause_gate.set()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_gate.set()

    def reset_stop(self) -> None:
        self._stop_event.clear()

    def _ensure_backend(self) -> UIABackend:
        if self.backend is None:
            self.backend = WindowsUIABackend()
        return self.backend

    def _ensure_driver(self) -> InputDriver:
        if self.driver is None:
            self.driver = PynputInputDriver()
        return self.driver

    # ------------------------------------------------------------------ pause helper
    def _pause(
        self,
        macro: UserMacro,
        step: MacroStep,
        *,
        reason: str,
        steps_done: int,
        log: list[dict[str, Any]],
        options: dict[str, Any],
        after_action: bool = False,
    ) -> ReplayResult:
        # If the action was already executed (e.g. post-condition failed), resume from the NEXT step
        # so a resume never repeats a click that could double-toggle or double-submit.
        resume_from = step.step_index + 1 if after_action else step.step_index
        state = {
            "run_id": uuid.uuid4().hex[:12],
            "macro_id": macro.macro_id,
            "macro_name": macro.name,
            "macro_revision": compute_macro_revision(macro),
            "step_fingerprint": compute_step_fingerprint(step),
            "phase": "after_action" if after_action else "before_action",
            "paused_on_step": step.step_index,
            "resume_from_step": resume_from,
            "after_action": bool(after_action),
            "reason": reason,
            "paused_at": time.time(),
            "options": dict(options),
        }
        with self._state_lock:
            self._paused = state
        try:
            self.store.save_paused_state(state)
        except Exception:
            logger.debug("Could not persist paused replay state", exc_info=True)
        log.append(
            {
                "step": step.step_index,
                "action": step.action,
                "event": "paused",
                "reason": reason,
            }
        )
        return ReplayResult(
            ok=False,
            status="paused",
            macro_id=macro.macro_id,
            macro_name=macro.name,
            steps_done=steps_done,
            total_steps=len(macro.steps),
            paused_on_step=step.step_index,
            reason=reason,
            log=log,
        )

    def _fail(
        self,
        macro: UserMacro,
        step: MacroStep,
        *,
        reason: str,
        steps_done: int,
        log: list[dict[str, Any]],
    ) -> ReplayResult:
        log.append(
            {
                "step": step.step_index,
                "action": step.action,
                "event": "failed",
                "reason": reason,
            }
        )
        return ReplayResult(
            ok=False,
            status="failed",
            macro_id=macro.macro_id,
            macro_name=macro.name,
            steps_done=steps_done,
            total_steps=len(macro.steps),
            reason=reason,
            log=log,
        )

    def _wait_manual_pause(self, macro: UserMacro) -> ReplayResult | None:
        if self._pause_gate.is_set():
            return None
        if not self._pause_gate.wait(timeout=60.0 * 60.0):
            return ReplayResult(
                ok=False,
                status="paused",
                macro_id=macro.macro_id,
                macro_name=macro.name,
                reason="manual_pause_timeout",
            )
        return None

    # ------------------------------------------------------------------ target resolution
    def _ocr_backend_or_none(self) -> Any:
        if not self.ocr_fallback:
            return None
        if self.ocr_backend is not None:
            return self.ocr_backend
        if self._ocr_checked:
            return None
        self._ocr_checked = True
        try:
            from uia_anchor.ocr_backend import get_default_ocr_backend

            self.ocr_backend = get_default_ocr_backend()
        except Exception:
            self.ocr_backend = None
        return self.ocr_backend

    def _resolve_with_ocr(
        self,
        anchor: UIAElementAnchor,
        step: MacroStep,
        *,
        prefer_point: tuple[int, int] | None = None,
    ) -> UIElement | None:
        if not (anchor.ocr_text or "").strip():
            return None
        backend = self._ocr_backend_or_none()
        if backend is None:
            return None
        prefer = prefer_point or (anchor.ocr_bbox.center if anchor.ocr_bbox.area > 0 else (step.x, step.y))
        try:
            match = backend.find_text(anchor.ocr_text, prefer_point=prefer)
        except Exception:
            match = None
        if match is None:
            return None
        bbox = getattr(match, "bbox", None)
        if bbox is None:
            return None
        try:
            bbox_data = bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox)
            bbox_obj = BBox.from_dict(bbox_data)
        except Exception:
            return None
        if bbox_obj.area <= 0:
            return None
        return UIElement(
            role="ocr",
            name=str(getattr(match, "text", "") or anchor.ocr_text)[:160],
            bbox=bbox_obj,
            enabled=True,
            source="ocr",
        )

    def _image_backend_or_none(self) -> Any:
        if not self.image_fallback:
            return None
        if self.image_backend is not None:
            return self.image_backend
        if self._image_checked:
            return None
        self._image_checked = True
        try:
            from uia_anchor.vision_backend import get_default_visual_backend

            self.image_backend = get_default_visual_backend()
        except Exception:
            self.image_backend = None
        return self.image_backend

    def _resolve_with_image(
        self,
        anchor: UIAElementAnchor,
        step: MacroStep,
        *,
        prefer_point: tuple[int, int] | None = None,
    ) -> UIElement | None:
        if not (anchor.image_template or "").strip():
            return None
        backend = self._image_backend_or_none()
        if backend is None:
            return None
        prefer = prefer_point or self._anchor_reference_point(anchor, step)
        try:
            match = backend.find_template(anchor.image_template, prefer_point=prefer)
        except Exception:
            match = None
        if match is None:
            return None
        bbox = getattr(match, "bbox", None)
        if bbox is None:
            return None
        try:
            bbox_obj = BBox.from_dict(bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox))
        except Exception:
            return None
        if bbox_obj.area <= 0:
            return None
        img_scale = float(getattr(match, "scale", 1.0) or 1.0)
        if len(anchor.image_offset) >= 2:
            offset_x = int(round(int(anchor.image_offset[0]) * img_scale))
            offset_y = int(round(int(anchor.image_offset[1]) * img_scale))
        else:
            offset_x, offset_y = bbox_obj.width // 2, bbox_obj.height // 2
        click_x = bbox_obj.x + offset_x
        click_y = bbox_obj.y + offset_y
        score_value = float(getattr(match, "score", 0.0) or 0.0)
        return UIElement(
            role="image",
            name="image_template",
            value=str(round(score_value, 4)),
            bbox=BBox(click_x - 2, click_y - 2, 4, 4),
            enabled=True,
            source="image_template",
        )

    @staticmethod
    def _anchor_reference_point(anchor: UIAElementAnchor, step: MacroStep) -> tuple[int, int]:
        if anchor.image_template and anchor.image_bbox.area > 0:
            if len(anchor.image_offset) >= 2:
                return (
                    int(anchor.image_bbox.x + anchor.image_offset[0]),
                    int(anchor.image_bbox.y + anchor.image_offset[1]),
                )
            return anchor.image_bbox.center
        if anchor.ocr_text and anchor.ocr_bbox.area > 0:
            return anchor.ocr_bbox.center
        if anchor.bbox.area > 0:
            return anchor.bbox.center
        return int(step.x), int(step.y)

    def _translated_reference_point(
        self,
        backend: UIABackend,
        anchor: UIAElementAnchor,
        step: MacroStep,
    ) -> tuple[int, int]:
        """Map the recorded reference point proportionally when the owning window moved or resized."""
        bx, by = self._anchor_reference_point(anchor, step)
        rec_win = anchor.window_bbox
        if rec_win.width <= 0 or rec_win.height <= 0:
            return bx, by
        live_win = _live_window_bbox(backend)
        if live_win.width <= 0 or live_win.height <= 0:
            return bx, by
        if anchor.app_name:
            live_app, _ = _live_window_context(backend)
            if live_app and normalize_text(live_app) != normalize_text(anchor.app_name):
                return bx, by
        rel_x = (bx - rec_win.x) / float(rec_win.width)
        rel_y = (by - rec_win.y) / float(rec_win.height)
        return (
            int(round(live_win.x + rel_x * live_win.width)),
            int(round(live_win.y + rel_y * live_win.height)),
        )

    def _vlm_backend_or_none(self, *, enabled_override: bool | None = None) -> Any:
        enabled = self.vlm_fallback if enabled_override is None else bool(enabled_override)
        if not enabled:
            return None
        if self.vlm_backend is not None:
            return self.vlm_backend
        if self._vlm_checked:
            return None
        self._vlm_checked = True
        try:
            self.vlm_backend = get_default_vlm_backend(self.vlm_config)
        except Exception:
            self.vlm_backend = None
        return self.vlm_backend

    @staticmethod
    def _sensitive_mask_regions(backend: UIABackend) -> list[BBox]:
        regions: list[BBox] = []
        try:
            for el in backend.all_elements(max_elements=250, max_depth=16):
                if el.bbox.area > 0 and is_sensitive_context(
                    el, window_title=el.window_title, app_name=el.app_name
                ):
                    regions.append(el.bbox)
        except Exception:
            return []
        return regions

    def _resolve_with_vlm(
        self,
        backend: UIABackend,
        anchor: UIAElementAnchor,
        step: MacroStep,
        *,
        prefer_point: tuple[int, int] | None = None,
        vlm_enabled: bool = False,
        vlm_min_confidence: float | None = None,
    ) -> tuple[UIElement | None, float, str]:
        description = (step.target_description or anchor.semantic_target or "").strip()
        if not description or not vlm_enabled:
            return None, 0.0, ""
        vlm = self._vlm_backend_or_none(enabled_override=vlm_enabled)
        if vlm is None:
            return None, 0.0, ""
        min_conf = (
            float(vlm_min_confidence)
            if vlm_min_confidence is not None
            else (self.vlm_config.min_confidence if self.vlm_config is not None else 0.55)
        )
        mask_regions = self._sensitive_mask_regions(backend)
        try:
            match = vlm.locate(
                description,
                prefer_point=prefer_point,
                min_confidence=min_conf,
                mask_regions=mask_regions,
            )
        except TimeoutError:
            return None, 0.0, "vlm_timeout"
        except Exception:
            return None, 0.0, "vlm_error"
        if match is None:
            return None, 0.0, "vlm_not_found"
        conf = float(getattr(match, "confidence", 0.0) or 0.0)
        if conf < min_conf:
            return None, conf, "vlm_low_confidence"
        bbox = getattr(match, "bbox", None)
        if bbox is None:
            return None, conf, "vlm_invalid_bbox"
        try:
            bbox_obj = BBox.from_dict(bbox.to_dict() if hasattr(bbox, "to_dict") else dict(bbox))
        except Exception:
            return None, conf, "vlm_invalid_bbox"
        if bbox_obj.area <= 0:
            return None, conf, "vlm_invalid_bbox"
        label = str(getattr(match, "label", "") or "")
        role = str(getattr(match, "role", "") or "vlm")
        return (
            UIElement(
                role=role or "vlm",
                name=label[:160],
                value=str(round(conf, 4)),
                bbox=bbox_obj,
                enabled=True,
                source="vlm",
            ),
            conf,
            "",
        )

    def _resolve_target(
        self,
        backend: UIABackend,
        step: MacroStep,
        *,
        timeout_ms: int,
        min_score: float,
        vlm_enabled: bool = False,
        vlm_min_confidence: float | None = None,
        vlm_notes: list[str] | None = None,
    ) -> tuple[UIElement | None, float, list[UIElement]]:
        anchor = step.anchor
        if anchor is None and not (step.target_description or "").strip():
            return None, 0.0, []
        eff_anchor = anchor if anchor is not None else UIAElementAnchor(semantic_target=step.target_description)
        expected_pt: tuple[int, int] | None = None
        if eff_anchor.window_bbox.area > 0:
            expected_pt = self._translated_reference_point(backend, eff_anchor, step)
        has_uia_identity = any((eff_anchor.name, eff_anchor.automation_id, eff_anchor.runtime_id))
        if has_uia_identity:
            found, score, candidates = resolve_anchor_live(
                backend,
                eff_anchor,
                click_x=step.x,
                click_y=step.y,
                min_score=min_score,
                expected_point=expected_pt,
            )
            if found is not None:
                return found, score, candidates
            found, score = wait_for_element(
                backend,
                eff_anchor,
                timeout_ms=max(0, timeout_ms),
                click_x=step.x,
                click_y=step.y,
                min_score=min_score,
                expected_point=expected_pt,
            )
            if found is not None:
                if not candidates:
                    try:
                        _, _, refreshed_candidates = resolve_anchor_live(
                            backend,
                            eff_anchor,
                            click_x=step.x,
                            click_y=step.y,
                            min_score=min_score,
                            expected_point=expected_pt,
                        )
                        candidates = refreshed_candidates
                    except Exception:
                        pass
                return found, score, candidates
        prefer_fallback = expected_pt if expected_pt is not None else self._anchor_reference_point(eff_anchor, step)
        ocr_match = self._resolve_with_ocr(eff_anchor, step, prefer_point=prefer_fallback)
        if ocr_match is not None:
            ocr_score = float(ocr_match.value or 85.0) if ocr_match.value else 85.0
            return ocr_match, ocr_score, []
        image_match = self._resolve_with_image(eff_anchor, step, prefer_point=prefer_fallback)
        if image_match is not None:
            img_score = float(image_match.value or 0.9)
            return image_match, img_score, []
        vlm_match, vlm_conf, vlm_note = self._resolve_with_vlm(
            backend,
            eff_anchor,
            step,
            prefer_point=prefer_fallback,
            vlm_enabled=vlm_enabled,
            vlm_min_confidence=vlm_min_confidence,
        )
        if vlm_note and vlm_notes is not None:
            vlm_notes.append(vlm_note)
        if vlm_match is not None:
            return vlm_match, vlm_conf, []
        return None, 0.0, []

    def _settle_live_target(
        self,
        backend: UIABackend,
        step: MacroStep,
        resolved: UIElement | None,
        *,
        min_score: float,
        candidates: list[UIElement] | None = None,
        settle_timeout_ms: int = 180,
    ) -> tuple[UIElement | None, bool, list[UIElement]]:
        """Re-probe immediately; only wait briefly if the target's bbox is actively shifting."""
        initial_candidates = list(candidates or [])
        anchor = step.anchor
        if (
            resolved is None
            or settle_timeout_ms <= 0
            or (resolved.source or "uia").casefold() != "uia"
            or anchor is None
            or not any((anchor.name, anchor.automation_id, anchor.runtime_id))
        ):
            return resolved, False, initial_candidates

        def _within_tol(a: BBox, b: BBox, tol: int = 2) -> bool:
            return (
                abs(a.x - b.x) <= tol
                and abs(a.y - b.y) <= tol
                and abs(a.width - b.width) <= tol
                and abs(a.height - b.height) <= tol
            )

        expected_pt = self._translated_reference_point(backend, anchor, step) if anchor.window_bbox.area > 0 else None
        fresh, _, fresh_candidates = resolve_anchor_live(
            backend,
            anchor,
            click_x=step.x,
            click_y=step.y,
            min_score=min_score,
            expected_point=expected_pt,
        )
        latest_candidates = fresh_candidates or initial_candidates
        if fresh is None:
            return resolved, False, initial_candidates
        if _within_tol(fresh.bbox, resolved.bbox):
            return fresh, False, latest_candidates

        latest = fresh
        deadline = time.monotonic() + settle_timeout_ms / 1000.0
        while time.monotonic() < deadline:
            time.sleep(0.035)
            probe, _, probe_candidates = resolve_anchor_live(
                backend,
                anchor,
                click_x=step.x,
                click_y=step.y,
                min_score=min_score,
                expected_point=expected_pt,
            )
            if probe is None:
                break
            if probe_candidates:
                latest_candidates = probe_candidates
            settled = _within_tol(probe.bbox, latest.bbox)
            latest = probe
            if settled:
                break
        return latest, True, latest_candidates

    def _adapt_anchor(
        self,
        step: MacroStep,
        resolved: UIElement | None,
        point: tuple[int, int],
        *,
        backend: UIABackend | None = None,
    ) -> dict[str, Any]:
        """Learn updated target metadata after a successful step; returns changed field names."""
        anchor = step.anchor
        if anchor is None or resolved is None:
            return {}
        changes: dict[str, Any] = {}
        source = (resolved.source or "uia").casefold()
        if source == "uia":
            old_w = int(anchor.bbox.width) if isinstance(anchor.bbox, BBox) else 0
            old_h = int(anchor.bbox.height) if isinstance(anchor.bbox, BBox) else 0
            if resolved.bbox.area > 0 and resolved.bbox != anchor.bbox:
                anchor.bbox = BBox.from_dict(resolved.bbox.to_dict())
                changes["bbox"] = anchor.bbox.to_dict()
                if (
                    anchor.safe_click_rel
                    and old_w > 0
                    and old_h > 0
                    and (
                        abs(resolved.bbox.width - old_w) > old_w * 0.4
                        or abs(resolved.bbox.height - old_h) > old_h * 0.4
                    )
                ):
                    anchor.safe_click_rel = []
                    changes["safe_click_rel"] = []
            if backend is not None:
                live_win = _live_window_bbox(backend)
                if live_win.area > 0 and live_win != anchor.window_bbox:
                    anchor.window_bbox = live_win
                    changes["window_bbox"] = anchor.window_bbox.to_dict()
            for field_name, value in (
                ("name", resolved.name),
                ("role", resolved.role),
                ("automation_id", resolved.automation_id),
                ("runtime_id", resolved.runtime_id),
                ("control_type_id", resolved.control_type_id),
                ("class_name", resolved.class_name),
                ("container_name", resolved.container_name),
                ("container_role", resolved.container_role),
                ("container_automation_id", resolved.container_automation_id),
            ):
                if value and getattr(anchor, field_name) != value:
                    setattr(anchor, field_name, value)
                    changes[field_name] = value
        elif source == "ocr":
            if resolved.bbox.area > 0 and resolved.bbox != anchor.ocr_bbox:
                anchor.ocr_bbox = BBox.from_dict(resolved.bbox.to_dict())
                changes["ocr_bbox"] = anchor.ocr_bbox.to_dict()
            if not any((anchor.name, anchor.automation_id, anchor.runtime_id)):
                if resolved.bbox.area > 0 and resolved.bbox != anchor.bbox:
                    anchor.bbox = BBox.from_dict(resolved.bbox.to_dict())
                    changes["bbox"] = anchor.bbox.to_dict()
        elif source == "image_template":
            if anchor.image_bbox.area > 0:
                if len(anchor.image_offset) >= 2:
                    off_x, off_y = int(anchor.image_offset[0]), int(anchor.image_offset[1])
                else:
                    off_x, off_y = anchor.image_bbox.width // 2, anchor.image_bbox.height // 2
                new_bbox = BBox(
                    int(point[0]) - off_x,
                    int(point[1]) - off_y,
                    anchor.image_bbox.width,
                    anchor.image_bbox.height,
                )
                if new_bbox != anchor.image_bbox:
                    anchor.image_bbox = new_bbox
                    changes["image_bbox"] = anchor.image_bbox.to_dict()
        return changes

    def _target_point(
        self,
        step: MacroStep,
        resolved: UIElement | None,
        *,
        candidates: list[UIElement] | None = None,
        backend: UIABackend | None = None,
    ) -> tuple[int, int]:
        if resolved is not None and resolved.bbox.area > 0:
            if (resolved.source or "uia").casefold() == "uia":
                pool = list(candidates or [])
                click_rel = step.anchor.click_rel if step.anchor is not None else None
                pt = safe_click_point(resolved, siblings=pool, click_rel=click_rel)
                if backend is not None:
                    for _ in range(2):
                        try:
                            hit = backend.probe_element_at_point(pt[0], pt[1])
                        except Exception:
                            hit = None
                        if (
                            hit is not None
                            and hit.enabled
                            and normalize_role(hit.role) in _INTERACTIVE_BLOCKER_ROLES
                            and 0 < hit.bbox.area < resolved.bbox.area * 0.6
                            and (
                                (hit.runtime_id and resolved.runtime_id and hit.runtime_id != resolved.runtime_id)
                                or hit.bbox != resolved.bbox
                            )
                        ):
                            pool.append(hit)
                            next_pt = safe_click_point(resolved, siblings=pool, click_rel=click_rel)
                            if next_pt == pt:
                                break
                            pt = next_pt
                        else:
                            break
                return pt
            return resolved.bbox.center
        # Coordinate-only steps must preserve the exact recorded click point.
        return step.x, step.y

    # ------------------------------------------------------------------ execution
    def _resolve_target_point_with_guard(
        self,
        step: MacroStep,
        resolved: UIElement | None,
        *,
        candidates: list[UIElement] | None = None,
        backend: UIABackend | None = None,
    ) -> tuple[tuple[int, int], dict[str, Any] | None, bool]:
        """Return ``(point, guard_event, blocked_no_safe_point)`` protecting against child icon overlays."""
        if resolved is None or resolved.bbox.area <= 0 or (resolved.source or "uia").casefold() != "uia":
            return self._target_point(step, resolved, candidates=candidates, backend=backend), None, False

        pool = list(candidates or [])
        click_rel = step.anchor.click_rel if step.anchor is not None else None
        raw_pt = safe_click_point(resolved, siblings=[], click_rel=click_rel)
        safe_pt = safe_click_point(resolved, siblings=pool, click_rel=click_rel)

        # Track whether a cross-role interactive child covers the original point
        blocker_hit: UIElement | None = None
        if backend is not None:
            for _ in range(2):
                try:
                    hit = backend.probe_element_at_point(safe_pt[0], safe_pt[1])
                except Exception:
                    hit = None
                if (
                    hit is not None
                    and hit.enabled
                    and normalize_role(hit.role) in _INTERACTIVE_BLOCKER_ROLES
                    and 0 < hit.bbox.area < resolved.bbox.area * 0.95
                    and (
                        (hit.runtime_id and resolved.runtime_id and hit.runtime_id != resolved.runtime_id)
                        or hit.bbox != resolved.bbox
                    )
                    and not (step.anchor is not None and anchor_matches_element(step.anchor, hit))
                ):
                    if blocker_hit is None:
                        blocker_hit = hit
                    pool.append(hit)
                    next_pt = safe_click_point(resolved, siblings=pool, click_rel=click_rel)
                    if next_pt == safe_pt:
                        # No safe interior point found outside the child blocker!
                        ev = {
                            "original": [raw_pt[0], raw_pt[1]],
                            "safe": None,
                            "blocker_role": hit.role,
                            "blocker_name": hit.name[:80],
                        }
                        return safe_pt, ev, True
                    safe_pt = next_pt
                else:
                    break

        if blocker_hit is None and safe_pt != raw_pt:
            for sib in pool:
                if (
                    sib.enabled
                    and normalize_role(sib.role) in _INTERACTIVE_BLOCKER_ROLES
                    and 0 < sib.bbox.area < resolved.bbox.area * 0.95
                    and sib.bbox.contains(raw_pt[0], raw_pt[1], pad=2)
                    and not (step.anchor is not None and anchor_matches_element(step.anchor, sib))
                ):
                    blocker_hit = sib
                    break

        if blocker_hit is not None:
            ev = {
                "original": [raw_pt[0], raw_pt[1]],
                "safe": [safe_pt[0], safe_pt[1]],
                "blocker_role": blocker_hit.role,
                "blocker_name": blocker_hit.name[:80],
            }
            return safe_pt, ev, False
        return safe_pt, None, False

    def _execute(
        self,
        driver: InputDriver,
        step: MacroStep,
        point: tuple[int, int],
        resolved: UIElement | None,
        *,
        focus_before_type: bool,
        backend: UIABackend | None = None,
        paste_text: bool = False,
        idempotent_typing: bool = False,
    ) -> tuple[bool, str]:
        action = (step.action or "click").casefold()
        px, py = int(point[0]), int(point[1])
        if action == "move":
            driver.move_to(px, py)
            return True, "moved"
        if action == "click":
            driver.click(px, py, button=step.button or "left")
            return True, "clicked"
        if action == "double_click":
            driver.double_click(px, py)
            return True, "double_clicked"
        if action == "right_click":
            driver.right_click(px, py)
            return True, "right_clicked"
        if action == "scroll":
            if hasattr(driver, "move_to"):
                driver.move_to(px, py)
            driver.scroll(int(step.scroll_dx), int(step.scroll_dy))
            return True, "scrolled"
        if action == "type_text":
            def _is_focus_mismatch(focus_el: UIElement | None) -> bool:
                if focus_el is None:
                    return False
                if step.anchor is not None and is_nested_editable_focus(
                    step.anchor.bbox, focus_el, expected_app=step.anchor.app_name
                ):
                    return False
                f_role = normalize_role(focus_el.role)
                a_role = normalize_role(step.anchor.role) if step.anchor is not None else ""
                if is_web_root_document(focus_el) and (
                    step.anchor is None
                    or (a_role in _EDITABLE_ROLES and a_role != "document")
                ):
                    return True
                return (
                    f_role in _NON_EDITABLE_FOCUS_ROLES
                    and (
                        step.anchor is None
                        or a_role in _EDITABLE_ROLES
                        or not anchor_matches_element(step.anchor, focus_el)
                    )
                )

            def _poll_focus(*, attempts: int = 3) -> tuple[UIElement | None, bool]:
                last_focus: UIElement | None = None
                for _ in range(max(1, attempts)):
                    time.sleep(0.06)
                    if backend is None:
                        return None, False
                    try:
                        last_focus = backend.focused_element()
                    except Exception:
                        last_focus = None
                    if last_focus is not None:
                        if is_sensitive_context(
                            last_focus,
                            window_title=last_focus.window_title,
                            app_name=last_focus.app_name,
                        ):
                            return last_focus, True
                        if not _is_focus_mismatch(last_focus):
                            return last_focus, False
                return last_focus, False

            live_focus: UIElement | None = None
            did_click_focus = False
            if focus_before_type and resolved is not None and resolved.bbox.area > 0 and not resolved.focused:
                driver.click(px, py, button="left")
                did_click_focus = True
                live_focus, is_sens = _poll_focus(attempts=3)
                if is_sens:
                    return False, "sensitive_focus_blocked"
            if backend is not None:
                if not did_click_focus:
                    try:
                        live_focus = backend.focused_element()
                    except Exception:
                        live_focus = None
                if live_focus is not None:
                    if is_sensitive_context(
                        live_focus,
                        window_title=live_focus.window_title,
                        app_name=live_focus.app_name,
                    ):
                        return False, "sensitive_focus_blocked"
                    mismatch = _is_focus_mismatch(live_focus)
                    if mismatch and focus_before_type and resolved is not None and resolved.bbox.area > 0:
                        driver.click(px, py, button="left")
                        live_focus, is_sens = _poll_focus(attempts=3)
                        if is_sens:
                            return False, "sensitive_focus_blocked"
                        mismatch = _is_focus_mismatch(live_focus)
                    if mismatch:
                        return False, "non_editable_focus"
            if idempotent_typing and not step.clear_first and step.text.strip():
                check_el = live_focus if (live_focus is not None and live_focus.value) else resolved
                if (
                    check_el is not None
                    and not check_el.is_password
                    and not is_web_root_document(check_el)
                    and (check_el.value or "").strip() == step.text.strip()
                ):
                    return True, "typing_already_satisfied"
            if step.clear_first:
                driver.hotkey(["ctrl", "a"])
                driver.press_key("backspace")
            use_paste = bool(paste_text or step.meta.get("paste_text"))
            if use_paste and not _is_terminal_target(backend, step, resolved) and hasattr(driver, "paste_text"):
                driver.paste_text(step.text)
                return True, f"pasted:{len(step.text)}chars"
            driver.type_text(step.text)
            return True, f"typed:{len(step.text)}chars"
        if action == "press_key":
            driver.press_key(step.key)
            return True, f"pressed:{step.key}"
        if action == "hotkey":
            driver.hotkey(step.keys)
            return True, "hotkey:" + "+".join(step.keys)
        return False, f"unsupported_action:{action}"

    def replay(
        self,
        macro: UserMacro | str,
        *,
        on_ui_change: str = "relocate",
        drift_pause_threshold_px: float = 48.0,
        min_anchor_score: float = 28.0,
        step_timeout_ms: int = 1500,
        post_verify_timeout_ms: int = 600,
        verify_post_actions: bool = True,
        speed: float = 1.0,
        start_from_step: int = 1,
        focus_before_type: bool = True,
        dry_run: bool = False,
        adapt: bool = False,
        paste_text: bool = False,
        strict_window: bool = False,
        self_heal: bool = True,
        idempotent_toggles: bool = False,
        idempotent_typing: bool = False,
        strict_ambiguity: bool = False,
        max_consecutive_failures: int = 3,
        check_obstruction: bool = False,
        vlm_fallback: bool | None = None,
        vlm_config: VLMConfig | None = None,
        variables: dict[str, Any] | None = None,
        data_file: str = "",
        data_sheet: str = "",
        row_range: str = "",
        max_iterations: int | None = None,
        _resume_cursor: list[dict[str, Any]] | None = None,
        _initial_log: list[dict[str, Any]] | None = None,
    ) -> ReplayResult:
        """Replay a macro with live UIA re-grounding, fallback chain, and verification.

        Fallback order: UIA -> OCR -> image template -> local VLM (opt-in only).
        Supports nested data-driven ``if``/``loop``/table actions via ``WorkflowEngine``.
        """
        if isinstance(macro, str):
            macro = self.store.require(macro)
        if on_ui_change not in ("relocate", "pause", "fail"):
            raise ValueError("on_ui_change must be one of: 'relocate', 'pause', 'fail'")
        acquired_run_lock = False
        if not dry_run:
            if not self._active_run_lock.acquire(blocking=False):
                return ReplayResult(
                    ok=False,
                    status="failed",
                    macro_id=macro.macro_id,
                    macro_name=macro.name,
                    total_steps=len(macro.steps),
                    reason="replay_already_in_progress",
                )
            acquired_run_lock = True
        try:
            return self._replay_impl(
                macro,
                on_ui_change=on_ui_change,
                drift_pause_threshold_px=drift_pause_threshold_px,
                min_anchor_score=min_anchor_score,
                step_timeout_ms=step_timeout_ms,
                post_verify_timeout_ms=post_verify_timeout_ms,
                verify_post_actions=verify_post_actions,
                speed=speed,
                start_from_step=start_from_step,
                focus_before_type=focus_before_type,
                dry_run=dry_run,
                adapt=adapt,
                paste_text=paste_text,
                strict_window=strict_window,
                self_heal=self_heal,
                idempotent_toggles=idempotent_toggles,
                idempotent_typing=idempotent_typing,
                strict_ambiguity=strict_ambiguity,
                max_consecutive_failures=max_consecutive_failures,
                check_obstruction=check_obstruction,
                vlm_fallback=vlm_fallback,
                vlm_config=vlm_config,
                variables=variables,
                data_file=data_file,
                data_sheet=data_sheet,
                row_range=row_range,
                max_iterations=max_iterations,
                _resume_cursor=_resume_cursor,
                _initial_log=_initial_log,
            )
        finally:
            if acquired_run_lock:
                self._active_run_lock.release()

    def _replay_impl(
        self,
        macro: UserMacro,
        *,
        on_ui_change: str = "relocate",
        drift_pause_threshold_px: float = 48.0,
        min_anchor_score: float = 28.0,
        step_timeout_ms: int = 1500,
        post_verify_timeout_ms: int = 600,
        verify_post_actions: bool = True,
        speed: float = 1.0,
        start_from_step: int = 1,
        focus_before_type: bool = True,
        dry_run: bool = False,
        adapt: bool = False,
        paste_text: bool = False,
        strict_window: bool = False,
        self_heal: bool = True,
        idempotent_toggles: bool = False,
        idempotent_typing: bool = False,
        strict_ambiguity: bool = False,
        max_consecutive_failures: int = 3,
        check_obstruction: bool = False,
        vlm_fallback: bool | None = None,
        vlm_config: VLMConfig | None = None,
        variables: dict[str, Any] | None = None,
        data_file: str = "",
        data_sheet: str = "",
        row_range: str = "",
        max_iterations: int | None = None,
        _resume_cursor: list[dict[str, Any]] | None = None,
        _initial_log: list[dict[str, Any]] | None = None,
    ) -> ReplayResult:
        macro.reindex()
        # Only a real replay replaces any stale automatic pause left by an earlier run.
        if not dry_run:
            self.clear_paused()
        if vlm_config is not None:
            self.vlm_config = vlm_config
            self._vlm_checked = self.vlm_backend is not None
        effective_vlm = self.vlm_fallback if vlm_fallback is None else bool(vlm_fallback)
        vlm_min_conf = self.vlm_config.min_confidence if self.vlm_config is not None else 0.55

        options = {
            "on_ui_change": on_ui_change,
            "drift_pause_threshold_px": float(drift_pause_threshold_px),
            "min_anchor_score": float(min_anchor_score),
            "step_timeout_ms": int(step_timeout_ms),
            "post_verify_timeout_ms": int(post_verify_timeout_ms),
            "verify_post_actions": bool(verify_post_actions),
            "speed": float(speed),
            "start_from_step": int(start_from_step),
            "focus_before_type": bool(focus_before_type),
            "dry_run": bool(dry_run),
            "adapt": bool(adapt),
            "paste_text": bool(paste_text),
            "strict_window": bool(strict_window),
            "self_heal": bool(self_heal),
            "idempotent_toggles": bool(idempotent_toggles),
            "idempotent_typing": bool(idempotent_typing),
            "strict_ambiguity": bool(strict_ambiguity),
            "max_consecutive_failures": int(max_consecutive_failures),
            "check_obstruction": bool(check_obstruction),
            "vlm_fallback": bool(effective_vlm),
            "max_iterations": max_iterations,
        }
        log: list[dict[str, Any]] = list(_initial_log or [])
        result = ReplayResult(
            ok=False,
            status="failed",
            macro_id=macro.macro_id,
            macro_name=macro.name,
            total_steps=len(macro.steps),
            dry_run=bool(dry_run),
            log=log,
        )
        if not macro.steps:
            result.ok = True
            result.status = "completed"
            result.reason = "empty_macro"
            return result

        try:
            backend = self._ensure_backend()
            driver = None if dry_run else self._ensure_driver()
        except Exception as exc:
            result.reason = f"runtime_unavailable: {exc}"
            return result

        runtime_vars: dict[str, Any] = dict(variables or {})
        if data_file:
            try:
                loaded_rows = load_table(data_file, sheet=data_sheet, row_range=row_range)
                runtime_vars["rows"] = loaded_rows
                log.append({"step": 0, "action": "load_table", "event": "table_loaded", "var_name": "rows", "rows": len(loaded_rows)})
            except TableError as exc:
                result.reason = f"table_error: {exc}"
                return result

        speed_factor = max(0.0, min(10.0, float(speed)))
        self.reset_stop()
        start_at = max(1, int(start_from_step))
        # Steps before the resume point are already considered done (including an action that
        # completed before its post-condition paused).
        steps_done = max(0, min(len(macro.steps), start_at - 1))
        breaker = ClickCircuitBreaker(max_failures=max(1, int(max_consecutive_failures)))
        inflight_state: dict[str, Any] | None = None
        run_id = uuid.uuid4().hex[:12]

        def _run_one(step: MacroStep) -> ReplayResult | None:
            nonlocal steps_done, inflight_state
            if self._stop_event.is_set():
                return self._fail(macro, step, reason="stopped_by_user", steps_done=steps_done, log=log)
            manual_pause = self._wait_manual_pause(macro)
            if manual_pause is not None:
                manual_pause.total_steps = len(macro.steps)
                manual_pause.steps_done = steps_done
                return manual_pause
            if self._stop_event.is_set():
                return self._fail(macro, step, reason="stopped_by_user", steps_done=steps_done, log=log)

            started = time.perf_counter()
            if step.wait_before_ms > 0 and not dry_run:
                time.sleep(
                    (step.wait_before_ms / 1000.0) / max(0.1, speed_factor)
                    if speed_factor
                    else step.wait_before_ms / 1000.0
                )

            if step.sensitive or (step.anchor is not None and (step.anchor.sensitive or step.anchor.is_password)):
                return self._fail(macro, step, reason="sensitive_step_not_replayable", steps_done=steps_done, log=log)

            if strict_window and step.anchor is not None and step.anchor.app_name:
                live_app, _ = _live_window_context(backend)
                if live_app and normalize_text(live_app) != normalize_text(step.anchor.app_name):
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "window_context_mismatch",
                            "expected_app": step.anchor.app_name,
                            "actual_app": live_app,
                        }
                    )
                    if on_ui_change == "fail":
                        return self._fail(macro, step, reason="window_context_mismatch", steps_done=steps_done, log=log)
                    return self._pause(macro, step, reason="window_context_mismatch", steps_done=steps_done, log=log, options=options)

            vlm_notes: list[str] = []
            resolved, score, candidates = self._resolve_target(
                backend,
                step,
                timeout_ms=step_timeout_ms,
                min_score=min_anchor_score,
                vlm_enabled=effective_vlm,
                vlm_min_confidence=vlm_min_conf,
                vlm_notes=vlm_notes,
            )
            has_identity = (
                step.anchor is not None
                and (
                    any((step.anchor.name, step.anchor.automation_id, step.anchor.runtime_id))
                    or bool((step.anchor.ocr_text or "").strip())
                    or bool((step.anchor.image_template or "").strip())
                    or bool((step.anchor.semantic_target or "").strip())
                )
            ) or bool((step.target_description or "").strip())
            if has_identity and resolved is None:
                entry: dict[str, Any] = {
                    "step": step.step_index,
                    "action": step.action,
                    "event": "anchor_missing",
                    "score": round(float(score), 1),
                }
                if vlm_notes:
                    entry["vlm_note"] = vlm_notes[-1]
                log.append(entry)
                if on_ui_change in ("pause", "relocate"):
                    return self._pause(macro, step, reason="anchor_missing", steps_done=steps_done, log=log, options=options)
                return self._fail(macro, step, reason="anchor_missing", steps_done=steps_done, log=log)

            if resolved is not None and not dry_run:
                resolved, did_settle, candidates = self._settle_live_target(
                    backend,
                    step,
                    resolved,
                    min_score=min_anchor_score,
                    candidates=candidates,
                )
                if did_settle and resolved is not None:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "target_settled",
                            "bbox": resolved.bbox.to_dict(),
                        }
                    )

            if resolved is not None and not resolved.enabled:
                log.append({"step": step.step_index, "action": step.action, "event": "target_disabled"})
                if on_ui_change in ("pause", "relocate"):
                    return self._pause(macro, step, reason="target_disabled", steps_done=steps_done, log=log, options=options)
                return self._fail(macro, step, reason="target_disabled", steps_done=steps_done, log=log)

            if (
                strict_ambiguity
                and resolved is not None
                and (resolved.source or "uia").casefold() == "uia"
                and step.anchor is not None
                and len(candidates) >= 2
            ):
                expected_pt = (
                    self._translated_reference_point(backend, step.anchor, step)
                    if step.anchor.window_bbox.area > 0
                    else None
                )
                scored_rows = score_candidates_with_ordinals(
                    backend,
                    step.anchor,
                    candidates,
                    click_x=step.x,
                    click_y=step.y,
                    expected_point=expected_pt,
                )
                scored_cands = [(sc, el) for sc, el, _bd in scored_rows]
                if is_ambiguous_resolution(step.anchor, scored_cands, min_score=min_anchor_score):
                    log.append({"step": step.step_index, "action": step.action, "event": "ambiguous_target"})
                    if on_ui_change == "fail":
                        return self._fail(macro, step, reason="ambiguous_target", steps_done=steps_done, log=log)
                    return self._pause(macro, step, reason="ambiguous_target", steps_done=steps_done, log=log, options=options)

            if resolved is not None and resolved.source == "ocr":
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "ocr_fallback_used",
                        "text": resolved.name,
                        "bbox": resolved.bbox.to_dict(),
                    }
                )
            elif resolved is not None and resolved.source == "image_template":
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "image_fallback_used",
                        "point": list(resolved.bbox.center),
                        "score": float(resolved.value or 0.0),
                    }
                )
            elif resolved is not None and resolved.source == "vlm":
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "vlm_fallback_used",
                        "bbox": resolved.bbox.to_dict(),
                        "confidence": round(float(score), 4),
                        "label": resolved.name[:160],
                        "role": resolved.role[:48],
                    }
                )

            before_pressed = ""
            if resolved is not None and step.anchor is not None:
                before_pressed = element_pressed_state(resolved)
                if (
                    idempotent_toggles
                    and (step.action or "").casefold() == "click"
                    and step.post_condition.expected_toggle_after
                    and before_pressed == step.post_condition.expected_toggle_after
                ):
                    steps_done += 1
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "already_satisfied",
                            "toggle_state": before_pressed,
                        }
                    )
                    return None
                if step.anchor.pressed_before and before_pressed and before_pressed != step.anchor.pressed_before:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "pre_state_mismatch",
                            "expected": step.anchor.pressed_before,
                            "actual": before_pressed,
                        }
                    )
                    if on_ui_change == "fail":
                        return self._fail(macro, step, reason="pre_state_mismatch", steps_done=steps_done, log=log)
                    return self._pause(macro, step, reason="pre_state_mismatch", steps_done=steps_done, log=log, options=options)

            step_sig = f"{step.step_index}:{step.action}:{step.anchor.display_name if step.anchor is not None else ''}"
            if (step.action or "").casefold() in ("click", "double_click", "right_click", "type_text"):
                decision = verify_and_adjust_click_point(
                    backend,
                    step,
                    resolved,
                    candidates=candidates,
                    check_obstruction=bool(
                        check_obstruction and (step.action or "").casefold() in ("click", "double_click", "right_click")
                    ),
                )
                point = decision.point
                if not decision.ok:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": decision.event or decision.reason,
                            **decision.detail,
                        }
                    )
                    if breaker.record_failure(step_sig, decision.reason):
                        log.append({"step": step.step_index, "action": step.action, "event": "circuit_breaker_tripped", "reason": decision.reason})
                        return self._fail(macro, step, reason="circuit_breaker_tripped", steps_done=steps_done, log=log)
                    if decision.reason == "unexpected_sensitive_target":
                        return self._fail(macro, step, reason="unexpected_sensitive_target", steps_done=steps_done, log=log)
                    if on_ui_change in ("pause", "relocate"):
                        return self._pause(
                            macro, step, reason=decision.reason, steps_done=steps_done, log=log, options=options
                        )
                    return self._fail(macro, step, reason=decision.reason, steps_done=steps_done, log=log)
                if decision.adjusted:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "cross_role_blocker_guarded",
                            **decision.detail,
                        }
                    )
                    if (adapt or self_heal) and step.anchor is not None and decision.learned_safe_rel:
                        if step.anchor.safe_click_rel != decision.learned_safe_rel:
                            step.anchor.safe_click_rel = list(decision.learned_safe_rel)
                            try:
                                self.store.save(macro, reason="adapt")
                            except Exception:
                                logger.debug("Could not persist learned safe_click_rel", exc_info=True)
            else:
                point = self._target_point(step, resolved, candidates=candidates, backend=backend)
            drift = 0.0
            if resolved is not None and step.anchor is not None:
                if (resolved.source or "uia").casefold() == "uia" and step.anchor.bbox.area > 0:
                    old_point = safe_click_point(
                        UIElement(bbox=step.anchor.bbox),
                        click_rel=step.anchor.click_rel,
                    )
                    point_drift = math.hypot(point[0] - old_point[0], point[1] - old_point[1])
                    center_drift = math.hypot(
                        resolved.bbox.center[0] - step.anchor.bbox.center[0],
                        resolved.bbox.center[1] - step.anchor.bbox.center[1],
                    )
                    drift = min(point_drift, center_drift)
                else:
                    old_point = self._anchor_reference_point(step.anchor, step)
                    drift = math.hypot(point[0] - old_point[0], point[1] - old_point[1])
                if drift > float(drift_pause_threshold_px):
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "drift_detected",
                            "drift_px": round(drift, 1),
                            "old": list(old_point),
                            "new": list(point),
                        }
                    )
                    if on_ui_change == "pause":
                        return self._pause(macro, step, reason="layout_drift_paused", steps_done=steps_done, log=log, options=options)
                    if on_ui_change == "fail":
                        return self._fail(macro, step, reason="layout_drift", steps_done=steps_done, log=log)

            if dry_run:
                steps_done += 1
                target_label = (
                    step.anchor.display_name
                    if step.anchor is not None
                    else (step.target_description[:60] if step.target_description else "")
                )
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "dry_run_plan",
                        "target": target_label,
                        "point": [point[0], point[1]],
                        "drift_px": round(drift, 1),
                        "anchor_score": round(float(score), 1),
                        "would_verify": bool(verify_post_actions and not step.post_condition.is_empty()),
                        "ms": round((time.perf_counter() - started) * 1000.0, 1),
                    }
                )
                return None

            if driver is None:  # pragma: no cover - defensive
                return self._fail(macro, step, reason="input_driver_unavailable", steps_done=steps_done, log=log)
            inflight_state = {
                "run_id": run_id,
                "macro_id": macro.macro_id,
                "macro_name": macro.name,
                "macro_revision": compute_macro_revision(macro),
                "step_fingerprint": compute_step_fingerprint(step),
                "step_dict": _sanitize_inflight_step_dict(step),
                "phase": "dispatched",
                "paused_on_step": step.step_index,
                "resume_from_step": step.step_index,
                "after_action": False,
                "reason": "interrupted_inflight",
                "paused_at": time.time(),
                "options": dict(options),
            }
            executed, detail = self._execute(
                driver,
                step,
                point,
                resolved,
                focus_before_type=focus_before_type,
                backend=backend,
                paste_text=paste_text,
                idempotent_typing=idempotent_typing,
            )
            if not executed:
                inflight_state = None
                if breaker.record_failure(step_sig, detail):
                    log.append({"step": step.step_index, "action": step.action, "event": "circuit_breaker_tripped", "reason": detail})
                    return self._fail(macro, step, reason="circuit_breaker_tripped", steps_done=steps_done, log=log)
                if detail == "non_editable_focus":
                    log.append({"step": step.step_index, "action": step.action, "event": "non_editable_focus"})
                    if on_ui_change in ("pause", "relocate"):
                        return self._pause(macro, step, reason="non_editable_focus", steps_done=steps_done, log=log, options=options, after_action=False)
                return self._fail(macro, step, reason=detail, steps_done=steps_done, log=log)
            if detail == "typing_already_satisfied":
                inflight_state = None
                breaker.record_success(step_sig)
                steps_done += 1
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "already_satisfied",
                        "detail": detail,
                    }
                )
                return None

            post_delay = max(0, int(step.post_delay_ms)) / 1000.0
            if post_delay:
                time.sleep(post_delay / max(0.1, speed_factor) if speed_factor else post_delay)

            if verify_post_actions and not step.post_condition.is_empty():
                ok_post, note = verify_post_condition(
                    backend,
                    step,
                    resolved_center=point,
                    timeout_ms=post_verify_timeout_ms,
                )
                if not ok_post:
                    inflight_state = None
                    log.append({"step": step.step_index, "action": step.action, "event": "post_condition_failed", "detail": note})
                    if breaker.record_failure(step_sig, note):
                        log.append({"step": step.step_index, "action": step.action, "event": "circuit_breaker_tripped", "reason": note})
                        return self._fail(macro, step, reason="circuit_breaker_tripped", steps_done=steps_done, log=log)
                    if on_ui_change in ("pause", "relocate"):
                        return self._pause(macro, step, reason=note, steps_done=steps_done, log=log, options=options, after_action=True)
                    return self._fail(macro, step, reason=note, steps_done=steps_done, log=log)
            inflight_state = None
            breaker.record_success(step_sig)

            if self_heal and resolved is not None and (resolved.source or "").casefold() in ("ocr", "image_template", "vlm"):
                heal_outcome = attempt_self_heal(
                    backend,
                    step,
                    resolved,
                    point,
                    fallback_confidence=score,
                    vlm_min_confidence=vlm_min_conf,
                )
                if heal_outcome.healed:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "anchor_self_healed",
                            "source": heal_outcome.fallback_source,
                            "confidence": round(heal_outcome.fallback_confidence, 4),
                            "uia_score": round(heal_outcome.uia_score, 1),
                            "fields": list(heal_outcome.changed_fields),
                        }
                    )
                    try:
                        self.store.save(macro, reason="self_heal")
                    except Exception:
                        logger.debug("Could not persist self-healed macro", exc_info=True)
                elif heal_outcome.reason not in ("not_fallback_source", "no_anchor", "unchanged"):
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "anchor_self_heal_skipped",
                            "source": heal_outcome.fallback_source,
                            "reason": heal_outcome.reason,
                        }
                    )

            if adapt:
                adapted_fields = self._adapt_anchor(step, resolved, point, backend=backend)
                if adapted_fields:
                    log.append({"step": step.step_index, "action": step.action, "event": "anchor_adapted", "fields": sorted(adapted_fields)})
                    try:
                        self.store.save(macro, reason="adapt")
                    except Exception:
                        logger.debug("Could not persist adapted macro", exc_info=True)

            steps_done += 1
            log.append(
                {
                    "step": step.step_index,
                    "action": step.action,
                    "event": "step_ok",
                    "detail": detail,
                    "point": [point[0], point[1]],
                    "drift_px": round(drift, 1),
                    "anchor_score": round(float(score), 1),
                    "ms": round((time.perf_counter() - started) * 1000.0, 1),
                }
            )
            return None

        try:
            if has_control_flow_or_data(macro.steps) or _resume_cursor or runtime_vars:
                engine = WorkflowEngine(
                    backend=backend,
                    ocr_backend=self._ocr_backend_or_none(),
                    image_backend=self._image_backend_or_none(),
                    max_iterations_override=max_iterations,
                    dry_run=bool(dry_run),
                )

                def _save_cursor(cursor_snap: list[dict[str, Any]], saved_vars: dict[str, Any]) -> None:
                    with self._state_lock:
                        if self._paused is not None:
                            self._paused["cursor_stack"] = cursor_snap
                            self._paused["variables"] = saved_vars
                            try:
                                self.store.save_paused_state(self._paused)
                            except Exception:
                                pass
                        elif inflight_state is not None:
                            inflight_state["cursor_stack"] = cursor_snap
                            inflight_state["variables"] = saved_vars

                stopped_result, _final_vars = engine.run(
                    macro,
                    variables=runtime_vars,
                    log=log,
                    run_atomic=lambda rendered_step, _env: _run_one(rendered_step),
                    fail_step=lambda bad_step, reason: self._fail(macro, bad_step, reason=reason, steps_done=steps_done, log=log),
                    start_from_step=start_at,
                    resume_cursor=_resume_cursor,
                    on_pause_cursor=_save_cursor,
                )
                if stopped_result is not None:
                    result = stopped_result
                    return result
            else:
                for step in macro.steps:
                    if step.step_index < start_at:
                        continue
                    stopped = _run_one(step)
                    if stopped is not None:
                        result = stopped
                        return result

            if not dry_run:
                self.clear_paused()
            result.ok = True
            result.status = "completed"
            result.steps_done = steps_done
            result.reason = "dry_run" if dry_run else "completed"
            result.dry_run = bool(dry_run)
            return result
        finally:
            if inflight_state is not None and not dry_run:
                with self._state_lock:
                    self._paused = dict(inflight_state)
                try:
                    self.store.save_paused_state(inflight_state)
                except Exception:
                    logger.debug("Could not persist interrupted inflight state", exc_info=True)
            if driver is not None and not result.ok and hasattr(driver, "release_all_keys"):
                try:
                    driver.release_all_keys()
                except Exception:
                    pass

    def resume_paused_replay(
        self,
        *,
        macro: UserMacro | None = None,
        allow_modified_macro: bool = False,
        force_retry_inflight: bool = False,
        **overrides: Any,
    ) -> ReplayResult:
        """Resume from the last automatic pause; re-grounds the paused step on live UIA.

        Works across processes: the pause state is persisted next to the macro store.
        """
        with self._state_lock:
            paused = dict(self._paused) if self._paused is not None else None
        if paused is None:
            checked_fn = getattr(self.store, "load_paused_state_checked", None)
            if callable(checked_fn):
                paused, load_err = checked_fn()
                if load_err:
                    return ReplayResult(ok=False, status="failed", reason=load_err)
            else:
                paused = self.store.load_paused_state()
        if paused is None:
            return ReplayResult(ok=False, status="failed", reason="no_paused_replay")
        macro_obj = macro
        if macro_obj is None:
            macro_obj = self.store.get(str(paused.get("macro_id") or ""))
        if macro_obj is None:
            return ReplayResult(
                ok=False,
                status="failed",
                macro_id=str(paused.get("macro_id") or ""),
                reason="paused_macro_not_found",
            )
        macro_obj.reindex()
        paused_rev = str(paused.get("macro_revision") or "")
        if paused_rev and paused_rev != compute_macro_revision(macro_obj) and not allow_modified_macro:
            return ReplayResult(
                ok=False,
                status="failed",
                macro_id=macro_obj.macro_id,
                macro_name=macro_obj.name,
                paused_on_step=int(paused.get("paused_on_step") or 0),
                total_steps=len(macro_obj.steps),
                reason="macro_modified_since_pause",
            )

        options = dict(paused.get("options") or {})
        options.update(overrides)
        initial_log: list[dict[str, Any]] = []
        advance_nested_cursor = False
        if paused.get("phase") == "dispatched":
            p_idx = int(paused.get("paused_on_step") or 0)
            if isinstance(paused.get("step_dict"), dict):
                p_step: MacroStep | None = MacroStep.from_dict(paused["step_dict"], default_index=p_idx or 1)
            elif 1 <= p_idx <= len(macro_obj.steps):
                p_step = macro_obj.steps[p_idx - 1]
            else:
                p_step = None
            if p_step is not None and not p_step.post_condition.is_empty():
                try:
                    ok_post, _note = verify_post_condition(self._ensure_backend(), p_step, timeout_ms=120)
                except Exception:
                    ok_post = False
                if ok_post:
                    if isinstance(paused.get("cursor_stack"), list) and paused.get("cursor_stack"):
                        advance_nested_cursor = True
                    else:
                        options["start_from_step"] = p_step.step_index + 1
                    initial_log.append(
                        {
                            "step": p_step.step_index,
                            "action": p_step.action,
                            "event": "inflight_verified_already_applied",
                        }
                    )
                elif not force_retry_inflight:
                    return ReplayResult(
                        ok=False,
                        status="paused",
                        macro_id=macro_obj.macro_id,
                        macro_name=macro_obj.name,
                        paused_on_step=p_step.step_index,
                        total_steps=len(macro_obj.steps),
                        reason="uncertain_inflight_step",
                    )
            elif (
                p_step is not None
                and (p_step.action or "").casefold()
                in ("click", "double_click", "right_click", "type_text", "press_key", "hotkey")
                and not force_retry_inflight
            ):
                return ReplayResult(
                    ok=False,
                    status="paused",
                    macro_id=macro_obj.macro_id,
                    macro_name=macro_obj.name,
                    paused_on_step=p_step.step_index,
                    total_steps=len(macro_obj.steps),
                    reason="uncertain_inflight_step",
                )

        if not bool(options.get("dry_run", False)):
            self.clear_paused()
        if "start_from_step" not in overrides and "start_from_step" not in options:
            options["start_from_step"] = int(paused.get("resume_from_step") or paused.get("paused_on_step") or 1)
        elif "start_from_step" not in overrides and paused.get("phase") != "dispatched":
            options["start_from_step"] = int(paused.get("resume_from_step") or paused.get("paused_on_step") or 1)
        if "cursor_stack" in paused and "_resume_cursor" not in overrides:
            import copy

            cursor_copy = copy.deepcopy(paused.get("cursor_stack"))
            if advance_nested_cursor and isinstance(cursor_copy, list) and cursor_copy:
                cursor_copy[-1]["index"] = int(cursor_copy[-1].get("index") or 0) + 1
            options["_resume_cursor"] = cursor_copy
        if "variables" in paused and "variables" not in overrides:
            options["variables"] = deserialize_variables(paused.get("variables"))
        if initial_log:
            options["_initial_log"] = initial_log
        return self.replay(macro_obj, **options)
