from __future__ import annotations

from typing import Any

from conftest import FakeBackend, FakeDriver, make_element

from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    UIAElementAnchor,
    UIAPostCondition,
    UserMacro,
)
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore


def _button_macro(*, on_ui_change_condition: UIAPostCondition | None = None) -> tuple[UserMacro, Any]:
    original = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        x=10,
        y=10,
        width=100,
        height=40,
        value=TOGGLE_OFF,
    )
    anchor = UIAElementAnchor.from_element(original, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=30,
        anchor=anchor,
        post_condition=on_ui_change_condition or UIAPostCondition(),
        post_delay_ms=0,
    )
    return UserMacro.new("demo", steps=[step]), original


def test_replay_relocates_moved_target(tmp_path) -> None:
    macro, _original = _button_macro()
    moved = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        x=300,
        y=200,
        width=100,
        height=40,
        value=TOGGLE_OFF,
    )
    backend = FakeBackend([moved])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=10, drift_pause_threshold_px=48.0)
    assert result.ok is True
    assert result.status == "completed"
    assert result.steps_done == 1
    clicks = [e for e in driver.events if e["type"] == "click"]
    assert clicks == [{"type": "click", "x": 350, "y": 220, "button": "left"}]
    assert any(entry["event"] == "drift_detected" for entry in result.log)


def test_replay_pauses_on_drift_and_resumes(tmp_path) -> None:
    macro, original = _button_macro()
    moved = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        x=300,
        y=200,
        width=100,
        height=40,
        value=TOGGLE_OFF,
    )
    backend = FakeBackend([moved])
    driver = FakeDriver()
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    replayer = MacroReplayer(backend=backend, driver=driver, store=store)

    paused = replayer.replay(macro, on_ui_change="pause", step_timeout_ms=10, drift_pause_threshold_px=48.0)
    assert paused.ok is False
    assert paused.status == "paused"
    assert paused.paused_on_step == 1
    assert driver.events == []
    assert replayer.paused_state is not None
    assert replayer.paused_state["reason"] == "layout_drift_paused"

    # Layout is fixed by the time the user resumes.
    backend.elements = [original]
    resumed = replayer.resume_paused_replay()
    assert resumed.ok is True
    assert resumed.status == "completed"
    assert resumed.steps_done == 1
    assert [e for e in driver.events if e["type"] == "click"] == [
        {"type": "click", "x": 60, "y": 30, "button": "left"}
    ]
    assert replayer.paused_state is None


def test_replay_pauses_when_target_missing_then_resumes_after_it_appears(tmp_path) -> None:
    macro, _original = _button_macro()
    backend = FakeBackend([])
    driver = FakeDriver()
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    replayer = MacroReplayer(backend=backend, driver=driver, store=store)

    paused = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=0)
    assert paused.status == "paused"
    assert paused.reason == "anchor_missing"
    assert driver.events == []

    backend.elements = [
        make_element(
            role="button",
            name="Submit",
            automation_id="btnSubmit",
            runtime_id="r:1.1",
            x=420,
            y=330,
            width=100,
            height=40,
            value=TOGGLE_OFF,
        )
    ]
    resumed = replayer.resume_paused_replay()
    assert resumed.ok is True
    clicks = [e for e in driver.events if e["type"] == "click"]
    assert clicks == [{"type": "click", "x": 470, "y": 350, "button": "left"}]


def test_post_condition_toggle_verified(tmp_path) -> None:
    toggle = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:7.7",
        x=20,
        y=20,
        width=80,
        height=40,
        value=TOGGLE_OFF,
    )
    anchor = UIAElementAnchor.from_element(toggle, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=40,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    macro = UserMacro.new("toggle", steps=[step])
    backend = FakeBackend([toggle])
    driver = FakeDriver()

    def flip(_x: int, _y: int, _button: str) -> None:
        toggle.value = TOGGLE_ON

    driver.after_click = flip
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, post_verify_timeout_ms=10)
    assert result.ok is True
    assert any(entry["event"] == "step_ok" for entry in result.log)


def test_post_condition_failure_is_detected(tmp_path) -> None:
    toggle = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:7.7",
        x=20,
        y=20,
        width=80,
        height=40,
        value=TOGGLE_OFF,
    )
    anchor = UIAElementAnchor.from_element(toggle, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=40,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    macro = UserMacro.new("toggle-fail", steps=[step])
    backend = FakeBackend([toggle])
    driver = FakeDriver()  # does not flip the toggle
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(
        macro,
        on_ui_change="fail",
        step_timeout_ms=10,
        post_verify_timeout_ms=0,
    )
    assert result.ok is False
    assert result.status == "failed"
    assert "toggle_mismatch" in result.reason
    assert r_calls(driver) == 1


def r_calls(driver: FakeDriver) -> int:
    return len([e for e in driver.events if e["type"] == "click"])


def test_pre_state_mismatch_pauses_without_clicking(tmp_path) -> None:
    live = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:8.8",
        x=20,
        y=20,
        width=80,
        height=40,
        value=TOGGLE_ON,  # already toggled compared to recording
    )
    anchor = UIAElementAnchor.from_element(live, pressed_before=TOGGLE_OFF)
    step = MacroStep(step_index=1, action="click", x=60, y=40, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("pre-state", steps=[step])
    backend = FakeBackend([live])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, on_ui_change="relocate", step_timeout_ms=10)
    assert result.status == "paused"
    assert result.reason == "pre_state_mismatch"
    assert driver.events == []


def test_type_text_focuses_anchor_before_typing(tmp_path) -> None:
    edit = make_element(
        role="edit",
        name="Search",
        automation_id="searchBox",
        runtime_id="r:2.2",
        x=100,
        y=100,
        width=200,
        height=30,
        focused=False,
    )
    anchor = UIAElementAnchor.from_element(edit)
    step = MacroStep(step_index=1, action="type_text", text="hello", anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("typing", steps=[step])
    backend = FakeBackend([edit])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, focus_before_type=True)
    assert result.ok is True
    assert driver.events == [
        {"type": "click", "x": 200, "y": 115, "button": "left"},
        {"type": "type_text", "text": "hello"},
    ]


def test_sensitive_step_is_refused_without_playback(tmp_path) -> None:
    element = make_element(
        role="edit",
        name="Password",
        automation_id="passwordBox",
        runtime_id="r:3.3",
        x=100,
        y=100,
        width=200,
        height=30,
        is_password=True,
        focused=True,
    )
    anchor = UIAElementAnchor.from_element(element, sensitive=True)
    step = MacroStep(step_index=1, action="type_text", text="secret", anchor=anchor, sensitive=True, post_delay_ms=0)
    macro = UserMacro.new("sensitive", steps=[step])
    backend = FakeBackend([element])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10)
    assert result.status == "failed"
    assert result.reason == "sensitive_step_not_replayable"
    assert driver.events == []


def test_resume_works_from_a_new_replayer_instance(tmp_path) -> None:
    macro, original = _button_macro()
    moved = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:1.1",
        x=300,
        y=200,
        width=100,
        height=40,
        value=TOGGLE_OFF,
    )
    backend = FakeBackend([moved])
    store = MacroStore(tmp_path / "persist.json")
    store.save(macro)
    first_driver = FakeDriver()
    first = MacroReplayer(backend=backend, driver=first_driver, store=store)
    paused = first.replay(macro, on_ui_change="pause", step_timeout_ms=10)
    assert paused.status == "paused"
    assert store.load_paused_state() is not None

    # Simulate a separate CLI process: new replayer + new store instance.
    backend.elements = [original]
    second_driver = FakeDriver()
    second = MacroReplayer(backend=backend, driver=second_driver, store=MacroStore(tmp_path / "persist.json"))
    resumed = second.resume_paused_replay()
    assert resumed.ok is True
    assert second_driver.events == [{"type": "click", "x": 60, "y": 30, "button": "left"}]
    assert store.load_paused_state() is None


def test_post_condition_failure_pauses_after_action_and_resume_skips_duplicate_click(tmp_path) -> None:
    toggle = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:7.8",
        x=20,
        y=20,
        width=80,
        height=40,
        value=TOGGLE_OFF,
    )
    next_btn = make_element(
        role="button",
        name="Next",
        automation_id="nextBtn",
        runtime_id="r:7.9",
        x=300,
        y=100,
        width=90,
        height=36,
    )
    anchor1 = UIAElementAnchor.from_element(toggle, pressed_before=TOGGLE_OFF)
    anchor2 = UIAElementAnchor.from_element(next_btn)
    step1 = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=40,
        anchor=anchor1,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    step2 = MacroStep(step_index=2, action="click", x=345, y=118, anchor=anchor2, post_delay_ms=0)
    macro = UserMacro.new("two-step", steps=[step1, step2])
    backend = FakeBackend([toggle, next_btn])
    driver = FakeDriver()  # toggle does not change -> post condition fails
    store = MacroStore(tmp_path / "m.json")
    store.save(macro)
    replayer = MacroReplayer(backend=backend, driver=driver, store=store)

    paused = replayer.replay(
        macro,
        on_ui_change="relocate",
        step_timeout_ms=10,
        post_verify_timeout_ms=0,
    )
    assert paused.status == "paused"
    assert paused.paused_on_step == 1
    assert paused.reason.startswith("toggle_mismatch")
    assert len([e for e in driver.events if e["type"] == "click"]) == 1
    assert replayer.paused_state is not None
    assert replayer.paused_state["resume_from_step"] == 2
    assert replayer.paused_state["after_action"] is True

    resumed = replayer.resume_paused_replay()
    assert resumed.ok is True
    assert resumed.steps_done == 2
    clicks = [e for e in driver.events if e["type"] == "click"]
    assert len(clicks) == 2
    assert clicks[0] == {"type": "click", "x": 60, "y": 40, "button": "left"}
    assert clicks[1] == {"type": "click", "x": 345, "y": 118, "button": "left"}


def test_strict_post_condition_does_not_pass_when_toggle_state_unreadable(tmp_path) -> None:
    control = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:7.10",
        x=20,
        y=20,
        width=80,
        height=40,
        value="",  # no toggle state exposed at replay time
    )
    anchor = UIAElementAnchor.from_element(control, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=40,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    macro = UserMacro.new("unreadable-toggle", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([control]), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(
        macro,
        on_ui_change="fail",
        step_timeout_ms=10,
        post_verify_timeout_ms=0,
    )
    assert result.status == "failed"
    assert "toggle_mismatch" in result.reason


def test_pre_state_mismatch_fails_when_policy_is_fail(tmp_path) -> None:
    live = make_element(
        role="button",
        name="Like",
        automation_id="like-btn",
        runtime_id="r:8.9",
        x=20,
        y=20,
        width=80,
        height=40,
        value=TOGGLE_ON,
    )
    anchor = UIAElementAnchor.from_element(live, pressed_before=TOGGLE_OFF)
    step = MacroStep(step_index=1, action="click", x=60, y=40, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("pre-state-fail", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([live]), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, on_ui_change="fail", step_timeout_ms=10)
    assert result.status == "failed"
    assert result.reason == "pre_state_mismatch"
    assert driver.events == []


def test_coordinate_only_step_preserves_exact_recorded_click_point(tmp_path) -> None:
    # No name/automation_id/runtime_id: coordinate-only fallback. Anchor bbox center differs from click point.
    anchor = UIAElementAnchor(role="unknown", bbox=BBox(0, 0, 100, 100))
    step = MacroStep(step_index=1, action="click", x=10, y=80, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("coords", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend(), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=0)
    assert result.ok is True
    assert driver.events == [{"type": "click", "x": 10, "y": 80, "button": "left"}]


def test_post_condition_focus_unavailable_fails(tmp_path) -> None:
    button = make_element(
        role="button",
        name="Submit",
        automation_id="btnSubmit",
        runtime_id="r:3.4",
        x=10,
        y=10,
        width=100,
        height=40,
    )
    anchor = UIAElementAnchor.from_element(button)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=30,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_focus_automation_id="someInput"),
        post_delay_ms=0,
    )
    macro = UserMacro.new("focus-check", steps=[step])
    backend = FakeBackend([button], focused=None)
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(
        macro,
        on_ui_change="fail",
        step_timeout_ms=10,
        post_verify_timeout_ms=0,
    )
    assert result.status == "failed"
    assert result.reason == "focus_unavailable"


def test_invalid_on_ui_change_raises_value_error(tmp_path) -> None:
    macro, _ = _button_macro()
    replayer = MacroReplayer(backend=FakeBackend([]), driver=FakeDriver(), store=MacroStore(tmp_path / "m.json"))
    try:
        replayer.replay(macro, on_ui_change="bogus")
    except ValueError as exc:
        assert "on_ui_change" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError")


def test_user_macro_new_reindexes_steps() -> None:
    steps = [MacroStep(step_index=5, action="click"), MacroStep(step_index=9, action="click")]
    macro = UserMacro.new("reindex", steps=steps)
    assert [s.step_index for s in macro.steps] == [1, 2]


def test_resume_without_pause_reports_clear_error(tmp_path) -> None:
    replayer = MacroReplayer(
        backend=FakeBackend(),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "m.json"),
    )
    result = replayer.resume_paused_replay()
    assert result.ok is False
    assert result.reason == "no_paused_replay"


def test_scroll_moves_cursor_then_scrolls(tmp_path) -> None:
    area = make_element(
        role="listitem",
        name="Feed",
        automation_id="feedArea",
        runtime_id="r:4.4",
        x=50,
        y=50,
        width=300,
        height=300,
    )
    anchor = UIAElementAnchor.from_element(area)
    step = MacroStep(
        step_index=1,
        action="scroll",
        x=100,
        y=100,
        scroll_dx=0,
        scroll_dy=-5,
        anchor=anchor,
        post_delay_ms=0,
    )
    macro = UserMacro.new("scroll", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([area]), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10)
    assert result.ok is True
    assert driver.events == [
        {"type": "move_to", "x": 200, "y": 200},
        {"type": "scroll", "dx": 0, "dy": -5},
    ]
