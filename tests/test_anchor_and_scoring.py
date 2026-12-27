from __future__ import annotations

from conftest import FakeBackend, make_element

from uia_anchor.models import BBox, UIAElementAnchor, normalize_text
from uia_anchor.uia_backend import rank_elements, resolve_anchor_live, score_anchor_candidate


def test_normalize_text_handles_vietnamese_accents() -> None:
    assert normalize_text("  ĐĂNG KÝ  ") == "dang ky"
    assert normalize_text("Hỏi về video") == "hoi ve video"


def test_anchor_roundtrip_dict() -> None:
    element = make_element(name="Like", automation_id="like-btn", runtime_id="r:9.9", value="pressed=off")
    anchor = UIAElementAnchor.from_element(element, ordinal=2, pressed_before="pressed=off")
    restored = UIAElementAnchor.from_dict(anchor.to_dict())
    assert restored == anchor
    assert restored.display_name == "Like"
    assert restored.bbox == BBox(10, 10, 100, 40)


def test_rank_elements_prefers_exact_name_and_role() -> None:
    elements = [
        make_element(role="button", name="Submit order", automation_id="submitOrder", runtime_id="r:1"),
        make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:2"),
        make_element(role="edit", name="Submit", automation_id="editSubmit", runtime_id="r:3"),
    ]
    ranked = rank_elements(elements, "Submit", role="button")
    assert ranked[0].automation_id == "btnSubmit"

    ranked_edit = rank_elements(elements, "Submit", role="edit")
    assert len(ranked_edit) == 1
    assert ranked_edit[0].role == "edit"


def test_score_anchor_prefers_runtime_id_over_same_name_sibling() -> None:
    anchor = UIAElementAnchor(
        name="Delete",
        role="button",
        automation_id="btnDelete",
        runtime_id="r:10.20",
        bbox=BBox(0, 0, 50, 24),
    )
    right = make_element(name="Delete", automation_id="btnDelete", runtime_id="r:10.20", x=0, y=0, width=50, height=24)
    sibling = make_element(name="Delete", automation_id="btnDelete", runtime_id="r:99.99", x=400, y=300, width=50, height=24)
    assert score_anchor_candidate(anchor, right) > score_anchor_candidate(anchor, sibling)


def test_resolve_anchor_live_relocates_moved_control() -> None:
    anchor = UIAElementAnchor(
        name="Search",
        role="edit",
        automation_id="searchBox",
        runtime_id="r:5.6",
        bbox=BBox(10, 10, 200, 30),
    )
    moved = make_element(
        role="edit",
        name="Search",
        automation_id="searchBox",
        runtime_id="r:5.6",
        x=500,
        y=300,
        width=200,
        height=30,
    )
    backend = FakeBackend([moved])
    found, score, _ = resolve_anchor_live(backend, anchor)
    assert found is moved
    assert score >= 28.0


def test_resolve_anchor_live_returns_none_when_absent() -> None:
    anchor = UIAElementAnchor(name="Missing", role="button", automation_id="gone", runtime_id="r:0")
    backend = FakeBackend([make_element(name="Other", automation_id="other", runtime_id="r:1")])
    found, _score, _ = resolve_anchor_live(backend, anchor)
    assert found is None
