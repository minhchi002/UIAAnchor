from __future__ import annotations

import json
from pathlib import Path

from uia_anchor import __version__
from uia_anchor.cli import main
from uia_anchor.models import MacroStep, UIAElementAnchor, UserMacro
from uia_anchor.storage import MacroStore


def _sample_macro(name: str = "demo") -> UserMacro:
    anchor = UIAElementAnchor(name="Save", role="button", automation_id="btnSave", runtime_id="r:1.1")
    return UserMacro.new(name, steps=[MacroStep(step_index=1, action="click", x=10, y=20, anchor=anchor)])


def test_store_save_list_show_delete_roundtrip(tmp_path) -> None:
    path = tmp_path / "macros.json"
    store = MacroStore(path)
    saved = store.save(_sample_macro("demo"))
    assert path.exists()
    assert store.get(saved.macro_id).name == "demo"
    assert store.get("demo").macro_id == saved.macro_id
    assert store.list()[0]["steps"] == 1
    assert store.delete("demo") is True
    assert store.get("demo") is None

    # Reload from disk sees persisted state.
    store2 = MacroStore(path)
    assert store2.get("demo") is None


def test_store_export_import_and_duplicate_safety(tmp_path) -> None:
    store = MacroStore(tmp_path / "a.json")
    macro = store.save(_sample_macro("exported"))
    exported = store.export_to(tmp_path / "export.json", identifier=macro.macro_id)
    raw = json.loads(exported.read_text(encoding="utf-8"))
    assert raw["name"] == "exported"

    target = MacroStore(tmp_path / "b.json")
    imported = target.import_from(exported)
    assert len(imported) == 1
    assert imported[0].macro_id == macro.macro_id

    # Importing the same file again without overwrite must not clobber the existing macro.
    again = target.import_from(exported)
    assert again[0].macro_id != macro.macro_id
    assert target.get(macro.macro_id) is not None


def test_cli_list_show_and_delete(tmp_path, capsys) -> None:
    path = tmp_path / "cli.json"
    store = MacroStore(path)
    macro = store.save(_sample_macro("cli-demo"))

    assert main(["--store", str(path), "list"]) == 0
    out = capsys.readouterr().out
    assert "cli-demo" in out

    assert main(["--store", str(path), "show", "cli-demo"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["macro_id"] == macro.macro_id
    assert shown["steps"][0]["action"] == "click"

    assert main(["--store", str(path), "delete", "cli-demo"]) == 0
    assert store.get("cli-demo") is None


def test_macro_step_roundtrip_preserves_zero_delay() -> None:
    step = MacroStep(step_index=1, action="click", x=0, y=0, post_delay_ms=0, wait_before_ms=0)
    restored = MacroStep.from_dict(step.to_dict())
    assert restored.post_delay_ms == 0
    assert restored.wait_before_ms == 0


def test_public_api_exports_recorder_and_replayer() -> None:
    import uia_anchor

    assert uia_anchor.MacroRecorder is not None
    assert uia_anchor.MacroReplayer is not None


def test_cli_record_no_hooks_with_duration_exits_cleanly(tmp_path, capsys) -> None:
    path = tmp_path / "record.json"
    code = main(["--store", str(path), "record", "smoke", "--no-hooks", "--duration", "0.05"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["steps"] == 0
    assert payload["saved"] is False


def test_cli_resume_without_paused_state_returns_nonzero(tmp_path, capsys) -> None:
    path = tmp_path / "empty.json"
    code = main(["--store", str(path), "resume"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["reason"] == "no_paused_replay"


def test_no_legacy_project_imports() -> None:
    root = Path(__file__).resolve().parents[1] / "src"
    forbidden = (
        bytes.fromhex("736b79646976655f6167656e74").decode(),
        bytes.fromhex("7761795f6169").decode(),
    )
    for file in root.rglob("*.py"):
        text = file.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{file} contains a forbidden import reference"


def test_package_version() -> None:
    assert __version__ == "0.8.0"
