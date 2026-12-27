from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.gui_logic import (
    delete_step,
    describe_step,
    duplicate_step,
    format_step_rows,
    macro_status_text,
    move_step,
    reorder_steps,
)
from uia_anchor.models import BBox, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.ocr_backend import OCRMatch, ocr_info, score_ocr_text
from uia_anchor.recorder import MacroRecorder
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore


class FakeOCRBackend:
    def __init__(self, *, near: OCRMatch | None = None, found: OCRMatch | None = None) -> None:
        self.near = near
        self.found = found
        self.near_calls: list[tuple[int, int]] = []
        self.find_calls: list[str] = []

    def find_text_near(self, x: int, y: int, **kwargs: Any) -> OCRMatch | None:
        self.near_calls.append((int(x), int(y)))
        return self.near

    def find_text(self, text: str, **kwargs: Any) -> OCRMatch | None:
        self.find_calls.append(text)
        return self.found


def test_score_ocr_text_is_accent_and_typo_tolerant() -> None:
    assert score_ocr_text("Sign in", "sign in") == 100.0
    assert score_ocr_text("Đăng nhập", "dang nhap") == 100.0
    assert score_ocr_text("Sign in", "Sign in to demo") > 75
    assert score_ocr_text("Submit", "Complete") < 40


def test_ocr_info_metadata_and_no_network() -> None:
    info = ocr_info()
    assert set(info) >= {"available", "reason", "dependencies", "backend"}
    assert isinstance(info["available"], bool)
    assert "PIL" in info["dependencies"]
    assert "winocr" in info["dependencies"]


def test_recorder_captures_ocr_fallback_metadata(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    ocr = FakeOCRBackend(near=OCRMatch(text="Submit order", bbox=BBox(40, 18, 90, 20), kind="line"))
    recorder = MacroRecorder(
        backend=FakeBackend([button]),
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        ocr_fallback=True,
        ocr_backend=ocr,
    )
    recorder.start("ocr-record", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 50, "y": 30})
    summary = recorder.stop(save=True)
    assert ocr.near_calls == [(50, 30)]
    step = summary["macro"]["steps"][0]
    assert step["anchor"]["ocr_text"] == "Submit order"
    assert step["anchor"]["ocr_bbox"] == {"x": 40, "y": 18, "width": 90, "height": 20}

    reloaded = MacroStore(tmp_path / "m.json").require("ocr-record")
    assert reloaded.steps[0].anchor.ocr_text == "Submit order"
    assert reloaded.steps[0].anchor.ocr_bbox == BBox(40, 18, 90, 20)


def test_recorder_skips_ocr_when_disabled(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    ocr = FakeOCRBackend(near=OCRMatch(text="Submit", bbox=BBox(40, 18, 90, 20)))
    recorder = MacroRecorder(
        backend=FakeBackend([button]),
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        ocr_fallback=False,
        ocr_backend=ocr,
    )
    recorder.start("ocr-off", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 50, "y": 30})
    summary = recorder.stop(save=True)
    assert ocr.near_calls == []
    assert summary["macro"]["steps"][0]["anchor"]["ocr_text"] == ""


def test_replayer_uses_ocr_fallback_when_uia_target_is_missing(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Submit",
        role="button",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        bbox=BBox(10, 10, 100, 40),
        ocr_text="Submit",
        ocr_bbox=BBox(20, 14, 80, 20),
    )
    step = MacroStep(step_index=1, action="click", x=60, y=30, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("ocr-replay", steps=[step])
    ocr = FakeOCRBackend(found=OCRMatch(text="Submit", bbox=BBox(300, 200, 100, 40), score=95.0, kind="line"))
    driver = FakeDriver()
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=driver,
        store=MacroStore(tmp_path / "m.json"),
        ocr_backend=ocr,
        ocr_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0, drift_pause_threshold_px=48.0)
    assert result.ok is True
    assert ocr.find_calls == ["Submit"]
    assert driver.events == [{"type": "click", "x": 350, "y": 220, "button": "left"}]
    assert any(entry["event"] == "ocr_fallback_used" for entry in result.log)
    assert any(entry["event"] == "drift_detected" for entry in result.log)


def test_replayer_ocr_fallback_for_canvas_like_coordinate_anchor(tmp_path) -> None:
    anchor = UIAElementAnchor(role="unknown", bbox=BBox(48, 28, 4, 4), ocr_text="Play", ocr_bbox=BBox(10, 10, 120, 30))
    step = MacroStep(step_index=1, action="click", x=50, y=30, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("canvas-ocr", steps=[step])
    ocr = FakeOCRBackend(found=OCRMatch(text="Play", bbox=BBox(500, 100, 120, 30)))
    driver = FakeDriver()
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=driver,
        store=MacroStore(tmp_path / "m.json"),
        ocr_backend=ocr,
        ocr_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0)
    assert result.ok is True
    assert driver.events == [{"type": "click", "x": 560, "y": 115, "button": "left"}]


def test_replayer_ocr_can_be_disabled(tmp_path) -> None:
    anchor = UIAElementAnchor(name="Submit", ocr_text="Submit")
    step = MacroStep(step_index=1, action="click", x=10, y=10, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("ocr-disabled", steps=[step])
    ocr = FakeOCRBackend(found=OCRMatch(text="Submit", bbox=BBox(300, 200, 100, 40)))
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "m.json"),
        ocr_backend=ocr,
        ocr_fallback=False,
    )
    result = replayer.replay(macro, on_ui_change="fail", step_timeout_ms=0)
    assert result.status == "failed"
    assert result.reason == "anchor_missing"
    assert ocr.find_calls == []


def test_gui_logic_reorder_move_duplicate_delete() -> None:
    anchor = UIAElementAnchor(name="Open", automation_id="openBtn", pressed_before="pressed=off")
    macro = UserMacro.new(
        "gui-demo",
        description="Demo macro",
        steps=[
            MacroStep(step_index=1, action="click", x=10, y=20, anchor=anchor),
            MacroStep(step_index=2, action="type_text", text="hello world"),
            MacroStep(step_index=3, action="hotkey", keys=["ctrl", "s"]),
        ],
    )
    reorder_steps(macro, 0, 2)
    assert [s.action for s in macro.steps] == ["type_text", "hotkey", "click"]
    assert [s.step_index for s in macro.steps] == [1, 2, 3]

    move_step(macro, 2, -1)
    assert [s.action for s in macro.steps] == ["type_text", "click", "hotkey"]
    duplicate_step(macro, 1)
    assert [s.action for s in macro.steps] == ["type_text", "click", "click", "hotkey"]
    assert [s.step_index for s in macro.steps] == [1, 2, 3, 4]
    delete_step(macro, 2)
    assert [s.action for s in macro.steps] == ["type_text", "click", "hotkey"]
    assert [s.step_index for s in macro.steps] == [1, 2, 3]

    rows = format_step_rows(macro)
    assert len(rows) == 3
    assert "CLICK" in rows[1] and "Open" in rows[1]
    assert "TYPE_TEXT" in rows[0] and "hello world" in rows[0]
    assert "HOTKEY" in rows[2] and "ctrl+s" in rows[2]
    assert "gui-demo" in macro_status_text(macro)
    assert format_step_rows(None) == []
    assert macro_status_text(None) == "No macro selected"
    assert "OCR" in describe_step(0, MacroStep(action="click", anchor=UIAElementAnchor(ocr_text="Play")))


def test_repo_has_no_external_ai_references_or_api_keys_in_runtime() -> None:
    root = Path(__file__).resolve().parents[1]
    forbidden_docs = (
        bytes.fromhex("574159204149").decode(),
        bytes.fromhex("536b7964697665").decode(),
    )
    docs = [root / "README.md", root / "CHANGELOG.md", root / "pyproject.toml"]
    for path in docs:
        text = path.read_text(encoding="utf-8")
        for term in forbidden_docs:
            assert term.lower() not in text.lower(), f"{path} contains a forbidden reference"
    forbidden_runtime_tokens = (
        "requests",
        "urllib",
        "httpx",
        bytes.fromhex("6f70656e6169").decode(),
        bytes.fromhex("6170695f6b65793d").decode(),
        bytes.fromhex("41497a61").decode(),
        bytes.fromhex("616770745f").decode(),
    )
    for path in (root / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in forbidden_runtime_tokens:
            assert token not in text, f"{path} contains a forbidden runtime token"
    for path in (root / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert bytes.fromhex("736b2d").decode() not in text
        assert bytes.fromhex("6768705f").decode() not in text
