"""PyInstaller headless/console entry point for UIAAnchorCLI.exe (no Tkinter)."""

from __future__ import annotations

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
    report["headless_cli"] = True
    report["tkinter_loaded"] = "tkinter" in sys.modules
    report["version"] = __version__
    report["frozen"] = bool(getattr(sys, "frozen", False))
    if out_path:
        try:
            Path(out_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return 0 if (report.get("ok") and not report["tkinter_loaded"]) else 1


def main() -> int:
    args = list(sys.argv[1:])
    if "--smoke-test" in args:
        return _smoke_test(args)
    from uia_anchor.cli import main as cli_main

    return cli_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
