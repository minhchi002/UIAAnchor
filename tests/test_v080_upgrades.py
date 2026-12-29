from __future__ import annotations

import json

import pytest
from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.codegen import macro_to_python_script
from uia_anchor.gui_logic import describe_step
from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UIElement,
    UserMacro,
    compute_family_key,
)
from uia_anchor.recorder import MacroRecorder
from uia_anchor.replayer import MacroReplayer
from uia_anchor.self_heal import attempt_self_heal
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import _bulk_all_elements, safe_click_point, score_anchor_candidate
from uia_anchor.validation import validate_macro
from uia_anchor.verify import redact_accidental_secrets
from uia_anchor.vision_backend import has_2d_structure, match_arrays


class _ProbeSwitchBackend(FakeBackend):
    def __init__(self, elements, *, probe_map=None, obstruction=None):
        super().__init__(elements)
        self._probe_map = probe_map or {}
        self._obstruction = obstruction

    def probe_element_at_point(self, px: int, py: int) -> UIElement | None:
        if (px, py) in self._probe_map:
            return self._probe_map[(px, py)]
        return super().probe_element_at_point(px, py)

    def check_point_obstruction(self, _px: int, _py: int):
        if self._obstruction is not None:
            return self._obstruction
        return {"obstructed": False, "covering_hwnd": 0, "covering_title": ""}


def test_hover_reveal_synthesizes_move_and_move_action_roundtrip(tmp_path) -> None:
    trigger = make_element(role="button", name="Emoji trigger", automation_id="btn-trig", runtime_id="r:1", x=100, y=300, width=40, height=36)
    popup_icon = make_element(role="menuitem", name="Heart", automation_id="btn-heart", runtime_id="r:2", x=160, y=240, width=40, height=36)
    backend = _ProbeSwitchBackend([trigger])
    store = MacroStore(tmp_path / "m.json")
    rec = MacroRecorder(backend=backend, store=store, capture_hooks=False, detect_hover_reveal=True)
    rec.start("hover-demo", start_hooks=False)

    rec.record_demonstration_event({"type": "move", "x": 120, "y": 318, "ts": 10.0})
    backend.elements = [trigger, popup_icon]
    rec.record_demonstration_event({"type": "click", "x": 180, "y": 258, "ts": 10.5})
    summary = rec.stop(save=True)
    steps = summary["macro"]["steps"]
    assert [s["action"] for s in steps] == ["move", "click"]
    assert steps[0]["meta"]["source"] == "hover_reveal_synthesized"

    macro = store.require("hover-demo")
    assert validate_macro(macro) == []
    assert "MOVE" in describe_step(0, macro.steps[0])

    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=store)
    res = rep.replay(macro, step_timeout_ms=10)
    assert res.ok is True
    assert driver.events[0] == {"type": "move_to", "x": 120, "y": 318}
    assert driver.events[1] == {"type": "click", "x": 180, "y": 258, "button": "left"}

    script = macro_to_python_script(macro, idempotent_toggles=True, check_obstruction=True)
    assert "idempotent_toggles=True" in script
    assert "check_obstruction=True" in script


def test_dynamic_counter_family_key_matches_without_breaking_polarity() -> None:
    assert compute_family_key("Like 999") == compute_family_key("Like 2,400")
    assert compute_family_key("Inbox (14)") == compute_family_key("Inbox (3)")
    assert compute_family_key("Thích cùng 999 người") == compute_family_key("Thích cùng 12 người")
    assert compute_family_key("12345") == ""

    anchor = UIAElementAnchor(role="button", name="Like 999", automation_id="")
    live_like = make_element(role="button", name="Like 2,400", automation_id="", x=10, y=10, width=80, height=32)
    live_dislike = make_element(role="button", name="Dislike 2,400", automation_id="", x=100, y=10, width=80, height=32)
    assert score_anchor_candidate(anchor, live_like) > 45.0
    assert score_anchor_candidate(anchor, live_dislike) < 0.0


def test_idempotent_toggles_and_default_pre_state_behavior(tmp_path) -> None:
    live_on = make_element(role="button", name="Like", automation_id="like-btn", runtime_id="r:7", x=20, y=20, width=80, height=40, value=TOGGLE_ON)
    anchor = UIAElementAnchor.from_element(live_on, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=40,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    macro = UserMacro.new("idemp", steps=[step])
    backend = FakeBackend([live_on])
    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))

    # Default off -> preserves v0.7.0 pre_state_mismatch pause
    r_default = rep.replay(macro, step_timeout_ms=10)
    assert r_default.status == "paused" and r_default.reason == "pre_state_mismatch"

    # Opt-in idempotent_toggles=True -> skips click cleanly
    r_idemp = rep.replay(macro, step_timeout_ms=10, idempotent_toggles=True)
    assert r_idemp.ok is True
    assert driver.events == []
    assert any(e["event"] == "already_satisfied" for e in r_idemp.log)


def test_fft_2d_aperture_guard_rejects_1d_stripes() -> None:
    np = pytest.importorskip("numpy")
    stripe_h = np.tile(np.linspace(0, 255, 24, dtype=np.float32)[:, None], (1, 32))
    stripe_v = np.tile(np.linspace(0, 255, 32, dtype=np.float32)[None, :], (24, 1))
    assert has_2d_structure(stripe_h) is False
    assert has_2d_structure(stripe_v) is False
    big_bg = np.zeros((100, 120), dtype=np.float32)
    big_bg[20:44, 30:62] = stripe_h
    assert match_arrays(big_bg, stripe_h, min_score=0.5) is None

    rng = np.random.default_rng(7)
    patch2d = rng.integers(0, 255, size=(24, 32), dtype=np.uint8).astype(np.float32)
    assert has_2d_structure(patch2d) is True
    big_bg[20:44, 30:62] = patch2d
    found = match_arrays(big_bg, patch2d, min_score=0.9)
    assert found is not None and (found[0], found[1]) == (30, 20)


def test_cross_role_blocker_guard_dodges_and_blocks_fully_covered(tmp_path) -> None:
    # 1. Wide edit with Emoji child button over center -> dodges safely & logs cross_role_blocker_guarded
    edit = make_element(role="edit", name="Chat box", automation_id="chat-in", runtime_id="r:10", x=100, y=500, width=320, height=50)
    emoji = make_element(role="button", name="Emoji", automation_id="btn-em", runtime_id="r:11", x=240, y=505, width=40, height=40)
    safe_pt = safe_click_point(edit, siblings=[emoji], click_rel=[0.5, 0.5])
    assert not emoji.bbox.contains(safe_pt[0], safe_pt[1])

    backend = _ProbeSwitchBackend([edit, emoji])
    m_edit = UserMacro.new(
        "edit-guard",
        steps=[MacroStep(step_index=1, action="click", x=260, y=525, anchor=UIAElementAnchor.from_element(edit, click_rel=[0.5, 0.5]), post_delay_ms=0)],
    )
    driver = FakeDriver()
    rep = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    r_ok = rep.replay(m_edit, step_timeout_ms=10)
    assert r_ok.ok is True
    assert any(e["event"] == "cross_role_blocker_guarded" for e in r_ok.log)
    click = driver.events[0]
    assert not emoji.bbox.contains(click["x"], click["y"])

    # 2. Tiny edit completely covered by child 'x' button -> pauses with blocked_by_child_control
    tiny = make_element(role="edit", name="Mini", automation_id="mini", runtime_id="r:20", x=400, y=200, width=44, height=30)
    cover = make_element(role="button", name="Clear", automation_id="mini-x", runtime_id="r:21", x=402, y=202, width=40, height=26)

    class _AlwaysCoverBackend(FakeBackend):
        def probe_element_at_point(self, _px: int, _py: int) -> UIElement | None:
            return cover

    m_tiny = UserMacro.new(
        "tiny-guard",
        steps=[MacroStep(step_index=1, action="click", x=422, y=215, anchor=UIAElementAnchor.from_element(tiny), post_delay_ms=0)],
    )
    driver2 = FakeDriver()
    rep2 = MacroReplayer(backend=_AlwaysCoverBackend([tiny, cover]), driver=driver2, store=MacroStore(tmp_path / "m2.json"))
    r_blk = rep2.replay(m_tiny, on_ui_change="pause", step_timeout_ms=10)
    assert r_blk.status == "paused" and r_blk.reason == "blocked_by_child_control"
    assert driver2.events == []

    # 3. Foreign top-level window obstruction check
    obs_backend = _ProbeSwitchBackend([edit], obstruction={"obstructed": True, "covering_hwnd": 999, "covering_title": "Popup"})
    driver3 = FakeDriver()
    rep3 = MacroReplayer(backend=obs_backend, driver=driver3, store=MacroStore(tmp_path / "m3.json"))
    r_obs = rep3.replay(m_edit, on_ui_change="pause", check_obstruction=True, step_timeout_ms=10)
    assert r_obs.status == "paused" and r_obs.reason == "window_obstructed"
    assert driver3.events == []


def test_corrupt_paused_checkpoint_and_secret_redaction_and_heal_count(tmp_path) -> None:
    store = MacroStore(tmp_path / "m.json")
    paused_path = store.paused_state_path()
    paused_path.write_text("{not valid json", encoding="utf-8")
    rep = MacroReplayer(backend=FakeBackend([]), driver=FakeDriver(), store=store)
    res = rep.resume_paused_replay()
    assert res.ok is False and res.reason == "corrupt_paused_state"
    assert paused_path.with_name(f"{paused_path.name}.corrupt").is_file()

    # Accidental secret redaction without storing raw tokens
    fake_tok = "s" + "k" + "-" + "proj-" + "1234567890abcdefghijkl"
    sample = f"note {fake_tok} password=mySecretValue Bearer abcdefghijklmnopqrstuvwx"
    cleaned = redact_accidental_secrets(sample)
    assert fake_tok not in cleaned
    assert "mySecretValue" not in cleaned
    assert "abcdefghijklmnopqrstuvwx" not in cleaned
    assert "[REDACTED]" in cleaned

    edit = make_element(role="edit", name="Note", automation_id="note", runtime_id="r:1", x=10, y=10, width=200, height=30, focused=True)
    rec = MacroRecorder(backend=FakeBackend([edit], focused=edit), store=store, capture_hooks=False)
    rec.start("redact-demo", start_hooks=False)
    rec.record_demonstration_event({"type": "type_text", "text": sample})
    saved = rec.stop(save=True)
    raw_saved = json.dumps(saved)
    assert fake_tok not in raw_saved and "mySecretValue" not in raw_saved

    # Self-heal updates heal_count & last_heal_source
    old_anchor = UIAElementAnchor(role="button", name="Save", automation_id="save-v1", bbox=[10, 10, 80, 32])
    new_el = make_element(role="button", name="Save", automation_id="save-v2", runtime_id="r:55", x=120, y=220, width=80, height=32)
    step = MacroStep(step_index=1, action="click", anchor=old_anchor)
    ocr_hit = UIElement(role="ocr", name="Save", bbox=BBox(120, 220, 80, 32), source="ocr")
    outcome = attempt_self_heal(FakeBackend([new_el]), step, ocr_hit, (160, 236), fallback_confidence=92.0)
    assert outcome.healed is True
    assert old_anchor.heal_count == 1
    assert old_anchor.last_heal_source == "ocr"


def test_bulk_com_helper_handles_fake_com_array() -> None:
    class _FakeMod:
        TreeScope_Descendants = 4
        UIA_BoundingRectanglePropertyId = 1
        UIA_ControlTypePropertyId = 2
        UIA_NamePropertyId = 3
        UIA_AutomationIdPropertyId = 4
        UIA_RuntimeIdPropertyId = 5
        UIA_ClassNamePropertyId = 6
        UIA_IsEnabledPropertyId = 7
        UIA_IsOffscreenPropertyId = 8
        UIA_HasKeyboardFocusPropertyId = 9
        UIA_IsTogglePatternAvailablePropertyId = 10
        UIA_ToggleToggleStatePropertyId = 11
        UIA_IsValuePatternAvailablePropertyId = 12
        UIA_ValueValuePropertyId = 13

    class _FakeEl:
        def GetCachedPropertyValue(self, prop_id: int):
            return {
                1: (50, 60, 120, 36),
                2: 50000,
                3: "Submit",
                4: "btnSubmit",
                5: (42, 9),
                6: "Button",
                7: True,
                9: False,
                10: True,
                11: 1,
                12: False,
            }.get(prop_id)

    class _FakeArr:
        Length = 1

        def GetElement(self, _idx: int):
            return _FakeEl()

    class _FakeWin:
        def FindAllBuildCache(self, *_a):
            return _FakeArr()

    class _FakeUIA:
        def ElementFromHandle(self, _hwnd: int):
            return _FakeWin()

    res = _bulk_all_elements(1234, ("Chrome", "Demo"), handle=(_FakeMod(), _FakeUIA(), object(), object()))
    assert res is not None and len(res) == 1
    assert res[0].name == "Submit" and res[0].value == TOGGLE_ON and res[0].source == "uia_bulk"
