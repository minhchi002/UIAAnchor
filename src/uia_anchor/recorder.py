"""Record human mouse/keyboard demonstrations anchored to UIA semantics."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
)
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import UIABackend, WindowsUIABackend, enable_dpi_awareness
from uia_anchor.verify import compute_role_ordinal, is_sensitive_context, redact_accidental_secrets

logger = logging.getLogger(__name__)

_NAV_KEYS = frozenset(
    {
        "enter",
        "return",
        "tab",
        "escape",
        "esc",
        "backspace",
        "delete",
        "del",
        "insert",
        "home",
        "end",
        "page_up",
        "page_down",
        "up",
        "down",
        "left",
        "right",
        "space",
        "f1",
        "f2",
        "f3",
        "f4",
        "f5",
        "f6",
        "f7",
        "f8",
        "f9",
        "f10",
        "f11",
        "f12",
    }
)
_MODIFIER_KEYS = frozenset({"ctrl", "ctrl_l", "ctrl_r", "alt", "alt_l", "alt_r", "shift", "shift_l", "shift_r", "cmd", "win"})


def normalize_key_name(name: str) -> str:
    raw = (name or "").strip().casefold()
    aliases = {
        "return": "enter",
        "esc": "escape",
        "del": "delete",
        "pgup": "page_up",
        "pgdn": "page_down",
        "spacebar": "space",
        "control": "ctrl",
        "control_l": "ctrl",
        "control_r": "ctrl",
        "ctrl_l": "ctrl",
        "ctrl_r": "ctrl",
        "alt_l": "alt",
        "alt_r": "alt",
        "shift_l": "shift",
        "shift_r": "shift",
        "cmd_l": "win",
        "cmd_r": "win",
    }
    return aliases.get(raw, raw)


def _opposite_toggle(pressed: str) -> str:
    if pressed == TOGGLE_ON:
        return TOGGLE_OFF
    if pressed == TOGGLE_OFF:
        return TOGGLE_ON
    return ""


class MacroRecorder:
    """Thread-safe recorder that turns physical demonstrations into UIA-anchored macro steps."""

    def __init__(
        self,
        *,
        backend: UIABackend | None = None,
        store: MacroStore | None = None,
        learn_post_conditions: bool = True,
        capture_hooks: bool = True,
        capture_role_ordinal: bool = False,
        stop_hotkey: tuple[str, ...] | None = None,
        capture_timing: bool = True,
        max_gap_ms: int = 3000,
        min_gap_ms: int = 80,
        ocr_fallback: bool = False,
        ocr_backend: Any = None,
        image_fallback: bool = False,
        image_backend: Any = None,
        detect_hover_reveal: bool = True,
        redact_secrets: bool = True,
    ) -> None:
        self.backend = backend
        self.store = store or MacroStore()
        self.learn_post_conditions = learn_post_conditions
        self.capture_hooks = capture_hooks
        # Enumerating the whole foreground UIA tree on every click can make recording feel laggy.
        # Enable this only when you need a same-role ordinal fallback in addition to semantic anchors.
        self.capture_role_ordinal = capture_role_ordinal
        # Optional stop shortcut (e.g. ("ctrl", "c") in CLI mode). It triggers request_stop()
        # and is NOT recorded as a macro step.
        self._stop_hotkey: frozenset[str] = frozenset(
            normalize_key_name(k) for k in (stop_hotkey or ()) if str(k).strip()
        )
        self._stop_hotkey_len = len(stop_hotkey or ())
        self._stop_requested = False
        # Preserve moderate human pauses between steps (capped) so replays keep a natural pace.
        self.capture_timing = capture_timing
        self.max_gap_ms = max(0, int(max_gap_ms))
        self.min_gap_ms = max(0, int(min_gap_ms))
        self.ocr_fallback = bool(ocr_fallback)
        self.ocr_backend = ocr_backend
        self._ocr_checked = ocr_backend is not None
        self.image_fallback = bool(image_fallback)
        self.image_backend = image_backend
        self._image_checked = image_backend is not None
        self.detect_hover_reveal = bool(detect_hover_reveal)
        self.redact_secrets = bool(redact_secrets)
        self._last_hover_candidate: tuple[float, int, int, UIElement | None] | None = None
        self._last_move_hook_ts = 0.0
        self._last_step_at = 0.0
        self._typing_started_at = 0.0
        self._typing_last_at = 0.0
        self._lock = threading.RLock()
        self._recording = False
        self._macro_name = "macro"
        self._macro_description = ""
        self._steps: list[MacroStep] = []
        self._typed_buffer: list[str] = []
        self._typing_anchor: UIAElementAnchor | None = None
        self._skipped_sensitive = 0
        self._mods: set[str] = set()
        self._hotkey_latched: set[str] = set()
        self._mouse_listener: Any = None
        self._keyboard_listener: Any = None
        self._started_at = 0.0
        self._last_click_at = 0.0
        self._last_click_pos: tuple[int, int] = (0, 0)
        self._last_click_button = ""
        self.last_macro: UserMacro | None = None

    # ------------------------------------------------------------------ state
    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def step_count(self) -> int:
        with self._lock:
            return len(self._steps)

    @property
    def stop_requested(self) -> bool:
        with self._lock:
            return self._stop_requested

    def _ensure_backend(self) -> UIABackend:
        if self.backend is None:
            self.backend = WindowsUIABackend()
        return self.backend

    # ------------------------------------------------------------------ lifecycle
    def start(
        self,
        name: str = "macro",
        *,
        description: str = "",
        start_hooks: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._recording:
                raise RuntimeError("Recorder is already running.")
            self._recording = True
            self._macro_name = (name or "macro").strip() or "macro"
            self._macro_description = (description or "").strip()
            self._steps = []
            self._typed_buffer = []
            self._typing_anchor = None
            self._skipped_sensitive = 0
            self._mods.clear()
            self._hotkey_latched.clear()
            self._started_at = time.time()
            self._last_click_at = 0.0
            self._last_click_pos = (0, 0)
            self._last_click_button = ""
            self._stop_requested = False
            self._typing_started_at = 0.0
            self._typing_last_at = 0.0
            self._last_step_at = 0.0
            self.last_macro = None
        use_hooks = self.capture_hooks if start_hooks is None else start_hooks
        if use_hooks:
            enable_dpi_awareness()
            self._start_listeners()
        return {"ok": True, "recording": True, "name": self._macro_name}

    def _start_listeners(self) -> None:
        try:
            from pynput import keyboard, mouse  # type: ignore
        except Exception as exc:  # pragma: no cover - only without optional dependency
            logger.warning("pynput is unavailable; recording hooks disabled: %s", exc)
            return

        self._mouse_listener = mouse.Listener(
            on_click=self._on_click,
            on_scroll=self._on_scroll,
            on_move=self._on_move if self.detect_hover_reveal else None,
        )
        self._keyboard_listener = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)
        self._mouse_listener.daemon = True
        self._keyboard_listener.daemon = True
        self._mouse_listener.start()
        self._keyboard_listener.start()

    def stop(self, *, save: bool = True) -> dict[str, Any]:
        with self._lock:
            if not self._recording:
                raise RuntimeError("Recorder is not running.")
            self._flush_typing_unlocked()
            self._recording = False
            steps = list(self._steps)
            skipped = self._skipped_sensitive
            name = self._macro_name
            description = self._macro_description
        self._stop_listeners()
        macro: UserMacro | None = None
        saved = False
        if steps:
            macro = UserMacro.new(name, description=description, steps=steps)
            meta_apps = sorted({s.anchor.app_name for s in steps if s.anchor and s.anchor.app_name})
            macro.meta = {"apps": meta_apps, "skipped_sensitive": skipped}
            self.last_macro = macro
            if save:
                self.store.save(macro)
                saved = True
        return {
            "ok": bool(steps),
            "saved": saved,
            "steps": len(steps),
            "skipped_sensitive": skipped,
            "macro": macro.to_dict() if macro is not None else None,
        }

    def _stop_listeners(self) -> None:
        for attr in ("_mouse_listener", "_keyboard_listener"):
            listener = getattr(self, attr, None)
            setattr(self, attr, None)
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass

    # ------------------------------------------------------------------ public test/integration API
    def record_demonstration_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """Process one normalized event. Integrations may call this instead of OS hooks."""
        with self._lock:
            if not self._recording:
                return {"ok": False, "recorded": False, "reason": "not_recording"}
            return self._process_event_unlocked(event)

    def _process_event_unlocked(self, event: dict[str, Any]) -> dict[str, Any]:
        kind = str(event.get("type") or "").strip().casefold()
        try:
            backend = self._ensure_backend()
        except Exception as exc:
            return {"ok": False, "recorded": False, "reason": f"backend_unavailable: {exc}"}

        if kind in ("move", "hover"):
            hx = int(event.get("x") or 0)
            hy = int(event.get("y") or 0)
            el: UIElement | None = None
            try:
                el = backend.probe_element_at_point(hx, hy)
            except Exception:
                el = None
            if event.get("record_step"):
                self._flush_typing_unlocked()
                anchor, sensitive = self._make_anchor(backend, el, hx, hy, include_ordinal=False)
                if sensitive:
                    self._skipped_sensitive += 1
                    return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
                self._steps.append(
                    MacroStep(
                        step_index=len(self._steps) + 1,
                        action="move",
                        x=hx,
                        y=hy,
                        wait_before_ms=self._next_wait_ms_unlocked(),
                        anchor=anchor,
                        meta={"source": "demonstration"},
                    )
                )
                self._mark_step_recorded_unlocked()
                return {"ok": True, "recorded": True, "action": "move"}
            if self.detect_hover_reveal:
                now_ts = float(event["ts"]) if "ts" in event else time.monotonic()
                self._last_hover_candidate = (now_ts, hx, hy, el)
            return {"ok": True, "recorded": False, "kind": "hover_tracked"}

        if kind != "click":
            self._last_click_at = 0.0
        if kind in ("click", "double_click", "right_click"):
            self._flush_typing_unlocked()
            x = int(event.get("x") or 0)
            y = int(event.get("y") or 0)
            button = str(event.get("button") or ("right" if kind == "right_click" else "left"))
            if kind == "click" and event.get("source") == "hook" and self._last_click_at > 0.0:
                now = time.monotonic()
                last_x, last_y = self._last_click_pos
                if (
                    button == "left"
                    and button == self._last_click_button
                    and now - self._last_click_at <= 0.45
                    and abs(x - last_x) <= 5
                    and abs(y - last_y) <= 5
                    and self._steps
                    and self._steps[-1].action == "click"
                ):
                    self._steps[-1].action = "double_click"
                    self._steps[-1].post_condition = UIAPostCondition()
                    self._last_click_at = 0.0
                    return {"ok": True, "recorded": True, "action": "double_click", "merged": True}
            result = self._record_pointer_step(backend, kind, x, y, button=button, event_ts=float(event["ts"]) if "ts" in event else None)
            if result.get("recorded") and kind == "click" and event.get("source") == "hook":
                self._last_click_at = time.monotonic()
                self._last_click_pos = (x, y)
                self._last_click_button = button
            return result
        if kind == "scroll":
            self._flush_typing_unlocked()
            x = int(event.get("x") or 0)
            y = int(event.get("y") or 0)
            return self._record_scroll_step(
                backend,
                x,
                y,
                int(event.get("dx") or 0),
                int(event.get("dy") or 0),
            )
        if kind in ("type_text", "text"):
            text = str(event.get("text") or "")
            if not text:
                return {"ok": True, "recorded": False, "reason": "empty_text"}
            anchor, element = self._focused_anchor(backend, event.get("x"), event.get("y"))
            if self._context_is_sensitive(backend, element):
                self._skipped_sensitive += 1
                return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
            self._append_typed_text_unlocked(anchor, text)
            return {"ok": True, "recorded": True, "action": "type_text"}
        if kind in ("press_key", "key", "special_key"):
            key = normalize_key_name(str(event.get("key") or ""))
            if not key:
                return {"ok": True, "recorded": False, "reason": "empty_key"}
            self._flush_typing_unlocked()
            anchor, element = self._focused_anchor(backend, event.get("x"), event.get("y"))
            if self._context_is_sensitive(backend, element):
                self._skipped_sensitive += 1
                return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
            self._steps.append(
                MacroStep(
                    step_index=len(self._steps) + 1,
                    action="press_key",
                    x=int(event.get("x") or 0),
                    y=int(event.get("y") or 0),
                    key=key,
                    wait_before_ms=self._next_wait_ms_unlocked(),
                    anchor=anchor,
                    meta={"source": "demonstration"},
                )
            )
            self._mark_step_recorded_unlocked()
            return {"ok": True, "recorded": True, "action": "press_key"}
        if kind == "hotkey":
            keys = [normalize_key_name(str(k)) for k in (event.get("keys") or []) if str(k).strip()]
            if not keys:
                return {"ok": True, "recorded": False, "reason": "empty_hotkey"}
            self._flush_typing_unlocked()
            anchor, element = self._focused_anchor(backend, event.get("x"), event.get("y"))
            if self._context_is_sensitive(backend, element):
                self._skipped_sensitive += 1
                return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
            self._steps.append(
                MacroStep(
                    step_index=len(self._steps) + 1,
                    action="hotkey",
                    x=int(event.get("x") or 0),
                    y=int(event.get("y") or 0),
                    keys=keys,
                    wait_before_ms=self._next_wait_ms_unlocked(),
                    anchor=anchor,
                    meta={"source": "demonstration"},
                )
            )
            self._mark_step_recorded_unlocked()
            return {"ok": True, "recorded": True, "action": "hotkey"}
        if kind in ("char", "type_char"):
            char = str(event.get("char") or event.get("text") or "")
            if not char:
                return {"ok": True, "recorded": False, "reason": "empty_char"}
            # Reuse the typing anchor while the same buffer is active: avoids one full UIA tree probe per keystroke.
            if self._typed_buffer and self._typing_anchor is not None:
                self._typed_buffer.append(char)
                return {"ok": True, "recorded": True, "action": "type_text"}
            anchor, element = self._focused_anchor(backend, event.get("x"), event.get("y"))
            if self._context_is_sensitive(backend, element):
                self._skipped_sensitive += 1
                return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
            self._append_typed_text_unlocked(anchor, char)
            return {"ok": True, "recorded": True, "action": "type_text"}
        return {"ok": True, "recorded": False, "reason": f"unknown_event:{kind}"}

    # ------------------------------------------------------------------ step builders
    def _wait_ms_since_unlocked(self, then_monotonic: float) -> int:
        if not self.capture_timing or self._last_step_at <= 0.0 or then_monotonic <= 0.0:
            return 0
        gap_ms = int((then_monotonic - self._last_step_at) * 1000.0)
        if gap_ms < self.min_gap_ms:
            return 0
        return min(self.max_gap_ms, gap_ms)

    def _next_wait_ms_unlocked(self) -> int:
        return self._wait_ms_since_unlocked(time.monotonic())

    def _mark_step_recorded_unlocked(self) -> None:
        self._last_step_at = time.monotonic()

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

    def _enrich_anchor_with_ocr(self, anchor: UIAElementAnchor, x: int, y: int) -> None:
        backend = self._ocr_backend_or_none()
        if backend is None:
            return
        try:
            match = backend.find_text_near(int(x), int(y))
        except Exception:
            match = None
        text = str(getattr(match, "text", "") or "").strip()
        if not text:
            return
        anchor.ocr_text = text[:160]
        bbox = getattr(match, "bbox", None)
        if bbox is not None:
            try:
                if hasattr(bbox, "to_dict"):
                    anchor.ocr_bbox = BBox.from_dict(bbox.to_dict())
                elif isinstance(bbox, dict):
                    anchor.ocr_bbox = BBox.from_dict(bbox)
            except Exception:
                pass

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

    def _enrich_anchor_with_image(self, anchor: UIAElementAnchor, x: int, y: int) -> None:
        backend = self._image_backend_or_none()
        if backend is None:
            return
        try:
            capture = backend.capture_template(int(x), int(y))
        except Exception:
            capture = None
        if capture is None:
            return
        template = str(getattr(capture, "template_b64", "") or getattr(capture, "template", "") or "")
        bbox = getattr(capture, "bbox", None)
        if not template or bbox is None:
            return
        try:
            if hasattr(bbox, "to_dict"):
                bbox_obj = BBox.from_dict(bbox.to_dict())
            elif isinstance(bbox, dict):
                bbox_obj = BBox.from_dict(bbox)
            else:
                return
        except Exception:
            return
        if bbox_obj.area <= 0:
            return
        anchor.image_template = template[:20000]
        anchor.image_bbox = bbox_obj
        anchor.image_offset = [int(x) - bbox_obj.x, int(y) - bbox_obj.y]

    def _context_is_sensitive(self, backend: UIABackend, element: UIElement | None) -> bool:
        if element is not None and is_sensitive_context(
            element, window_title=element.window_title, app_name=element.app_name
        ):
            return True
        getter = getattr(backend, "foreground_window_context", None)
        if callable(getter):
            try:
                info = getter()
            except Exception:
                info = None
            if isinstance(info, (tuple, list)) and len(info) >= 2:
                app_name, title = str(info[0] or ""), str(info[1] or "")
                if is_sensitive_context(None, window_title=title, app_name=app_name):
                    return True
        return False

    def _make_anchor(
        self,
        backend: UIABackend,
        element: UIElement | None,
        x: int,
        y: int,
        *,
        include_ordinal: bool = True,
    ) -> tuple[UIAElementAnchor, bool]:
        sensitive = self._context_is_sensitive(backend, element)
        win_bbox = BBox()
        bbox_getter = getattr(backend, "foreground_window_bbox", None)
        if callable(bbox_getter):
            try:
                raw_bbox = bbox_getter()
                if isinstance(raw_bbox, BBox):
                    win_bbox = BBox.from_dict(raw_bbox.to_dict())
            except Exception:
                win_bbox = BBox()
        if element is None:
            return (
                UIAElementAnchor(
                    role="unknown",
                    bbox=BBox(x - 2, y - 2, 4, 4),
                    sensitive=sensitive,
                    window_bbox=win_bbox,
                ),
                sensitive,
            )
        ordinal = 0
        if self.capture_role_ordinal and include_ordinal:
            try:
                try:
                    elements = backend.all_elements(max_elements=400)
                except TypeError:
                    elements = backend.all_elements()
                ordinal = compute_role_ordinal(elements, element)
            except Exception:
                ordinal = 0
        click_rel: list[float] = []
        if element.bbox.width > 0 and element.bbox.height > 0 and element.bbox.contains(x, y):
            rx = max(0.0, min(1.0, (x - element.bbox.x) / float(element.bbox.width)))
            ry = max(0.0, min(1.0, (y - element.bbox.y) / float(element.bbox.height)))
            click_rel = [round(rx, 4), round(ry, 4)]
        pressed = (element.value or "").strip().casefold() if (element.value or "").strip().casefold() in (TOGGLE_ON, TOGGLE_OFF) else ""
        return (
            UIAElementAnchor.from_element(
                element,
                ordinal=ordinal,
                pressed_before=pressed,
                sensitive=sensitive,
                click_rel=click_rel,
                window_bbox=win_bbox,
            ),
            sensitive,
        )

    def _record_pointer_step(
        self,
        backend: UIABackend,
        action: str,
        x: int,
        y: int,
        *,
        button: str,
        event_ts: float | None = None,
    ) -> dict[str, Any]:
        element: UIElement | None = None
        try:
            element = backend.probe_element_at_point(x, y)
        except Exception:
            element = None
        anchor, sensitive = self._make_anchor(backend, element, x, y)
        if sensitive:
            self._skipped_sensitive += 1
            return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}

        # Hover-to-reveal auto-synthesis: prepend a `move` step when clicking a newly revealed popup/menu icon.
        if (
            action == "click"
            and self.detect_hover_reveal
            and self._last_hover_candidate is not None
            and element is not None
        ):
            h_ts, hx, hy, h_el = self._last_hover_candidate
            now_ts = event_ts if event_ts is not None else time.monotonic()
            dt = now_ts - h_ts
            dist = ((x - hx) ** 2 + (y - hy) ** 2) ** 0.5
            same_ctrl = bool(
                h_el is not None
                and (
                    (h_el.runtime_id and element.runtime_id and h_el.runtime_id == element.runtime_id)
                    or (h_el.name and element.name and h_el.name == element.name and h_el.bbox == element.bbox)
                )
            )
            is_popup_role = (element.role or "").strip().casefold() in {
                "menuitem",
                "hover_icon",
                "button",
                "hyperlink",
            }
            if 0.15 <= dt <= 4.0 and dist >= 12.0 and not same_ctrl and is_popup_role:
                h_anchor, h_sens = self._make_anchor(backend, h_el, hx, hy, include_ordinal=False)
                if not h_sens:
                    self._steps.append(
                        MacroStep(
                            step_index=len(self._steps) + 1,
                            action="move",
                            x=hx,
                            y=hy,
                            wait_before_ms=self._next_wait_ms_unlocked(),
                            anchor=h_anchor,
                            meta={"source": "hover_reveal_synthesized"},
                        )
                    )
                    self._mark_step_recorded_unlocked()
            self._last_hover_candidate = None

        self._enrich_anchor_with_ocr(anchor, x, y)
        self._enrich_anchor_with_image(anchor, x, y)
        post = UIAPostCondition()
        if action == "click" and anchor.pressed_before:
            opposite = _opposite_toggle(anchor.pressed_before)
            if opposite:
                post = UIAPostCondition(
                    expected_toggle_after=opposite,
                    note="inferred_toggle_transition_from_recording",
                )
        self._steps.append(
            MacroStep(
                step_index=len(self._steps) + 1,
                action=action,
                x=x,
                y=y,
                button=button,
                wait_before_ms=self._next_wait_ms_unlocked(),
                anchor=anchor,
                post_condition=post,
                meta={"source": "demonstration"},
            )
        )
        self._mark_step_recorded_unlocked()
        return {"ok": True, "recorded": True, "action": action, "anchor": anchor.display_name}

    def _record_scroll_step(self, backend: UIABackend, x: int, y: int, dx: int, dy: int) -> dict[str, Any]:
        element: UIElement | None = None
        try:
            element = backend.probe_element_at_point(x, y)
        except Exception:
            element = None
        anchor, sensitive = self._make_anchor(backend, element, x, y, include_ordinal=False)
        if sensitive:
            self._skipped_sensitive += 1
            return {"ok": True, "recorded": False, "skipped_sensitive": True, "reason": "sensitive_field"}
        self._steps.append(
            MacroStep(
                step_index=len(self._steps) + 1,
                action="scroll",
                x=x,
                y=y,
                scroll_dx=dx,
                scroll_dy=dy,
                wait_before_ms=self._next_wait_ms_unlocked(),
                anchor=anchor,
                sensitive=sensitive,
                meta={"source": "demonstration"},
            )
        )
        self._mark_step_recorded_unlocked()
        return {"ok": True, "recorded": True, "action": "scroll"}

    def _focused_anchor(
        self,
        backend: UIABackend,
        x: Any,
        y: Any,
    ) -> tuple[UIAElementAnchor, UIElement | None]:
        element: UIElement | None = None
        try:
            element = backend.focused_element()
        except Exception:
            element = None
        if element is None:
            try:
                fx, fy = int(x or 0), int(y or 0)
                if fx or fy:
                    element = backend.probe_element_at_point(fx, fy)
                else:
                    element = None
            except Exception:
                element = None
        anchor, _ = self._make_anchor(backend, element, int(x or 0), int(y or 0), include_ordinal=False)
        return anchor, element

    def _append_typed_text_unlocked(self, anchor: UIAElementAnchor, text: str) -> None:
        now = time.monotonic()
        if self._typing_anchor is None:
            self._typed_buffer = []
            self._typing_anchor = anchor
            self._typing_started_at = now
        self._typing_last_at = now
        self._typed_buffer.append(text)

    def _flush_typing_unlocked(self) -> None:
        if not self._typed_buffer:
            return
        text = "".join(self._typed_buffer)
        self._typed_buffer = []
        anchor = self._typing_anchor
        started_at = self._typing_started_at
        last_at = self._typing_last_at
        self._typing_anchor = None
        self._typing_started_at = 0.0
        self._typing_last_at = 0.0
        if not text:
            return
        if anchor is not None and (anchor.sensitive or anchor.is_password):
            self._skipped_sensitive += 1
            return
        clean_text = redact_accidental_secrets(text) if self.redact_secrets else text
        self._steps.append(
            MacroStep(
                step_index=len(self._steps) + 1,
                action="type_text",
                text=clean_text,
                wait_before_ms=self._wait_ms_since_unlocked(started_at),
                anchor=anchor,
                meta={"source": "demonstration"},
            )
        )
        # The next step's wait should be measured from the last keystroke, not from the flush moment.
        self._last_step_at = last_at or started_at or time.monotonic()

    # ------------------------------------------------------------------ pynput hooks
    def _on_move(self, x: int, y: int) -> None:  # pragma: no cover - OS hook
        if not self.detect_hover_reveal or not self.is_recording:
            return
        now = time.monotonic()
        if (now - self._last_move_hook_ts) < 0.12:
            return
        self._last_move_hook_ts = now
        self.record_demonstration_event({"type": "move", "x": int(x), "y": int(y), "ts": now, "source": "hook"})

    def _on_click(self, x: int, y: int, button: Any, pressed: bool) -> None:  # pragma: no cover - OS hook
        if not pressed:
            return
        name = getattr(button, "name", str(button)).split(".")[-1]
        action = "click" if name == "left" else ("right_click" if name == "right" else "click")
        self.record_demonstration_event(
            {"type": action, "x": int(x), "y": int(y), "button": name, "source": "hook"}
        )

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:  # pragma: no cover - OS hook
        self.record_demonstration_event(
            {
                "type": "scroll",
                "x": int(x),
                "y": int(y),
                "dx": int(round(dx or 0)),
                "dy": int(round(dy or 0)),
            }
        )

    @staticmethod
    def _key_name(key: Any) -> tuple[str, str]:
        """Return (normalized name, printable char or '')."""
        char = getattr(key, "char", None)
        name_attr = getattr(key, "name", None)
        if name_attr:
            return normalize_key_name(str(name_attr)), ""
        if char:
            return normalize_key_name(str(char)), str(char)
        return normalize_key_name(str(key).split(".")[-1]), ""

    def _on_press(self, key: Any) -> None:  # pragma: no cover - OS hook
        name, char = self._key_name(key)
        if not name:
            return
        if name in _MODIFIER_KEYS:
            self._mods.add(name)
            return
        normalized_mods = {normalize_key_name(m) for m in self._mods}
        if "cmd" in normalized_mods:
            normalized_mods.add("win")
        base_mods = {m for m in normalized_mods if m in ("ctrl", "alt", "win")}
        if base_mods:
            if "shift" in normalized_mods:
                base_mods.add("shift")
            mods = sorted(base_mods)
            if name in self._hotkey_latched:
                return
            self._hotkey_latched.add(name)
            keys = [*mods, name]
            if (
                self._stop_hotkey
                and len(keys) == self._stop_hotkey_len
                and frozenset(normalize_key_name(k) for k in keys) == self._stop_hotkey
            ):
                with self._lock:
                    self._stop_requested = True
                return
            self.record_demonstration_event({"type": "hotkey", "keys": keys})
            return
        if name in _NAV_KEYS:
            if "shift" in normalized_mods:
                if name in self._hotkey_latched:
                    return
                self._hotkey_latched.add(name)
                self.record_demonstration_event({"type": "hotkey", "keys": ["shift", name]})
            else:
                self.record_demonstration_event({"type": "press_key", "key": name})
            return
        if char and char.isprintable():
            self.record_demonstration_event({"type": "char", "char": char})

    def _on_release(self, key: Any) -> None:  # pragma: no cover - OS hook
        name, _ = self._key_name(key)
        if name in _MODIFIER_KEYS:
            self._mods.discard(name)
            return
        self._hotkey_latched.discard(name)
