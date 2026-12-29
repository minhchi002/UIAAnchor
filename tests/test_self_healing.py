from __future__ import annotations

from conftest import FakeBackend, FakeDriver, make_element
from test_ocr_and_gui import FakeOCRBackend
from test_vision_fallback import FakeVisualBackend
from test_vlm_fallback import FakeVLMBackend

from uia_anchor.models import BBox, MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.ocr_backend import OCRMatch
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.vision_backend import ImageMatch
from uia_anchor.vlm_backend import VLMMatch


def test_self_heal_via_ocr_then_second_run_uses_uia_fast_path(tmp_path) -> None:
    # Old anchor cannot be found in live UIA; OCR finds text at (400, 250) where a new button lives.
    old_anchor = UIAElementAnchor(
        name="Old Label",
        role="button",
        automation_id="oldBtnId",
        runtime_id="r:1.1",
        bbox=BBox(10, 10, 80, 30),
        ocr_text="Submit",
        ocr_bbox=BBox(10, 10, 80, 30),
    )
    step = MacroStep(step_index=1, action="click", x=50, y=25, anchor=old_anchor, post_delay_ms=0)
    macro = UserMacro.new("heal-ocr", steps=[step])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)

    new_btn = make_element(
        role="button",
        name="Submit",
        automation_id="newSubmitBtn",
        runtime_id="r:9.9",
        x=380,
        y=235,
        width=100,
        height=36,
    )
    # First run: search misses old anchor, probe_element_at_point finds new_btn after OCR locates it.
    class HealBackend(FakeBackend):
        def search_elements(self, query: str, *, role: str = "", max_results: int = 18, elements=None):
            if "Old Label" in query or "oldBtnId" in query:
                return []
            return super().search_elements(query, role=role, max_results=max_results, elements=elements)

    ocr = FakeOCRBackend(found=OCRMatch(text="Submit", bbox=BBox(390, 240, 80, 26), score=92.0))
    replayer = MacroReplayer(backend=HealBackend([new_btn]), driver=FakeDriver(), store=store, ocr_backend=ocr, ocr_fallback=True)
    res1 = replayer.replay(macro, step_timeout_ms=0, self_heal=True)
    assert res1.ok is True
    assert any(entry["event"] == "anchor_self_healed" and entry["source"] == "ocr" for entry in res1.log)

    persisted = store.require("heal-ocr")
    assert persisted.steps[0].anchor is not None
    assert persisted.steps[0].anchor.automation_id == "newSubmitBtn"
    assert persisted.steps[0].anchor.runtime_id == "r:9.9"

    # Second run: UIA finds newSubmitBtn immediately without calling OCR.
    ocr2 = FakeOCRBackend(found=OCRMatch(text="Submit", bbox=BBox(390, 240, 80, 26), score=92.0))
    res2 = MacroReplayer(backend=FakeBackend([new_btn]), driver=FakeDriver(), store=store, ocr_backend=ocr2, ocr_fallback=True).replay(
        persisted, step_timeout_ms=0, self_heal=True
    )
    assert res2.ok is True
    assert ocr2.find_calls == []
    assert not any(entry["event"] == "ocr_fallback_used" for entry in res2.log)


def test_self_heal_via_image_and_vlm(tmp_path) -> None:
    new_cart = make_element(role="button", name="Cart", automation_id="cartBtn", runtime_id="r:7.1", x=800, y=20, width=50, height=40)
    # Image template fallback
    anchor_img = UIAElementAnchor(
        name="OldCart",
        role="button",
        image_template="TPL",
        image_bbox=BBox(10, 10, 50, 40),
        image_offset=[25, 20],
    )
    macro_img = UserMacro.new("heal-img", steps=[MacroStep(action="click", x=35, y=30, anchor=anchor_img, post_delay_ms=0)])
    store = MacroStore(tmp_path / "m.json")
    store.save(macro_img)
    replayer_img = MacroReplayer(
        backend=FakeBackend([new_cart]),
        driver=FakeDriver(),
        store=store,
        ocr_backend=FakeOCRBackend(found=None),
        image_backend=FakeVisualBackend(found=ImageMatch(bbox=BBox(800, 20, 50, 40), score=0.95)),
        image_fallback=True,
    )
    # Force search miss so image fallback runs
    replayer_img.backend.search_elements = lambda *_a, **_k: []  # type: ignore[method-assign]
    res_img = replayer_img.replay(macro_img, step_timeout_ms=0, self_heal=True)
    assert res_img.ok is True
    assert any(e["event"] == "anchor_self_healed" and e["source"] == "image_template" for e in res_img.log)
    assert store.require("heal-img").steps[0].anchor.automation_id == "cartBtn"

    # VLM fallback
    anchor_vlm = UIAElementAnchor(name="", role="button", semantic_target="orange cart button top-right")
    macro_vlm = UserMacro.new("heal-vlm", steps=[MacroStep(action="click", anchor=anchor_vlm, post_delay_ms=0)])
    store.save(macro_vlm)
    replayer_vlm = MacroReplayer(
        backend=FakeBackend([new_cart]),
        driver=FakeDriver(),
        store=store,
        ocr_backend=FakeOCRBackend(found=None),
        image_backend=FakeVisualBackend(found=None),
        vlm_backend=FakeVLMBackend(match=VLMMatch(bbox=BBox(800, 20, 50, 40), confidence=0.88, label="Cart", role="button")),
        vlm_fallback=True,
    )
    res_vlm = replayer_vlm.replay(macro_vlm, step_timeout_ms=0, self_heal=True)
    assert res_vlm.ok is True
    assert any(e["event"] == "anchor_self_healed" and e["source"] == "vlm" for e in res_vlm.log)
    assert store.require("heal-vlm").steps[0].anchor.automation_id == "cartBtn"


def test_self_heal_rejects_incompatible_role_low_conf_and_dry_run(tmp_path) -> None:
    edit_instead = make_element(role="edit", name="Search", automation_id="searchBox", runtime_id="r:5.5", x=300, y=200, width=160, height=34)
    anchor = UIAElementAnchor(name="MissingBtn", role="button", ocr_text="Search", bbox=BBox(10, 10, 80, 30))
    macro = UserMacro.new("no-heal", steps=[MacroStep(action="click", anchor=anchor, post_delay_ms=0)])
    store = MacroStore(tmp_path / "nh.json")
    store.save(macro)

    backend = FakeBackend([edit_instead])
    backend.search_elements = lambda *_a, **_k: []  # type: ignore[method-assign]
    res_role = MacroReplayer(
        backend=backend,
        driver=FakeDriver(),
        store=store,
        ocr_backend=FakeOCRBackend(found=OCRMatch(text="Search", bbox=BBox(320, 205, 80, 24), score=92.0)),
    ).replay(macro, step_timeout_ms=0, self_heal=True)
    assert res_role.ok is True
    assert any(e["event"] == "anchor_self_heal_skipped" and e["reason"] == "incompatible_role" for e in res_role.log)
    assert store.require("no-heal").steps[0].anchor.automation_id == ""

    btn_ok = make_element(role="button", name="Search", automation_id="searchBtn", runtime_id="r:5.6", x=300, y=200, width=90, height=34)
    backend2 = FakeBackend([btn_ok])
    backend2.search_elements = lambda *_a, **_k: []  # type: ignore[method-assign]
    res_dry = MacroReplayer(
        backend=backend2,
        driver=FakeDriver(),
        store=store,
        ocr_backend=FakeOCRBackend(found=OCRMatch(text="Search", bbox=BBox(300, 200, 90, 34), score=95.0)),
    ).replay(macro, dry_run=True, step_timeout_ms=0, self_heal=True)
    assert res_dry.ok is True
    assert not any(e["event"] == "anchor_self_healed" for e in res_dry.log)
    assert store.require("no-heal").steps[0].anchor.automation_id == ""
