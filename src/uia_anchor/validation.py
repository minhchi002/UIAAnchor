"""Static validation for saved UserMacro definitions (flat and data-driven)."""

from __future__ import annotations

from uia_anchor.conditions import validate_condition_spec
from uia_anchor.models import CONTROL_FLOW_AND_DATA_ACTIONS, MacroStep, UserMacro

SUPPORTED_ACTIONS = frozenset(
    {"click", "double_click", "right_click", "move", "scroll", "type_text", "press_key", "hotkey"}
    | set(CONTROL_FLOW_AND_DATA_ACTIONS)
)
_VALID_BUTTONS = frozenset({"left", "right", "middle"})
_VALID_LOOP_KINDS = frozenset({"count", "while", "until", "for_each_row"})


def _validate_step(step: MacroStep, label: str, *, in_loop: bool, issues: list[str]) -> None:
    action = (step.action or "").strip().casefold()
    if action not in SUPPORTED_ACTIONS:
        issues.append(f"{label}: unsupported action {step.action!r}")
        return
    if action == "type_text" and not step.text:
        issues.append(f"{label}: type_text has empty text")
    if action == "press_key" and not (step.key or "").strip():
        issues.append(f"{label}: press_key has empty key")
    if action == "hotkey":
        if not step.keys or any(not str(k).strip() for k in step.keys):
            issues.append(f"{label}: hotkey has empty keys")
    if action == "scroll" and int(step.scroll_dx) == 0 and int(step.scroll_dy) == 0:
        issues.append(f"{label}: scroll has zero delta")
    if action in ("click", "double_click", "right_click") and (step.button or "left").casefold() not in _VALID_BUTTONS:
        issues.append(f"{label}: unsupported mouse button {step.button!r}")
    if step.clear_first and action != "type_text":
        issues.append(f"{label}: clear_first is only valid for type_text")
    if step.anchor is not None and step.anchor.click_rel:
        bad_rel = len(step.anchor.click_rel) != 2
        if not bad_rel:
            try:
                bad_rel = any(not (0.0 <= float(v) <= 1.0) for v in step.anchor.click_rel)
            except (TypeError, ValueError):
                bad_rel = True
        if bad_rel:
            issues.append(f"{label}: anchor click_rel must contain two ratios in [0.0, 1.0]")
    if step.anchor is not None and step.anchor.safe_click_rel:
        bad_safe = len(step.anchor.safe_click_rel) != 2
        if not bad_safe:
            try:
                bad_safe = any(not (0.0 <= float(v) <= 1.0) for v in step.anchor.safe_click_rel)
            except (TypeError, ValueError):
                bad_safe = True
        if bad_safe:
            issues.append(f"{label}: anchor safe_click_rel must contain two ratios in [0.0, 1.0]")
    if int(step.wait_before_ms) < 0:
        issues.append(f"{label}: wait_before_ms must be >= 0")
    if int(step.post_delay_ms) < 0:
        issues.append(f"{label}: post_delay_ms must be >= 0")
    if step.sensitive or (
        step.anchor is not None and (step.anchor.sensitive or step.anchor.is_password)
    ):
        issues.append(f"{label}: marked sensitive and cannot be replayed")

    if action == "if":
        issues.extend(validate_condition_spec(step.condition, prefix=f"{label}: "))
        if not step.then_steps and not step.else_steps and not step.elif_branches:
            issues.append(f"{label}: if block has no branches")
        for sub_i, child in enumerate(step.then_steps, start=1):
            _validate_step(child, f"{label}.then[{sub_i}]", in_loop=in_loop, issues=issues)
        for br_i, br in enumerate(step.elif_branches, start=1):
            issues.extend(validate_condition_spec(br.get("condition"), prefix=f"{label}.elif[{br_i}]: "))
            for sub_i, child in enumerate(br.get("steps") or [], start=1):
                _validate_step(child, f"{label}.elif[{br_i}][{sub_i}]", in_loop=in_loop, issues=issues)
        for sub_i, child in enumerate(step.else_steps, start=1):
            _validate_step(child, f"{label}.else[{sub_i}]", in_loop=in_loop, issues=issues)
    elif action == "loop":
        kind = (step.loop_kind or "").strip().casefold()
        if kind not in _VALID_LOOP_KINDS:
            issues.append(f"{label}: unsupported loop_kind {step.loop_kind!r}")
        if int(step.max_iterations or 0) < 1:
            issues.append(f"{label}: max_iterations must be >= 1")
        if kind == "count" and int(step.loop_count or 0) < 1:
            issues.append(f"{label}: count loop requires loop_count >= 1")
        if kind in ("while", "until"):
            issues.extend(validate_condition_spec(step.condition, prefix=f"{label}: "))
        if kind == "for_each_row" and not (step.loop_source or step.table_path).strip():
            issues.append(f"{label}: for_each_row loop requires loop_source or table_path")
        if not step.body_steps:
            issues.append(f"{label}: loop has no body steps")
        for sub_i, child in enumerate(step.body_steps, start=1):
            _validate_step(child, f"{label}.body[{sub_i}]", in_loop=True, issues=issues)
    elif action in ("break", "continue") and not in_loop:
        issues.append(f"{label}: {action} is only valid inside a loop block")
    elif action in ("set_var", "increment_var", "parse_int"):
        if not (step.var_name or "").strip():
            issues.append(f"{label}: {action} requires var_name")
    elif action in ("load_table", "write_table", "append_row", "export_csv"):
        if not (step.table_path or "").strip():
            issues.append(f"{label}: {action} requires table_path")


def validate_macro(macro: UserMacro) -> list[str]:
    """Return human-readable issues that would prevent or complicate replay."""
    issues: list[str] = []
    if not (macro.name or "").strip():
        issues.append("macro name is empty")
    if not macro.steps:
        issues.append("macro has no steps")
        return issues

    for idx, step in enumerate(macro.steps, start=1):
        _validate_step(step, f"step {idx}", in_loop=False, issues=issues)
    return issues
