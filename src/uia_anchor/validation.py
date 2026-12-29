"""Static validation for saved UserMacro definitions."""

from __future__ import annotations

from uia_anchor.models import UserMacro

SUPPORTED_ACTIONS = frozenset({"click", "double_click", "right_click", "scroll", "type_text", "press_key", "hotkey"})
_VALID_BUTTONS = frozenset({"left", "right", "middle"})


def validate_macro(macro: UserMacro) -> list[str]:
    """Return human-readable issues that would prevent or complicate replay."""
    issues: list[str] = []
    if not (macro.name or "").strip():
        issues.append("macro name is empty")
    if not macro.steps:
        issues.append("macro has no steps")
        return issues

    for idx, step in enumerate(macro.steps, start=1):
        action = (step.action or "").strip().casefold()
        if action not in SUPPORTED_ACTIONS:
            issues.append(f"step {idx}: unsupported action {step.action!r}")
        if action == "type_text" and not step.text:
            issues.append(f"step {idx}: type_text has empty text")
        if action == "press_key" and not (step.key or "").strip():
            issues.append(f"step {idx}: press_key has empty key")
        if action == "hotkey":
            if not step.keys or any(not str(k).strip() for k in step.keys):
                issues.append(f"step {idx}: hotkey has empty keys")
        if action == "scroll" and int(step.scroll_dx) == 0 and int(step.scroll_dy) == 0:
            issues.append(f"step {idx}: scroll has zero delta")
        if action in ("click", "double_click", "right_click") and (step.button or "left").casefold() not in _VALID_BUTTONS:
            issues.append(f"step {idx}: unsupported mouse button {step.button!r}")
        if step.clear_first and action != "type_text":
            issues.append(f"step {idx}: clear_first is only valid for type_text")
        if step.anchor is not None and step.anchor.click_rel:
            bad_rel = len(step.anchor.click_rel) != 2
            if not bad_rel:
                try:
                    bad_rel = any(not (0.0 <= float(v) <= 1.0) for v in step.anchor.click_rel)
                except (TypeError, ValueError):
                    bad_rel = True
            if bad_rel:
                issues.append(f"step {idx}: anchor click_rel must contain two ratios in [0.0, 1.0]")
        if int(step.wait_before_ms) < 0:
            issues.append(f"step {idx}: wait_before_ms must be >= 0")
        if int(step.post_delay_ms) < 0:
            issues.append(f"step {idx}: post_delay_ms must be >= 0")
        if step.sensitive or (
            step.anchor is not None and (step.anchor.sensitive or step.anchor.is_password)
        ):
            issues.append(f"step {idx}: marked sensitive and cannot be replayed")
    return issues
