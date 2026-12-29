"""Ground-truth verification helpers shared by the recorder and replayer."""

from __future__ import annotations

import re
import time
from typing import Any

from uia_anchor.models import (
    _EDITABLE_ROLES,
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAPostCondition,
    UIElement,
    is_web_root_document,
    normalize_text,
)
from uia_anchor.uia_backend import UIABackend, element_pressed_state, normalize_role, resolve_anchor_live

SENSITIVE_WINDOW_RE = re.compile(
    r"(?:incognito|inprivate|private browsing|1password|bitwarden|keepass|lastpass|dashlane|"
    r"password manager|trinh quan ly mat khau|authenticator|authy|seed phrase|banking|ngan hang)",
    re.IGNORECASE,
)
PASSWORD_FIELD_RE = re.compile(
    r"\b(?:password|passcode|passphrase|mat\s*khau|pin\s*code|ma\s*pin|otp|2fa|cvv|cvc|"
    r"secret\s*key|private\s*key|api\s*key|access\s*token)\b",
    re.IGNORECASE,
)
MASKED_BULLETS_RE = re.compile(r"^[•●✱\*]{3,}$")

_ACCIDENTAL_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{16,}"), r"\1 [REDACTED]"),
    (re.compile(r"\bs[k]-(?:proj-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bg[h][pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bA[I]za[0-9A-Za-z_\-]{25,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)\b((?:pass(?:word|phrase)|secret|token|auth[_-]?key|access[_-]?key|api[_-]?key)\s*[:=]\s*)(\S+)"
        ),
        r"\1[REDACTED]",
    ),
)


def redact_accidental_secrets(text: str) -> str:
    """Mask accidental credentials or tokens pasted into ordinary text inputs before saving."""
    out = str(text or "")
    if not out:
        return out
    for pattern, repl in _ACCIDENTAL_SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def is_sensitive_context(
    element: UIElement | None = None,
    *,
    window_title: str = "",
    app_name: str = "",
) -> bool:
    """Return True when typing/recording around this control would expose secrets."""
    if element is not None and element.is_password:
        return True
    text = f"{window_title} {app_name}"
    if SENSITIVE_WINDOW_RE.search(text):
        return True
    if element is not None:
        name_blob = f"{element.name} {element.automation_id} {element.role}"
        if PASSWORD_FIELD_RE.search(name_blob):
            return True
        value = (element.value or "").strip()
        if value and MASKED_BULLETS_RE.match(value):
            return True
    return False


def describe_element_state(element: UIElement | None) -> str:
    if element is None:
        return "missing"
    bits = [element.role or "control"]
    if element.name:
        bits.append(f"name={element.name!r}")
    pressed = element_pressed_state(element)
    if pressed:
        bits.append(f"[{pressed}]")
    bits.append("enabled" if element.enabled else "disabled")
    if element.focused:
        bits.append("focused")
    return " ".join(bits)


def compute_role_ordinal(elements: list[UIElement], target: UIElement) -> int:
    """Stable index among same-role controls in visual reading order (1-based), 0 if unknown."""
    if not elements or target is None:
        return 0
    role = normalize_text(target.role)
    same = [el for el in elements if normalize_text(el.role) == role]
    same.sort(key=lambda el: (el.bbox.y, el.bbox.x))
    for idx, el in enumerate(same, start=1):
        if (
            el.runtime_id
            and target.runtime_id
            and el.runtime_id == target.runtime_id
        ):
            return idx
        if (
            el.automation_id
            and target.automation_id
            and el.automation_id == target.automation_id
            and normalize_text(el.name) == normalize_text(target.name)
        ):
            return idx
        if (
            normalize_text(el.name) == normalize_text(target.name)
            and el.bbox.x == target.bbox.x
            and el.bbox.y == target.bbox.y
            and el.bbox.width == target.bbox.width
            and el.bbox.height == target.bbox.height
        ):
            return idx
    return 0


def state_changed(before: UIElement | None, after: UIElement | None) -> bool:
    """True when UIA key state changed between two observation snapshots."""
    if before is None or after is None:
        return before is not after
    if element_pressed_state(before) != element_pressed_state(after):
        return True
    if before.focused != after.focused:
        return True
    if normalize_text(before.name) != normalize_text(after.name):
        return True
    if normalize_text(before.value) != normalize_text(after.value):
        return True
    if before.bbox.to_dict() != after.bbox.to_dict():
        # Geometry move alone is not an action effect; only consider content/state changes here.
        return False
    return False


def is_nested_editable_focus(
    container_bbox: BBox | None,
    focused: UIElement | None,
    *,
    expected_app: str = "",
) -> bool:
    """Return True when focus moved to an editable child nested inside a container bbox."""
    if container_bbox is None or container_bbox.area <= 0:
        return False
    if focused is None or not focused.enabled or focused.bbox.area <= 0:
        return False
    if normalize_role(focused.role) not in _EDITABLE_ROLES or is_web_root_document(focused):
        return False
    if expected_app and focused.app_name and normalize_text(expected_app) != normalize_text(focused.app_name):
        return False
    cx, cy = focused.bbox.center
    return container_bbox.contains(cx, cy, pad=8)


def expected_toggle_matches(
    condition: UIAPostCondition,
    current_element: UIElement | None,
) -> bool:
    expected = condition.expected_toggle_after
    if not expected:
        return True
    actual = element_pressed_state(current_element)
    if expected == TOGGLE_ON:
        return actual == TOGGLE_ON
    if expected == TOGGLE_OFF:
        return actual == TOGGLE_OFF
    return False


_URL_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)


def _normalize_url_for_match(text: str) -> str:
    raw = (text or "").strip()
    if _URL_SCHEME_RE.match(raw):
        raw = _URL_SCHEME_RE.sub("", raw)
    return raw.rstrip("/")


def expected_value_matches(
    condition: UIAPostCondition,
    current_element: UIElement | None,
) -> tuple[bool, str]:
    """Check expected post-action value without exposing sensitive text in diagnostic notes."""
    expected = (condition.expected_value or "").strip()
    if not expected:
        return True, "no_value_condition"
    if current_element is None or current_element.is_password:
        return False, "value_unreadable"
    actual = (current_element.value or "").strip()
    if not actual:
        return False, "value_unreadable"
    if normalize_text(expected) in normalize_text(actual):
        return True, "value_verified"
    if _URL_SCHEME_RE.match(expected):
        norm_exp = normalize_text(_normalize_url_for_match(expected))
        norm_act = normalize_text(_normalize_url_for_match(actual))
        if norm_exp and norm_act and (
            norm_exp == norm_act
            or norm_act.startswith(f"{norm_exp}/")
            or norm_act.startswith(f"{norm_exp}?")
        ):
            return True, "value_verified"
    return False, "value_mismatch"


def verify_post_condition(
    backend: UIABackend,
    step: MacroStep,
    *,
    resolved_center: tuple[int, int] | None = None,
    timeout_ms: int = 600,
    poll_ms: int = 80,
) -> tuple[bool, str]:
    """Verify the post-action UIA state right after a click or type, retrying briefly for animations."""
    condition = step.post_condition
    if condition.is_empty():
        return True, "no_post_condition"
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    last_note = "unverified"
    while True:
        current: UIElement | None = None
        if resolved_center is not None:
            try:
                current = backend.probe_element_at_point(int(resolved_center[0]), int(resolved_center[1]))
            except Exception:
                current = None
        if step.anchor is not None:
            found, _, _ = resolve_anchor_live(
                backend,
                step.anchor,
                click_x=step.x,
                click_y=step.y,
                min_score=20.0,
                allow_opposite_polarity=True,
            )
            if found is not None:
                current = found
        if expected_toggle_matches(condition, current):
            value_target = current
            if condition.expected_value and step.action == "type_text" and (value_target is None or not value_target.value):
                try:
                    focused_val = backend.focused_element()
                except Exception:
                    focused_val = None
                if focused_val is not None:
                    value_target = focused_val
            val_ok, val_note = expected_value_matches(condition, value_target)
            if not val_ok:
                last_note = val_note
            else:
                focus_ok_flag = True
                if condition.expected_focus_automation_id or condition.expected_focus_name:
                    focused = None
                    try:
                        focused = backend.focused_element()
                    except Exception:
                        focused = None
                    if focused is None:
                        last_note = "focus_unavailable"
                        focus_ok_flag = False
                    else:
                        focus_ok = True
                        if condition.expected_focus_automation_id:
                            focus_ok = focused.automation_id == condition.expected_focus_automation_id
                        if focus_ok and condition.expected_focus_name:
                            focus_ok = normalize_text(focused.name) == normalize_text(condition.expected_focus_name)
                        if not focus_ok:
                            if step.anchor is not None and is_nested_editable_focus(
                                step.anchor.bbox, focused, expected_app=step.anchor.app_name
                            ):
                                focus_ok = True
                            else:
                                last_note = f"focus_mismatch actual={describe_element_state(focused)}"
                                focus_ok_flag = False
                if focus_ok_flag:
                    expected_title = (condition.expected_window_title or "").strip()
                    if expected_title:
                        live_title = ""
                        ctx_getter = getattr(backend, "foreground_window_context", None)
                        if callable(ctx_getter):
                            try:
                                ctx = ctx_getter()
                                if isinstance(ctx, (tuple, list)) and len(ctx) >= 2:
                                    live_title = str(ctx[1] or "").strip()
                            except Exception:
                                live_title = ""
                        if not live_title and current is not None:
                            live_title = str(current.window_title or "").strip()
                        if not live_title:
                            try:
                                focused_win = backend.focused_element()
                            except Exception:
                                focused_win = None
                            if focused_win is not None:
                                live_title = str(focused_win.window_title or "").strip()
                        if not live_title:
                            last_note = "window_title_unavailable"
                        elif normalize_text(expected_title) not in normalize_text(live_title):
                            last_note = f"window_title_mismatch actual={live_title[:80]!r}"
                        else:
                            return True, "post_condition_verified"
                    else:
                        return True, "post_condition_verified"
        else:
            last_note = (
                f"toggle_mismatch expected={condition.expected_toggle_after} "
                f"actual={element_pressed_state(current) or 'unknown'}"
            )
        if time.monotonic() >= deadline:
            return False, last_note
        time.sleep(max(0.01, poll_ms / 1000.0))


def capture_post_condition(
    backend: UIABackend,
    *,
    anchor: Any,
    before_pressed: str = "",
    timeout_ms: int = 260,
    poll_ms: int = 60,
) -> UIAPostCondition:
    """After recording a click, sample live UIA to learn toggle/focus transition expectations."""
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    start = time.monotonic()
    last: UIElement | None = None
    while True:
        found = None
        try:
            found, _, _ = resolve_anchor_live(
                backend,
                anchor,
                min_score=18.0,
                allow_opposite_polarity=True,
            )
        except Exception:
            found = None
        if found is not None:
            last = found
            pressed_now = element_pressed_state(found)
            if before_pressed and pressed_now and pressed_now != before_pressed:
                return UIAPostCondition(
                    expected_toggle_after=pressed_now,
                    note="learned_toggle_transition",
                )
        if time.monotonic() >= deadline:
            break
        time.sleep(max(0.01, poll_ms / 1000.0))
    if before_pressed and last is not None:
        pressed_now = element_pressed_state(last)
        if pressed_now and pressed_now != before_pressed:
            return UIAPostCondition(expected_toggle_after=pressed_now, note="learned_toggle_transition")
    focused = None
    try:
        focused = backend.focused_element()
    except Exception:
        focused = None
    if focused is not None and (focused.automation_id or focused.name):
        return UIAPostCondition(
            expected_focus_automation_id=focused.automation_id if len(focused.automation_id) > 0 else "",
            expected_focus_name=focused.name[:120] if len(focused.name) > 0 else "",
            note=f"learned_focus_after_{int((time.monotonic() - start) * 1000)}ms",
        )
    return UIAPostCondition()
