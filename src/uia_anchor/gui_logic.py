"""Pure macro-manager logic shared by the drag-and-drop GUI and unit tests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from uia_anchor.models import MacroStep, UserMacro

_CLICK_ACTIONS = frozenset({"click", "double_click", "right_click", "move"})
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
        "target_description",
        "var_name",
        "var_value",
        "table_path",
        "table_sheet",
        "loop_kind",
        "loop_count",
        "max_iterations",
        "loop_source",
        "row_var",
    }
)


@dataclass
class StepViewRow:
    """Flattened display row for nested If/Else and Loop macro blocks."""

    label: str
    path: tuple[Any, ...]
    depth: int
    action: str
    is_header: bool = False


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
    elif action == "if":
        ctype = str(step.condition.get("type") or "condition")
        parts.append(f"[{ctype}] (then:{len(step.then_steps)} else:{len(step.else_steps)})")
    elif action == "loop":
        kind = step.loop_kind or "count"
        detail = f"x{step.loop_count}" if kind == "count" else (step.loop_source or step.table_path or str(step.condition.get("type") or ""))
        parts.append(f"[{kind} {detail} max={step.max_iterations}] ({len(step.body_steps)} steps)")
    elif action in ("set_var", "increment_var", "parse_int"):
        parts.append(f"{step.var_name}={step.var_value!r}")
    elif action in ("load_table", "write_table", "append_row", "export_csv"):
        parts.append(f"{step.table_path}")
    anchor = step.anchor
    if anchor is not None:
        label = anchor.name or anchor.automation_id or anchor.ocr_text or anchor.semantic_target or anchor.role
        if label:
            parts.append(f"-> {label[:36]}")
        if anchor.container_name:
            parts.append(f"[GRP:{anchor.container_name[:20]}]")
        if anchor.ocr_text and not anchor.name and not anchor.automation_id:
            parts.append("[OCR]")
        if anchor.image_template:
            parts.append("[IMG]")
        if anchor.semantic_target or step.target_description:
            parts.append("[VLM]")
        if anchor.pressed_before:
            parts.append(f"[{anchor.pressed_before}]")
    elif step.target_description:
        parts.append(f'-> "{step.target_description[:36]}" [VLM]')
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


def flatten_macro_view(macro: UserMacro | None) -> list[StepViewRow]:
    """Flatten nested If/Else and Loop blocks into indented rows with stable edit paths."""
    if macro is None:
        return []
    rows: list[StepViewRow] = []

    def _walk(steps: list[MacroStep], parent_path: tuple[Any, ...], depth: int) -> None:
        indent = "  " * depth
        for idx, step in enumerate(steps):
            path = (*parent_path, idx)
            rows.append(
                StepViewRow(
                    label=indent + describe_step(idx, step),
                    path=path,
                    depth=depth,
                    action=(step.action or "click").casefold(),
                )
            )
            act = (step.action or "").casefold()
            if act == "if":
                rows.append(StepViewRow(label=f"{indent}  THEN:", path=(*path, "then"), depth=depth + 1, action="branch", is_header=True))
                _walk(step.then_steps, (*path, "then"), depth + 2)
                for br_i, br in enumerate(step.elif_branches):
                    ctype = str((br.get("condition") or {}).get("type") or "condition")
                    rows.append(StepViewRow(label=f"{indent}  ELIF [{ctype}]:", path=(*path, f"elif:{br_i}"), depth=depth + 1, action="branch", is_header=True))
                    _walk(list(br.get("steps") or []), (*path, f"elif:{br_i}"), depth + 2)
                if step.else_steps:
                    rows.append(StepViewRow(label=f"{indent}  ELSE:", path=(*path, "else"), depth=depth + 1, action="branch", is_header=True))
                    _walk(step.else_steps, (*path, "else"), depth + 2)
            elif act == "loop":
                rows.append(StepViewRow(label=f"{indent}  BODY:", path=(*path, "body"), depth=depth + 1, action="branch", is_header=True))
                _walk(step.body_steps, (*path, "body"), depth + 2)

    _walk(macro.steps, (), 0)
    return rows


def _get_step_list_at_path(macro: UserMacro, list_path: tuple[Any, ...]) -> list[MacroStep] | None:
    current = macro.steps
    idx = 0
    while idx < len(list_path):
        step_pos = int(list_path[idx])
        branch = str(list_path[idx + 1])
        idx += 2
        if not (0 <= step_pos < len(current)):
            return None
        owner = current[step_pos]
        if branch == "then":
            current = owner.then_steps
        elif branch == "else":
            current = owner.else_steps
        elif branch == "body":
            current = owner.body_steps
        elif branch.startswith("elif:"):
            br_i = int(branch.split(":", 1)[1])
            if 0 <= br_i < len(owner.elif_branches):
                current = owner.elif_branches[br_i].setdefault("steps", [])
            else:
                return None
        else:
            return None
    return current


def get_step_at_path(macro: UserMacro, step_path: tuple[Any, ...]) -> MacroStep | None:
    """Resolve a step from a flat ``(idx,)`` or nested ``(0, 'then', 1)`` path tuple."""
    if not step_path or len(step_path) % 2 == 0:
        return None
    parent_list = _get_step_list_at_path(macro, step_path[:-1])
    if parent_list is None:
        return None
    idx = int(step_path[-1])
    if not (0 <= idx < len(parent_list)):
        return None
    return parent_list[idx]


def duplicate_step_at_path(macro: UserMacro, step_path: tuple[Any, ...]) -> UserMacro:
    """Clone the step at ``step_path`` right after itself inside its owning branch/body."""
    if not step_path or len(step_path) % 2 == 0:
        return macro
    parent_list = _get_step_list_at_path(macro, step_path[:-1])
    if parent_list is None:
        return macro
    idx = int(step_path[-1])
    if not (0 <= idx < len(parent_list)):
        return macro
    clone = MacroStep.from_dict(parent_list[idx].to_dict(), default_index=idx + 2)
    parent_list.insert(idx + 1, clone)
    macro.reindex()
    return macro


_PATH_SEGMENT_RE = re.compile(r"^(then|else|body|elif)\[(\d+)\]$")


def parse_step_path_label(macro: UserMacro, spec: str) -> tuple[MacroStep | None, str]:
    """Parse ``'2'`` or rehearsal paths like ``'2.then[1]'``, ``'2.elif[1][1]'``, ``'3.body[2]'``."""
    raw = (spec or "").strip()
    if not raw:
        return None, ""
    if raw.isdigit():
        idx = int(raw)
        if 1 <= idx <= len(macro.steps):
            return macro.steps[idx - 1], str(idx)
        return None, ""
    tokens = raw.split(".")
    if not tokens or not tokens[0].isdigit():
        return None, ""
    cur_idx = int(tokens[0]) - 1
    if not (0 <= cur_idx < len(macro.steps)):
        return None, ""
    cur_step = macro.steps[cur_idx]
    norm_parts = [str(cur_idx + 1)]
    t_i = 1
    while t_i < len(tokens):
        seg = tokens[t_i].strip()
        if seg.startswith("elif["):
            m_elif = re.fullmatch(r"elif\[(\d+)\]\[(\d+)\]", seg)
            if not m_elif:
                return None, ""
            br_num, child_num = int(m_elif.group(1)), int(m_elif.group(2))
            if not (1 <= br_num <= len(cur_step.elif_branches)):
                return None, ""
            br_steps = list(cur_step.elif_branches[br_num - 1].get("steps") or [])
            if not (1 <= child_num <= len(br_steps)):
                return None, ""
            cur_step = br_steps[child_num - 1]
            norm_parts.append(f"elif[{br_num}][{child_num}]")
            t_i += 1
            continue
        m = _PATH_SEGMENT_RE.match(seg)
        if not m:
            return None, ""
        branch, child_num_str = m.group(1), m.group(2)
        child_num = int(child_num_str)
        if branch == "then":
            children = cur_step.then_steps
        elif branch == "else":
            children = cur_step.else_steps
        elif branch == "body":
            children = cur_step.body_steps
        else:
            return None, ""
        if not (1 <= child_num <= len(children)):
            return None, ""
        cur_step = children[child_num - 1]
        norm_parts.append(f"{branch}[{child_num}]")
        t_i += 1
    return cur_step, ".".join(norm_parts)


def insert_step_at_path(macro: UserMacro, list_path: tuple[Any, ...], step: MacroStep, *, index: int | None = None) -> UserMacro:
    target_list = _get_step_list_at_path(macro, list_path)
    if target_list is None:
        return macro
    if index is None or index >= len(target_list):
        target_list.append(step)
    else:
        target_list.insert(max(0, int(index)), step)
    macro.reindex()
    return macro


def delete_step_at_path(macro: UserMacro, step_path: tuple[Any, ...]) -> UserMacro:
    if not step_path or len(step_path) % 2 == 0:
        return macro
    parent_list = _get_step_list_at_path(macro, step_path[:-1])
    idx = int(step_path[-1])
    if parent_list is not None and 0 <= idx < len(parent_list):
        parent_list.pop(idx)
        macro.reindex()
    return macro


def move_step_at_path(macro: UserMacro, step_path: tuple[Any, ...], delta: int) -> UserMacro:
    if not step_path or len(step_path) % 2 == 0:
        return macro
    parent_list = _get_step_list_at_path(macro, step_path[:-1])
    if parent_list is None or not parent_list:
        return macro
    src = int(step_path[-1])
    if not (0 <= src < len(parent_list)):
        return macro
    dst = max(0, min(len(parent_list) - 1, src + int(delta)))
    if src == dst:
        return macro
    item = parent_list.pop(src)
    parent_list.insert(dst, item)
    macro.reindex()
    return macro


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


def apply_step_edits_at_path(macro: UserMacro, step_path: tuple[Any, ...], updates: dict[str, Any]) -> UserMacro:
    """Apply allowed scalar/list edits to a flat or nested step in place and reindex.

    Validation happens before mutation, so invalid input never leaves a step partially edited.
    """
    step = get_step_at_path(macro, step_path)
    if step is None:
        return macro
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
        elif field_name in ("x", "y", "scroll_dx", "scroll_dy", "wait_before_ms", "post_delay_ms", "loop_count", "max_iterations"):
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


def apply_step_edits(macro: UserMacro, index: int, updates: dict[str, Any]) -> UserMacro:
    """Apply allowed scalar/list edits to a top-level step in place and reindex the macro."""
    return apply_step_edits_at_path(macro, (index,), updates)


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
