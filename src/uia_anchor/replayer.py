"""Real-time UIA-verified macro replayer with drift relocation and pause/resume."""

from __future__ import annotations

import logging
import math
import threading
import time
from typing import Any

from uia_anchor.input_driver import InputDriver, PynputInputDriver
from uia_anchor.models import (
    BBox,
    MacroStep,
    ReplayResult,
    UIAElementAnchor,
    UIElement,
    UserMacro,
)
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import (
    UIABackend,
    WindowsUIABackend,
    element_pressed_state,
    resolve_anchor_live,
    wait_for_element,
)
from uia_anchor.verify import verify_post_condition

logger = logging.getLogger(__name__)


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
        self._paused: dict[str, Any] | None = None
        self._pause_gate = threading.Event()
        self._pause_gate.set()
        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()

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
            "macro_id": macro.macro_id,
            "macro_name": macro.name,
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

    def _resolve_with_ocr(self, anchor: UIAElementAnchor, step: MacroStep) -> UIElement | None:
        if not (anchor.ocr_text or "").strip():
            return None
        backend = self._ocr_backend_or_none()
        if backend is None:
            return None
        prefer = anchor.ocr_bbox.center if anchor.ocr_bbox.area > 0 else (step.x, step.y)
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

    def _resolve_with_image(self, anchor: UIAElementAnchor, step: MacroStep) -> UIElement | None:
        if not (anchor.image_template or "").strip():
            return None
        backend = self._image_backend_or_none()
        if backend is None:
            return None
        prefer = self._anchor_reference_point(anchor, step)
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
        if len(anchor.image_offset) >= 2:
            offset_x, offset_y = int(anchor.image_offset[0]), int(anchor.image_offset[1])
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

    def _resolve_target(
        self,
        backend: UIABackend,
        step: MacroStep,
        *,
        timeout_ms: int,
        min_score: float,
    ) -> tuple[UIElement | None, float]:
        anchor = step.anchor
        if anchor is None:
            return None, 0.0
        has_uia_identity = any((anchor.name, anchor.automation_id, anchor.runtime_id))
        if has_uia_identity:
            found, score, _ = resolve_anchor_live(
                backend,
                anchor,
                click_x=step.x,
                click_y=step.y,
                min_score=min_score,
            )
            if found is not None:
                return found, score
            found, score = wait_for_element(
                backend,
                anchor,
                timeout_ms=max(0, timeout_ms),
                click_x=step.x,
                click_y=step.y,
                min_score=min_score,
            )
            if found is not None:
                return found, score
        ocr_match = self._resolve_with_ocr(anchor, step)
        if ocr_match is not None:
            return ocr_match, 50.0
        image_match = self._resolve_with_image(anchor, step)
        if image_match is not None:
            return image_match, 50.0
        return None, 0.0

    def _adapt_anchor(self, step: MacroStep, resolved: UIElement | None, point: tuple[int, int]) -> dict[str, Any]:
        """Learn updated target metadata after a successful step; returns changed field names."""
        anchor = step.anchor
        if anchor is None or resolved is None:
            return {}
        changes: dict[str, Any] = {}
        source = (resolved.source or "uia").casefold()
        if source == "uia":
            if resolved.bbox.area > 0 and resolved.bbox != anchor.bbox:
                anchor.bbox = BBox.from_dict(resolved.bbox.to_dict())
                changes["bbox"] = anchor.bbox.to_dict()
            for field_name, value in (
                ("name", resolved.name),
                ("role", resolved.role),
                ("automation_id", resolved.automation_id),
                ("runtime_id", resolved.runtime_id),
                ("control_type_id", resolved.control_type_id),
                ("class_name", resolved.class_name),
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

    def _target_point(self, step: MacroStep, resolved: UIElement | None) -> tuple[int, int]:
        if resolved is not None and resolved.bbox.area > 0:
            return resolved.bbox.center
        # Coordinate-only steps must preserve the exact recorded click point.
        return step.x, step.y

    # ------------------------------------------------------------------ execution
    def _execute(
        self,
        driver: InputDriver,
        step: MacroStep,
        point: tuple[int, int],
        resolved: UIElement | None,
        *,
        focus_before_type: bool,
    ) -> tuple[bool, str]:
        action = (step.action or "click").casefold()
        px, py = int(point[0]), int(point[1])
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
            if focus_before_type and resolved is not None and resolved.bbox.area > 0 and not resolved.focused:
                fc = resolved.bbox.center
                driver.click(int(fc[0]), int(fc[1]), button="left")
                time.sleep(0.06)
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
    ) -> ReplayResult:
        """Replay a macro with live UIA re-grounding and verification.

        ``on_ui_change``:
          - ``"relocate"``: target found at a new location within drift threshold is used automatically;
            if the target disappears entirely, replay pauses for user intervention.
          - ``"pause"``: any drift beyond threshold or missing target pauses replay.
          - ``"fail"``: any drift beyond threshold or missing target fails replay.

        ``dry_run=True`` resolves live targets and computes the planned click points/logs without
        sending any mouse or keyboard input (no InputDriver is created).

        ``adapt=True`` updates successful step anchors with the live target location/identity
        (UIA bbox/identity, OCR bbox, or matched image-template bbox) and persists the macro.
        """
        if isinstance(macro, str):
            macro = self.store.require(macro)
        if on_ui_change not in ("relocate", "pause", "fail"):
            raise ValueError("on_ui_change must be one of: 'relocate', 'pause', 'fail'")
        macro.reindex()
        # A brand-new replay replaces any stale automatic pause left by an earlier run.
        self.clear_paused()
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
        }
        log: list[dict[str, Any]] = []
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

        speed_factor = max(0.0, min(10.0, float(speed)))
        self.reset_stop()
        start_at = max(1, int(start_from_step))
        # Steps before the resume point are already considered done (including an action that
        # completed before its post-condition paused).
        steps_done = max(0, min(len(macro.steps), start_at - 1))
        for step in macro.steps:
            if step.step_index < start_at:
                continue
            if self._stop_event.is_set():
                return self._fail(
                    macro,
                    step,
                    reason="stopped_by_user",
                    steps_done=steps_done,
                    log=log,
                )
            manual_pause = self._wait_manual_pause(macro)
            if manual_pause is not None:
                manual_pause.total_steps = len(macro.steps)
                manual_pause.steps_done = steps_done
                return manual_pause
            if self._stop_event.is_set():
                return self._fail(
                    macro,
                    step,
                    reason="stopped_by_user",
                    steps_done=steps_done,
                    log=log,
                )

            started = time.perf_counter()
            if step.wait_before_ms > 0 and not dry_run:
                time.sleep((step.wait_before_ms / 1000.0) / max(0.1, speed_factor) if speed_factor else step.wait_before_ms / 1000.0)

            if step.sensitive or (step.anchor is not None and (step.anchor.sensitive or step.anchor.is_password)):
                return self._fail(
                    macro,
                    step,
                    reason="sensitive_step_not_replayable",
                    steps_done=steps_done,
                    log=log,
                )

            resolved, score = self._resolve_target(
                backend,
                step,
                timeout_ms=step_timeout_ms,
                min_score=min_anchor_score,
            )
            has_identity = step.anchor is not None and (
                any((step.anchor.name, step.anchor.automation_id, step.anchor.runtime_id))
                or bool((step.anchor.ocr_text or "").strip())
                or bool((step.anchor.image_template or "").strip())
            )
            if has_identity and resolved is None:
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "anchor_missing",
                        "score": round(float(score), 1),
                    }
                )
                if on_ui_change in ("pause", "relocate"):
                    return self._pause(
                        macro,
                        step,
                        reason="anchor_missing",
                        steps_done=steps_done,
                        log=log,
                        options=options,
                    )
                return self._fail(
                    macro,
                    step,
                    reason="anchor_missing",
                    steps_done=steps_done,
                    log=log,
                )

            if resolved is not None and not resolved.enabled:
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "target_disabled",
                    }
                )
                if on_ui_change in ("pause", "relocate"):
                    return self._pause(
                        macro,
                        step,
                        reason="target_disabled",
                        steps_done=steps_done,
                        log=log,
                        options=options,
                    )
                return self._fail(
                    macro,
                    step,
                    reason="target_disabled",
                    steps_done=steps_done,
                    log=log,
                )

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

            before_pressed = ""
            if resolved is not None and step.anchor is not None:
                before_pressed = element_pressed_state(resolved)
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
                        return self._fail(
                            macro,
                            step,
                            reason="pre_state_mismatch",
                            steps_done=steps_done,
                            log=log,
                        )
                    return self._pause(
                        macro,
                        step,
                        reason="pre_state_mismatch",
                        steps_done=steps_done,
                        log=log,
                        options=options,
                    )

            point = self._target_point(step, resolved)
            drift = 0.0
            if resolved is not None and step.anchor is not None:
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
                        return self._pause(
                            macro,
                            step,
                            reason="layout_drift_paused",
                            steps_done=steps_done,
                            log=log,
                            options=options,
                        )
                    if on_ui_change == "fail":
                        return self._fail(
                            macro,
                            step,
                            reason="layout_drift",
                            steps_done=steps_done,
                            log=log,
                        )

            if dry_run:
                steps_done += 1
                log.append(
                    {
                        "step": step.step_index,
                        "action": step.action,
                        "event": "dry_run_plan",
                        "target": step.anchor.display_name if step.anchor is not None else "",
                        "point": [point[0], point[1]],
                        "drift_px": round(drift, 1),
                        "anchor_score": round(float(score), 1),
                        "would_verify": bool(verify_post_actions and not step.post_condition.is_empty()),
                        "ms": round((time.perf_counter() - started) * 1000.0, 1),
                    }
                )
                continue

            if driver is None:  # pragma: no cover - defensive; driver is always created before non-dry-run loop
                return self._fail(
                    macro,
                    step,
                    reason="input_driver_unavailable",
                    steps_done=steps_done,
                    log=log,
                )
            executed, detail = self._execute(
                driver,
                step,
                point,
                resolved,
                focus_before_type=focus_before_type,
            )
            if not executed:
                return self._fail(
                    macro,
                    step,
                    reason=detail,
                    steps_done=steps_done,
                    log=log,
                )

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
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "post_condition_failed",
                            "detail": note,
                        }
                    )
                    if on_ui_change in ("pause", "relocate"):
                        return self._pause(
                            macro,
                            step,
                            reason=note,
                            steps_done=steps_done,
                            log=log,
                            options=options,
                            after_action=True,
                        )
                    return self._fail(
                        macro,
                        step,
                        reason=note,
                        steps_done=steps_done,
                        log=log,
                    )

            if adapt:
                adapted_fields = self._adapt_anchor(step, resolved, point)
                if adapted_fields:
                    log.append(
                        {
                            "step": step.step_index,
                            "action": step.action,
                            "event": "anchor_adapted",
                            "fields": sorted(adapted_fields),
                        }
                    )
                    try:
                        self.store.save(macro)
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

        self.clear_paused()
        result.ok = True
        result.status = "completed"
        result.steps_done = steps_done
        result.reason = "dry_run" if dry_run else "completed"
        result.dry_run = bool(dry_run)
        return result

    def resume_paused_replay(
        self,
        *,
        macro: UserMacro | None = None,
        **overrides: Any,
    ) -> ReplayResult:
        """Resume from the last automatic pause; re-grounds the paused step on live UIA.

        Works across processes: the pause state is persisted next to the macro store.
        """
        with self._state_lock:
            paused = dict(self._paused) if self._paused is not None else None
        if paused is None:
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
        self.clear_paused()
        options = dict(paused.get("options") or {})
        options.update(overrides)
        if "start_from_step" not in overrides:
            options["start_from_step"] = int(paused.get("resume_from_step") or paused.get("paused_on_step") or 1)
        return self.replay(macro_obj, **options)
