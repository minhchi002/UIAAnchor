# Changelog

## 0.5.1 — 2026-12-28

### Fixed / Improved
- `apply_step_edits` now validates all edited fields before mutating a step, so invalid input cannot leave a partially edited step.
- Malformed `image_offset` values in loaded macro JSON are ignored safely instead of raising.
- Added regression tests for atomic step editing and malformed image offset loading (76 tests total).

## 0.5.0 — 2026-12-28

### Added
- Adaptive replay (`adapt=True` / `--adapt`): after a successful step, updates the stored anchor with live UIA metadata (bbox, name, role, automation_id, runtime_id, class/control type), OCR bbox, or matched image-template bbox, saves the macro, and logs `anchor_adapted`.
- `export-script NAME PATH` CLI command and **Export .py** GUI button: generate a standalone Python replay script embedding macro JSON, `on_ui_change`, and `adapt`.
- GUI upgrades: macro search/filter, duplicate macro, edit step dialog (double-click a step), undo/redo history (`Ctrl+Z` / `Ctrl+Y`), and an **Adapt anchors after replay** checkbox.
- `apply_step_edits`, `duplicate_macro`, `EditHistory`, and `filter_macro_summaries` helpers in `gui_logic.py`.

### Tests
- Added 6 tests for adaptive UIA/OCR/image anchors, code generation, and GUI edit/history/filter logic (75 total).

## 0.4.0 — 2026-12-28

### Added
- Optional offline image-template fallback (`[image]` extra: Pillow + numpy): click recording stores a small grayscale PNG template and offset (`anchor.image_template`, `anchor.image_bbox`, `anchor.image_offset`).
- Replay fallback chain: UIA → offline OCR text → offline image-template matching (numpy FFT normalized cross-correlation, min score 0.82, search radius 600 px), with `image_fallback_used` log events and offset-aware click points.
- `--no-image` option for `record`, `replay`, `resume`, and `gui`.
- `doctor` now reports optional image-template backend availability (`image`).
- `[vision]` extra to install both OCR (`winocr`) and image (`numpy` + Pillow) fallbacks together.
- GUI step rows show `[IMG]` markers for steps with image templates.

### Tests
- Added 7 tests for image-template capture/replay/offset/disable/priority and FFT matching math (69 total).

## 0.3.1 — 2026-12-28

### Fixed / Improved
- GUI worker threads never call Tkinter APIs directly; replay/resume results are delivered through a thread-safe queue drained on the Tk main thread.
- GUI background polling stops cleanly when the window closes.
- OCR `find_text_near` ignores distant text outside a 64 px radius so click anchors do not capture unrelated labels.
- README documents `ocr_backend` injection for tests/integrations.

## 0.3.0 — 2026-12-28

### Added
- Drag-and-drop Tkinter macro manager GUI (`uia-anchor gui`): browse macros, drag step rows to reorder (auto-saved on drop), move/duplicate/delete steps, validate, record, dry-run, replay, resume, and import/export JSON.
- Optional offline OCR/image fallback via the `[ocr]` extra (`Pillow` + `winocr`): click recording stores nearby `ocr_text` / `ocr_bbox`, and replay re-locates missing UIA targets by matching OCR text on a local screenshot crop (`ocr_fallback_used` log event).
- `--no-ocr` option for `record`, `replay`, `resume`, and `gui`.
- `doctor` now reports optional OCR availability.
- Pure `gui_logic.py` module for testable drag/reorder/duplicate/delete step operations.

### Security and privacy
- Removed all references to third-party AI projects from documentation.
- Runtime has no AI provider integration, no API keys/credentials, no telemetry, and no network calls; OCR runs fully offline using Windows OCR.
- `.gitignore` excludes `.env` files and key files; a regression test guards forbidden runtime tokens and credential patterns.

## 0.2.0 — 2026-12-28

### Added
- `doctor`: checks Python/Windows environment, admin status, DPI awareness, dependencies (`uiautomation`, `pynput`), macro store, paused replay state, and live UIA context; outputs a read-only JSON report.
- `inspect`: read-only UIA inspection for the focused control (`--focused`), a screen point (`--point X Y`), or a search query (`--query ... --role ...`).
- `validate`: checks action names, required fields, delays, zero scroll deltas, and sensitive steps before replay.
- `replay --dry-run` / `resume --dry-run`: resolves live targets, computes drift, and emits `dry_run_plan` entries without creating an InputDriver or sending mouse/keyboard input.
- Step timing capture (`wait_before_ms`): ignores short gaps and caps long gaps; CLI flags `--no-timing`, `--min-gap-ms`, `--max-gap-ms`.
- Configurable CLI `--stop-hotkey` (default `ctrl+c`).
- `ReplayResult.dry_run` field in JSON output.
- `CHANGELOG.md`.

### Fixed / Improved
- Ctrl+C during CLI recording is no longer recorded as a macro step.
- Double-click coalescing only applies to the left mouse button; middle-click events are preserved as separate clicks.
- `Shift+Tab` and other modified navigation keys are recorded as hotkeys.
- Focus verification now fails with `focus_unavailable` when no focused control can be read, instead of passing silently.
- Validate `on_ui_change` values; reindex `step_index`; preserve `post_delay_ms = 0` after JSON round-trip.
- Atomic temporary file names include the thread id; JSON import accepts a top-level list as well.
- Persisted paused replay state allows `resume` across separate CLI processes.
- Resuming after a post-condition failure continues from the next step to prevent duplicate clicks.
- Strict toggle verification: unreadable toggle state is treated as a failure, not a pass.
- Coordinate-only steps preserve the exact recorded click point instead of the anchor bbox center.
- Typing anchor reuse and opt-in role ordinal capture reduce recording overhead.
- UIA backend prefers focused editable controls when point probing hits a wrapper/container, and enables per-monitor DPI awareness.
- Removed the unused `Pillow` runtime dependency.

## 0.1.0 — 2026-12-28

- Initial standalone release: UIA-anchored Windows macro recorder and replayer.
- Records clicks, right-clicks, double-clicks, scroll, typing, special keys, and hotkeys.
- Real-time UIA verification of `pressed=on/off`, drift detection, relocate/pause/fail policies, persistent pause/resume.
- Skips password fields and sensitive windows; stores macros in atomic local JSON.
- CLI commands: `record`, `list`, `show`, `replay`, `resume`, `delete`, `export`, `import`.
