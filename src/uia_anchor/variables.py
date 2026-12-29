"""Safe template variable interpolation for data-driven UIAAnchor macros (no eval)."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from typing import Any

from uia_anchor.models import MacroStep

_TOKEN_RE = re.compile(r"\$\$\{([^}]+)\}|\$\{([^}]+)\}")


class TableRow(dict[str, Any]):
    """Dictionary row that also supports positional lookup (``row[0]``) and case-insensitive keys."""

    def __init__(self, columns: list[str], values: list[Any]) -> None:
        super().__init__()
        self.columns: list[str] = list(columns)
        self.values: list[Any] = list(values)
        for col, val in zip(self.columns, self.values, strict=False):
            self[str(col)] = val

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            if 0 <= key < len(self.values):
                return self.values[key]
            raise KeyError(key)
        if super().__contains__(key):
            return super().__getitem__(key)
        folded = str(key).casefold()
        for existing_key, existing_val in self.items():
            if str(existing_key).casefold() == folded:
                return existing_val
        raise KeyError(key)

    def get_path(self, field: str, default: Any = "") -> Any:
        try:
            return self[field]
        except KeyError:
            return default


def _lookup_expr(expr: str, variables: Mapping[str, Any]) -> tuple[bool, Any]:
    raw = (expr or "").strip()
    if not raw:
        return False, ""
    idx_match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]", raw)
    if idx_match:
        name, idx_str = idx_match.group(1), idx_match.group(2)
        if name not in variables:
            return False, ""
        container = variables[name]
        idx = int(idx_str)
        if isinstance(container, TableRow) and 0 <= idx < len(container.values):
            return True, container.values[idx]
        if isinstance(container, (list, tuple)) and 0 <= idx < len(container):
            return True, container[idx]
        return False, ""
    if "." in raw:
        parts = raw.split(".")
        current: Any = variables
        for part in parts:
            if isinstance(current, TableRow):
                try:
                    current = current[part]
                except KeyError:
                    return False, ""
            elif isinstance(current, Mapping):
                if part in current:
                    current = current[part]
                else:
                    return False, ""
            else:
                return False, ""
        return True, current
    if raw in variables:
        return True, variables[raw]
    return False, ""


def render_template(text: str, variables: Mapping[str, Any] | None) -> str:
    """Substitute ``${var}``, ``${row.col}``, and ``${row[0]}`` safely; ``$${...}`` escapes to literal."""
    if not text or "$" not in text:
        return text
    env = variables or {}

    def _replace(match: re.Match[str]) -> str:
        escaped = match.group(1)
        if escaped is not None:
            return "${" + escaped + "}"
        expr = match.group(2) or ""
        found, value = _lookup_expr(expr, env)
        if not found:
            return match.group(0)
        return "" if value is None else str(value)

    return _TOKEN_RE.sub(_replace, text)


def parse_int_value(raw: Any, default: int = 0) -> int:
    """Parse an integer from a string/number, ignoring grouping commas/spaces."""
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw)
    cleaned = re.sub(r"[,\s_]+", "", str(raw or "").strip())
    if not cleaned:
        return int(default)
    try:
        return int(cleaned)
    except ValueError:
        try:
            return int(float(cleaned))
        except ValueError:
            return int(default)


def parse_cli_vars(items: list[str] | None) -> dict[str, Any]:
    """Parse ``KEY=VALUE`` pairs passed on the command line."""
    out: dict[str, Any] = {}
    for item in items or []:
        raw = str(item or "")
        if "=" not in raw:
            raise ValueError(f"Variable must use KEY=VALUE format: {raw!r}")
        key, val = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Variable name is empty: {raw!r}")
        out[key] = val
    return out


def render_step_for_execution(step: MacroStep, variables: Mapping[str, Any] | None) -> MacroStep:
    """Return a shallow clone of ``step`` with ``${...}`` templates substituted for runtime execution."""
    if not variables:
        return step
    clone = copy.copy(step)
    clone.text = render_template(step.text, variables)
    clone.key = render_template(step.key, variables)
    clone.target_description = render_template(step.target_description, variables)
    clone.var_value = render_template(step.var_value, variables)
    clone.table_path = render_template(step.table_path, variables)
    clone.table_sheet = render_template(step.table_sheet, variables)
    clone.row_values = [render_template(v, variables) for v in step.row_values]
    if step.anchor is not None:
        anchor_clone = copy.copy(step.anchor)
        anchor_clone.name = render_template(step.anchor.name, variables)
        anchor_clone.automation_id = render_template(step.anchor.automation_id, variables)
        anchor_clone.window_title = render_template(step.anchor.window_title, variables)
        anchor_clone.container_name = render_template(step.anchor.container_name, variables)
        anchor_clone.container_automation_id = render_template(step.anchor.container_automation_id, variables)
        anchor_clone.ocr_text = render_template(step.anchor.ocr_text, variables)
        anchor_clone.semantic_target = render_template(step.anchor.semantic_target, variables)
        clone.anchor = anchor_clone
    post_clone = copy.copy(step.post_condition)
    post_clone.expected_value = render_template(step.post_condition.expected_value, variables)
    post_clone.expected_window_title = render_template(step.post_condition.expected_window_title, variables)
    post_clone.expected_focus_name = render_template(step.post_condition.expected_focus_name, variables)
    clone.post_condition = post_clone
    return clone
