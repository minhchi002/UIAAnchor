"""Pure macro-manager logic shared by the drag-and-drop GUI and unit tests."""

from __future__ import annotations

from typing import Any

from uia_anchor.models import MacroStep, UserMacro

_CLICK_ACTIONS = frozenset({"click", "double_click", "right_click"})
_EDITABLE_STEP_FIELDS = frozenset(
    {
        "action",
        "x",
        "y",
        "button",
        "text",
        "key",
        "keys",
        "scroll_dx",
        "scroll_dy",
        "wait_before_ms",
        "post_delay_ms",
        "clear_first",
    }
)


class EditHistory:
    """Bounded undo/redo snapshots for macro edits in the GUI."""

    def __init__(self, *, max_items: int = 50) -> None:
        self.max_items = max(1, int(max_items))
        self._undo: list[dict[str, Any]] = []
        self._redo: list[dict[str, Any]] = []

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def push(self, macro: UserMacro) -> None:
        self.push_snapshot(macro.to_dict())

    def push_snapshot(self, snapshot: dict[str, Any]) -> None:
        self._undo.append(snapshot)
        if len(self._undo) > self.max_items:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self, current_macro: UserMacro) -> UserMacro | None:
        if not self._undo:
            return None
        self._redo.append(current_macro.to_dict())
        return UserMacro.from_dict(self._undo.pop())

    def redo(self, current_macro: UserMacro) -> UserMacro | None:
        if not self._redo:
            return None
        self._undo.append(current_macro.to_dict())
        return UserMacro.from_dict(self._redo.pop())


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
    if step.clear_first:
        parts.append("[CLEAR]")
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


def apply_step_edits(macro: UserMacro, index: int, updates: dict[str, Any]) -> UserMacro:
    """Apply allowed scalar/list edits to a step in place and reindex the macro.

    Validation happens before mutation, so invalid input never leaves a step partially edited.
    """
    if not 0 <= index < len(macro.steps):
        return macro
    step = macro.steps[index]
    normalized: dict[str, Any] = {}
    for field_name, value in updates.items():
        if field_name not in _EDITABLE_STEP_FIELDS:
            continue
        if field_name == "keys":
            if isinstance(value, str):
                normalized[field_name] = [part.strip() for part in value.split("+") if part.strip()]
            elif isinstance(value, (list, tuple)):
                normalized[field_name] = [str(part).strip() for part in value if str(part).strip()]
            else:
                normalized[field_name] = []
        elif field_name in ("x", "y", "scroll_dx", "scroll_dy", "wait_before_ms", "post_delay_ms"):
            try:
                normalized[field_name] = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{field_name} must be an integer") from None
        elif field_name == "clear_first":
            if isinstance(value, bool):
                normalized[field_name] = value
            else:
                raw_bool = str(value).strip().casefold()
                if raw_bool in ("true", "1", "yes", "on"):
                    normalized[field_name] = True
                elif raw_bool in ("false", "0", "no", "off", ""):
                    normalized[field_name] = False
                else:
                    raise ValueError("clear_first must be true or false")
        elif field_name == "action":
            normalized[field_name] = str(value or "click").strip().casefold()
        else:
            normalized[field_name] = str(value or "")
    for field_name, value in normalized.items():
        setattr(step, field_name, value)
    macro.reindex()
    return macro


def duplicate_macro(macro: UserMacro, *, new_name: str | None = None) -> UserMacro:
    """Create an independent copy of a macro with a fresh macro id."""
    copy = UserMacro.new(
        (new_name or f"{macro.name} copy").strip(),
        description=macro.description,
        steps=[MacroStep.from_dict(step.to_dict()) for step in macro.steps],
    )
    copy.meta = dict(macro.meta)
    return copy


def filter_macro_summaries(summaries: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Filter macro summaries by case-insensitive substring on name, id, or description."""
    needle = (query or "").strip().casefold()
    if not needle:
        return list(summaries)
    filtered = []
    for item in summaries:
        haystack = " ".join(
            str(item.get(key) or "") for key in ("name", "macro_id", "description")
        ).casefold()
        if needle in haystack:
            filtered.append(item)
    return filtered


def macro_status_text(macro: UserMacro | None) -> str:
    if macro is None:
        return "No macro selected"
    desc = f" — {macro.description}" if macro.description else ""
    return f"{macro.name}{desc}  ·  id: {macro.macro_id}  ·  {len(macro.steps)} steps"
