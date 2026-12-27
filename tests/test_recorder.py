from __future__ import annotations

from conftest import FakeBackend, make_element

from uia_anchor.models import TOGGLE_OFF, TOGGLE_ON
from uia_anchor.recorder import MacroRecorder, normalize_key_name
from uia_anchor.storage import MacroStore


def test_normalize_key_name_aliases() -> None:
    assert normalize_key_name("Return") == "enter"
    assert normalize_key_name("Control_L") == "ctrl"
    assert normalize_key_name("Esc") == "escape"


def test_record_click_type_key_hotkey_roundtrip(tmp_path) -> None:
    button = make_element(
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
    edit = make_element(
        role="edit",
        name="Search",
        automation_id="searchBox",
        runtime_id="r:2.2",
        x=200,
        y=200,
        width=240,
        height=32,
        focused=True,
    )
    backend = FakeBackend([button, edit], focused=edit)
    store = MacroStore(tmp_path / "macros.json")
    recorder = MacroRecorder(
        backend=backend,
        store=store,
        capture_hooks=False,
        capture_role_ordinal=True,
    )

    recorder.start("demo", description="demo macro", start_hooks=False)
    r1 = recorder.record_demonstration_event({"type": "click", "x": 50, "y": 30})
    r2 = recorder.record_demonstration_event({"type": "char", "char": "h"})
    r3 = recorder.record_demonstration_event({"type": "char", "char": "i"})
    r4 = recorder.record_demonstration_event({"type": "press_key", "key": "enter"})
    r5 = recorder.record_demonstration_event({"type": "hotkey", "keys": ["ctrl", "s"]})
    assert all(r.get("recorded") for r in (r1, r2, r3, r4, r5))

    summary = recorder.stop(save=True)
    assert summary["ok"] is True
    assert summary["saved"] is True
    assert summary["steps"] == 4

    macro = store.get("demo")
    assert macro is not None
    assert [s.action for s in macro.steps] == ["click", "type_text", "press_key", "hotkey"]

    click_step = macro.steps[0]
    assert click_step.x == 50 and click_step.y == 30
    assert click_step.anchor is not None
    assert click_step.anchor.automation_id == "btnSubmit"
    assert click_step.anchor.role == "button"
    assert click_step.anchor.pressed_before == TOGGLE_OFF
    # Clicking a toggleable control infers the expected opposite state.
    assert click_step.post_condition.expected_toggle_after == TOGGLE_ON
    assert click_step.anchor.role_ordinal == 1

    typed = macro.steps[1]
    assert typed.text == "hi"
    assert typed.anchor is not None
    assert typed.anchor.automation_id == "searchBox"

    assert macro.steps[2].key == "enter"
    assert macro.steps[3].keys == ["ctrl", "s"]


def test_recorder_skips_password_fields(tmp_path) -> None:
    password = make_element(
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
    backend = FakeBackend([password], focused=password)
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("secret", start_hooks=False)

    click_res = recorder.record_demonstration_event({"type": "click", "x": 150, "y": 110})
    char_res = recorder.record_demonstration_event({"type": "char", "char": "x"})
    assert click_res["recorded"] is False
    assert click_res["skipped_sensitive"] is True
    assert char_res["recorded"] is False
    assert char_res["skipped_sensitive"] is True

    summary = recorder.stop(save=True)
    assert summary["steps"] == 0
    assert summary["skipped_sensitive"] == 2
    assert summary["saved"] is False


def test_recorder_skips_sensitive_window_title(tmp_path) -> None:
    element = make_element(
        name="Open",
        automation_id="open",
        runtime_id="r:4.4",
        x=10,
        y=10,
        width=80,
        height=30,
        window_title="1Password - Vault",
    )
    backend = FakeBackend([element])
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("vault", start_hooks=False)
    res = recorder.record_demonstration_event({"type": "click", "x": 20, "y": 20})
    assert res["recorded"] is False
    assert res["skipped_sensitive"] is True


def test_recorder_skips_sensitive_foreground_window_even_without_element_context(tmp_path) -> None:
    element = make_element(
        name="Open",
        automation_id="open",
        runtime_id="r:5.5",
        x=10,
        y=10,
        width=80,
        height=30,
        window_title="",
    )
    backend = FakeBackend([element])
    backend.foreground_window_context = lambda: ("1Password.exe", "1Password - Vault")  # type: ignore[attr-defined]
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("vault2", start_hooks=False)
    res = recorder.record_demonstration_event({"type": "click", "x": 20, "y": 20})
    assert res["recorded"] is False
    assert res["skipped_sensitive"] is True


def test_recorder_typing_reuses_anchor_and_avoids_tree_walk_by_default(tmp_path) -> None:
    edit = make_element(
        role="edit",
        name="Message",
        automation_id="msgInput",
        runtime_id="r:6.6",
        x=100,
        y=100,
        width=300,
        height=30,
        focused=True,
    )
    backend = FakeBackend([edit], focused=edit)
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("typing-fast", start_hooks=False)
    for ch in "hello":
        assert recorder.record_demonstration_event({"type": "char", "char": ch})["recorded"] is True
    summary = recorder.stop(save=True)
    assert summary["steps"] == 1
    assert summary["macro"]["steps"][0]["text"] == "hello"
    # One focused probe for the whole typing buffer, and no full UIA tree walk by default.
    assert backend.focused_calls == 1
    assert backend.probe_calls == 0
    assert backend.all_elements_calls == 0


def test_hook_double_click_coalesces_two_presses(tmp_path) -> None:
    button = make_element(role="button", name="Open", automation_id="openBtn", runtime_id="r:9.1", x=10, y=10, width=80, height=30)
    backend = FakeBackend([button])
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("dbl", start_hooks=False)
    first = recorder.record_demonstration_event({"type": "click", "x": 30, "y": 20, "source": "hook"})
    second = recorder.record_demonstration_event({"type": "click", "x": 31, "y": 20, "source": "hook"})
    assert first["recorded"] is True
    assert second.get("merged") is True
    summary = recorder.stop(save=True)
    assert summary["steps"] == 1
    assert summary["macro"]["steps"][0]["action"] == "double_click"
    assert summary["macro"]["steps"][0]["post_condition"]["expected_toggle_after"] == ""


def test_keyboard_hook_keeps_shift_in_hotkey(tmp_path) -> None:
    from types import SimpleNamespace

    backend = FakeBackend([])
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("hotkeys", start_hooks=False)
    recorder._on_press(SimpleNamespace(name="ctrl", char=None))
    recorder._on_press(SimpleNamespace(name="shift", char=None))
    recorder._on_press(SimpleNamespace(name=None, char="s"))
    recorder._on_release(SimpleNamespace(name=None, char="s"))
    recorder._on_release(SimpleNamespace(name="shift", char=None))
    recorder._on_release(SimpleNamespace(name="ctrl", char=None))
    summary = recorder.stop(save=True)
    assert summary["steps"] == 1
    assert summary["macro"]["steps"][0]["action"] == "hotkey"
    assert summary["macro"]["steps"][0]["keys"] == ["ctrl", "shift", "s"]


def test_middle_click_is_not_merged_into_left_double_click(tmp_path) -> None:
    button = make_element(role="button", name="Open", automation_id="openBtn", runtime_id="r:9.2", x=10, y=10, width=80, height=30)
    recorder = MacroRecorder(backend=FakeBackend([button]), store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("middle", start_hooks=False)
    r1 = recorder.record_demonstration_event({"type": "click", "x": 30, "y": 20, "button": "middle", "source": "hook"})
    r2 = recorder.record_demonstration_event({"type": "click", "x": 31, "y": 20, "button": "middle", "source": "hook"})
    assert r1["recorded"] is True
    assert r2["recorded"] is True
    assert not r2.get("merged")
    summary = recorder.stop(save=True)
    assert summary["steps"] == 2
    assert [s["action"] for s in summary["macro"]["steps"]] == ["click", "click"]
    assert [s["button"] for s in summary["macro"]["steps"]] == ["middle", "middle"]


def test_shift_tab_recorded_as_hotkey(tmp_path) -> None:
    from types import SimpleNamespace

    recorder = MacroRecorder(backend=FakeBackend([]), store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("shift-tab", start_hooks=False)
    recorder._on_press(SimpleNamespace(name="shift", char=None))
    recorder._on_press(SimpleNamespace(name="tab", char=None))
    recorder._on_release(SimpleNamespace(name="tab", char=None))
    recorder._on_release(SimpleNamespace(name="shift", char=None))
    summary = recorder.stop(save=True)
    assert summary["steps"] == 1
    assert summary["macro"]["steps"][0]["action"] == "hotkey"
    assert summary["macro"]["steps"][0]["keys"] == ["shift", "tab"]


def test_cli_stop_hotkey_is_not_recorded(tmp_path) -> None:
    from types import SimpleNamespace

    recorder = MacroRecorder(
        backend=FakeBackend([]),
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        stop_hotkey=("ctrl", "c"),
    )
    recorder.start("stop-key", start_hooks=False)
    recorder._on_press(SimpleNamespace(name="ctrl", char=None))
    recorder._on_press(SimpleNamespace(name=None, char="c"))
    assert recorder.stop_requested is True
    recorder._on_release(SimpleNamespace(name=None, char="c"))
    recorder._on_release(SimpleNamespace(name="ctrl", char=None))
    summary = recorder.stop(save=True)
    assert summary["steps"] == 0


def test_recorder_scroll_and_right_click(tmp_path) -> None:
    element = make_element(x=0, y=0, width=300, height=300, role="listitem", name="Item", automation_id="item1")
    backend = FakeBackend([element])
    recorder = MacroRecorder(backend=backend, store=MacroStore(tmp_path / "m.json"), capture_hooks=False)
    recorder.start("misc", start_hooks=False)
    assert recorder.record_demonstration_event({"type": "right_click", "x": 10, "y": 10})["recorded"] is True
    assert recorder.record_demonstration_event({"type": "scroll", "x": 10, "y": 10, "dx": 0, "dy": -3})["recorded"] is True
    summary = recorder.stop(save=True)
    assert summary["steps"] == 2
    assert [s.action for s in recorder.last_macro.steps] == ["right_click", "scroll"]
