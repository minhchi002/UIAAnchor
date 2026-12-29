"""Command line interface for UIAAnchor (GUI-free unless ``gui`` is invoked)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from uia_anchor import __version__
from uia_anchor.codegen import macro_to_python_script
from uia_anchor.data_table import TableError, load_table
from uia_anchor.diagnostics import _element_summary, doctor, inspect_focused, inspect_point, inspect_query
from uia_anchor.gui_logic import parse_step_path_label
from uia_anchor.headless import (
    StoreExecutionLock,
    StoreLockedError,
    export_standalone_exe,
    write_json_output,
    write_jsonl_log,
    write_scheduler_bundle,
)
from uia_anchor.recorder import MacroRecorder, normalize_key_name
from uia_anchor.rehearsal import explain_step_target, rehearse_macro
from uia_anchor.replayer import MacroReplayer
from uia_anchor.storage import MacroStore, StoreError
from uia_anchor.uia_backend import WindowsUIABackend
from uia_anchor.validation import validate_macro
from uia_anchor.variables import parse_cli_vars
from uia_anchor.vlm_backend import VLMConfig, get_default_vlm_backend


def _print_json(data: Any, *, quiet: bool = False) -> None:
    if not quiet:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def _parse_hotkey(value: str) -> tuple[str, ...]:
    text = (value or "").replace(" + ", "+").strip()
    return tuple(normalize_key_name(part.strip()) for part in text.split("+") if part.strip())


def _add_vlm_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--vlm", action="store_true", help="Enable optional offline local VLM fallback")
    group.add_argument("--no-vlm", action="store_true", help="Disable offline local VLM fallback")
    parser.add_argument(
        "--vlm-backend",
        choices=("auto", "omniparser", "florence2", "qwen_vl", "llama_cpp", "onnx"),
        default=None,
        help="Offline VLM backend adapter (default: auto)",
    )
    parser.add_argument("--vlm-model", default=None, help="Local filesystem path to VLM model weights (no URLs)")
    parser.add_argument(
        "--vlm-device",
        choices=("auto", "cpu", "cuda", "dml"),
        default=None,
        help="Execution device for local VLM (default: auto)",
    )
    parser.add_argument("--vlm-min-confidence", type=float, default=None, help="Minimum VLM confidence (0.0-1.0)")
    parser.add_argument("--vlm-timeout-ms", type=int, default=None, help="Timeout for local VLM inference in ms")


def _add_headless_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--headless", action="store_true", help="Run in headless/background mode without GUI state")
    parser.add_argument("--quiet", action="store_true", help="Suppress JSON stdout output")
    parser.add_argument("--log-file", default=None, help="Append JSONL replay logs to this file")
    parser.add_argument("--json-output", default=None, help="Write final replay result JSON atomically to this file")
    parser.add_argument("--no-lock", action="store_true", help="Do not acquire per-store run lock file")


def _build_vlm_config(args: argparse.Namespace) -> VLMConfig | None:
    overrides: dict[str, Any] = {}
    if getattr(args, "vlm", False):
        overrides["enabled"] = True
    elif getattr(args, "no_vlm", False):
        overrides["enabled"] = False
    if getattr(args, "vlm_backend", None) is not None:
        overrides["backend"] = args.vlm_backend
    if getattr(args, "vlm_model", None) is not None:
        overrides["model_path"] = args.vlm_model
    if getattr(args, "vlm_device", None) is not None:
        overrides["device"] = args.vlm_device
    if getattr(args, "vlm_min_confidence", None) is not None:
        overrides["min_confidence"] = args.vlm_min_confidence
    if getattr(args, "vlm_timeout_ms", None) is not None:
        overrides["timeout_ms"] = args.vlm_timeout_ms
    if not overrides:
        return None
    return VLMConfig.from_env(**overrides)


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
    rep.add_argument(
        "--idempotent-toggles",
        action="store_true",
        help="Skip clicking toggle buttons that already match expected_toggle_after",
    )
    rep.add_argument(
        "--idempotent-typing",
        action="store_true",
        help="Skip typing when the target input already contains the exact text",
    )
    rep.add_argument(
        "--strict-ambiguity",
        action="store_true",
        help="Pause (or fail) when two live UIA controls tie closely on score",
    )
    rep.add_argument(
        "--check-obstruction",
        action="store_true",
        help="Pause (or fail) if a foreign top-level window covers the target click point",
    )
    heal_grp = rep.add_mutually_exclusive_group()
    heal_grp.add_argument("--self-heal", action="store_true", help="Auto-heal UIA anchors after fallback match (default)")
    heal_grp.add_argument("--no-self-heal", action="store_true", help="Disable locator self-healing")
    rep.add_argument("--vars", action="append", default=[], metavar="KEY=VALUE", help="Initial variable (repeatable)")
    rep.add_argument("--data-file", default="", help="Optional CSV or XLSX file loaded into variable 'rows'")
    rep.add_argument("--sheet", default="", help="Excel sheet name for --data-file")
    rep.add_argument("--row-range", default="", help="Optional 1-based inclusive row range, e.g. 2-10")
    rep.add_argument("--max-iterations", type=int, default=None, help="Global cap for loop iterations")
    _add_vlm_args(rep)
    _add_headless_args(rep)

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
    res.add_argument(
        "--idempotent-toggles",
        action="store_true",
        help="Skip clicking toggle buttons that already match expected_toggle_after",
    )
    res.add_argument(
        "--idempotent-typing",
        action="store_true",
        help="Skip typing when the target input already contains the exact text",
    )
    res.add_argument(
        "--strict-ambiguity",
        action="store_true",
        help="Pause (or fail) when two live UIA controls tie closely on score",
    )
    res.add_argument(
        "--allow-modified",
        action="store_true",
        help="Allow resuming even if the macro changed after it paused",
    )
    res.add_argument(
        "--retry-inflight",
        action="store_true",
        help="Force retrying a step that was interrupted mid-dispatch with unknown result",
    )
    res.add_argument(
        "--check-obstruction",
        action="store_true",
        help="Pause (or fail) if a foreign top-level window covers the target click point",
    )
    res_heal = res.add_mutually_exclusive_group()
    res_heal.add_argument("--self-heal", action="store_true", help="Enable locator self-healing")
    res_heal.add_argument("--no-self-heal", action="store_true", help="Disable locator self-healing")
    _add_vlm_args(res)
    _add_headless_args(res)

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
    exp_script.add_argument("--no-self-heal", action="store_true", help="Disable locator self-healing in script")
    exp_script.add_argument("--vlm", action="store_true", help="Enable offline VLM fallback in script")
    exp_script.add_argument("--idempotent-toggles", action="store_true", help="Skip already-satisfied toggles in script")
    exp_script.add_argument("--idempotent-typing", action="store_true", help="Skip typing already-present text in script")
    exp_script.add_argument("--strict-ambiguity", action="store_true", help="Pause/fail on closely tied targets in script")
    exp_script.add_argument("--check-obstruction", action="store_true", help="Check top-level window obstruction in script")
    _add_headless_args(exp_script)

    reh = sub.add_parser("rehearse", help="Read-only pre-flight check of every step against live UIA")
    reh.add_argument("name", help="Macro name or id")
    reh.add_argument("--drift-px", type=float, default=48.0, help="Drift threshold in pixels (default: 48)")
    reh.add_argument("--strict-window", action="store_true", help="Flag foreground app mismatches")
    reh.add_argument("--idempotent-toggles", action="store_true", help="Check already-satisfied toggle state")
    reh.add_argument("--idempotent-typing", action="store_true", help="Check already-present text values")
    reh.add_argument("--no-obstruction", action="store_true", help="Skip foreign window obstruction checks")
    reh.add_argument("--no-ocr", action="store_true", help="Disable optional OCR fallback during rehearsal")
    reh.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback during rehearsal")
    reh.add_argument("--vars", action="append", default=[], metavar="KEY=VALUE", help="Preview variable (repeatable)")
    reh.add_argument("--data-file", default="", help="Optional CSV or XLSX file loaded for template preview")
    reh.add_argument("--sheet", default="", help="Excel sheet name for --data-file")
    reh.add_argument("--row-range", default="", help="Optional 1-based inclusive row range, e.g. 1-5")
    _add_vlm_args(reh)

    expl = sub.add_parser("explain", help="Read-only target resolution and score breakdown for one step")
    expl.add_argument("name", help="Macro name or id")
    expl.add_argument("--step", type=int, default=1, help="1-based step index (default: 1)")
    expl.add_argument("--path", dest="step_path", default="", help="Hierarchical path label (e.g. 2.then[1], 3.body[1])")
    expl.add_argument("--drift-px", type=float, default=48.0, help="Drift threshold in pixels (default: 48)")
    expl.add_argument("--no-ocr", action="store_true", help="Disable optional OCR fallback")
    expl.add_argument("--no-image", action="store_true", help="Disable optional image-template fallback")
    expl.add_argument("--vars", action="append", default=[], metavar="KEY=VALUE", help="Preview variable (repeatable)")
    expl.add_argument("--data-file", default="", help="Optional CSV or XLSX file loaded for template preview")
    expl.add_argument("--sheet", default="", help="Excel sheet name for --data-file")
    expl.add_argument("--row-range", default="", help="Optional 1-based inclusive row range, e.g. 1-5")
    _add_vlm_args(expl)

    vers = sub.add_parser("versions", help="List saved revision snapshots for a macro")
    vers.add_argument("name", help="Macro name or id")

    diff_p = sub.add_parser("diff", help="Diff two saved macro versions (or a version against current)")
    diff_p.add_argument("name", help="Macro name or id")
    diff_p.add_argument("--from", dest="from_version", type=int, required=True, help="Source version id")
    diff_p.add_argument("--to", dest="to_version", type=int, default=None, help="Target version id (default: current)")

    rb = sub.add_parser("rollback", help="Restore a macro to a previous saved version")
    rb.add_argument("name", help="Macro name or id")
    rb.add_argument("--version", dest="version_id", type=int, required=True, help="Version id to restore")

    exp_exe = sub.add_parser("export-exe", help="Bundle one macro into a standalone console EXE (requires PyInstaller)")
    exp_exe.add_argument("name", help="Macro name or id")
    exp_exe.add_argument("path", help="Destination .exe file")
    exp_exe.add_argument("--on-ui-change", choices=("relocate", "pause", "fail"), default="relocate")
    exp_exe.add_argument("--no-adapt", action="store_true")
    exp_exe.add_argument("--paste-text", action="store_true")
    exp_exe.add_argument("--strict-window", action="store_true")
    exp_exe.add_argument("--no-self-heal", action="store_true")
    exp_exe.add_argument("--vlm", action="store_true")
    exp_exe.add_argument("--idempotent-toggles", action="store_true")
    exp_exe.add_argument("--idempotent-typing", action="store_true")
    exp_exe.add_argument("--strict-ambiguity", action="store_true")
    exp_exe.add_argument("--check-obstruction", action="store_true")

    sched = sub.add_parser("export-schedule", help="Write Windows Task Scheduler XML and wrapper scripts")
    sched.add_argument("name", help="Macro name or id")
    sched.add_argument("output_dir", help="Directory for .cmd, .ps1, and .xml outputs")
    sched.add_argument("--exe", default="UIAAnchorCLI.exe", help="Executable path for scheduled command")
    sched.add_argument("--start-time", default="08:00", help="Daily start time HH:MM (default: 08:00)")
    sched.add_argument("--schedule", default="DAILY", help="schtasks schedule type (default: DAILY)")
    sched.add_argument("--extra-args", default="", help="Extra CLI arguments appended after --headless")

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


def _finalize_replay_output(payload: dict[str, Any], args: argparse.Namespace) -> None:
    if getattr(args, "log_file", None):
        write_jsonl_log(args.log_file, payload)
    if getattr(args, "json_output", None):
        write_json_output(args.json_output, payload)
    _print_json(payload, quiet=bool(getattr(args, "quiet", False)))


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
                self_heal=not args.no_self_heal,
                vlm_fallback=bool(args.vlm),
                idempotent_toggles=bool(args.idempotent_toggles),
                idempotent_typing=bool(args.idempotent_typing),
                strict_ambiguity=bool(args.strict_ambiguity),
                check_obstruction=bool(args.check_obstruction),
            )
            target = Path(args.path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(script, encoding="utf-8")
            out_payload = {
                "ok": True,
                "path": str(target),
                "macro_id": macro.macro_id,
                "macro_name": macro.name,
            }
            _finalize_replay_output(out_payload, args)
            return 0
        if args.command == "export-exe":
            macro = store.require(args.name)
            res = export_standalone_exe(
                macro,
                args.path,
                on_ui_change=args.on_ui_change,
                adapt=not args.no_adapt,
                paste_text=bool(args.paste_text),
                strict_window=bool(args.strict_window),
                self_heal=not args.no_self_heal,
                vlm_fallback=bool(args.vlm),
                idempotent_toggles=bool(args.idempotent_toggles),
                idempotent_typing=bool(args.idempotent_typing),
                strict_ambiguity=bool(args.strict_ambiguity),
                check_obstruction=bool(args.check_obstruction),
            )
            _print_json(res)
            return 0 if res.get("ok") else 1
        if args.command == "export-schedule":
            macro = store.require(args.name)
            bundle = write_scheduler_bundle(
                args.output_dir,
                macro.name,
                executable_path=args.exe,
                start_time=args.start_time,
                schedule=args.schedule,
                extra_args=args.extra_args,
            )
            _print_json(bundle)
            return 0
        if args.command == "rehearse":
            macro = store.require(args.name)
            backend = WindowsUIABackend()
            vlm_cfg = _build_vlm_config(args)
            preview_vars = parse_cli_vars(args.vars)
            if args.data_file:
                try:
                    loaded_rows = load_table(args.data_file, sheet=args.sheet, row_range=args.row_range)
                except TableError as exc:
                    print(json.dumps({"ok": False, "error": f"table_error: {exc}"}, ensure_ascii=False), file=sys.stderr)
                    return 1
                preview_vars["rows"] = loaded_rows
                if loaded_rows and "row" not in preview_vars:
                    preview_vars["row"] = loaded_rows[0]
            ocr_be = None
            img_be = None
            vlm_be = None
            if not args.no_ocr:
                try:
                    from uia_anchor.ocr_backend import get_default_ocr_backend

                    ocr_be = get_default_ocr_backend()
                except Exception:
                    ocr_be = None
            if not args.no_image:
                try:
                    from uia_anchor.vision_backend import get_default_visual_backend

                    img_be = get_default_visual_backend()
                except Exception:
                    img_be = None
            vlm_on = bool(vlm_cfg.enabled) if vlm_cfg is not None else False
            if vlm_on:
                try:
                    vlm_be = get_default_vlm_backend(vlm_cfg)
                except Exception:
                    vlm_be = None
            report = rehearse_macro(
                macro,
                backend=backend,
                drift_pause_threshold_px=args.drift_px,
                strict_window=bool(args.strict_window),
                idempotent_toggles=bool(args.idempotent_toggles),
                idempotent_typing=bool(args.idempotent_typing),
                check_obstruction=not args.no_obstruction,
                ocr_backend=ocr_be,
                image_backend=img_be,
                vlm_backend=vlm_be,
                vlm_enabled=vlm_on,
                vlm_min_confidence=vlm_cfg.min_confidence if vlm_cfg is not None else 0.55,
                variables=preview_vars or None,
            )
            _print_json(report)
            return 0 if report.get("ok") else 1
        if args.command == "explain":
            macro = store.require(args.name)
            path_spec = (args.step_path or "").strip() or str(int(args.step))
            target_step, norm_path = parse_step_path_label(macro, path_spec)
            if target_step is None:
                print(json.dumps({"ok": False, "error": f"Step/path out of range: {path_spec}"}, ensure_ascii=False), file=sys.stderr)
                return 1
            backend = WindowsUIABackend()
            vlm_cfg = _build_vlm_config(args)
            preview_vars = parse_cli_vars(args.vars)
            if args.data_file:
                try:
                    loaded_rows = load_table(args.data_file, sheet=args.sheet, row_range=args.row_range)
                except TableError as exc:
                    print(json.dumps({"ok": False, "error": f"table_error: {exc}"}, ensure_ascii=False), file=sys.stderr)
                    return 1
                preview_vars["rows"] = loaded_rows
                if loaded_rows and "row" not in preview_vars:
                    preview_vars["row"] = loaded_rows[0]
            ocr_be = None
            img_be = None
            vlm_be = None
            if not args.no_ocr:
                try:
                    from uia_anchor.ocr_backend import get_default_ocr_backend

                    ocr_be = get_default_ocr_backend()
                except Exception:
                    ocr_be = None
            if not args.no_image:
                try:
                    from uia_anchor.vision_backend import get_default_visual_backend

                    img_be = get_default_visual_backend()
                except Exception:
                    img_be = None
            vlm_on = bool(vlm_cfg.enabled) if vlm_cfg is not None else False
            if vlm_on:
                try:
                    vlm_be = get_default_vlm_backend(vlm_cfg)
                except Exception:
                    vlm_be = None
            report = explain_step_target(
                backend,
                target_step,
                drift_pause_threshold_px=args.drift_px,
                ocr_backend=ocr_be,
                image_backend=img_be,
                vlm_backend=vlm_be,
                vlm_enabled=vlm_on,
                vlm_min_confidence=vlm_cfg.min_confidence if vlm_cfg is not None else 0.55,
                variables=preview_vars or None,
                step_path=norm_path,
            )
            _print_json(report)
            return 0 if report.get("status") in ("ready", "fallback_ready", "already_satisfied", "control_flow") else 1
        if args.command == "versions":
            macro = store.require(args.name)
            _print_json(
                {
                    "ok": True,
                    "macro_id": macro.macro_id,
                    "name": macro.name,
                    "versions": store.list_versions(macro.macro_id),
                }
            )
            return 0
        if args.command == "diff":
            diff_res = store.diff_versions(args.name, args.from_version, args.to_version)
            _print_json({"ok": True, **diff_res})
            return 0
        if args.command == "rollback":
            restored = store.rollback_version(args.name, args.version_id)
            _print_json({"ok": True, "restored_version": args.version_id, "macro": restored.summary_dict()})
            return 0
        if args.command == "import":
            imported = store.import_from(args.path, overwrite=args.overwrite)
            _print_json({"ok": True, "imported": [m.summary_dict() for m in imported]})
            return 0
        if args.command == "replay":
            macro = store.require(args.name)
            vlm_cfg = _build_vlm_config(args)
            variables = parse_cli_vars(args.vars)
            self_heal = not bool(args.no_self_heal)
            replayer_kwargs: dict[str, Any] = {
                "store": store,
                "ocr_fallback": not args.no_ocr,
                "image_fallback": not args.no_image,
            }
            if vlm_cfg is not None:
                replayer_kwargs["vlm_fallback"] = bool(vlm_cfg.enabled)
                replayer_kwargs["vlm_config"] = vlm_cfg
            replay_kwargs: dict[str, Any] = {
                "on_ui_change": args.on_ui_change,
                "drift_pause_threshold_px": args.drift_px,
                "speed": args.speed,
                "start_from_step": args.start_step,
                "verify_post_actions": not args.no_verify,
                "dry_run": bool(args.dry_run),
                "adapt": bool(args.adapt),
                "paste_text": bool(args.paste_text),
                "strict_window": bool(args.strict_window),
            }
            if args.idempotent_toggles:
                replay_kwargs["idempotent_toggles"] = True
            if args.idempotent_typing:
                replay_kwargs["idempotent_typing"] = True
            if args.strict_ambiguity:
                replay_kwargs["strict_ambiguity"] = True
            if args.check_obstruction:
                replay_kwargs["check_obstruction"] = True
            if not self_heal:
                replay_kwargs["self_heal"] = False
            if vlm_cfg is not None:
                replay_kwargs["vlm_fallback"] = bool(vlm_cfg.enabled)
            if variables:
                replay_kwargs["variables"] = variables
            if args.data_file:
                replay_kwargs["data_file"] = args.data_file
            if args.sheet:
                replay_kwargs["data_sheet"] = args.sheet
            if args.row_range:
                replay_kwargs["row_range"] = args.row_range
            if args.max_iterations is not None:
                replay_kwargs["max_iterations"] = args.max_iterations

            lock = StoreExecutionLock(store.path) if (args.headless and not args.no_lock) else None
            if lock is not None:
                with lock:
                    replayer = MacroReplayer(**replayer_kwargs)
                    result = replayer.replay(macro, **replay_kwargs)
            else:
                replayer = MacroReplayer(**replayer_kwargs)
                result = replayer.replay(macro, **replay_kwargs)
            _finalize_replay_output(result.to_dict(), args)
            return 0 if result.ok else (2 if result.status == "paused" else 1)
        if args.command == "resume":
            vlm_cfg = _build_vlm_config(args)
            replayer_kwargs = {
                "store": store,
                "ocr_fallback": not args.no_ocr,
                "image_fallback": not args.no_image,
            }
            if vlm_cfg is not None:
                replayer_kwargs["vlm_fallback"] = bool(vlm_cfg.enabled)
                replayer_kwargs["vlm_config"] = vlm_cfg
            overrides: dict[str, Any] = {}
            if getattr(args, "dry_run", False):
                overrides["dry_run"] = True
            if getattr(args, "adapt", False):
                overrides["adapt"] = True
            if getattr(args, "paste_text", False):
                overrides["paste_text"] = True
            if getattr(args, "strict_window", False):
                overrides["strict_window"] = True
            if getattr(args, "idempotent_toggles", False):
                overrides["idempotent_toggles"] = True
            if getattr(args, "idempotent_typing", False):
                overrides["idempotent_typing"] = True
            if getattr(args, "strict_ambiguity", False):
                overrides["strict_ambiguity"] = True
            if getattr(args, "allow_modified", False):
                overrides["allow_modified_macro"] = True
            if getattr(args, "retry_inflight", False):
                overrides["force_retry_inflight"] = True
            if getattr(args, "check_obstruction", False):
                overrides["check_obstruction"] = True
            if getattr(args, "no_self_heal", False):
                overrides["self_heal"] = False
            elif getattr(args, "self_heal", False):
                overrides["self_heal"] = True
            if vlm_cfg is not None:
                overrides["vlm_fallback"] = bool(vlm_cfg.enabled)
            lock = StoreExecutionLock(store.path) if (args.headless and not args.no_lock) else None
            if lock is not None:
                with lock:
                    replayer = MacroReplayer(**replayer_kwargs)
                    result = replayer.resume_paused_replay(**overrides)
            else:
                replayer = MacroReplayer(**replayer_kwargs)
                result = replayer.resume_paused_replay(**overrides)
            _finalize_replay_output(result.to_dict(), args)
            return 0 if result.ok else (2 if result.status == "paused" else 1)
    except (StoreError, StoreLockedError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    parser.print_help()
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
