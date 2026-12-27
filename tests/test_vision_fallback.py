from __future__ import annotations

from typing import Any

import pytest
from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.models import BBox, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.recorder import MacroRecorder
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.vision_backend import (
    ImageMatch,
    TemplateCapture,
    image_info,
    match_arrays,
)


class FakeVisualBackend:
    def __init__(self, *, capture: TemplateCapture | None = None, found: ImageMatch | None = None) -> None:
        self.capture = capture
        self.found = found
        self.capture_calls: list[tuple[int, int]] = []
        self.find_calls: list[tuple[str, tuple[int, int] | None]] = []

    def capture_template(self, x: int, y: int, **kwargs: Any) -> TemplateCapture | None:
        self.capture_calls.append((int(x), int(y)))
        return self.capture

    def find_template(
        self,
        template_b64: str,
        *,
        prefer_point: tuple[int, int] | None = None,
        **kwargs: Any,
    ) -> ImageMatch | None:
        self.find_calls.append((template_b64, prefer_point))
        return self.found


def test_image_info_metadata() -> None:
    info = image_info()
    assert set(info) >= {"available", "reason", "dependencies", "backend"}
    assert isinstance(info["available"], bool)
    assert "PIL" in info["dependencies"]
    assert "numpy" in info["dependencies"]


def test_recorder_captures_image_template_and_roundtrip(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    visual = FakeVisualBackend(capture=TemplateCapture(template_b64="QkFTRTY0", bbox=BBox(10, 10, 64, 40)))
    recorder = MacroRecorder(
        backend=FakeBackend([button]),
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        image_fallback=True,
        image_backend=visual,
    )
    recorder.start("img-record", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 50, "y": 30})
    summary = recorder.stop(save=True)
    assert visual.capture_calls == [(50, 30)]
    anchor = summary["macro"]["steps"][0]["anchor"]
    assert anchor["image_template"] == "QkFTRTY0"
    assert anchor["image_bbox"] == {"x": 10, "y": 10, "width": 64, "height": 40}
    assert anchor["image_offset"] == [40, 20]

    reloaded = MacroStore(tmp_path / "m.json").require("img-record")
    assert reloaded.steps[0].anchor.image_template == "QkFTRTY0"
    assert reloaded.steps[0].anchor.image_offset == [40, 20]


def test_recorder_skips_image_capture_when_disabled(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    visual = FakeVisualBackend(capture=TemplateCapture(template_b64="QkFTRTY0", bbox=BBox(10, 10, 64, 40)))
    recorder = MacroRecorder(
        backend=FakeBackend([button]),
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        image_fallback=False,
        image_backend=visual,
    )
    recorder.start("img-off", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 50, "y": 30})
    summary = recorder.stop(save=True)
    assert visual.capture_calls == []
    assert summary["macro"]["steps"][0]["anchor"]["image_template"] == ""


def test_replayer_uses_image_template_fallback_with_offset(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Submit",
        role="button",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        bbox=BBox(10, 10, 100, 40),
        image_template="TEMPLATE_B64",
        image_bbox=BBox(0, 0, 64, 40),
        image_offset=[30, 20],
    )
    step = MacroStep(step_index=1, action="click", x=30, y=20, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("img-replay", steps=[step])
    visual = FakeVisualBackend(found=ImageMatch(bbox=BBox(500, 300, 64, 40), score=0.93))
    driver = FakeDriver()
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=driver,
        store=MacroStore(tmp_path / "m.json"),
        image_backend=visual,
        image_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0, drift_pause_threshold_px=48.0)
    assert result.ok is True
    assert visual.find_calls == [("TEMPLATE_B64", (30, 20))]
    assert driver.events == [{"type": "click", "x": 530, "y": 320, "button": "left"}]
    fallback_events = [entry for entry in result.log if entry["event"] == "image_fallback_used"]
    assert len(fallback_events) == 1
    assert fallback_events[0]["point"] == [530, 320]
    assert any(entry["event"] == "drift_detected" for entry in result.log)


def test_replayer_image_fallback_can_be_disabled(tmp_path) -> None:
    anchor = UIAElementAnchor(name="Submit", image_template="TEMPLATE_B64", image_bbox=BBox(0, 0, 64, 40))
    step = MacroStep(step_index=1, action="click", x=30, y=20, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("img-disabled", steps=[step])
    visual = FakeVisualBackend(found=ImageMatch(bbox=BBox(500, 300, 64, 40), score=0.93))
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "m.json"),
        image_backend=visual,
        image_fallback=False,
    )
    result = replayer.replay(macro, on_ui_change="fail", step_timeout_ms=0)
    assert result.status == "failed"
    assert result.reason == "anchor_missing"
    assert visual.find_calls == []


def test_replayer_prefers_ocr_before_image_template(tmp_path) -> None:
    from test_ocr_and_gui import FakeOCRBackend

    from uia_anchor.ocr_backend import OCRMatch

    anchor = UIAElementAnchor(
        name="Submit",
        ocr_text="Submit",
        ocr_bbox=BBox(10, 10, 80, 30),
        image_template="TEMPLATE_B64",
        image_bbox=BBox(0, 0, 64, 40),
    )
    step = MacroStep(step_index=1, action="click", x=30, y=20, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("ocr-before-image", steps=[step])
    ocr = FakeOCRBackend(found=OCRMatch(text="Submit", bbox=BBox(200, 200, 80, 30)))
    visual = FakeVisualBackend(found=ImageMatch(bbox=BBox(500, 300, 64, 40), score=0.95))
    driver = FakeDriver()
    replayer = MacroReplayer(
        backend=FakeBackend([]),
        driver=driver,
        store=MacroStore(tmp_path / "m.json"),
        ocr_backend=ocr,
        image_backend=visual,
        ocr_fallback=True,
        image_fallback=True,
    )
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0)
    assert result.ok is True
    assert ocr.find_calls == ["Submit"]
    assert visual.find_calls == []
    assert driver.events == [{"type": "click", "x": 240, "y": 215, "button": "left"}]


def test_match_arrays_finds_template_and_rejects_flat_template() -> None:
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(42)
    image = rng.integers(0, 60, size=(180, 260), dtype=np.uint8).astype(np.float32)
    template = rng.integers(0, 255, size=(24, 32), dtype=np.uint8).astype(np.float32)
    image[70:94, 120:152] = template
    found = match_arrays(image, template, min_score=0.9)
    assert found is not None
    x_idx, y_idx, score = found
    assert (x_idx, y_idx) == (120, 70)
    assert score > 0.99

    flat_template = np.full((12, 12), 100.0, dtype=np.float32)
    flat_image = np.full((40, 40), 100.0, dtype=np.float32)
    assert match_arrays(flat_image, flat_template) is None
    assert match_arrays(flat_image, template) is None
