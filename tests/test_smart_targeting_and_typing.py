from __future__ import annotations

from conftest import FakeBackend, FakeDriver, make_element
from test_ocr_and_gui import FakeOCRBackend
from test_vision_fallback import FakeVisualBackend

import uia_anchor.cli as cli
from uia_anchor.codegen import macro_to_python_script
from uia_anchor.gui_logic import apply_step_edits, describe_step
from uia_anchor.models import (
    TOGGLE_OFF,
    TOGGLE_ON,
    BBox,
    MacroStep,
    ReplayResult,
    UIAElementAnchor,
    UIAPostCondition,
    UserMacro,
    has_opposite_polarity,
)
from uia_anchor.ocr_backend import OCRMatch
from uia_anchor.recorder import MacroRecorder
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.uia_backend import (
    WindowsUIABackend,
    resolve_anchor_live,
    safe_click_point,
    score_anchor_candidate,
)
from uia_anchor.validation import validate_macro
from uia_anchor.vision_backend import ImageMatch


def test_opposite_polarity_whole_word_and_vietnamese() -> None:
    assert has_opposite_polarity("Like", "Dislike") is True
    assert has_opposite_polarity("Like", "Unlike") is True
    assert has_opposite_polarity("Thích", "Bỏ thích") is True
    assert has_opposite_polarity("Bỏ thích", "Thích") is True
    assert has_opposite_polarity("Mute (m)", "Unmute (m)") is True
    assert has_opposite_polarity("Show panel", "Hide panel") is True
    assert has_opposite_polarity("Expand details", "Collapse details") is True
    # Whole-word matching must not confuse substrings like "on" in "Confirm" or "an" in "Cancel".
    assert has_opposite_polarity("Confirm", "Off") is False
    assert has_opposite_polarity("Cancel", "Hiện") is False
    assert has_opposite_polarity("Like", "Like") is False


def test_score_and_resolve_reject_opposite_polarity_button() -> None:
    anchor = UIAElementAnchor(
        name="Like",
        role="button",
        automation_id="",
        runtime_id="",
        bbox=BBox(100, 100, 80, 36),
    )
    dislike = make_element(
        role="button",
        name="Dislike",
        automation_id="dislikeBtn",
        runtime_id="r:2.2",
        x=100,
        y=100,
        width=80,
        height=36,
    )
    unlike = make_element(
        role="button",
        name="Unlike",
        automation_id="",
        runtime_id="r:2.3",
        x=100,
        y=100,
        width=80,
        height=36,
    )
    assert score_anchor_candidate(anchor, dislike) < 0.0
    assert score_anchor_candidate(anchor, unlike) < 0.0
    found, _, _ = resolve_anchor_live(FakeBackend([dislike, unlike]), anchor)
    assert found is None

    # Post-action verification allows opposite-polarity label changes when runtime_id matches.
    assert score_anchor_candidate(anchor, unlike, allow_opposite_polarity=True) > 20.0


def test_post_condition_verifies_toggle_when_label_flips_polarity(tmp_path) -> None:
    mute_btn = make_element(
        role="button",
        name="Mute",
        automation_id="btnMute",
        runtime_id="r:11.1",
        x=20,
        y=20,
        width=80,
        height=36,
        value=TOGGLE_OFF,
    )
    anchor = UIAElementAnchor.from_element(mute_btn, pressed_before=TOGGLE_OFF)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=38,
        anchor=anchor,
        post_condition=UIAPostCondition(expected_toggle_after=TOGGLE_ON),
        post_delay_ms=0,
    )
    macro = UserMacro.new("mute-flip", steps=[step])
    driver = FakeDriver()

    def flip(_x: int, _y: int, _button: str) -> None:
        mute_btn.name = "Unmute"
        mute_btn.value = TOGGLE_ON

    driver.after_click = flip
    replayer = MacroReplayer(backend=FakeBackend([mute_btn]), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, post_verify_timeout_ms=10)
    assert result.ok is True


def test_role_ordinal_breaks_ties_across_identical_controls() -> None:
    row1 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:1.1", x=50, y=100, width=60, height=30)
    row2 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:1.2", x=50, y=200, width=60, height=30)
    row3 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:1.3", x=50, y=300, width=60, height=30)
    anchor = UIAElementAnchor(
        name="Edit",
        role="button",
        automation_id="editRow",
        runtime_id="",
        role_ordinal=3,
        bbox=BBox(50, 300, 60, 30),
    )
    # Move all rows far away to another monitor so raw bbox proximity cannot pick row 3.
    moved1 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:2.1", x=2000, y=100, width=60, height=30)
    moved2 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:2.2", x=2000, y=200, width=60, height=30)
    moved3 = make_element(role="button", name="Edit", automation_id="editRow", runtime_id="r:2.3", x=2000, y=300, width=60, height=30)
    assert row1.runtime_id != row2.runtime_id != row3.runtime_id
    found, _, _ = resolve_anchor_live(FakeBackend([moved1, moved2, moved3]), anchor)
    assert found is moved3


def test_safe_click_point_center_wide_offset_and_overlap_avoidance() -> None:
    normal = make_element(role="button", name="OK", x=100, y=100, width=80, height=36)
    assert safe_click_point(normal, click_rel=[0.1, 0.2]) == (140, 118)

    wide = make_element(role="edit", name="Editor", x=100, y=100, width=300, height=120)
    pt = safe_click_point(wide, click_rel=[0.15, 0.8])
    assert pt[0] == 145
    assert pt[1] == 196

    container = make_element(role="listitem", name="Row", runtime_id="r:1", x=100, y=100, width=200, height=50)
    badge = make_element(role="button", name="x", runtime_id="r:2", x=180, y=110, width=40, height=30)
    safe = safe_click_point(container, siblings=[container, badge])
    assert container.bbox.contains(safe[0], safe[1])
    assert not badge.bbox.contains(safe[0], safe[1], pad=2)


def test_recorder_captures_click_rel_and_window_bbox(tmp_path) -> None:
    wide = make_element(role="edit", name="Notes", automation_id="notes", runtime_id="r:1", x=100, y=100, width=200, height=100)
    win = BBox(50, 40, 800, 600)
    backend = FakeBackend([wide], window_bbox=win)
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("geom", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 150, "y": 175})
    summary = recorder.stop(save=True)
    anchor = summary["macro"]["steps"][0]["anchor"]
    assert anchor["click_rel"] == [0.25, 0.75]
    assert anchor["window_bbox"] == {"x": 50, "y": 40, "width": 800, "height": 600}


def test_replayer_settles_moving_target_before_clicking(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Save",
        role="button",
        automation_id="btnSave",
        runtime_id="r:5.1",
        bbox=BBox(100, 100, 80, 36),
    )
    step = MacroStep(step_index=1, action="click", x=140, y=118, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("moving", steps=[step])

    class MovingBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__([])
            self.calls = 0

        def search_elements(self, query: str, *, role: str = "", max_results: int = 18, elements=None):
            self.calls += 1
            if self.calls == 1:
                x = 100
            elif self.calls == 2:
                x = 140
            else:
                x = 180
            return [
                make_element(
                    role="button",
                    name="Save",
                    automation_id="btnSave",
                    runtime_id="r:5.1",
                    x=x,
                    y=100,
                    width=80,
                    height=36,
                )
            ]

    driver = FakeDriver()
    replayer = MacroReplayer(backend=MovingBackend(), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10)
    assert result.ok is True
    assert driver.events == [{"type": "click", "x": 220, "y": 118, "button": "left"}]
    assert any(entry["event"] == "target_settled" for entry in result.log)


def test_unfocused_editable_descendant_promotion() -> None:
    class FakeNode:
        def __init__(self, el_data, children=None):
            self.el_data = el_data
            self._children = list(children or [])

        def GetChildren(self):
            return list(self._children)

    backend = object.__new__(WindowsUIABackend)
    backend._window_context = lambda: ("DemoApp", "Demo Window")  # type: ignore[method-assign]
    backend._element_from_control = lambda node, context=None: node.el_data  # type: ignore[method-assign]

    wrapper = make_element(role="group", name="chat-input-container", runtime_id="r:1", x=10, y=10, width=400, height=80)
    nested_edit = make_element(role="edit", name="Message", runtime_id="r:2", x=20, y=20, width=360, height=40)
    root = FakeNode(wrapper, children=[FakeNode(nested_edit)])
    found = backend._find_editable_descendant_at_point(root, 100, 40)
    assert found is nested_edit


def test_type_text_pauses_on_non_editable_focus_and_releases_keys(tmp_path) -> None:
    edit = make_element(role="edit", name="Search", automation_id="searchBox", runtime_id="r:2.1", x=100, y=100, width=200, height=30)
    toolbar_btn = make_element(role="button", name="Less app bar", automation_id="lessBtn", runtime_id="r:9.9", x=0, y=0, width=80, height=30, focused=True)
    step = MacroStep(
        step_index=1,
        action="type_text",
        text="du an",
        anchor=UIAElementAnchor.from_element(edit),
        post_delay_ms=0,
    )
    macro = UserMacro.new("bad-focus", steps=[step])
    backend = FakeBackend([edit, toolbar_btn], focused=toolbar_btn)
    driver = FakeDriver()
    replayer = MacroReplayer(backend=backend, driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, focus_before_type=True)
    assert result.status == "paused"
    assert result.reason == "non_editable_focus"
    assert not any(ev["type"] in ("type_text", "paste_text") for ev in driver.events)
    assert driver.release_all_calls == 1


def test_type_text_blocks_sensitive_focus(tmp_path) -> None:
    edit = make_element(role="edit", name="Search", automation_id="searchBox", runtime_id="r:2.1", x=100, y=100, width=200, height=30)
    pwd = make_element(role="edit", name="Password", automation_id="pwd", runtime_id="r:2.2", is_password=True, focused=True)
    step = MacroStep(
        step_index=1,
        action="type_text",
        text="never-type",
        anchor=UIAElementAnchor.from_element(edit),
        post_delay_ms=0,
    )
    macro = UserMacro.new("pwd-focus", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([edit], focused=pwd), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, focus_before_type=False)
    assert result.status == "failed"
    assert result.reason == "sensitive_focus_blocked"
    assert driver.events == []
    assert driver.release_all_calls == 1


def test_clear_first_paste_unicode_and_terminal_fallback(tmp_path) -> None:
    edit = make_element(
        role="edit",
        name="Note",
        automation_id="noteBox",
        runtime_id="r:3.1",
        x=10,
        y=10,
        width=200,
        height=30,
        focused=True,
        app_name="notepad.exe",
    )
    step = MacroStep(
        step_index=1,
        action="type_text",
        text="Dự án tiếng Việt",
        clear_first=True,
        anchor=UIAElementAnchor.from_element(edit),
        post_delay_ms=0,
    )
    macro = UserMacro.new("unicode-paste", steps=[step])
    driver = FakeDriver()
    replayer = MacroReplayer(backend=FakeBackend([edit], focused=edit), driver=driver, store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, step_timeout_ms=10, paste_text=True)
    assert result.ok is True
    assert driver.events == [
        {"type": "hotkey", "keys": ["ctrl", "a"]},
        {"type": "press_key", "key": "backspace"},
        {"type": "paste_text", "text": "Dự án tiếng Việt"},
    ]

    term = make_element(
        role="edit",
        name="Prompt",
        automation_id="termBox",
        runtime_id="r:3.2",
        x=10,
        y=10,
        width=200,
        height=30,
        focused=True,
        app_name="WindowsTerminal.exe",
    )
    step_term = MacroStep(
        step_index=1,
        action="type_text",
        text="echo hi",
        anchor=UIAElementAnchor.from_element(term),
        post_delay_ms=0,
    )
    term_driver = FakeDriver()
    term_replayer = MacroReplayer(
        backend=FakeBackend([term], focused=term, window_context=("WindowsTerminal.exe", "PowerShell")),
        driver=term_driver,
        store=MacroStore(tmp_path / "t.json"),
    )
    term_res = term_replayer.replay(UserMacro.new("term", steps=[step_term]), step_timeout_ms=10, paste_text=True)
    assert term_res.ok is True
    assert term_driver.events == [{"type": "type_text", "text": "echo hi"}]


def test_expected_value_verification_masks_values_on_mismatch(tmp_path) -> None:
    edit = make_element(
        role="edit",
        name="Title",
        automation_id="titleBox",
        runtime_id="r:4.1",
        x=10,
        y=10,
        width=200,
        height=30,
        focused=True,
        value="wrong text",
    )
    secret_needle = "super-secret-value"
    step = MacroStep(
        step_index=1,
        action="type_text",
        text=secret_needle,
        anchor=UIAElementAnchor.from_element(edit),
        post_condition=UIAPostCondition(expected_value=secret_needle),
        post_delay_ms=0,
    )
    macro = UserMacro.new("val-check", steps=[step])
    replayer = MacroReplayer(backend=FakeBackend([edit], focused=edit), driver=FakeDriver(), store=MacroStore(tmp_path / "m.json"))
    result = replayer.replay(macro, on_ui_change="fail", step_timeout_ms=10, post_verify_timeout_ms=0)
    assert result.ok is False
    assert result.reason == "value_mismatch"
    assert secret_needle not in str(result.to_dict())
    assert "wrong text" not in str(result.to_dict())

    edit.value = f"prefix {secret_needle} suffix"
    ok_res = replayer.replay(macro, on_ui_change="fail", step_timeout_ms=10, post_verify_timeout_ms=0)
    assert ok_res.ok is True


def test_window_bbox_translates_fallback_search_and_strict_window_guards(tmp_path) -> None:
    anchor = UIAElementAnchor(
        name="Play",
        app_name="MediaApp",
        ocr_text="Play",
        ocr_bbox=BBox(100, 100, 80, 30),
        image_template="TPL",
        image_bbox=BBox(100, 100, 64, 40),
        image_offset=[32, 20],
        window_bbox=BBox(0, 0, 800, 600),
    )
    step = MacroStep(step_index=1, action="click", x=140, y=115, anchor=anchor, post_delay_ms=0)
    macro = UserMacro.new("moved-win", steps=[step])

    captured_prefer: list[tuple[int, int] | None] = []

    class CapturingOCR(FakeOCRBackend):
        def find_text(self, text: str, **kwargs):
            captured_prefer.append(kwargs.get("prefer_point"))
            return super().find_text(text, **kwargs)

    ocr = CapturingOCR(found=OCRMatch(text="Play", bbox=BBox(2100, 300, 80, 30)))
    visual = FakeVisualBackend(found=ImageMatch(bbox=BBox(2100, 300, 64, 40), score=0.95))
    backend = FakeBackend(
        [],
        window_bbox=BBox(2000, 200, 800, 600),
        window_context=("MediaApp", "Moved"),
    )
    replayer = MacroReplayer(
        backend=backend,
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "m.json"),
        ocr_backend=ocr,
        image_backend=visual,
        ocr_fallback=True,
        image_fallback=True,
    )
    res = replayer.replay(macro, step_timeout_ms=0, strict_window=True)
    assert res.ok is True
    # Original ref was (132, 120) inside (0,0,800,600) -> translated to (2132, 320) inside (2000,200,800,600).
    assert captured_prefer == [(2132, 320)]

    wrong_app_backend = FakeBackend([], window_context=("OtherApp", "Popup"))
    driver = FakeDriver()
    strict_replayer = MacroReplayer(
        backend=wrong_app_backend,
        driver=driver,
        store=MacroStore(tmp_path / "s.json"),
        ocr_backend=ocr,
        ocr_fallback=True,
    )
    paused = strict_replayer.replay(macro, step_timeout_ms=0, strict_window=True)
    assert paused.status == "paused"
    assert paused.reason == "window_context_mismatch"
    assert driver.events == []


def test_validation_gui_logic_codegen_and_cli_flags(tmp_path, capsys, monkeypatch) -> None:
    bad_macro = UserMacro.new(
        "bad-new-fields",
        steps=[
            MacroStep(
                step_index=1,
                action="click",
                clear_first=True,
                anchor=UIAElementAnchor(click_rel=[1.5, 0.2]),
            )
        ],
    )
    issues = validate_macro(bad_macro)
    assert any("clear_first" in msg for msg in issues)
    assert any("click_rel" in msg for msg in issues)

    macro = UserMacro.new(
        "edit-new",
        steps=[MacroStep(step_index=1, action="type_text", text="hello", post_delay_ms=0)],
    )
    apply_step_edits(macro, 0, {"clear_first": "true"})
    assert macro.steps[0].clear_first is True
    assert "[CLEAR]" in describe_step(0, macro.steps[0])

    try:
        apply_step_edits(macro, 0, {"clear_first": "maybe"})
    except ValueError as exc:
        assert "clear_first" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("Expected ValueError")

    script = macro_to_python_script(macro, on_ui_change="pause", adapt=True, paste_text=True, strict_window=True)
    compile(script, "generated.py", "exec")
    assert "paste_text=True" in script
    assert "strict_window=True" in script

    store_path = tmp_path / "cli.json"
    MacroStore(store_path).save(macro)
    captured: dict[str, object] = {}

    class FakeReplayer:
        def __init__(self, *, store=None, ocr_fallback=True, image_fallback=True) -> None:
            pass

        def replay(self, m, **kwargs):
            captured.update(kwargs)
            return ReplayResult(ok=True, status="completed", macro_id=m.macro_id, macro_name=m.name, steps_done=1, total_steps=1)

    monkeypatch.setattr(cli, "MacroReplayer", FakeReplayer)
    assert cli.main(["--store", str(store_path), "replay", "edit-new", "--paste-text", "--strict-window"]) == 0
    capsys.readouterr()
    assert captured["paste_text"] is True
    assert captured["strict_window"] is True

    anchor_loaded = UIAElementAnchor.from_dict({"name": "X", "click_rel": ["bad", 0.5], "window_bbox": {"x": 10, "y": 20, "width": 300, "height": 200}})
    assert anchor_loaded.click_rel == []
    assert anchor_loaded.window_bbox == BBox(10, 20, 300, 200)


def test_unmoved_wide_click_rel_and_overlap_nudge_do_not_trigger_false_drift(tmp_path) -> None:
    wide = make_element(
        role="edit",
        name="SearchBar",
        automation_id="searchBar",
        runtime_id="r:21.1",
        x=100,
        y=100,
        width=400,
        height=80,
    )
    anchor_wide = UIAElementAnchor.from_element(wide, click_rel=[0.9, 0.5])
    step_wide = MacroStep(step_index=1, action="click", x=460, y=140, anchor=anchor_wide, post_delay_ms=0)
    driver1 = FakeDriver()
    replayer1 = MacroReplayer(backend=FakeBackend([wide]), driver=driver1, store=MacroStore(tmp_path / "w.json"))
    res1 = replayer1.replay(
        UserMacro.new("wide-no-drift", steps=[step_wide]),
        on_ui_change="pause",
        drift_pause_threshold_px=10.0,
        step_timeout_ms=10,
    )
    assert res1.ok is True
    assert driver1.events == [{"type": "click", "x": 460, "y": 140, "button": "left"}]
    step_ok1 = [entry for entry in res1.log if entry["event"] == "step_ok"][0]
    assert step_ok1["drift_px"] == 0.0
    assert not any(entry["event"] == "drift_detected" for entry in res1.log)

    container = make_element(
        role="listitem",
        name="RowItem",
        automation_id="rowItem",
        runtime_id="r:22.1",
        x=100,
        y=100,
        width=320,
        height=50,
    )
    badge = make_element(
        role="button",
        name="RowItem badge",
        automation_id="rowItemBadge",
        runtime_id="r:22.2",
        x=240,
        y=110,
        width=40,
        height=30,
    )
    anchor_row = UIAElementAnchor.from_element(container)
    step_row = MacroStep(step_index=1, action="click", x=260, y=125, anchor=anchor_row, post_delay_ms=0)
    driver2 = FakeDriver()
    replayer2 = MacroReplayer(
        backend=FakeBackend([container, badge]),
        driver=driver2,
        store=MacroStore(tmp_path / "r.json"),
    )
    res2 = replayer2.replay(
        UserMacro.new("badge-no-drift", steps=[step_row]),
        on_ui_change="pause",
        drift_pause_threshold_px=10.0,
        step_timeout_ms=10,
    )
    assert res2.ok is True
    assert not badge.bbox.contains(driver2.events[0]["x"], driver2.events[0]["y"], pad=2)
    step_ok2 = [entry for entry in res2.log if entry["event"] == "step_ok"][0]
    assert step_ok2["drift_px"] == 0.0
    assert not any(entry["event"] == "drift_detected" for entry in res2.log)


def test_post_condition_expected_window_title_is_enforced(tmp_path) -> None:
    btn = make_element(
        role="button",
        name="Open Settings",
        automation_id="btnSettings",
        runtime_id="r:31.1",
        x=20,
        y=20,
        width=120,
        height=36,
        window_title="Home",
    )
    step = MacroStep(
        step_index=1,
        action="click",
        x=80,
        y=38,
        anchor=UIAElementAnchor.from_element(btn),
        post_condition=UIAPostCondition(expected_window_title="Settings"),
        post_delay_ms=0,
    )
    macro = UserMacro.new("win-title-check", steps=[step])

    backend_mismatch = FakeBackend([btn], window_context=("DemoApp", "Home"))
    rep_mismatch = MacroReplayer(backend=backend_mismatch, driver=FakeDriver(), store=MacroStore(tmp_path / "m1.json"))
    res_mismatch = rep_mismatch.replay(macro, on_ui_change="fail", step_timeout_ms=10, post_verify_timeout_ms=0)
    assert res_mismatch.ok is False
    assert res_mismatch.reason.startswith("window_title_mismatch")

    btn_no_title = make_element(
        role="button",
        name="Open Settings",
        automation_id="btnSettings",
        runtime_id="r:31.1",
        x=20,
        y=20,
        width=120,
        height=36,
        window_title="",
    )
    rep_unavail = MacroReplayer(
        backend=FakeBackend([btn_no_title], window_context=("DemoApp", "")),
        driver=FakeDriver(),
        store=MacroStore(tmp_path / "m2.json"),
    )
    res_unavail = rep_unavail.replay(macro, on_ui_change="fail", step_timeout_ms=10, post_verify_timeout_ms=0)
    assert res_unavail.ok is False
    assert res_unavail.reason == "window_title_unavailable"

    backend_ok = FakeBackend([btn], window_context=("DemoApp", "App Settings"))
    rep_ok = MacroReplayer(backend=backend_ok, driver=FakeDriver(), store=MacroStore(tmp_path / "m3.json"))
    res_ok = rep_ok.replay(macro, on_ui_change="fail", step_timeout_ms=10, post_verify_timeout_ms=0)
    assert res_ok.ok is True


def test_recorder_skips_scroll_in_sensitive_window(tmp_path) -> None:
    el = make_element(
        role="listitem",
        name="Vault Item",
        automation_id="item1",
        runtime_id="r:41.1",
        x=10,
        y=10,
        width=200,
        height=40,
        window_title="1Password - Vault",
    )
    backend = FakeBackend([el], window_context=("1Password.exe", "1Password - Vault"))
    store = MacroStore(tmp_path / "sec.json")
    recorder = MacroRecorder(backend=backend, store=store, capture_hooks=False)
    recorder.start("vault-scroll", start_hooks=False)
    res = recorder.record_demonstration_event({"type": "scroll", "x": 50, "y": 25, "dx": 0, "dy": -3})
    assert res["recorded"] is False
    assert res["skipped_sensitive"] is True
    summary = recorder.stop(save=True)
    assert summary["steps"] == 0
    assert summary["skipped_sensitive"] == 1
    assert summary["saved"] is False


def test_type_text_focus_click_uses_safe_interior_point(tmp_path) -> None:
    edit = make_element(
        role="edit",
        name="Search field",
        automation_id="searchField",
        runtime_id="r:51.1",
        x=100,
        y=100,
        width=320,
        height=50,
        focused=False,
    )
    clear_btn = make_element(
        role="button",
        name="Search field clear",
        automation_id="searchFieldClear",
        runtime_id="r:51.2",
        x=240,
        y=110,
        width=40,
        height=30,
    )
    step = MacroStep(
        step_index=1,
        action="type_text",
        text="hello",
        anchor=UIAElementAnchor.from_element(edit),
        post_delay_ms=0,
    )
    driver = FakeDriver()
    replayer = MacroReplayer(
        backend=FakeBackend([edit, clear_btn], focused=None),
        driver=driver,
        store=MacroStore(tmp_path / "f.json"),
    )
    res = replayer.replay(UserMacro.new("safe-focus", steps=[step]), step_timeout_ms=10, focus_before_type=True)
    assert res.ok is True
    click_ev = driver.events[0]
    assert click_ev["type"] == "click"
    assert not clear_btn.bbox.contains(click_ev["x"], click_ev["y"], pad=2)
    assert driver.events[1] == {"type": "type_text", "text": "hello"}


def test_resolve_target_refreshes_candidates_after_wait_for_element(tmp_path) -> None:
    container = make_element(
        role="listitem",
        name="Late Row",
        automation_id="lateRow",
        runtime_id="r:61.1",
        x=100,
        y=100,
        width=320,
        height=50,
    )
    badge = make_element(
        role="button",
        name="Late Row badge",
        automation_id="lateRowBadge",
        runtime_id="r:61.2",
        x=240,
        y=110,
        width=40,
        height=30,
    )
    step = MacroStep(
        step_index=1,
        action="click",
        x=260,
        y=125,
        anchor=UIAElementAnchor.from_element(container),
        post_delay_ms=0,
    )

    class LateBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__([])
            self.calls = 0

        def search_elements(self, query: str, *, role: str = "", max_results: int = 18, elements=None):
            self.calls += 1
            if self.calls == 1:
                return []
            return [container, badge]

    driver = FakeDriver()
    replayer = MacroReplayer(backend=LateBackend(), driver=driver, store=MacroStore(tmp_path / "late.json"))
    res = replayer.replay(UserMacro.new("late-avoid", steps=[step]), step_timeout_ms=200)
    assert res.ok is True
    assert not badge.bbox.contains(driver.events[0]["x"], driver.events[0]["y"], pad=2)

