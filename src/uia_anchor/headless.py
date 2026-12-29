"""Headless execution helpers, store lockfile, portable EXE builder, and Task Scheduler output."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from uia_anchor.codegen import macro_to_python_script
from uia_anchor.models import UserMacro


class StoreLockedError(RuntimeError):
    """Raised when another active headless replay already holds the store lock."""


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class StoreExecutionLock:
    """Exclusive per-store lock file with stale dead-PID recovery."""

    def __init__(self, store_path: str | os.PathLike[str], *, stale_after_s: float = 3600.0) -> None:
        base = Path(store_path).expanduser()
        self.path = base.with_suffix(base.suffix + ".run.lock")
        self.stale_after_s = max(10.0, float(stale_after_s))
        self._acquired = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._try_clear_stale():
                    continue
                holder = ""
                try:
                    holder = self.path.read_text(encoding="utf-8").strip()
                except Exception:
                    holder = "unknown"
                raise StoreLockedError(f"Macro store is locked by another replay ({self.path}): {holder}") from None
            else:
                try:
                    payload = json.dumps({"pid": os.getpid(), "started_at": time.time()})
                    os.write(fd, payload.encode("utf-8"))
                finally:
                    os.close(fd)
                self._acquired = True
                return
        raise StoreLockedError(f"Could not acquire lock: {self.path}")

    def _try_clear_stale(self) -> bool:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            pid = int(raw.get("pid") or 0)
            started_at = float(raw.get("started_at") or 0.0)
        except Exception:
            try:
                age = time.time() - self.path.stat().st_mtime
            except OSError:
                return True
            if age > 5.0:
                try:
                    self.path.unlink(missing_ok=True)
                    return True
                except OSError:
                    return False
            return False
        if pid > 0 and not _pid_is_alive(pid):
            try:
                self.path.unlink(missing_ok=True)
                return True
            except OSError:
                return False
        if started_at > 0 and (time.time() - started_at) > self.stale_after_s:
            try:
                self.path.unlink(missing_ok=True)
                return True
            except OSError:
                return False
        return False

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> StoreExecutionLock:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def write_jsonl_log(path: str | os.PathLike[str], payload: dict[str, Any]) -> Path:
    """Append a structured JSONL result record to ``path``."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"timestamp": time.time(), **payload}
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


def write_json_output(path: str | os.PathLike[str], payload: dict[str, Any]) -> Path:
    """Atomically write the replay JSON result to ``path``."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def pyinstaller_available() -> bool:
    try:
        return importlib.util.find_spec("PyInstaller") is not None
    except Exception:
        return False


def export_standalone_exe(
    macro: UserMacro,
    output_path: str | os.PathLike[str],
    *,
    on_ui_change: str = "relocate",
    adapt: bool = False,
    paste_text: bool = False,
    strict_window: bool = False,
    self_heal: bool = True,
    vlm_fallback: bool = False,
    idempotent_toggles: bool = False,
    idempotent_typing: bool = False,
    strict_ambiguity: bool = False,
    check_obstruction: bool = False,
    runner: Any = None,
) -> dict[str, Any]:
    """Bundle one macro into a standalone console executable using PyInstaller when installed."""
    if not pyinstaller_available():
        return {
            "ok": False,
            "error": "PyInstaller is not installed (install extra: pip install -e '.[packaging]')",
        }
    target = Path(output_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    exe_name = target.stem
    script_source = macro_to_python_script(
        macro,
        on_ui_change=on_ui_change,
        adapt=adapt,
        paste_text=paste_text,
        strict_window=strict_window,
        self_heal=self_heal,
        vlm_fallback=vlm_fallback,
        idempotent_toggles=idempotent_toggles,
        idempotent_typing=idempotent_typing,
        strict_ambiguity=strict_ambiguity,
        check_obstruction=check_obstruction,
    )
    exec_fn = runner or subprocess.run
    with tempfile.TemporaryDirectory(prefix="uia_anchor_exe_") as tmp_dir:
        tmp = Path(tmp_dir)
        entry_py = tmp / f"{exe_name}.py"
        entry_py.write_text(script_source, encoding="utf-8")
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--console",
            "--name",
            exe_name,
            "--exclude-module",
            "tkinter",
            "--distpath",
            str(target.parent),
            "--workpath",
            str(tmp / "work"),
            "--specpath",
            str(tmp / "spec"),
            str(entry_py),
        ]
        proc = exec_fn(cmd, capture_output=True, text=True, check=False)
        if getattr(proc, "returncode", 1) != 0:
            return {
                "ok": False,
                "error": f"PyInstaller failed with exit code {getattr(proc, 'returncode', 1)}",
                "stderr": str(getattr(proc, "stderr", "") or "")[-1000:],
            }
    return {
        "ok": True,
        "path": str(target),
        "macro_id": macro.macro_id,
        "macro_name": macro.name,
        "note": "Standalone console executable built without Tkinter.",
    }


def build_schtasks_command(
    task_name: str,
    executable_path: str,
    macro_name: str,
    *,
    schedule: str = "DAILY",
    start_time: str = "08:00",
    extra_args: str = "",
) -> str:
    """Return a ready-to-run Windows ``schtasks`` command string."""
    args_tail = f" {extra_args.strip()}" if extra_args.strip() else ""
    tr = f'\\"{executable_path}\\" replay \\"{macro_name}\\" --headless{args_tail}'
    return f'schtasks /Create /SC {schedule.upper()} /TN "{task_name}" /TR "{tr}" /ST {start_time} /F'


def build_scheduler_xml(
    task_name: str,
    executable_path: str,
    macro_name: str,
    *,
    start_boundary: str = "2026-01-01T08:00:00",
    extra_args: str = "--headless",
) -> str:
    """Generate a UTF-16-compatible Windows Task Scheduler XML definition."""
    full_args = f'replay "{macro_name}" {extra_args}'.strip()
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>UIAAnchor scheduled replay: {xml_escape(task_name)}</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{xml_escape(start_boundary)}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(executable_path)}</Command>
      <Arguments>{xml_escape(full_args)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def write_scheduler_bundle(
    output_dir: str | os.PathLike[str],
    macro_name: str,
    *,
    executable_path: str = "UIAAnchorCLI.exe",
    start_time: str = "08:00",
    schedule: str = "DAILY",
    extra_args: str = "",
) -> dict[str, Any]:
    """Write ``run_macro.cmd``, ``run_macro.ps1``, and ``scheduler.xml`` into ``output_dir``."""
    out = Path(output_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in macro_name).strip("_") or "macro"
    task_name = f"UIAAnchor {macro_name}"
    cmd_path = out / f"run_{safe_name}.cmd"
    ps1_path = out / f"run_{safe_name}.ps1"
    xml_path = out / f"schedule_{safe_name}.xml"
    tail = f" {extra_args.strip()}" if extra_args.strip() else ""
    cmd_path.write_text(
        f'@echo off\r\n"{executable_path}" replay "{macro_name}" --headless{tail}\r\nexit /b %ERRORLEVEL%\r\n',
        encoding="utf-8",
    )
    ps1_path.write_text(
        f'& "{executable_path}" replay "{macro_name}" --headless{tail}\nexit $LASTEXITCODE\n',
        encoding="utf-8",
    )
    xml_path.write_text(
        build_scheduler_xml(
            task_name,
            executable_path,
            macro_name,
            start_boundary=f"2026-01-01T{start_time}:00",
            extra_args=f"--headless{tail}",
        ),
        encoding="utf-8",
    )
    schtasks_cmd = build_schtasks_command(
        task_name,
        executable_path,
        macro_name,
        schedule=schedule,
        start_time=start_time,
        extra_args=extra_args,
    )
    return {
        "ok": True,
        "cmd": str(cmd_path),
        "ps1": str(ps1_path),
        "xml": str(xml_path),
        "schtasks_command": schtasks_cmd,
        "note": "Run Task Scheduler with the same elevation level as the target Windows application.",
    }
