from __future__ import annotations

from conftest import FakeBackend, FakeDriver, make_element
from test_ocr_and_gui import FakeOCRBackend
from test_vision_fallback import FakeVisualBackend

import uia_anchor.cli as cli
from uia_anchor.codegen import macro_to_python_script
from uia_anchor.gui_logic import (
    EditHistory,
    apply_step_edits,
    duplicate_macro,
    filter_macro_summaries,
)
from uia_anchor.models import BBox, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.ocr_backend import OCRMatch
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.vision_backend import ImageMatch


def test_adaptive_replay_updates_uia_anchor_and_persists(tmp_path) -> None:
    original = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        x=10,
        y=10,
        width=100,
        height=40,
    )
    anchor = UIAElementAnchor.from_element(original)
    step = MacroStep(step_index=1, action="click", x=60, y=30, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("adapt-uia", steps=[step])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)

    moved = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:9.9",
        class_name="ModernButton",
        x=200,
        y=150,
        width=120,
        height=44,
    )
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([moved]), driver=driver, store=store)
    result = replayer.replay(
        macro,
        on_ui_change="relocate",
        step_timeout_ms=10,
        adapt=True,
    )
    assert result.ok is True
    assert driver.events == [{"type": "click", "x": 260, "y": 172, "button": "left"}]
    adapted = [entry for entry in result.log if entry["event"] == "anchor_adapted"]
    assert len(adapted) == 1
    assert "bbox" in adapted[0]["fields"]
    assert "runtime_id" in adapted[0]["fields"]
    stored = store.require("adapt-uia")
    assert stored.steps[0].anchor.bbox == BBox(200, 150, 120, 44)
    assert stored.steps[0].anchor.runtime_id == "r:9.9"
    assert stored.steps[0].anchor.class_name == "ModernButton"


def test_adaptive_replay_disabled_by_default(tmp_path) -> None:
    original = make_element(name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    anchor = UIAElementAnchor.from_element(original)
    step = MacroStep(step_index=1, action="click", x=60, y=30, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("no-adapt", steps=[step])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    moved = make_element(name="Submit", automation_id="btnSubmit", runtime_id="r:9.9", x=200, y=150, width=120, height=44)
    replayer = MacroReplayer(backend=FakeBackend([moved]), driver=FakeDriver(), store=store)
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=10)
    assert result.ok is True
    assert not any(entry["event"] == "anchor_adapted" for entry in result.log)
    assert store.require("no-adapt").steps[0].anchor.bbox == BBox(10, 10, 100, 40)


def test_adaptive_replay_updates_ocr_anchor(tmp_path) -> None:
    anchor = UIAElementAnchor(role="unknown", ocr_text="Play", ocr_bbox=BBox(10, 10, 80, 30))
    step = MacroStep(step_index=1, action="click", x=50, y=25, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("adapt-ocr", steps=[step])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    ocr = FakeOCRBackend(found=OCRMatch(text="Play", bbox=BBox(400, 300, 82, 31)))
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=store,
        ocr_backend=ocr,
        ocr_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0, adapt=True)
    assert result.ok is True
    stored = store.require("adapt-ocr")
    assert stored.steps[0].anchor.ocr_bbox == BBox(400, 300, 82, 31)
    assert stored.steps[0].anchor.bbox == BBox(400, 300, 82, 31)
    assert any(entry["event"] == "anchor_adapted" for entry in result.log)


def test_adaptive_replay_updates_image_template_anchor(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Icon",
        image_template="TPL",
        image_bbox=BBox(100, 100, 64, 40),
        image_offset=[32, 20],
    )
    step = MacroStep(step_index=1, action="click", x=132, y=120, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("adapt-image", steps=[step])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    visual = FakeVisualBackend(found=ImageMatch(bbox=BBox(500, 300, 64, 40), score=0.95))
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=store,
        image_backend=visual,
        image_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0, adapt=True)
    assert result.ok is True
    stored = store.require("adapt-image")
    assert stored.steps[0].anchor.image_bbox == BBox(500, 300, 64, 40)
    assert any(entry["event"] == "anchor_adapted" for entry in result.log)


def test_codegen_script_is_valid_python_and_embeds_macro(tmp_path) -> None:
    anchor = UIAElementAnchor(name="Save", role="button", automation_id="btnSave")
    macro = UserMacro.new(
        "code-demo",
        steps=[
            MacroStep(step_index=1, action="click", x=10, y=20, anchor=anchor, post_delay_ms=0),
            MacroStep(step_index=2, action="type_text", text='quote " and \n newline'),
        ],
    )
    script = macro_to_python_script(macro, on_ui_change="pause", adapt=True)
    compile(script, "generated-replay.py", "exec")
    assert "code-demo" in script
    assert "on_ui_change='pause'" in script
    assert "adapt=True" in script
    assert "MACRO_JSON =" in script
    try:
        macro_to_python_script(macro, on_ui_change="bogus")
    except ValueError as exc:
        assert "on_ui_change" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError")

    path = tmp_path / "code-demo.py"
    store_path = tmp_path / "m.json"
    MacroStore(store_path).save(macro)
    code = cli.main(["--store", str(store_path), "export-script", "code-demo", str(path)])
    assert code == 0
    assert path.exists()
    generated = path.read_text(encoding="utf-8")
    compile(generated, str(path), "exec")
    assert "code-demo" in generated


def test_gui_logic_edit_history_edit_duplicate_filter() -> None:
    anchor = UIAElementAnchor(name="Save", automation_id="btnSave")
    macro = UserMacro.new(
        "original",
        description="demo",
        steps=[
            MacroStep(step_index=1, action="click", x=10, y=20, anchor=anchor),
            MacroStep(step_index=2, action="hotkey", keys=["ctrl", "s"]),
        ],
    )
    history = EditHistory(max_items=2)
    history.push(macro)
    apply_step_edits(macro, 0, {"x": "99", "y": "88", "wait_before_ms": "15"})
    assert macro.steps[0].x == 99
    assert macro.steps[0].y == 88
    assert macro.steps[0].wait_before_ms == 15
    apply_step_edits(macro, 1, {"keys": "ctrl + shift + s", "action": "HOTKEY"})
    assert macro.steps[1].keys == ["ctrl", "shift", "s"]
    assert macro.steps[1].action == "hotkey"
    try:
        apply_step_edits(macro, 0, {"x": "not-a-number", "y": "123"})
    except ValueError as exc:
        assert "integer" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError")
    # Validation is atomic: neither x nor y changed after the rejected edit.
    assert macro.steps[0].x == 99
    assert macro.steps[0].y == 88

    restored = history.undo(macro)
    assert restored is not None
    assert restored.steps[0].x == 10
    redone = history.redo(restored)
    assert redone is not None
    assert redone.steps[0].x == 99
    assert history.can_undo() is True
    history.clear()
    assert history.can_undo() is False and history.can_redo() is False

    copy_macro = duplicate_macro(macro, new_name="copy-name")
    assert copy_macro.macro_id != macro.macro_id
    assert copy_macro.name == "copy-name"
    assert len(copy_macro.steps) == len(macro.steps)
    assert copy_macro.steps[0] is not macro.steps[0]

    summaries = [
        {"macro_id": "aaa", "name": "Sign in", "description": "Login flow", "steps": 2},
        {"macro_id": "bbb", "name": "Export", "description": "CSV", "steps": 1},
    ]
    assert [item["macro_id"] for item in filter_macro_summaries(summaries, "login")] == ["aaa"]
    assert [item["macro_id"] for item in filter_macro_summaries(summaries, "BBB")] == ["bbb"]
    assert len(filter_macro_summaries(summaries, "  ")) == 2
    assert filter_macro_summaries(summaries, "missing") == []


def test_malformed_anchor_image_offset_is_ignored_on_load() -> None:
    anchor = UIAElementAnchor.from_dict({"name": "X", "image_offset": "not-a-list"})
    assert anchor.image_offset == []
    anchor2 = UIAElementAnchor.from_dict({"name": "X", "image_offset": ["bad", 12, 99]})
    assert anchor2.image_offset == [12]
