"""Command line interface for UIAAnchor."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from uia_anchor import __version__
from uia_anchor.codegen import macro_to_python_script
from uia_anchor.diagnostics import _element_summary, doctor, inspect_focused, inspect_point, inspect_query
from uia_anchor.recorder import MacroRecorder, normalize_key_name
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore, StoreError
from uia_anchor.uia_backend import WindowsUIABackend
from uia_anchor.validation import validate_macro


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _parse_hotkey(value: str) -> tuple[str, ...]:
    text = (value or "").replace(" + ", "+").strip()
    return tuple(normalize_key_name(part.strip()) for part in text.split("+") if part.strip())


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uia-anchor",
        description="UIAAnchor — record once, replay reliably with real-time Windows UIA verification.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--store", default=None, help="Path to macros JSON store (default: ~/.uia_anchor/macros.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="Record a new macro from mouse/keyboard input")
    rec.add_argument("name", help="Macro name")
    rec.add_argument("-d", "--description", default="", help="Optional description")
    rec.add_argument("--no-hooks", action="store_true", help="Do not attach OS input hooks (integration/testing mode)")
    rec.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help="Stop automatically after N seconds (0 = wait for stop hotkey/Ctrl+C)",
    )
    rec.add_argument(
        "--stop-hotkey",
        default="ctrl+c",
        help="Stop shortcut during recording, e.g. ctrl+c or ctrl+alt+q (not recorded as a step)",
    )
    rec.add_argument("--no-timing", action="store_true", help="Do not record pauses between steps")
    rec.add_argument("--min-gap-ms", type=int, default=80, help="Ignore pauses shorter than this (default: 80)")
    rec.add_argument("--max-gap-ms", type=int, default=3000, help="Cap recorded pause at this value (default: 3000)")
    rec.add_argument("--no-ocr", action="store_true", help="Disable optional OCR text fallback while recording")
    rec.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback while recording")

    sub.add_parser("list", help="List saved macros")
    show = sub.add_parser("show", help="Show a saved macro")
    show.add_argument("name", help="Macro name or id")

    val = sub.add_parser("validate", help="Validate a saved macro definition")
    val.add_argument("name", help="Macro name or id")

    sub.add_parser("doctor", help="Check environment, dependencies, store and live UIA availability")

    insp = sub.add_parser("inspect", help="Read-only inspection of live Windows UIA controls")
    insp_group = insp.add_mutually_exclusive_group()
    insp_group.add_argument("--point", nargs=2, type=int, metavar=("X", "Y"), help="Probe the control at screen point X Y")
    insp_group.add_argument("--query", default=None, help="Search live UIA controls by text")
    insp_group.add_argument("--focused", action="store_true", help="Inspect the currently focused control (default)")
    insp.add_argument("--role", default="", help="Optional role filter for --query, e.g. button or edit")
    insp.add_argument("--limit", type=int, default=15, help="Max results for --query (default: 15)")

    rep = sub.add_parser("replay", help="Replay a saved macro with live UIA verification")
    rep.add_argument("name", help="Macro name or id")
    rep.add_argument(
        "--on-ui-change",
        choices=("relocate", "pause", "fail"),
        default="relocate",
        help="Behavior when a target moves or disappears (default: relocate)",
    )
    rep.add_argument("--drift-px", type=float, default=48.0, help="Drift threshold in pixels (default: 48)")
    rep.add_argument("--speed", type=float, default=1.0, help="Replay speed factor (default: 1.0)")
    rep.add_argument("--start-step", type=int, default=1, help="Start from this step index (default: 1)")
    rep.add_argument("--no-verify", action="store_true", help="Skip post-action verification")
    rep.add_argument("--dry-run", action="store_true", help="Resolve targets and print planned points without input")
    rep.add_argument("--no-ocr", action="store_true", help="Disable optional OCR text fallback")
    rep.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback")
    rep.add_argument("--adapt", action="store_true", help="Save relocated target metadata back into the macro")
    rep.add_argument(
        "--paste-text",
        action="store_true",
        help="Use Unicode clipboard paste for type_text steps (auto-falls back to typing in terminals)",
    )
    rep.add_argument(
        "--strict-window",
        action="store_true",
        help="Pause (or fail) if the foreground app differs from the recorded anchor app",
    )

    res = sub.add_parser("resume", help="Resume from the last automatic pause")
    res.add_argument("--dry-run", action="store_true", help="Resume in dry-run mode (plan only, no input)")
    res.add_argument("--no-ocr", action="store_true", help="Disable optional OCR text fallback")
    res.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback")
    res.add_argument("--adapt", action="store_true", help="Save relocated target metadata back into the macro")
    res.add_argument(
        "--paste-text",
        action="store_true",
        help="Use Unicode clipboard paste for type_text steps (auto-falls back to typing in terminals)",
    )
    res.add_argument(
        "--strict-window",
        action="store_true",
        help="Pause (or fail) if the foreground app differs from the recorded anchor app",
    )

    gui = sub.add_parser("gui", help="Open the drag-and-drop macro manager GUI")
    gui.add_argument("--no-ocr", action="store_true", help="Disable optional OCR text fallback")
    gui.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback")

    delete = sub.add_parser("delete", help="Delete a saved macro")
    delete.add_argument("name", help="Macro name or id")

    exp = sub.add_parser("export", help="Export macros to a JSON file")
    exp.add_argument("path", help="Destination file")
    exp.add_argument("--name", default=None, help="Export only this macro")

    exp_script = sub.add_parser("export-script", help="Export one macro as a standalone Python replay script")
    exp_script.add_argument("name", help="Macro name or id")
    exp_script.add_argument("path", help="Destination .py file")
    exp_script.add_argument(
        "--on-ui-change",
        choices=("relocate", "pause", "fail"),
        default="relocate",
        help="Policy embedded in the generated script (default: relocate)",
    )
    exp_script.add_argument("--no-adapt", action="store_true", help="Do not enable anchor adaptation in the script")
    exp_script.add_argument(
        "--paste-text",
        action="store_true",
        help="Enable Unicode clipboard paste for type_text steps in the generated script",
    )
    exp_script.add_argument(
        "--strict-window",
        action="store_true",
        help="Enable foreground app context verification in the generated script",
    )

    imp = sub.add_parser("import", help="Import macros from a JSON file")
    imp.add_argument("path", help="Source file")
    imp.add_argument("--overwrite", action="store_true", help="Overwrite existing macros with same id")
    return parser


def _cmd_record(args: argparse.Namespace, store: MacroStore) -> int:
    stop_keys = _parse_hotkey(args.stop_hotkey) or ("ctrl", "c")
    recorder = MacroRecorder(
        store=store,
        capture_hooks=not args.no_hooks,
        stop_hotkey=stop_keys,
        capture_timing=not args.no_timing,
        min_gap_ms=args.min_gap_ms,
        max_gap_ms=args.max_gap_ms,
        ocr_fallback=not args.no_ocr,
        image_fallback=not args.no_image,
    )
    recorder.start(args.name, description=args.description)
    stop_label = args.stop_hotkey or "Ctrl+C"
    print(
        f"Recording '{args.name}'. Perform your actions, then press {stop_label} (or Ctrl+C) to stop and save.",
        file=sys.stderr,
    )
    started = time.monotonic()
    try:
        while recorder.is_recording and not recorder.stop_requested:
            if args.duration and (time.monotonic() - started) >= max(0.0, args.duration):
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    try:
        summary = recorder.stop(save=True)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # Do not echo typed text; summary contains only metadata/steps.
    safe = {k: v for k, v in summary.items() if k != "macro"}
    safe["macro_id"] = (summary.get("macro") or {}).get("macro_id", "")
    _print_json(safe)
    return 0 if summary.get("steps") else 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    store = MacroStore(args.store)
    try:
        if args.command == "doctor":
            report = doctor(store)
            _print_json(report)
            return 0 if report.get("ok") else 1
        if args.command == "inspect":
            backend = WindowsUIABackend()
            if args.query is not None:
                elements = inspect_query(backend, args.query, role=args.role, limit=args.limit)
                payload: dict[str, Any] = {
                    "ok": True,
                    "query": args.query,
                    "role": args.role,
                    "count": len(elements),
                    "elements": [el.to_dict() for el in elements],
                }
            elif args.point is not None:
                element = inspect_point(backend, args.point[0], args.point[1])
                payload = {
                    "ok": element is not None,
                    "point": [args.point[0], args.point[1]],
                    "element": _element_summary(element),
                }
            else:
                element = inspect_focused(backend)
                payload = {"ok": element is not None, "element": _element_summary(element)}
            _print_json(payload)
            return 0 if payload.get("ok") else 1
        if args.command == "gui":
            from uia_anchor.gui import run_gui

            return run_gui(
                args.store,
                ocr_fallback=not args.no_ocr,
                image_fallback=not args.no_image,
            )
        if args.command == "validate":
            macro = store.require(args.name)
            issues = validate_macro(macro)
            _print_json(
                {
                    "ok": not issues,
                    "macro_id": macro.macro_id,
                    "name": macro.name,
                    "steps": len(macro.steps),
                    "issues": issues,
                }
            )
            return 0 if not issues else 1
        if args.command == "list":
            _print_json(store.list())
            return 0
        if args.command == "show":
            macro = store.require(args.name)
            _print_json(macro.to_dict())
            return 0
        if args.command == "record":
            return _cmd_record(args, store)
        if args.command == "delete":
            deleted = store.delete(args.name)
            _print_json({"ok": deleted, "deleted": args.name})
            return 0 if deleted else 1
        if args.command == "export":
            target = store.export_to(args.path, args.name)
            _print_json({"ok": True, "path": str(target)})
            return 0
        if args.command == "export-script":
            macro = store.require(args.name)
            script = macro_to_python_script(
                macro,
                on_ui_change=args.on_ui_change,
                adapt=not args.no_adapt,
                paste_text=bool(args.paste_text),
                strict_window=bool(args.strict_window),
            )
            target = Path(args.path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(script, encoding="utf-8")
            _print_json(
                {
                    "ok": True,
                    "path": str(target),
                    "macro_id": macro.macro_id,
                    "macro_name": macro.name,
                }
            )
            return 0
        if args.command == "import":
            imported = store.import_from(args.path, overwrite=args.overwrite)
            _print_json({"ok": True, "imported": [m.summary_dict() for m in imported]})
            return 0
        if args.command == "replay":
            macro = store.require(args.name)
            replayer = MacroReplayer(
                store=store,
                ocr_fallback=not args.no_ocr,
                image_fallback=not args.no_image,
            )
            result = replayer.replay(
                macro,
                on_ui_change=args.on_ui_change,
                drift_pause_threshold_px=args.drift_px,
                speed=args.speed,
                start_from_step=args.start_step,
                verify_post_actions=not args.no_verify,
                dry_run=bool(args.dry_run),
                adapt=bool(args.adapt),
                paste_text=bool(args.paste_text),
                strict_window=bool(args.strict_window),
            )
            _print_json(result.to_dict())
            return 0 if result.ok else (2 if result.status == "paused" else 1)
        if args.command == "resume":
            replayer = MacroReplayer(
                store=store,
                ocr_fallback=not args.no_ocr,
                image_fallback=not args.no_image,
            )
            overrides: dict[str, Any] = {}
            if getattr(args, "dry_run", False):
                overrides["dry_run"] = True
            if getattr(args, "adapt", False):
                overrides["adapt"] = True
            if getattr(args, "paste_text", False):
                overrides["paste_text"] = True
            if getattr(args, "strict_window", False):
                overrides["strict_window"] = True
            result = replayer.resume_paused_replay(**overrides)
            _print_json(result.to_dict())
            return 0 if result.ok else (2 if result.status == "paused" else 1)
    except StoreError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    parser.print_help()
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
