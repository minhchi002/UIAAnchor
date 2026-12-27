# Changelog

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
