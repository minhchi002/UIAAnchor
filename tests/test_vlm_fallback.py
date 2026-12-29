from __future__ import annotations

import hashlib
import json
import time

import pytest
from conftest import FakeBackend, FakeDriver, make_element
from test_ocr_and_gui import FakeOCRBackend
from test_vision_fallback import FakeVisualBackend

from uia_anchor.models import BBox, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.ocr_backend import OCRMatch
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.vision_backend import ImageMatch
from uia_anchor.vlm_backend import (
    OfflineVLMRouter,
    OmniParserLocalAdapter,
    VLMConfig,
    VLMMatch,
    VLMUnavailable,
    _extract_json_bbox,
    score_box_against_description,
    validate_local_model_path,
    verify_model_checksum,
    vlm_info,
)


class FakeVLMBackend:
    def __init__(self, match: VLMMatch | None = None, *, error: Exception | None = None, sleep_s: float = 0.0) -> None:
        self.match = match
        self.error = error
        self.sleep_s = sleep_s
        self.calls: list[dict[str, object]] = []
        self.released = 0

    def locate(self, description: str, *, region=None, prefer_point=None, min_confidence=None, mask_regions=None):
        self.calls.append(
            {
                "description": description,
                "region": region,
                "prefer_point": prefer_point,
                "min_confidence": min_confidence,
                "mask_regions": list(mask_regions or []),
            }
        )
        if self.sleep_s:
            time.sleep(self.sleep_s)
        if self.error is not None:
            raise self.error
        return self.match

    def release(self) -> None:
        self.released += 1


def test_vlm_config_rejects_urls_and_ignores_secrets(monkeypatch, tmp_path) -> None:
    with pytest.raises(ValueError):
        validate_local_model_path("https://example.com/model.gguf")
    with pytest.raises(ValueError):
        VLMConfig(enabled=True, model_path="http://localhost:8000/v1")

    cfg_file = tmp_path / "vlm.json"
    cfg_file.write_text(
        json.dumps(
            {
                "enabled": True,
                "backend": "onnx",
                "model_path": str(tmp_path / "m.onnx"),
                "device": "cpu",
                "api_secret": "ignored",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("UIA_ANCHOR_VLM_MIN_CONFIDENCE", "0.72")
    cfg = VLMConfig.from_env(config_file=cfg_file)
    assert cfg.enabled is True
    assert cfg.backend == "onnx"
    assert cfg.device == "cpu"
    assert cfg.min_confidence == 0.72
    assert "api_secret" not in cfg.to_dict()


def test_vlm_checksum_verification(tmp_path) -> None:
    model_file = tmp_path / "model.onnx"
    model_file.write_bytes(b"offline-weights")
    good_hash = hashlib.sha256(b"offline-weights").hexdigest()
    assert verify_model_checksum(model_file, good_hash) is True
    with pytest.raises(VLMUnavailable):
        verify_model_checksum(model_file, "0" * 64)


def test_vlm_fallback_order_and_opt_in_gate(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Cart",
        role="button",
        ocr_text="Cart",
        image_template="TPL",
        image_bbox=BBox(0, 0, 40, 40),
        semantic_target="orange cart button top-right",
    )
    step = MacroStep(step_index=1, action="click", x=20, y=20, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("vlm-order", steps=[step])
    vlm = FakeVLMBackend(match=VLMMatch(bbox=BBox(900, 20, 40, 40), confidence=0.88, label="Cart", role="button"))

    # 1. Opt-in disabled: VLM must never be called even when UIA/OCR/Image all miss.
    replayer_off = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "off.json"),
        ocr_backend=FakeOCRBackend(found=None),
        image_backend=FakeVisualBackend(found=None),
        vlm_backend=vlm,
        vlm_fallback=False,
    )
    res_off = replayer_off.replay(macro, on_ui_change="fail", step_timeout_ms=0)
    assert res_off.ok is False
    assert vlm.calls == []

    # 2. UIA match stops fallback before OCR/Image/VLM.
    btn = make_element(role="button", name="Cart", x=10, y=10, width=40, height=40)
    replayer_uia = MacroReplayer(
        backend=FakeBackend([btn]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "uia.json"),
        ocr_backend=FakeOCRBackend(found=OCRMatch(text="Cart", bbox=BBox(50, 50, 40, 40))),
        image_backend=FakeVisualBackend(found=ImageMatch(bbox=BBox(80, 80, 40, 40), score=0.95)),
        vlm_backend=vlm,
        vlm_fallback=True,
    )
    assert replayer_uia.replay(macro, step_timeout_ms=0).ok is True
    assert vlm.calls == []

    # 3. OCR match stops fallback before Image/VLM.
    replayer_ocr = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "ocr.json"),
        ocr_backend=FakeOCRBackend(found=OCRMatch(text="Cart", bbox=BBox(50, 50, 40, 40))),
        image_backend=FakeVisualBackend(found=None),
        vlm_backend=vlm,
        vlm_fallback=True,
    )
    assert replayer_ocr.replay(macro, step_timeout_ms=0).ok is True
    assert vlm.calls == []

    # 4. Image match stops fallback before VLM.
    replayer_img = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "img.json"),
        ocr_backend=FakeOCRBackend(found=None),
        image_backend=FakeVisualBackend(found=ImageMatch(bbox=BBox(80, 80, 40, 40), score=0.95)),
        vlm_backend=vlm,
        vlm_fallback=True,
    )
    assert replayer_img.replay(macro, step_timeout_ms=0).ok is True
    assert vlm.calls == []

    # 5. All three miss -> VLM runs, masks sensitive regions, and logs metadata.
    pwd = make_element(role="edit", name="Password", is_password=True, x=200, y=200, width=180, height=30)
    driver = FakeDriver()
    replayer_vlm = MacroReplayer(
        backend=FakeBackend([pwd]),
        driver=driver,
        store=MacroStore(tmp_path / "vlm.json"),
        ocr_backend=FakeOCRBackend(found=None),
        image_backend=FakeVisualBackend(found=None),
        vlm_backend=vlm,
        vlm_fallback=True,
        vlm_config=VLMConfig(enabled=True, min_confidence=0.6),
    )
    res_vlm = replayer_vlm.replay(macro, step_timeout_ms=0)
    assert res_vlm.ok is True
    assert driver.events == [{"type": "click", "x": 920, "y": 40, "button": "left"}]
    assert len(vlm.calls) == 1
    assert vlm.calls[0]["mask_regions"] == [pwd.bbox]
    assert any(entry["event"] == "vlm_fallback_used" for entry in res_vlm.log)


def test_vlm_dry_run_low_confidence_and_timeout_release(tmp_path) -> None:
    step = MacroStep(step_index=1, action="click", target_description="orange cart button", post_delay_ms=0)
    macro = UserMacro.new("vlm-dry", steps=[step])

    vlm_good = FakeVLMBackend(match=VLMMatch(bbox=BBox(500, 10, 40, 40), confidence=0.91, label="Cart", role="button"))
    res_dry = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "dry.json"),
        vlm_backend=vlm_good,
        vlm_fallback=True,
        vlm_config=VLMConfig(enabled=True, min_confidence=0.6),
    ).replay(macro, dry_run=True, step_timeout_ms=0)
    assert res_dry.ok is True
    assert res_dry.dry_run is True
    assert any(entry["event"] == "vlm_fallback_used" for entry in res_dry.log)

    vlm_low = FakeVLMBackend(match=VLMMatch(bbox=BBox(500, 10, 40, 40), confidence=0.35, label="Cart"))
    res_low = MacroReplayer(
        backend=FakeBackend([]),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "low.json"),
        vlm_backend=vlm_low,
        vlm_fallback=True,
        vlm_config=VLMConfig(enabled=True, min_confidence=0.6),
    ).replay(macro, on_ui_change="pause", step_timeout_ms=0)
    assert res_low.status == "paused"
    assert res_low.reason == "anchor_missing"

    slow_adapter = FakeVLMBackend(
        match=VLMMatch(bbox=BBox(10, 10, 20, 20), confidence=0.9),
        sleep_s=0.6,
    )
    router = OfflineVLMRouter(VLMConfig(enabled=True, timeout_ms=250), adapter=slow_adapter)
    with pytest.raises(TimeoutError):
        router.locate("orange cart button")
    assert slow_adapter.released == 1


def test_omniparser_json_adapter_and_spatial_color_scoring(tmp_path) -> None:
    boxes_path = tmp_path / "boxes.json"
    boxes_path.write_text(
        json.dumps(
            [
                {"bbox": {"x": 20, "y": 900, "width": 60, "height": 40}, "label": "Settings", "role": "button", "confidence": 0.9},
                {"bbox": {"x": 1800, "y": 20, "width": 60, "height": 40}, "label": "Cart", "role": "button", "confidence": 0.9},
            ]
        ),
        encoding="utf-8",
    )
    adapter = OmniParserLocalAdapter(VLMConfig(enabled=True, backend="omniparser", model_path=str(boxes_path), min_confidence=0.4))
    hit = adapter.locate("cart button top-right", region=BBox(0, 0, 1920, 1080))
    assert hit is not None
    assert hit.label == "Cart"
    assert score_box_against_description("nut gio hang goc tren phai", "gio hang", BBox(1700, 30, 50, 40), BBox(0, 0, 1920, 1080)) > 0.7

    box, conf, label, role = _extract_json_bbox('{"bbox": [100, 200, 300, 400], "confidence": 0.85, "label": "Save", "role": "button", "normalized": true}', (1920, 1080))
    assert box is not None and label == "Save" and role == "button" and conf == 0.85

    info = vlm_info(VLMConfig(enabled=False))
    assert info["offline_only"] is True
    assert info["available"] is False
