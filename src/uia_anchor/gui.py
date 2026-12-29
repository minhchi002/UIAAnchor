"""Tkinter drag-and-drop macro manager for UIAAnchor."""

from __future__ import annotations

import json
import queue
import threading
from typing import Any

from uia_anchor.codegen import macro_to_python_script
from uia_anchor.gui_logic import (
    EditHistory,
    apply_step_edits_at_path,
    delete_step_at_path,
    duplicate_macro,
    duplicate_step_at_path,
    filter_macro_summaries,
    flatten_macro_view,
    get_step_at_path,
    insert_step_at_path,
    macro_status_text,
    move_step_at_path,
    reorder_steps,
)
from uia_anchor.models import MacroStep, UserMacro
from uia_anchor.recorder import MacroRecorder
from uia_anchor.rehearsal import explain_step_target, rehearse_macro
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import WindowsUIABackend
from uia_anchor.validation import validate_macro

try:  # pragma: no cover - GUI toolkit availability depends on the Python installation
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
except Exception as _tk_exc:  # pragma: no cover
    tk = None  # type: ignore[assignment]
    filedialog = messagebox = simpledialog = None  # type: ignore[assignment]
    _TK_IMPORT_ERROR = str(_tk_exc)
else:
    _TK_IMPORT_ERROR = ""


class MacroManagerApp:
    """Drag-and-drop GUI for browsing, reordering, recording, and replaying macros."""

    def __init__(
        self,
        store: MacroStore,
        *,
        ocr_fallback: bool = True,
        image_fallback: bool = True,
    ) -> None:
        if tk is None:  # pragma: no cover
            raise RuntimeError(f"Tkinter is unavailable: {_TK_IMPORT_ERROR}")
        self.store = store
        self.ocr_fallback = ocr_fallback
        self.image_fallback = image_fallback
        self.macros: list[dict[str, Any]] = []
        self._all_macros: list[dict[str, Any]] = []
        self.current_macro: Any = None
        self.history = EditHistory()
        self._drag_from: int | None = None
        self._drag_snapshot: dict[str, Any] | None = None
        self._drag_history_pushed = False
        self._recorder: MacroRecorder | None = None
        self._replaying = False
        self._closed = False
        self._result_queue: queue.Queue[tuple[dict[str, Any], str]] = queue.Queue()
        self._action_buttons: list[Any] = []

        self.root = tk.Tk()
        self.root.title("UIAAnchor — Macro Manager")
        self.root.geometry("1040x680")
        self.root.minsize(860, 560)
        self.status_var = tk.StringVar(value="Ready")
        self.macro_info_var = tk.StringVar(value="No macro selected")
        self.search_var = tk.StringVar(value="")
        self.adapt_var = tk.BooleanVar(value=False)
        self.paste_var = tk.BooleanVar(value=False)
        self.self_heal_var = tk.BooleanVar(value=True)
        self.vlm_var = tk.BooleanVar(value=False)
        self._step_view_rows: list[Any] = []
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Control-z>", lambda _event: self._undo())
        self.root.bind("<Control-y>", lambda _event: self._redo())
        self.root.bind("<Control-Shift-Z>", lambda _event: self._redo())
        self.search_var.trace_add("write", lambda *_args: self._on_search_changed())
        self._refresh_macros()
        self.root.after(50, self._poll_background)

    # ------------------------------------------------------------------ UI construction
    def _build_ui(self) -> None:
        top = tk.Frame(self.root, padx=8, pady=6)
        top.pack(fill=tk.X)
        self.record_btn = tk.Button(top, text="Record Macro", width=14, command=self._on_record_clicked)
        self.record_btn.pack(side=tk.LEFT, padx=3)
        tk.Button(top, text="Import JSON", command=self._import_macros).pack(side=tk.LEFT, padx=3)
        tk.Button(top, text="Export JSON", command=self._export_macros).pack(side=tk.LEFT, padx=3)
        tk.Button(top, text="Export .py", command=self._export_script).pack(side=tk.LEFT, padx=3)
        tk.Button(top, text="Refresh", command=lambda: self._refresh_macros()).pack(side=tk.LEFT, padx=3)
        tk.Label(
            top,
            text="Tip: drag steps on the right to reorder, then release to save.",
            fg="#555555",
        ).pack(side=tk.LEFT, padx=12)

        body = tk.PanedWindow(self.root, orient=tk.HORIZONTAL, sashrelief=tk.RAISED, sashwidth=5)
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        # Left: macro list
        left = tk.Frame(body)
        tk.Label(left, text="Macros", anchor="w").pack(fill=tk.X)
        search_row = tk.Frame(left)
        search_row.pack(fill=tk.X, pady=(0, 4))
        tk.Label(search_row, text="Filter:").pack(side=tk.LEFT)
        tk.Entry(search_row, textvariable=self.search_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))
        left_list_frame = tk.Frame(left)
        left_list_frame.pack(fill=tk.BOTH, expand=True)
        self.macro_list = tk.Listbox(left_list_frame, exportselection=False, activestyle="none")
        macro_scroll = tk.Scrollbar(left_list_frame, orient=tk.VERTICAL, command=self.macro_list.yview)
        self.macro_list.configure(yscrollcommand=macro_scroll.set)
        self.macro_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        macro_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.macro_list.bind("<<ListboxSelect>>", self._on_macro_select)
        left_actions = tk.Frame(left)
        left_actions.pack(fill=tk.X, pady=4)
        tk.Button(left_actions, text="Duplicate", command=self._duplicate_macro).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(left_actions, text="Validate", command=self._validate_macro).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(left_actions, text="Delete", command=self._delete_macro).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        left_actions2 = tk.Frame(left)
        left_actions2.pack(fill=tk.X, pady=(0, 4))
        tk.Button(left_actions2, text="Undo", command=self._undo).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(left_actions2, text="Redo", command=self._redo).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(left_actions2, text="Versions", command=self._show_versions).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        body.add(left, minsize=260, width=310)

        # Right: step list with drag-and-drop reorder
        right = tk.Frame(body)
        tk.Label(right, textvariable=self.macro_info_var, anchor="w", font=("Segoe UI", 10, "bold")).pack(fill=tk.X)
        steps_frame = tk.Frame(right)
        steps_frame.pack(fill=tk.BOTH, expand=True, pady=4)
        self.step_list = tk.Listbox(steps_frame, exportselection=False, activestyle="none")
        step_scroll = tk.Scrollbar(steps_frame, orient=tk.VERTICAL, command=self.step_list.yview)
        self.step_list.configure(yscrollcommand=step_scroll.set)
        self.step_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        step_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.step_list.bind("<Button-1>", self._on_step_press)
        self.step_list.bind("<B1-Motion>", self._on_step_motion)
        self.step_list.bind("<ButtonRelease-1>", self._on_step_release)
        self.step_list.bind("<Double-Button-1>", self._on_step_double_click)

        step_actions = tk.Frame(right)
        step_actions.pack(fill=tk.X, pady=3)
        for label, command in (
            ("Move Up", lambda: self._move_selected(-1)),
            ("Move Down", lambda: self._move_selected(1)),
            ("Edit Step", self._edit_selected_step),
            ("Explain Step", self._explain_selected_step),
            ("Duplicate", self._duplicate_selected),
            ("Delete Step", self._delete_selected_step),
            ("Save Order", self._save_order),
        ):
            tk.Button(step_actions, text=label, command=command).pack(side=tk.LEFT, padx=2)

        block_actions = tk.Frame(right)
        block_actions.pack(fill=tk.X, pady=2)
        tk.Button(block_actions, text="+ If/Else", command=self._add_if_block).pack(side=tk.LEFT, padx=2)
        tk.Button(block_actions, text="+ Loop", command=self._add_loop_block).pack(side=tk.LEFT, padx=2)
        tk.Button(block_actions, text="+ Data/Var", command=self._add_data_step).pack(side=tk.LEFT, padx=2)

        replay_actions = tk.Frame(right)
        replay_actions.pack(fill=tk.X, pady=4)
        for label, command in (
            ("Rehearse", lambda: self._run_rehearse()),
            ("Dry Run", lambda: self._run_replay(dry_run=True)),
            ("Replay", lambda: self._run_replay(dry_run=False)),
            ("Resume", lambda: self._run_resume()),
        ):
            btn = tk.Button(replay_actions, text=label, width=12, command=command)
            btn.pack(side=tk.LEFT, padx=2)
            self._action_buttons.append(btn)
        tk.Checkbutton(
            replay_actions,
            text="Adapt anchors",
            variable=self.adapt_var,
        ).pack(side=tk.LEFT, padx=5)
        tk.Checkbutton(
            replay_actions,
            text="Paste Unicode",
            variable=self.paste_var,
        ).pack(side=tk.LEFT, padx=5)
        tk.Checkbutton(
            replay_actions,
            text="Self-heal",
            variable=self.self_heal_var,
        ).pack(side=tk.LEFT, padx=5)
        tk.Checkbutton(
            replay_actions,
            text="Local VLM",
            variable=self.vlm_var,
        ).pack(side=tk.LEFT, padx=5)

        tk.Label(right, text="Result / log", anchor="w").pack(fill=tk.X, pady=(6, 0))
        log_frame = tk.Frame(right)
        log_frame.pack(fill=tk.BOTH, expand=False)
        self.log_text = tk.Text(log_frame, height=8, wrap=tk.WORD, state=tk.DISABLED)
        log_scroll = tk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        body.add(right, minsize=520)

        status = tk.Label(self.root, textvariable=self.status_var, anchor="w", relief=tk.SUNKEN, padx=6)
        status.pack(fill=tk.X, side=tk.BOTTOM)

    # ------------------------------------------------------------------ helpers
    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _show_log(self, payload: Any) -> None:
        try:
            text = json.dumps(payload, ensure_ascii=False, indent=2) if not isinstance(payload, str) else payload
        except Exception:
            text = str(payload)
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.insert(tk.END, text)
        self.log_text.configure(state=tk.DISABLED)
        self.log_text.see(tk.END)

    def _set_action_buttons_enabled(self, enabled: bool) -> None:
        state = tk.NORMAL if enabled else tk.DISABLED
        for btn in self._action_buttons:
            btn.configure(state=state)

    def _selected_macro_index(self) -> int | None:
        sel = self.macro_list.curselection()
        return int(sel[0]) if sel else None

    def _selected_step_index(self) -> int | None:
        sel = self.step_list.curselection()
        return int(sel[0]) if sel else None

    # ------------------------------------------------------------------ macro list/steps
    def _refresh_macros(self, *, select_id: str | None = None) -> None:
        if self._recorder is not None and self._recorder.is_recording:
            return
        try:
            self._all_macros = self.store.list(limit=500)
        except Exception as exc:
            self._all_macros = []
            self._set_status(f"Store error: {exc}")
        self.macros = filter_macro_summaries(self._all_macros, self.search_var.get())
        self.macro_list.delete(0, tk.END)
        for item in self.macros:
            self.macro_list.insert(tk.END, f"{item['name']}  ({item['steps']} steps)")
        if not self.macros:
            self.current_macro = None
            self.macro_info_var.set(macro_status_text(None))
            self._refresh_steps()
            if self._all_macros:
                self._set_status("No macros match the filter")
            return
        target = 0
        wanted = select_id or (self.current_macro.macro_id if self.current_macro is not None else None)
        if wanted:
            for idx, item in enumerate(self.macros):
                if item.get("macro_id") == wanted:
                    target = idx
                    break
        target = max(0, min(len(self.macros) - 1, target))
        self.macro_list.selection_set(target)
        self.macro_list.see(target)
        self._load_macro_by_index(target)

    def _on_search_changed(self) -> None:
        current_id = self.current_macro.macro_id if self.current_macro is not None else None
        self._refresh_macros(select_id=current_id)

    def _load_macro_by_index(self, index: int) -> None:
        if not (0 <= index < len(self.macros)):
            return
        macro_id = str(self.macros[index].get("macro_id") or "")
        self.current_macro = self.store.get(macro_id)
        self.macro_info_var.set(macro_status_text(self.current_macro))
        self._refresh_steps()

    def _on_macro_select(self, _event: Any = None) -> None:
        idx = self._selected_macro_index()
        if idx is None:
            return
        if self.current_macro is not None and idx < len(self.macros):
            if self.macros[idx].get("macro_id") == self.current_macro.macro_id:
                return
        self.history.clear()
        self._load_macro_by_index(idx)

    def _refresh_steps(self, *, select: int | None = None) -> None:
        self.step_list.delete(0, tk.END)
        self._step_view_rows = flatten_macro_view(self.current_macro)
        for row in self._step_view_rows:
            self.step_list.insert(tk.END, row.label)
        if self.current_macro is not None and select is not None and self._step_view_rows:
            idx = max(0, min(len(self._step_view_rows) - 1, int(select)))
            self.step_list.selection_clear(0, tk.END)
            self.step_list.selection_set(idx)
            self.step_list.see(idx)

    def _selected_view_row(self) -> Any | None:
        view_idx = self._selected_step_index()
        if view_idx is None or not (0 <= view_idx < len(self._step_view_rows)):
            return None
        row = self._step_view_rows[view_idx]
        if row.is_header:
            return None
        return row

    def _find_view_index_for_path(self, target_path: tuple[Any, ...]) -> int | None:
        for i, row in enumerate(self._step_view_rows):
            if not row.is_header and tuple(row.path) == tuple(target_path):
                return i
        return None

    def _selected_top_level_index(self) -> int | None:
        row = self._selected_view_row()
        if row is None or len(row.path) != 1:
            return None
        return int(row.path[0])

    def _add_if_block(self) -> None:
        if self.current_macro is None:
            return
        cond_type = simpledialog.askstring(
            "Add If/Else Block",
            "Condition type (e.g. uia_exists, ocr_exists, var_equals, window_title, file_exists):",
            initialvalue="var_equals",
            parent=self.root,
        )
        if not cond_type:
            return
        cond_value = simpledialog.askstring(
            "Add If/Else Block",
            "Target name/text/value (or var=value for var_equals):",
            parent=self.root,
        ) or ""
        spec: dict[str, Any] = {"type": cond_type.strip().casefold()}
        if spec["type"] in ("var_equals", "var_not_equals", "var_contains", "var_startswith", "var_regex") and "=" in cond_value:
            k, v = cond_value.split("=", 1)
            spec["var"] = k.strip()
            spec["value"] = v.strip()
        elif spec["type"] in ("uia_exists", "uia_not_exists", "element_exists", "element_not_exists"):
            spec["name"] = cond_value
        elif spec["type"] in ("ocr_exists", "ocr_not_exists"):
            spec["text"] = cond_value
        elif spec["type"] in ("file_exists", "file_not_exists"):
            spec["path"] = cond_value
        else:
            spec["value"] = cond_value
        self.history.push(self.current_macro)
        block = MacroStep(action="if", condition=spec, then_steps=[], else_steps=[])
        insert_step_at_path(self.current_macro, (), block)
        self._save_and_reload(select_step=len(self.current_macro.steps) - 1)
        self._set_status("Added If/Else block")

    def _add_loop_block(self) -> None:
        if self.current_macro is None:
            return
        kind = simpledialog.askstring(
            "Add Loop Block",
            "Loop kind (count, while, until, for_each_row):",
            initialvalue="count",
            parent=self.root,
        )
        if not kind:
            return
        norm_kind = kind.strip().casefold()
        loop_count = 0
        loop_source = ""
        if norm_kind == "count":
            count_val = simpledialog.askinteger("Add Loop Block", "Iteration count:", initialvalue=3, minvalue=1, parent=self.root)
            if count_val is None:
                return
            loop_count = int(count_val)
        elif norm_kind == "for_each_row":
            loop_source = simpledialog.askstring(
                "Add Loop Block",
                "CSV/XLSX path or table variable name (default: rows):",
                initialvalue="rows",
                parent=self.root,
            ) or "rows"
        self.history.push(self.current_macro)
        block = MacroStep(
            action="loop",
            loop_kind=norm_kind,
            loop_count=loop_count,
            max_iterations=max(10, loop_count or 100),
            loop_source=loop_source,
            row_var="row",
            body_steps=[],
        )
        insert_step_at_path(self.current_macro, (), block)
        self._save_and_reload(select_step=len(self.current_macro.steps) - 1)
        self._set_status("Added Loop block")

    def _add_data_step(self) -> None:
        if self.current_macro is None:
            return
        action = simpledialog.askstring(
            "Add Data/Variable Step",
            "Action (set_var, increment_var, parse_int, load_table, write_table, append_row, export_csv):",
            initialvalue="set_var",
            parent=self.root,
        )
        if not action:
            return
        norm = action.strip().casefold()
        self.history.push(self.current_macro)
        if norm in ("load_table", "write_table", "append_row", "export_csv"):
            path = simpledialog.askstring("Data Step", "CSV/XLSX file path:", parent=self.root) or ""
            var_name = simpledialog.askstring("Data Step", "Table variable name (default: rows):", initialvalue="rows", parent=self.root) or "rows"
            step = MacroStep(action=norm, table_path=path, var_name=var_name)
        else:
            var_name = simpledialog.askstring("Variable Step", "Variable name:", parent=self.root) or "count"
            var_value = simpledialog.askstring("Variable Step", "Value / template / delta:", initialvalue="0", parent=self.root) or ""
            step = MacroStep(action=norm, var_name=var_name, var_value=var_value)
        insert_step_at_path(self.current_macro, (), step)
        self._save_and_reload(select_step=len(self.current_macro.steps) - 1)
        self._set_status(f"Added {norm} step")

    def _save_and_reload(self, *, select_step: int | None = None, reason: str = "edit") -> None:
        if self.current_macro is None:
            return
        self.store.save(self.current_macro, reason=reason)
        macro_id = self.current_macro.macro_id
        self._refresh_macros(select_id=macro_id)
        if select_step is not None and self.current_macro is not None and self.current_macro.steps:
            self._refresh_steps(select=select_step)

    # ------------------------------------------------------------------ drag-and-drop
    def _top_level_index_for_view_index(self, view_idx: int) -> int | None:
        if not (0 <= view_idx < len(self._step_view_rows)):
            return None
        row = self._step_view_rows[view_idx]
        if row.is_header or len(row.path) != 1:
            return None
        return int(row.path[0])

    def _on_step_press(self, event: Any) -> None:
        if self.current_macro is None or not self.current_macro.steps:
            return
        view_idx = int(self.step_list.nearest(event.y))
        top_idx = self._top_level_index_for_view_index(view_idx)
        if top_idx is not None:
            self._drag_from = top_idx
            self._drag_snapshot = self.current_macro.to_dict()
            self._drag_history_pushed = False
            self.step_list.selection_clear(0, tk.END)
            self.step_list.selection_set(view_idx)
            self.step_list.configure(cursor="fleur")
        else:
            self._drag_from = None
            if 0 <= view_idx < len(self._step_view_rows):
                self.step_list.selection_clear(0, tk.END)
                self.step_list.selection_set(view_idx)

    def _on_step_motion(self, event: Any) -> None:
        if self._drag_from is None or self.current_macro is None or not self.current_macro.steps:
            return
        view_idx = int(self.step_list.nearest(event.y))
        top_idx = self._top_level_index_for_view_index(view_idx)
        if top_idx is None:
            return
        top_idx = max(0, min(len(self.current_macro.steps) - 1, top_idx))
        if top_idx != self._drag_from:
            if not self._drag_history_pushed and self._drag_snapshot is not None:
                self.history.push_snapshot(self._drag_snapshot)
                self._drag_history_pushed = True
            reorder_steps(self.current_macro, self._drag_from, top_idx)
            self._drag_from = top_idx
            self._refresh_steps()
            new_view = self._find_view_index_for_path((top_idx,))
            if new_view is not None:
                self.step_list.selection_clear(0, tk.END)
                self.step_list.selection_set(new_view)
                self.step_list.see(new_view)
            self._set_status("Reordering steps — release to save")

    def _on_step_release(self, _event: Any = None) -> None:
        self.step_list.configure(cursor="")
        self._drag_snapshot = None
        self._drag_history_pushed = False
        if self._drag_from is None:
            return
        top_idx = self._drag_from
        self._drag_from = None
        if self.current_macro is None:
            return
        self._save_and_reload(reason="reorder")
        new_view = self._find_view_index_for_path((top_idx,))
        if new_view is not None:
            self.step_list.selection_clear(0, tk.END)
            self.step_list.selection_set(new_view)
            self.step_list.see(new_view)
        self._set_status("Saved reordered steps")

    def _on_step_double_click(self, event: Any) -> None:
        if self.current_macro is None or not self.current_macro.steps:
            return
        view_idx = int(self.step_list.nearest(event.y))
        if 0 <= view_idx < len(self._step_view_rows):
            row = self._step_view_rows[view_idx]
            if not row.is_header:
                self._open_step_editor_at_path(tuple(row.path))

    # ------------------------------------------------------------------ step actions
    def _move_selected(self, delta: int) -> None:
        if self.current_macro is None:
            return
        row = self._selected_view_row()
        if row is None:
            return
        path = tuple(row.path)
        self.history.push(self.current_macro)
        move_step_at_path(self.current_macro, path, delta)
        new_path = (*path[:-1], max(0, int(path[-1]) + int(delta)))
        self._save_and_reload()
        new_view = self._find_view_index_for_path(new_path)
        if new_view is not None:
            self.step_list.selection_clear(0, tk.END)
            self.step_list.selection_set(new_view)
            self.step_list.see(new_view)
        self._set_status("Step moved")

    def _duplicate_selected(self) -> None:
        if self.current_macro is None:
            return
        row = self._selected_view_row()
        if row is None:
            return
        path = tuple(row.path)
        self.history.push(self.current_macro)
        duplicate_step_at_path(self.current_macro, path)
        new_path = (*path[:-1], int(path[-1]) + 1)
        self._save_and_reload()
        new_view = self._find_view_index_for_path(new_path)
        if new_view is not None:
            self.step_list.selection_clear(0, tk.END)
            self.step_list.selection_set(new_view)
            self.step_list.see(new_view)
        self._set_status("Step duplicated")

    def _delete_selected_step(self) -> None:
        if self.current_macro is None:
            return
        row = self._selected_view_row()
        if row is None:
            return
        path = tuple(row.path)
        self.history.push(self.current_macro)
        delete_step_at_path(self.current_macro, path)
        self._save_and_reload()
        self._set_status("Step deleted")

    def _edit_selected_step(self) -> None:
        if self.current_macro is None:
            return
        row = self._selected_view_row()
        if row is None:
            return
        self._open_step_editor_at_path(tuple(row.path))

    def _open_step_editor(self, index: int) -> None:
        self._open_step_editor_at_path((index,))

    def _open_step_editor_at_path(self, step_path: tuple[Any, ...]) -> None:
        if self.current_macro is None:
            return
        step = get_step_at_path(self.current_macro, step_path)
        if step is None:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Edit Step {step.step_index}")
        dialog.transient(self.root)
        dialog.grab_set()
        fields = [
            ("action", step.action),
            ("x", str(step.x)),
            ("y", str(step.y)),
            ("button", step.button),
            ("text", step.text),
            ("key", step.key),
            ("keys", "+".join(step.keys)),
            ("scroll_dx", str(step.scroll_dx)),
            ("scroll_dy", str(step.scroll_dy)),
            ("wait_before_ms", str(step.wait_before_ms)),
            ("post_delay_ms", str(step.post_delay_ms)),
            ("target_description", step.target_description),
            ("var_name", step.var_name),
            ("var_value", step.var_value),
            ("table_path", step.table_path),
        ]
        vars_map: dict[str, Any] = {}
        for row, (name, value) in enumerate(fields):
            tk.Label(dialog, text=name, anchor="e").grid(row=row, column=0, sticky="e", padx=(10, 6), pady=2)
            var = tk.StringVar(value=value)
            entry = tk.Entry(dialog, textvariable=var, width=52)
            entry.grid(row=row, column=1, sticky="we", padx=(0, 10), pady=2)
            vars_map[name] = var

        clear_var = tk.BooleanVar(value=bool(step.clear_first))
        tk.Checkbutton(
            dialog,
            text="Clear field before typing",
            variable=clear_var,
        ).grid(row=len(fields), column=0, columnspan=2, sticky="w", padx=10, pady=2)

        buttons = tk.Frame(dialog)
        buttons.grid(row=len(fields) + 1, column=0, columnspan=2, pady=8)

        def save() -> None:
            updates: dict[str, Any] = {name: var.get() for name, var in vars_map.items()}
            updates["clear_first"] = bool(clear_var.get())
            try:
                candidate = UserMacro.from_dict(self.current_macro.to_dict())
                apply_step_edits_at_path(candidate, step_path, updates)
            except Exception as exc:
                messagebox.showerror("Edit Step", str(exc), parent=dialog)
                return
            self.history.push(self.current_macro)
            self.current_macro = candidate
            dialog.destroy()
            self._save_and_reload()
            new_view = self._find_view_index_for_path(step_path)
            if new_view is not None:
                self.step_list.selection_clear(0, tk.END)
                self.step_list.selection_set(new_view)
                self.step_list.see(new_view)
            self._set_status("Step updated")

        tk.Button(buttons, text="Save", width=10, command=save).pack(side=tk.LEFT, padx=4)
        tk.Button(buttons, text="Cancel", width=10, command=dialog.destroy).pack(side=tk.LEFT, padx=4)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.wait_window()

    def _undo(self) -> None:
        if self.current_macro is None:
            return
        previous = self.history.undo(self.current_macro)
        if previous is None:
            self._set_status("Nothing to undo")
            return
        self.current_macro = previous
        self.store.save(self.current_macro, reason="undo")
        self._refresh_macros(select_id=self.current_macro.macro_id)
        self._set_status("Undo")

    def _redo(self) -> None:
        if self.current_macro is None:
            return
        replayed = self.history.redo(self.current_macro)
        if replayed is None:
            self._set_status("Nothing to redo")
            return
        self.current_macro = replayed
        self.store.save(self.current_macro, reason="redo")
        self._refresh_macros(select_id=self.current_macro.macro_id)
        self._set_status("Redo")

    def _show_versions(self) -> None:
        if self.current_macro is None:
            return
        versions = self.store.list_versions(self.current_macro.macro_id)
        if not versions:
            messagebox.showinfo("Versions", "No saved versions yet.", parent=self.root)
            return
        lines = [
            f"v{v['version_id']}  [{v['revision_hash'][:8]}]  {v['reason']}  ({v['step_count']} steps)"
            for v in versions[:15]
        ]
        chosen = simpledialog.askinteger(
            "Rollback Version",
            "Saved revisions:\n" + "\n".join(lines) + "\n\nEnter version number to restore:",
            parent=self.root,
            minvalue=1,
        )
        if chosen is None:
            return
        try:
            restored = self.store.rollback_version(self.current_macro.macro_id, int(chosen))
        except Exception as exc:
            messagebox.showerror("Rollback failed", str(exc), parent=self.root)
            return
        self.history.clear()
        self.current_macro = restored
        self._refresh_macros(select_id=restored.macro_id)
        self._set_status(f"Restored macro to v{chosen}")

    def _explain_selected_step(self) -> None:
        if self._replaying or self.current_macro is None:
            return
        row = self._selected_view_row()
        if row is None:
            self._set_status("Select a step to explain")
            return
        step = get_step_at_path(self.current_macro, tuple(row.path))
        if step is None:
            self._set_status("Selected step is unavailable")
            return

        class _DictResult:
            def __init__(self, data: dict[str, Any]) -> None:
                self._data = data

            def to_dict(self) -> dict[str, Any]:
                return self._data

        def _run() -> _DictResult:
            backend = WindowsUIABackend()
            return _DictResult(explain_step_target(backend, step))

        self._start_worker(_run, dry_run=True, label=f"explain step {step.step_index}")

    def _run_rehearse(self) -> None:
        if self._replaying or self.current_macro is None:
            return
        macro = self.current_macro

        class _DictResult:
            def __init__(self, data: dict[str, Any]) -> None:
                self._data = data

            def to_dict(self) -> dict[str, Any]:
                return self._data

        def _run() -> _DictResult:
            backend = WindowsUIABackend()
            return _DictResult(rehearse_macro(macro, backend=backend))

        self._start_worker(_run, dry_run=True, label="rehearse")

    def _save_order(self) -> None:
        if self.current_macro is None:
            return
        self.store.save(self.current_macro)
        self._set_status("Macro saved")

    def _validate_macro(self) -> None:
        if self.current_macro is None:
            return
        issues = validate_macro(self.current_macro)
        if issues:
            messagebox.showwarning("Validation", "\n".join(issues), parent=self.root)
            self._set_status(f"Validation found {len(issues)} issue(s)")
        else:
            messagebox.showinfo("Validation", "Macro is valid.", parent=self.root)
            self._set_status("Macro is valid")

    def _delete_macro(self) -> None:
        if self.current_macro is None:
            return
        name = self.current_macro.name
        if not messagebox.askyesno("Delete Macro", f"Delete macro '{name}'?", parent=self.root):
            return
        self.store.delete(self.current_macro.macro_id)
        self.current_macro = None
        self.history.clear()
        self._refresh_macros()
        self._set_status(f"Deleted macro '{name}'")

    def _duplicate_macro(self) -> None:
        if self.current_macro is None:
            return
        copy = duplicate_macro(self.current_macro)
        self.store.save(copy)
        self.history.clear()
        self._refresh_macros(select_id=copy.macro_id)
        self._set_status(f"Duplicated macro as '{copy.name}'")

    def _export_script(self) -> None:
        if self.current_macro is None:
            return
        path = filedialog.asksaveasfilename(
            title="Export Python replay script",
            defaultextension=".py",
            initialfile=f"{self.current_macro.name.replace(' ', '-')}-replay.py",
            filetypes=[("Python files", "*.py"), ("All files", "*.*")],
            parent=self.root,
        )
        if not path:
            return
        try:
            script = macro_to_python_script(
                self.current_macro,
                on_ui_change="relocate",
                adapt=bool(self.adapt_var.get()),
                paste_text=bool(self.paste_var.get()),
                self_heal=bool(self.self_heal_var.get()),
                vlm_fallback=bool(self.vlm_var.get()),
            )
            from pathlib import Path

            Path(path).write_text(script, encoding="utf-8")
        except Exception as exc:
            messagebox.showerror("Export script failed", str(exc), parent=self.root)
            return
        self._set_status(f"Exported Python script to {path}")

    def _import_macros(self) -> None:
        path = filedialog.askopenfilename(
            title="Import macros JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            parent=self.root,
        )
        if not path:
            return
        try:
            imported = self.store.import_from(path)
        except Exception as exc:
            messagebox.showerror("Import failed", str(exc), parent=self.root)
            return
        select_id = imported[0].macro_id if imported else None
        self._refresh_macros(select_id=select_id)
        self._set_status(f"Imported {len(imported)} macro(s)")

    def _export_macros(self) -> None:
        initial = f"{self.current_macro.name}.json" if self.current_macro is not None else "macros.json"
        path = filedialog.asksaveasfilename(
            title="Export macros JSON",
            defaultextension=".json",
            initialfile=initial.replace(" ", "-"),
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            parent=self.root,
        )
        if not path:
            return
        try:
            target = self.store.export_to(
                path,
                self.current_macro.macro_id if self.current_macro is not None else None,
            )
        except Exception as exc:
            messagebox.showerror("Export failed", str(exc), parent=self.root)
            return
        self._set_status(f"Exported to {target}")

    # ------------------------------------------------------------------ record / replay
    def _on_record_clicked(self) -> None:
        if self._recorder is not None and self._recorder.is_recording:
            self._stop_recording()
            return
        name = simpledialog.askstring("Record Macro", "Macro name:", parent=self.root)
        if not name:
            return
        recorder = MacroRecorder(
            store=self.store,
            stop_hotkey=("ctrl", "c"),
            ocr_fallback=self.ocr_fallback,
            image_fallback=self.image_fallback,
        )
        try:
            recorder.start(name.strip())
        except Exception as exc:
            messagebox.showerror("Record failed", str(exc), parent=self.root)
            return
        self._recorder = recorder
        self.record_btn.configure(text="Stop Recording")
        self._set_status("Recording… press Ctrl+C to stop (window minimized while recording)")
        self.root.iconify()

    def _stop_recording(self) -> None:
        recorder = self._recorder
        self._recorder = None
        if recorder is None:
            return
        summary: dict[str, Any]
        try:
            if recorder.is_recording:
                summary = recorder.stop(save=True)
            else:
                summary = {"ok": False, "steps": 0}
        except Exception as exc:
            summary = {"ok": False, "error": str(exc)}
        try:
            self.root.deiconify()
        except Exception:
            pass
        self.record_btn.configure(text="Record Macro")
        macro_data = summary.get("macro") or {}
        macro_id = macro_data.get("macro_id")
        if macro_id:
            self._refresh_macros(select_id=str(macro_id))
            self._set_status(f"Recorded {summary.get('steps', 0)} step(s)")
        else:
            self._refresh_macros()
            self._set_status("No steps recorded")
        self._show_log({k: v for k, v in summary.items() if k != "macro"} | {"macro_id": macro_id})

    def _poll_background(self) -> None:
        if self._closed:
            return
        try:
            while True:
                payload, label = self._result_queue.get_nowait()
                self._finish_worker(payload, label)
        except queue.Empty:
            pass
        try:
            if self._recorder is not None and (
                not self._recorder.is_recording or self._recorder.stop_requested
            ):
                self._stop_recording()
        finally:
            if not self._closed:
                try:
                    self.root.after(100, self._poll_background)
                except Exception:
                    pass

    def _run_replay(self, *, dry_run: bool) -> None:
        if self._replaying or self.current_macro is None:
            return
        self._save_and_reload()
        macro = self.current_macro
        replayer = MacroReplayer(
            store=self.store,
            ocr_fallback=self.ocr_fallback,
            image_fallback=self.image_fallback,
        )
        adapt = bool(self.adapt_var.get())
        paste_text = bool(self.paste_var.get())
        self_heal = bool(self.self_heal_var.get())
        vlm_fallback = bool(self.vlm_var.get())
        self._start_worker(
            lambda: replayer.replay(
                macro,
                dry_run=dry_run,
                adapt=adapt,
                paste_text=paste_text,
                self_heal=self_heal,
                vlm_fallback=vlm_fallback,
            ),
            dry_run=dry_run,
            label="dry-run" if dry_run else "replay",
        )

    def _run_resume(self) -> None:
        if self._replaying:
            return
        replayer = MacroReplayer(
            store=self.store,
            ocr_fallback=self.ocr_fallback,
            image_fallback=self.image_fallback,
        )
        adapt = bool(self.adapt_var.get())
        paste_text = bool(self.paste_var.get())
        self_heal = bool(self.self_heal_var.get())
        vlm_fallback = bool(self.vlm_var.get())
        self._start_worker(
            lambda: replayer.resume_paused_replay(
                adapt=adapt,
                paste_text=paste_text,
                self_heal=self_heal,
                vlm_fallback=vlm_fallback,
            ),
            dry_run=False,
            label="resume",
        )

    def _start_worker(self, action: Any, *, dry_run: bool, label: str) -> None:
        self._replaying = True
        self._set_action_buttons_enabled(False)
        self._set_status(f"Running {label}…")
        if not dry_run:
            self.root.iconify()

        def worker() -> None:
            try:
                payload = action().to_dict()
            except Exception as exc:
                payload = {"ok": False, "status": "failed", "error": str(exc)}
            # Never call Tkinter APIs from a worker thread; main-thread poll drains this queue.
            self._result_queue.put((payload, label))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_worker(self, payload: dict[str, Any], label: str) -> None:
        self._replaying = False
        try:
            self.root.deiconify()
        except Exception:
            pass
        self._set_action_buttons_enabled(True)
        self._show_log(payload)
        status = str(payload.get("status") or ("error" if "error" in payload else "unknown"))
        if status == "paused":
            self._set_status(f"{label}: paused at step {payload.get('paused_on_step', '?')} — fix UI then click Resume")
        elif payload.get("ok"):
            self._set_status(f"{label}: {status}")
        else:
            self._set_status(f"{label}: {status} — {payload.get('reason') or payload.get('error') or ''}")

    # ------------------------------------------------------------------ lifecycle
    def _on_close(self) -> None:
        self._closed = True
        try:
            if self._recorder is not None and self._recorder.is_recording:
                self._recorder.stop(save=True)
        except Exception:
            pass
        self._recorder = None
        self.root.destroy()

    def mainloop(self) -> None:
        self.root.mainloop()


def run_gui(
    store_path: str | None = None,
    *,
    ocr_fallback: bool = True,
    image_fallback: bool = True,
) -> int:
    """Launch the drag-and-drop macro manager; returns process exit code."""
    if tk is None:  # pragma: no cover
        raise RuntimeError(f"Tkinter is unavailable: {_TK_IMPORT_ERROR}")
    app = MacroManagerApp(
        MacroStore(store_path),
        ocr_fallback=ocr_fallback,
        image_fallback=image_fallback,
    )
    app.mainloop()
    return 0
