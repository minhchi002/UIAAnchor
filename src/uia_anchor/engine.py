"""GUI-free stack-based workflow engine for data-driven UIAAnchor macros.

Executes flat steps as well as nested ``if``/``elif``/``else``, ``loop`` (count,
while, until, for_each_row), ``break``/``continue``, variable helpers, and CSV/XLSX
table actions with serializable pause/resume cursor state.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from uia_anchor.conditions import evaluate_condition
from uia_anchor.data_table import TableError, append_row, export_csv, load_table, write_table
from uia_anchor.models import MacroStep, ReplayResult, UserMacro
from uia_anchor.variables import TableRow, parse_int_value, render_step_for_execution, render_template

AtomicRunner = Callable[[MacroStep, dict[str, Any]], ReplayResult | None]


def _serialize_var_value(value: Any) -> Any:
    if isinstance(value, TableRow):
        return {"__table_row__": True, "columns": list(value.columns), "values": list(value.values)}
    if isinstance(value, list):
        return [_serialize_var_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_var_value(v) for k, v in value.items()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _deserialize_var_value(value: Any) -> Any:
    if isinstance(value, dict) and value.get("__table_row__"):
        return TableRow(list(value.get("columns") or []), list(value.get("values") or []))
    if isinstance(value, list):
        return [_deserialize_var_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _deserialize_var_value(v) for k, v in value.items()}
    return value


def serialize_variables(variables: dict[str, Any]) -> dict[str, Any]:
    return {str(k): _serialize_var_value(v) for k, v in variables.items()}


def deserialize_variables(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): _deserialize_var_value(v) for k, v in raw.items()}


def has_control_flow_or_data(steps: list[MacroStep]) -> bool:
    flow = {
        "if",
        "loop",
        "break",
        "continue",
        "set_var",
        "increment_var",
        "parse_int",
        "load_table",
        "write_table",
        "append_row",
        "export_csv",
    }
    return any((s.action or "").strip().casefold() in flow for s in steps)


def _make_frame_dict(kind: str, steps: list[MacroStep], index: int = 0, **extra: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {"kind": kind, "steps": steps, "index": int(index)}
    frame.update(extra)
    return frame


def _serialize_cursor_stack(stack: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for frame in stack:
        snap: dict[str, Any] = {
            "kind": str(frame["kind"]),
            "index": int(frame["index"]),
            "path": list(frame.get("path") or []),
        }
        if frame["kind"] == "loop":
            for key in ("loop_kind", "iteration", "max_iterations", "loop_count", "row_var", "rows_var", "owner_path", "owner_step_idx"):
                if key in frame:
                    snap[key] = frame[key]
            if "rows" in frame:
                snap["rows"] = _serialize_var_value(frame["rows"])
        out.append(snap)
    return out


def _resolve_steps_at_path(root_steps: list[MacroStep], path: list[Any]) -> list[MacroStep]:
    current = root_steps
    idx = 0
    while idx < len(path):
        step_pos = int(path[idx])
        branch = str(path[idx + 1])
        idx += 2
        if not (0 <= step_pos < len(current)):
            return []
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
                current = owner.elif_branches[br_i].get("steps") or []
            else:
                return []
        else:
            return []
    return current


def _restore_cursor_stack(root_steps: list[MacroStep], raw_stack: list[dict[str, Any]]) -> list[dict[str, Any]]:
    restored: list[dict[str, Any]] = []
    for snap in raw_stack:
        path = list(snap.get("path") or [])
        steps = _resolve_steps_at_path(root_steps, path)
        frame: dict[str, Any] = {
            "kind": str(snap.get("kind") or "seq"),
            "steps": steps,
            "index": int(snap.get("index") or 0),
            "path": path,
        }
        if frame["kind"] == "loop":
            for key in ("loop_kind", "iteration", "max_iterations", "loop_count", "row_var", "rows_var", "owner_path", "owner_step_idx"):
                if key in snap:
                    frame[key] = snap[key]
            if "rows" in snap:
                frame["rows"] = _deserialize_var_value(snap["rows"])
            owner_path = list(snap.get("owner_path") or [])
            owner_idx = int(snap.get("owner_step_idx") or 0)
            owner_list = _resolve_steps_at_path(root_steps, owner_path)
            frame["owner_step"] = owner_list[owner_idx] if 0 <= owner_idx < len(owner_list) else MacroStep(action="loop")
        restored.append(frame)
    return restored


class WorkflowEngine:
    """Interprets nested control-flow and data-driven steps with checkpointable cursor state."""

    def __init__(
        self,
        *,
        backend: Any,
        ocr_backend: Any = None,
        image_backend: Any = None,
        max_iterations_override: int | None = None,
        dry_run: bool = False,
        dry_run_max_iterations: int = 3,
    ) -> None:
        self.backend = backend
        self.ocr_backend = ocr_backend
        self.image_backend = image_backend
        self.max_iterations_override = max_iterations_override
        self.dry_run = bool(dry_run)
        self.dry_run_max_iterations = max(1, int(dry_run_max_iterations))

    def _effective_max_iters(self, step: MacroStep) -> int:
        limit = max(1, int(step.max_iterations or 100))
        if self.max_iterations_override is not None:
            limit = min(limit, max(1, int(self.max_iterations_override)))
        if self.dry_run:
            limit = min(limit, self.dry_run_max_iterations)
        return limit

    def run(
        self,
        macro: UserMacro,
        *,
        variables: dict[str, Any] | None,
        log: list[dict[str, Any]],
        run_atomic: AtomicRunner,
        fail_step: Callable[[MacroStep, str], ReplayResult],
        start_from_step: int = 1,
        resume_cursor: list[dict[str, Any]] | None = None,
        on_pause_cursor: Callable[[list[dict[str, Any]], dict[str, Any]], None] | None = None,
    ) -> tuple[ReplayResult | None, dict[str, Any]]:
        env: dict[str, Any] = dict(variables or {})
        if resume_cursor:
            stack = _restore_cursor_stack(macro.steps, resume_cursor)
        else:
            start_idx = max(0, min(len(macro.steps), int(start_from_step) - 1))
            stack = [_make_frame_dict("seq", macro.steps, index=start_idx, path=[])]

        def _capture_pause(result: ReplayResult, *, advance_current: bool) -> None:
            if on_pause_cursor is None:
                return
            snap = copy.deepcopy(_serialize_cursor_stack(stack))
            if advance_current and snap:
                snap[-1]["index"] = int(snap[-1]["index"]) + 1
            on_pause_cursor(snap, serialize_variables(env))

        while stack:
            frame = stack[-1]
            steps: list[MacroStep] = frame["steps"]
            idx = int(frame["index"])

            if idx >= len(steps):
                if frame["kind"] != "loop":
                    stack.pop()
                    continue
                # End of one loop body iteration: decide whether to repeat.
                loop_kind = str(frame.get("loop_kind") or "count")
                iteration = int(frame.get("iteration") or 0)
                max_iters = int(frame.get("max_iterations") or 1)
                owner_path: list[Any] = frame.get("owner_path") or []
                owner_step: MacroStep = frame["owner_step"]
                if loop_kind == "until":
                    cond_ok, _ = evaluate_condition(
                        owner_step.condition,
                        backend=self.backend,
                        variables=env,
                        ocr_backend=self.ocr_backend,
                        image_backend=self.image_backend,
                    )
                    if cond_ok:
                        log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_finished", "iterations": iteration + 1, "reason": "until_met"})
                        stack.pop()
                        continue
                next_iter = iteration + 1
                if loop_kind == "count" and next_iter >= int(frame.get("loop_count") or 0):
                    log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_finished", "iterations": next_iter, "reason": "count_reached"})
                    stack.pop()
                    continue
                if loop_kind == "for_each_row" and next_iter >= len(frame.get("rows") or []):
                    log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_finished", "iterations": next_iter, "reason": "rows_exhausted"})
                    stack.pop()
                    continue
                if next_iter >= max_iters:
                    log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_finished", "iterations": next_iter, "reason": "max_iterations"})
                    stack.pop()
                    continue
                if loop_kind == "while":
                    cond_ok, _ = evaluate_condition(
                        owner_step.condition,
                        backend=self.backend,
                        variables=env,
                        ocr_backend=self.ocr_backend,
                        image_backend=self.image_backend,
                    )
                    if not cond_ok:
                        log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_finished", "iterations": next_iter, "reason": "while_false"})
                        stack.pop()
                        continue
                frame["iteration"] = next_iter
                frame["index"] = 0
                env["loop_index"] = next_iter
                if loop_kind == "for_each_row":
                    env[str(frame.get("row_var") or "row")] = frame["rows"][next_iter]
                log.append({"step": owner_step.step_index, "action": "loop", "event": "loop_iteration", "iteration": next_iter + 1, "path": owner_path})
                continue

            step = steps[idx]
            action = (step.action or "click").strip().casefold()

            if action == "if":
                frame["index"] = idx + 1
                parent_path = list(frame.get("path") or [])
                matched_branch = "else"
                branch_steps: list[MacroStep] = step.else_steps
                branch_key = "else"
                cond_ok, cond_reason = evaluate_condition(
                    step.condition,
                    backend=self.backend,
                    variables=env,
                    ocr_backend=self.ocr_backend,
                    image_backend=self.image_backend,
                )
                if cond_ok:
                    matched_branch = "then"
                    branch_steps = step.then_steps
                    branch_key = "then"
                else:
                    for br_idx, br in enumerate(step.elif_branches):
                        br_ok, br_reason = evaluate_condition(
                            br.get("condition") if isinstance(br, dict) else {},
                            backend=self.backend,
                            variables=env,
                            ocr_backend=self.ocr_backend,
                            image_backend=self.image_backend,
                        )
                        if br_ok:
                            matched_branch = f"elif:{br_idx}"
                            branch_steps = list(br.get("steps") or [])
                            branch_key = matched_branch
                            cond_reason = br_reason
                            break
                log.append(
                    {
                        "step": step.step_index,
                        "action": "if",
                        "event": "if_branch_taken",
                        "branch": matched_branch,
                        "reason": cond_reason,
                    }
                )
                if branch_steps:
                    stack.append(
                        _make_frame_dict(
                            "seq",
                            branch_steps,
                            index=0,
                            path=[*parent_path, idx, branch_key],
                        )
                    )
                continue

            if action == "loop":
                frame["index"] = idx + 1
                parent_path = list(frame.get("path") or [])
                loop_kind = (step.loop_kind or "count").strip().casefold()
                max_iters = self._effective_max_iters(step)
                body = step.body_steps
                if not body:
                    log.append({"step": step.step_index, "action": "loop", "event": "loop_finished", "iterations": 0, "reason": "empty_body"})
                    continue
                if loop_kind == "count":
                    if int(step.loop_count) <= 0:
                        log.append({"step": step.step_index, "action": "loop", "event": "loop_finished", "iterations": 0, "reason": "zero_count"})
                        continue
                    target_count = min(int(step.loop_count), max_iters)
                    env["loop_index"] = 0
                    log.append({"step": step.step_index, "action": "loop", "event": "loop_iteration", "iteration": 1})
                    stack.append(
                        _make_frame_dict(
                            "loop",
                            body,
                            index=0,
                            path=[*parent_path, idx, "body"],
                            owner_path=parent_path,
                            owner_step_idx=idx,
                            owner_step=step,
                            loop_kind="count",
                            loop_count=target_count,
                            iteration=0,
                            max_iterations=max_iters,
                        )
                    )
                    continue
                if loop_kind == "while":
                    cond_ok, _ = evaluate_condition(
                        step.condition,
                        backend=self.backend,
                        variables=env,
                        ocr_backend=self.ocr_backend,
                        image_backend=self.image_backend,
                    )
                    if not cond_ok:
                        log.append({"step": step.step_index, "action": "loop", "event": "loop_finished", "iterations": 0, "reason": "while_false"})
                        continue
                    env["loop_index"] = 0
                    log.append({"step": step.step_index, "action": "loop", "event": "loop_iteration", "iteration": 1})
                    stack.append(
                        _make_frame_dict(
                            "loop",
                            body,
                            index=0,
                            path=[*parent_path, idx, "body"],
                            owner_path=parent_path,
                            owner_step_idx=idx,
                            owner_step=step,
                            loop_kind="while",
                            iteration=0,
                            max_iterations=max_iters,
                        )
                    )
                    continue
                if loop_kind == "until":
                    env["loop_index"] = 0
                    log.append({"step": step.step_index, "action": "loop", "event": "loop_iteration", "iteration": 1})
                    stack.append(
                        _make_frame_dict(
                            "loop",
                            body,
                            index=0,
                            path=[*parent_path, idx, "body"],
                            owner_path=parent_path,
                            owner_step_idx=idx,
                            owner_step=step,
                            loop_kind="until",
                            iteration=0,
                            max_iterations=max_iters,
                        )
                    )
                    continue
                if loop_kind == "for_each_row":
                    src = render_template(step.loop_source or step.table_path, env).strip()
                    rows: list[Any]
                    if src in env and isinstance(env[src], list):
                        rows = list(env[src])
                    elif src:
                        try:
                            rows = load_table(
                                src,
                                sheet=render_template(step.table_sheet, env),
                                has_header=step.table_has_header,
                            )
                        except TableError as exc:
                            return fail_step(step, f"table_error: {exc}"), env
                    elif "rows" in env and isinstance(env["rows"], list):
                        rows = list(env["rows"])
                    else:
                        return fail_step(step, "loop_source_missing"), env
                    if not rows:
                        log.append({"step": step.step_index, "action": "loop", "event": "loop_finished", "iterations": 0, "reason": "rows_empty"})
                        continue
                    row_var = step.row_var or "row"
                    env["loop_index"] = 0
                    env[row_var] = rows[0]
                    log.append({"step": step.step_index, "action": "loop", "event": "loop_iteration", "iteration": 1})
                    stack.append(
                        _make_frame_dict(
                            "loop",
                            body,
                            index=0,
                            path=[*parent_path, idx, "body"],
                            owner_path=parent_path,
                            owner_step_idx=idx,
                            owner_step=step,
                            loop_kind="for_each_row",
                            rows=rows[:max_iters],
                            row_var=row_var,
                            iteration=0,
                            max_iterations=max_iters,
                        )
                    )
                    continue
                return fail_step(step, f"unsupported_loop_kind:{loop_kind}"), env

            if action == "break":
                log.append({"step": step.step_index, "action": "break", "event": "loop_break"})
                while stack:
                    popped = stack.pop()
                    if popped["kind"] == "loop":
                        owner = popped.get("owner_step")
                        log.append(
                            {
                                "step": owner.step_index if owner is not None else step.step_index,
                                "action": "loop",
                                "event": "loop_finished",
                                "iterations": int(popped.get("iteration") or 0) + 1,
                                "reason": "break",
                            }
                        )
                        break
                continue

            if action == "continue":
                log.append({"step": step.step_index, "action": "continue", "event": "loop_continue"})
                while stack and stack[-1]["kind"] != "loop":
                    stack.pop()
                if stack:
                    stack[-1]["index"] = len(stack[-1]["steps"])
                continue

            rendered = render_step_for_execution(step, env)
            if action == "set_var":
                frame["index"] = idx + 1
                if not rendered.var_name:
                    return fail_step(step, "var_name_empty"), env
                env[rendered.var_name] = rendered.var_value
                log.append({"step": step.step_index, "action": action, "event": "variable_set", "var_name": rendered.var_name})
                continue

            if action == "increment_var":
                frame["index"] = idx + 1
                if not rendered.var_name:
                    return fail_step(step, "var_name_empty"), env
                delta = parse_int_value(rendered.var_value, default=1) if rendered.var_value else 1
                env[rendered.var_name] = parse_int_value(env.get(rendered.var_name, 0), default=0) + delta
                log.append({"step": step.step_index, "action": action, "event": "variable_set", "var_name": rendered.var_name})
                continue

            if action == "parse_int":
                frame["index"] = idx + 1
                if not rendered.var_name:
                    return fail_step(step, "var_name_empty"), env
                raw_val = rendered.var_value if rendered.var_value else env.get(rendered.var_name, 0)
                env[rendered.var_name] = parse_int_value(raw_val, default=0)
                log.append({"step": step.step_index, "action": action, "event": "variable_set", "var_name": rendered.var_name})
                continue

            if action == "load_table":
                frame["index"] = idx + 1
                target_var = rendered.var_name or "rows"
                try:
                    loaded = load_table(
                        rendered.table_path,
                        sheet=rendered.table_sheet,
                        has_header=rendered.table_has_header,
                    )
                except TableError as exc:
                    return fail_step(step, f"table_error: {exc}"), env
                env[target_var] = loaded
                log.append({"step": step.step_index, "action": action, "event": "table_loaded", "var_name": target_var, "rows": len(loaded)})
                continue

            if action in ("write_table", "export_csv"):
                frame["index"] = idx + 1
                src_var = rendered.var_name or "rows"
                rows_to_write = env.get(src_var)
                if not isinstance(rows_to_write, list):
                    return fail_step(step, f"table_var_missing:{src_var}"), env
                if self.dry_run:
                    log.append({"step": step.step_index, "action": action, "event": "dry_run_plan", "path": rendered.table_path, "rows": len(rows_to_write)})
                    continue
                try:
                    if action == "export_csv":
                        export_csv(rendered.table_path, rows_to_write)
                        log.append({"step": step.step_index, "action": action, "event": "csv_exported", "path": rendered.table_path, "rows": len(rows_to_write)})
                    else:
                        write_table(rendered.table_path, rows_to_write, sheet=rendered.table_sheet)
                        log.append({"step": step.step_index, "action": action, "event": "table_written", "path": rendered.table_path, "rows": len(rows_to_write)})
                except TableError as exc:
                    return fail_step(step, f"table_error: {exc}"), env
                continue

            if action == "append_row":
                frame["index"] = idx + 1
                if self.dry_run:
                    log.append({"step": step.step_index, "action": action, "event": "dry_run_plan", "path": rendered.table_path, "columns": len(rendered.row_values)})
                    continue
                try:
                    append_row(rendered.table_path, rendered.row_values, sheet=rendered.table_sheet)
                except TableError as exc:
                    return fail_step(step, f"table_error: {exc}"), env
                log.append({"step": step.step_index, "action": action, "event": "row_appended", "path": rendered.table_path})
                continue

            # Atomic UI action
            try:
                outcome = run_atomic(rendered, env)
            except BaseException:
                _capture_pause(ReplayResult(ok=False, status="paused"), advance_current=False)
                raise
            if outcome is not None:
                if outcome.status == "paused":
                    advance = bool(outcome.log and any(e.get("event") == "post_condition_failed" for e in outcome.log))
                    _capture_pause(outcome, advance_current=advance)
                return outcome, env
            frame["index"] = idx + 1

        return None, env
