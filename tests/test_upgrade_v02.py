from __future__ import annotations

import json
import time

from conftest import FakeBackend, make_element

import uia_anchor.cli as cli
from uia_anchor.diagnostics import doctor, inspect_focused, inspect_point, inspect_query
from uia_anchor.models import BBox, MacroStep, ReplayResult, UIAElementAnchor, UserMacro
from uia_anchor.recorder import MacroRecorder
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore
from uia_anchor.validation import validate_macro


def test_recorder_captures_and_caps_step_timing(tmp_path) -> None:
    button = make_element(role="button", name="Open", automation_id="openBtn", runtime_id="r:1.1", x=10, y=10, width=80, height=40)
    edit = make_element(
        role="edit",
        name="Input",
        automation_id="inputBox",
        runtime_id="r:2.2",
        x=100,
        y=100,
        width=200,
        height=30,
        focused=True,
    )
    backend = FakeBackend([button, edit], focused=edit)
    recorder = MacroRecorder(
        backend=backend,
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        capture_timing=True,
        min_gap_ms=10,
        max_gap_ms=60,
    )
    recorder.start("timed", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 30, "y": 20})
    time.sleep(0.12)
    recorder.record_demonstration_event({"type": "press_key", "key": "enter"})
    time.sleep(0.03)
    recorder.record_demonstration_event({"type": "scroll", "x": 30, "y": 20, "dx": 0, "dy": -1})
    summary = recorder.stop(save=True)
    steps = summary["macro"]["steps"]
    assert steps[0]["wait_before_ms"] == 0
    assert steps[1]["wait_before_ms"] == 60  # capped
    assert 10 <= steps[2]["wait_before_ms"] <= 60


def test_recorder_timing_can_be_disabled(tmp_path) -> None:
    button = make_element(role="button", name="Open", automation_id="openBtn", runtime_id="r:1.1", x=10, y=10, width=80, height=40)
    backend = FakeBackend([button], focused=button)
    recorder = MacroRecorder(
        backend=backend,
        store=MacroStore(tmp_path / "m.json"),
        capture_hooks=False,
        capture_timing=False,
    )
    recorder.start("untimed", start_hooks=False)
    recorder.record_demonstration_event({"type": "click", "x": 30, "y": 20})
    time.sleep(0.05)
    recorder.record_demonstration_event({"type": "press_key", "key": "tab"})
    summary = recorder.stop(save=True)
    assert [s["wait_before_ms"] for s in summary["macro"]["steps"]] == [0, 0]


def test_replay_dry_run_never_calls_input_driver(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    anchor = UIAElementAnchor.from_element(button)
    step = MacroStep(
        step_index=1,
        action="click",
        x=60,
        y=30,
        wait_before_ms=200,
        anchor=anchor,
        post_delay_ms=100,
    )
    macro = UserMacro.new("dry", steps=[step])

    class BoomDriver:
        def move_to(self, *_a, **_k):
            raise AssertionError("dry-run must not move pointer")

        def click(self, *_a, **_k):
            raise AssertionError("dry-run must not click")

    backend = FakeBackend([button])
    replayer = MacroReplayer(backend=backend, driver=BoomDriver(), store=MacroStore(tmp_path / "m.json"))  # type: ignore[arg-type]
    started = time.monotonic()
    result = replayer.replay(macro, dry_run=True, step_timeout_ms=10)
    elapsed = time.monotonic() - started
    assert result.ok is True
    assert result.status == "completed"
    assert result.reason == "dry_run"
    assert result.dry_run is True
    assert result.steps_done == 1
    planned = [entry for entry in result.log if entry["event"] == "dry_run_plan"]
    assert len(planned) == 1
    assert planned[0]["point"] == [60, 30]
    assert planned[0]["target"] == "Submit"
    assert elapsed < 0.5  # dry-run skips recorded waits/post delays


def test_doctor_and_inspect_helpers(tmp_path) -> None:
    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    backend = FakeBackend([button], focused=button)
    store = MacroStore(tmp_path / "m.json")
    store.save(UserMacro.new("demo", steps=[MacroStep(step_index=1, action="click")]))

    report = doctor(store, backend=backend)
    assert report["version"] == "0.5.0"
    assert report["store"]["macros"] == 1
    assert report["store"]["paused_replay"] is False
    assert report["live_uia"]["ok"] is True
    assert report["foreground"]["focused"]["name"] == "Submit"

    assert inspect_point(backend, 50, 30).automation_id == "btnSubmit"
    assert inspect_focused(backend).automation_id == "btnSubmit"
    assert inspect_point(backend, 1, 1) is None
    results = inspect_query(backend, "Submit", role="button", limit=5)
    assert len(results) == 1
    assert results[0].name == "Submit"


def test_validate_macro_reports_actionable_issues() -> None:
    valid = UserMacro.new(
        "valid",
        steps=[
            MacroStep(step_index=1, action="click", x=10, y=10, post_delay_ms=0),
            MacroStep(step_index=2, action="type_text", text="hello"),
            MacroStep(step_index=3, action="hotkey", keys=["ctrl", "s"]),
        ],
    )
    assert validate_macro(valid) == []

    sensitive_anchor = UIAElementAnchor(name="Password", role="edit", is_password=True, sensitive=True)
    broken = UserMacro.new(
        "broken",
        steps=[
            MacroStep(step_index=1, action="teleport"),
            MacroStep(step_index=2, action="type_text", text=""),
            MacroStep(step_index=3, action="scroll", scroll_dx=0, scroll_dy=0),
            MacroStep(step_index=4, action="press_key", key=""),
            MacroStep(step_index=5, action="click", anchor=sensitive_anchor, sensitive=True),
            MacroStep(step_index=6, action="click", wait_before_ms=-5),
        ],
    )
    issues = validate_macro(broken)
    assert any("unsupported action" in item for item in issues)
    assert any("empty text" in item for item in issues)
    assert any("zero delta" in item for item in issues)
    assert any("empty key" in item for item in issues)
    assert any("sensitive" in item for item in issues)
    assert any("wait_before_ms" in item for item in issues)


def test_cli_validate_doctor_and_inspect(tmp_path, capsys, monkeypatch) -> None:
    path = tmp_path / "cli.json"
    store = MacroStore(path)
    store.save(
        UserMacro.new(
            "demo",
            steps=[MacroStep(step_index=1, action="click", x=10, y=20, post_delay_ms=0)],
        )
    )
    store.save(UserMacro.new("bad", steps=[MacroStep(step_index=1, action="teleport")]))

    assert cli.main(["--store", str(path), "validate", "demo"]) == 0
    assert json.loads(capsys.readouterr().out)["issues"] == []
    assert cli.main(["--store", str(path), "validate", "bad"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"]

    monkeypatch.setattr(cli, "doctor", lambda _store: {"ok": True, "version": "0.2.0"})
    assert cli.main(["--store", str(path), "doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    button = make_element(role="button", name="Submit", automation_id="btnSubmit", runtime_id="r:1.1", x=10, y=10, width=100, height=40)
    monkeypatch.setattr(cli, "WindowsUIABackend", lambda: FakeBackend([button], focused=button))
    assert cli.main(["--store", str(path), "inspect", "--focused"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["element"]["name"] == "Submit"

    assert cli.main(["--store", str(path), "inspect", "--query", "Submit", "--role", "button"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["elements"][0]["automation_id"] == "btnSubmit"


def test_cli_replay_passes_dry_run(tmp_path, capsys, monkeypatch) -> None:
    path = tmp_path / "cli.json"
    MacroStore(path).save(
        UserMacro.new(
            "demo",
            steps=[MacroStep(step_index=1, action="click", x=10, y=20, post_delay_ms=0)],
        )
    )
    captured: dict[str, object] = {}

    class FakeReplayer:
        def __init__(self, *, store=None, ocr_fallback=True, image_fallback=True) -> None:
            captured["image_fallback_init"] = image_fallback

        def replay(self, macro, **kwargs):
            captured.update(kwargs)
            return ReplayResult(
                ok=True,
                status="completed",
                macro_id=macro.macro_id,
                macro_name=macro.name,
                steps_done=1,
                total_steps=1,
                reason="dry_run",
                dry_run=True,
                log=[],
            )

    monkeypatch.setattr(cli, "MacroReplayer", FakeReplayer)
    assert cli.main(["--store", str(path), "replay", "demo", "--dry-run"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert captured["dry_run"] is True
    assert captured["image_fallback_init"] is True


def test_sensitive_anchor_preserves_toggle_value_privacy_in_summary() -> None:
    # Sanity check: mask non-toggle values in diagnostics summaries via doctor/inspect helpers.
    el = make_element(role="edit", name="Note", automation_id="note", runtime_id="r:1", value="secret text")
    backend = FakeBackend([el], focused=el)
    report = doctor(MacroStore(), backend=backend)
    assert report["foreground"]["focused"]["value"] == ""
    # BBox import ensures this test file also covers dataclass serialization from v0.2
    assert BBox(1, 2, 3, 4).to_dict() == {"x": 1, "y": 2, "width": 3, "height": 4}
