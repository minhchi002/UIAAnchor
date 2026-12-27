"""Pure macro-manager logic shared by the drag-and-drop GUI and unit tests."""

from __future__ import annotations

from uia_anchor.models import MacroStep, UserMacro

_CLICK_ACTIONS = frozenset({"click", "double_click", "right_click"})


def describe_step(index: int, step: MacroStep) -> str:
    """Human-readable one-line summary for a macro step row in the GUI."""
    action = (step.action or "click").casefold()
    parts = [f"{index + 1:02d}.", action.upper()]
    if action in _CLICK_ACTIONS:
        parts.append(f"@({step.x}, {step.y})")
    elif action == "scroll":
        parts.append(f"@({step.x}, {step.y}) dx={step.scroll_dx} dy={step.scroll_dy}")
    elif action == "type_text":
        preview = step.text.replace("\n", "\\n")
        if len(preview) > 36:
            preview = preview[:33] + "..."
        parts.append(f'"{preview}"')
    elif action == "press_key":
        parts.append(step.key)
    elif action == "hotkey":
        parts.append("+".join(step.keys))
    anchor = step.anchor
    if anchor is not None:
        label = anchor.name or anchor.automation_id or anchor.ocr_text or anchor.role
        if label:
            parts.append(f"-> {label[:36]}")
        if anchor.ocr_text and not anchor.name and not anchor.automation_id:
            parts.append("[OCR]")
        if anchor.image_template:
            parts.append("[IMG]")
        if anchor.pressed_before:
            parts.append(f"[{anchor.pressed_before}]")
    if step.wait_before_ms > 0:
        parts.append(f"[wait {step.wait_before_ms}ms]")
    if step.sensitive:
        parts.append("[SENSITIVE]")
    return " ".join(part for part in parts if part)


def format_step_rows(macro: UserMacro | None) -> list[str]:
    if macro is None:
        return []
    return [describe_step(idx, step) for idx, step in enumerate(macro.steps)]


def reorder_steps(macro: UserMacro, from_index: int, to_index: int) -> UserMacro:
    """Move a step from one 0-based index to another (in place) and reindex the macro."""
    if not macro.steps:
        return macro
    last = len(macro.steps) - 1
    src = max(0, min(last, int(from_index)))
    dst = max(0, min(last, int(to_index)))
    if src == dst:
        macro.reindex()
        return macro
    step = macro.steps.pop(src)
    macro.steps.insert(dst, step)
    macro.reindex()
    return macro


def move_step(macro: UserMacro, index: int, delta: int) -> UserMacro:
    return reorder_steps(macro, index, index + int(delta))


def duplicate_step(macro: UserMacro, index: int) -> UserMacro:
    if not 0 <= index < len(macro.steps):
        return macro
    clone = MacroStep.from_dict(macro.steps[index].to_dict(), default_index=index + 2)
    macro.steps.insert(index + 1, clone)
    macro.reindex()
    return macro


def delete_step(macro: UserMacro, index: int) -> UserMacro:
    if 0 <= index < len(macro.steps):
        macro.steps.pop(index)
        macro.reindex()
    return macro


def macro_status_text(macro: UserMacro | None) -> str:
    if macro is None:
        return "No macro selected"
    desc = f" — {macro.description}" if macro.description else ""
    return f"{macro.name}{desc}  ·  id: {macro.macro_id}  ·  {len(macro.steps)} steps"
