"""PyInstaller entry point for UIAAnchor.exe.

Double-click (no arguments) opens the drag-and-drop GUI. CLI arguments are forwarded to the
normal CLI; ``--smoke-test OUTPUT.json`` runs a hidden self-check for packaged builds.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path


def _smoke_test(args: list[str]) -> int:
    out_path = ""
    try:
        idx = args.index("--smoke-test")
        if idx + 1 < len(args):
            out_path = args[idx + 1]
    except ValueError:
        pass
    from uia_anchor import __version__
    from uia_anchor.diagnostics import doctor
    from uia_anchor.storage import MacroStore

    report = doctor(MacroStore())
    report["exe"] = True
    report["version"] = __version__
    report["frozen"] = bool(getattr(sys, "frozen", False))
    if out_path:
        try:
            Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return 0 if report.get("ok") else 1


def main() -> int:
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    args = list(sys.argv[1:])
    if "--smoke-test" in args:
        return _smoke_test(args)
    if args:
        from uia_anchor.cli import main as cli_main

        return cli_main(args)
    from uia_anchor.gui import run_gui

    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
