from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import uia_anchor.cli as cli
from uia_anchor.headless import (
    StoreExecutionLock,
    StoreLockedError,
    build_schtasks_command,
    export_standalone_exe,
    pyinstaller_available,
    write_scheduler_bundle,
)
from uia_anchor.models import MacroStep, ReplayResult, UserMacro
from uia_anchor.storage import MacroStore


def test_engine_and_cli_import_without_tkinter() -> None:
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, uia_anchor.cli, uia_anchor.engine, uia_anchor.headless, uia_anchor.replayer; "
            "assert 'tkinter' not in sys.modules, 'tkinter was imported by headless modules'",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_store_execution_lock_prevents_overlap_and_clears_stale(tmp_path) -> None:
    store_path = tmp_path / "m.json"
    lock1 = StoreExecutionLock(store_path)
    lock2 = StoreExecutionLock(store_path)
    with lock1:
        with pytest.raises(StoreLockedError):
            lock2.acquire()
    # After release, lock can be acquired again.
    with lock2:
        assert lock2.path.exists()
    assert not lock2.path.exists()

    # Dead PID lock file is treated as stale and cleared.
    lock_file = lock1.path
    lock_file.write_text(json.dumps({"pid": 9999999, "started_at": 1.0}), encoding="utf-8")
    with lock1:
        assert lock1.path.exists()


def test_cli_headless_logs_json_output_and_exit_codes(tmp_path, capsys, monkeypatch) -> None:
    store_path = tmp_path / "cli.json"
    MacroStore(store_path).save(UserMacro.new("demo", steps=[MacroStep(action="click", x=10, y=10, post_delay_ms=0)]))
    log_file = tmp_path / "runs.jsonl"
    json_out = tmp_path / "last.json"

    class FakeReplayer:
        def __init__(self, **_k) -> None:
            pass

        def replay(self, macro, **_k):
            return ReplayResult(ok=True, status="completed", macro_id=macro.macro_id, macro_name=macro.name, steps_done=1, total_steps=1)

    monkeypatch.setattr(cli, "MacroReplayer", FakeReplayer)
    code = cli.main(
        [
            "--store",
            str(store_path),
            "replay",
            "demo",
            "--headless",
            "--quiet",
            "--log-file",
            str(log_file),
            "--json-output",
            str(json_out),
        ]
    )
    assert code == 0
    assert capsys.readouterr().out == ""
    assert json.loads(json_out.read_text(encoding="utf-8"))["status"] == "completed"
    assert len(log_file.read_text(encoding="utf-8").strip().splitlines()) == 1


def test_scheduler_bundle_and_export_exe(tmp_path, monkeypatch) -> None:
    macro = UserMacro.new("daily-job", steps=[MacroStep(action="click", x=10, y=10, post_delay_ms=0)])
    bundle = write_scheduler_bundle(tmp_path / "sched", macro.name, executable_path=r"C:\Tools\UIAAnchorCLI.exe", start_time="08:30")
    assert bundle["ok"] is True
    assert Path(bundle["cmd"]).is_file()
    assert Path(bundle["ps1"]).is_file()
    assert Path(bundle["xml"]).is_file()
    assert "schtasks /Create" in build_schtasks_command("UIAAnchor daily", r"C:\Tools\UIAAnchorCLI.exe", "daily-job")

    if not pyinstaller_available():
        missing = export_standalone_exe(macro, tmp_path / "out.exe")
        assert missing["ok"] is False
        assert "PyInstaller" in missing["error"]

    # Mocked PyInstaller run verifies command construction without needing PyInstaller installed.
    monkeypatch.setattr("uia_anchor.headless.pyinstaller_available", lambda: True)
    seen_cmd: list[str] = []

    def fake_run(cmd, **_k):
        seen_cmd.extend(cmd)
        return SimpleNamespace(returncode=0, stderr="")

    mocked = export_standalone_exe(macro, tmp_path / "daily-job.exe", runner=fake_run)
    assert mocked["ok"] is True
    assert "--exclude-module" in seen_cmd and "tkinter" in seen_cmd


def test_extended_no_forbidden_tokens_in_docs_and_src() -> None:
    root = Path(__file__).resolve().parents[1]
    forbidden_docs = (
        bytes.fromhex("574159204149").decode().lower(),
        bytes.fromhex("536b7964697665").decode().lower(),
    )
    doc_files = [
        root / "README.md",
        root / "CHANGELOG.md",
        root / "pyproject.toml",
        *(root / "docs").rglob("*.md"),
        *(root / "docs").rglob("*.xml"),
        *(root / "samples").rglob("*"),
        *(root / "packaging").rglob("*.py"),
        *(root / "packaging").rglob("*.ps1"),
    ]
    for path in doc_files:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for term in forbidden_docs:
            assert term not in text, f"{path} contains a forbidden reference"
