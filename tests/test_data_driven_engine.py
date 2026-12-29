from __future__ import annotations

import pytest
from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.data_table import TableError, append_row, excel_available, export_csv, load_table, write_table
from uia_anchor.gui_logic import (
    delete_step_at_path,
    flatten_macro_view,
    insert_step_at_path,
    move_step_at_path,
)
from uia_anchor.models import CURRENT_SCHEMA_VERSION, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.validation import validate_macro
from uia_anchor.variables import TableRow, render_template


def test_schema_v1_migrates_to_v2_and_templates_render() -> None:
    v1_raw = {
        "schema_version": 1,
        "macro_id": "legacy01",
        "name": "legacy",
        "steps": [
            {
                "step_index": 1,
                "action": "click",
                "x": 10,
                "y": 20,
                "anchor": {"name": "OK", "role": "button", "bbox": {"x": 0, "y": 0, "width": 40, "height": 20}},
            }
        ],
    }
    macro = UserMacro.from_dict(v1_raw)
    assert macro.schema_version == CURRENT_SCHEMA_VERSION
    assert macro.steps[0].anchor is not None
    assert macro.steps[0].anchor.semantic_target == ""
    assert macro.steps[0].target_description == ""

    row = TableRow(["name", "city"], ["Lan", "Hanoi"])
    assert render_template("Hi ${row.name} from ${row[1]} ($${row.name})", {"row": row}) == "Hi Lan from Hanoi (${row.name})"
    assert render_template("Count=${missing}", {}) == "Count=${missing}"


def test_if_elif_else_nested_and_loop_count_break_continue(tmp_path) -> None:
    btn = make_element(role="button", name="Next", automation_id="nextBtn", x=10, y=10, width=80, height=30)
    steps = [
        MacroStep(action="set_var", var_name="mode", var_value="b"),
        MacroStep(
            action="if",
            condition={"type": "var_equals", "var": "mode", "value": "a"},
            then_steps=[MacroStep(action="type_text", text="branch_a", post_delay_ms=0)],
            elif_branches=[
                {
                    "condition": {"type": "var_equals", "var": "mode", "value": "b"},
                    "steps": [
                        MacroStep(
                            action="if",
                            condition={"type": "uia_exists", "name": "Next", "role": "button"},
                            then_steps=[MacroStep(action="type_text", text="nested_ok", post_delay_ms=0)],
                            else_steps=[MacroStep(action="type_text", text="nested_fail", post_delay_ms=0)],
                        )
                    ],
                }
            ],
            else_steps=[MacroStep(action="type_text", text="branch_else", post_delay_ms=0)],
        ),
        MacroStep(action="set_var", var_name="counter", var_value="0"),
        MacroStep(
            action="loop",
            loop_kind="count",
            loop_count=5,
            max_iterations=10,
            body_steps=[
                MacroStep(action="increment_var", var_name="counter", var_value="1"),
                MacroStep(
                    action="if",
                    condition={"type": "var_equals", "var": "counter", "value": "2"},
                    then_steps=[MacroStep(action="continue")],
                ),
                MacroStep(
                    action="if",
                    condition={"type": "var_equals", "var": "counter", "value": "4"},
                    then_steps=[MacroStep(action="break")],
                ),
                MacroStep(action="type_text", text="item-${counter}", post_delay_ms=0),
            ],
        ),
    ]
    driver = FakeDriver()
    res = MacroReplayer(backend=FakeBackend([btn]), driver=driver, store=MacroStore(tmp_path / "m.json")).replay(
        UserMacro.new("flow", steps=steps),
        step_timeout_ms=10,
    )
    assert res.ok is True
    typed = [ev["text"] for ev in driver.events if ev["type"] == "type_text"]
    assert typed == ["nested_ok", "item-1", "item-3"]
    assert any(ev["event"] == "if_branch_taken" and ev["branch"] == "elif:0" for ev in res.log)
    assert any(ev["event"] == "loop_finished" for ev in res.log)


def test_for_each_row_csv_dry_run_no_write_and_xlsx_skip(tmp_path) -> None:
    csv_in = tmp_path / "in.csv"
    csv_out = tmp_path / "out.csv"
    export_csv(csv_in, [{"name": "Alice", "email": "a@example.com"}, {"name": "Bob", "email": "b@example.com"}])
    append_row(csv_in, ["Cara", "c@example.com"])
    rows = load_table(csv_in, row_range="1-2")
    assert len(rows) == 2
    assert rows[0]["name"] == "Alice"
    assert rows[1][1] == "b@example.com"

    steps = [
        MacroStep(action="load_table", var_name="rows", table_path=str(csv_in), table_has_header=True),
        MacroStep(
            action="loop",
            loop_kind="for_each_row",
            loop_source="rows",
            row_var="row",
            max_iterations=2,
            body_steps=[
                MacroStep(action="type_text", text="${row.name}:${row.email}", post_delay_ms=0),
            ],
        ),
        MacroStep(action="export_csv", var_name="rows", table_path=str(csv_out)),
    ]
    macro = UserMacro.new("csv-loop", steps=steps)
    driver_dry = FakeDriver()
    dry_res = MacroReplayer(backend=FakeBackend([]), driver=driver_dry, store=MacroStore(tmp_path / "d.json")).replay(
        macro, dry_run=True, step_timeout_ms=0
    )
    assert dry_res.ok is True
    assert not csv_out.exists()
    assert driver_dry.events == []

    driver_real = FakeDriver()
    real_res = MacroReplayer(backend=FakeBackend([]), driver=driver_real, store=MacroStore(tmp_path / "r.json")).replay(
        macro, step_timeout_ms=0
    )
    assert real_res.ok is True
    assert [ev["text"] for ev in driver_real.events] == ["Alice:a@example.com", "Bob:b@example.com"]
    assert csv_out.exists()

    if not excel_available():
        with pytest.raises(TableError):
            write_table(tmp_path / "bad.xlsx", [{"a": 1}])
    else:
        xlsx_path = tmp_path / "ok.xlsx"
        write_table(xlsx_path, [{"name": "Test"}], sheet="Data")
        assert load_table(xlsx_path, sheet="Data")[0]["name"] == "Test"


def test_loop_until_max_iterations_and_pause_resume_inside_loop(tmp_path) -> None:
    btn_ok = make_element(role="button", name="RowBtn", automation_id="rowBtn", x=10, y=10, width=80, height=30)
    steps = [
        MacroStep(action="set_var", var_name="n", var_value="0"),
        MacroStep(
            action="loop",
            loop_kind="until",
            condition={"type": "var_equals", "var": "n", "value": "999"},
            max_iterations=3,
            body_steps=[
                MacroStep(action="increment_var", var_name="n", var_value="1"),
                MacroStep(action="click", x=50, y=25, anchor=UIAElementAnchor.from_element(btn_ok), post_delay_ms=0),
            ],
        ),
    ]
    macro = UserMacro.new("loop-pause", steps=steps)
    store = MacroStore(tmp_path / "lp.json")
    store.save(macro)

    # First run: missing button on iteration 1 pauses inside loop body.
    backend = FakeBackend([])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=store)
    paused = replayer.replay(macro, on_ui_change="pause", step_timeout_ms=0)
    assert paused.status == "paused"
    assert store.load_paused_state() is not None

    # Restore UI and resume: completes remaining iterations cleanly without infinite loop.
    backend.elements = [btn_ok]
    resumed = replayer.resume_paused_replay()
    assert resumed.ok is True
    assert len([ev for ev in driver.events if ev["type"] == "click"]) == 3


def test_validate_and_gui_logic_nested_blocks() -> None:
    bad = UserMacro.new(
        "bad-flow",
        steps=[
            MacroStep(action="break"),
            MacroStep(action="if", condition={}),
            MacroStep(action="loop", loop_kind="for_each_row", max_iterations=10, body_steps=[]),
            MacroStep(action="load_table", table_path=""),
        ],
    )
    issues = validate_macro(bad)
    assert any("break" in msg for msg in issues)
    assert any("no branches" in msg for msg in issues)
    assert any("loop_source" in msg for msg in issues)
    assert any("table_path" in msg for msg in issues)

    macro = UserMacro.new("nested-gui", steps=[MacroStep(action="if", condition={"type": "var_equals", "var": "x", "value": "1"})])
    insert_step_at_path(macro, (0, "then"), MacroStep(action="type_text", text="a"))
    insert_step_at_path(macro, (0, "then"), MacroStep(action="type_text", text="b"))
    move_step_at_path(macro, (0, "then", 1), -1)
    assert [s.text for s in macro.steps[0].then_steps] == ["b", "a"]
    rows = flatten_macro_view(macro)
    assert any(r.is_header and "THEN:" in r.label for r in rows)
    delete_step_at_path(macro, (0, "then", 0))
    assert [s.text for s in macro.steps[0].then_steps] == ["a"]
