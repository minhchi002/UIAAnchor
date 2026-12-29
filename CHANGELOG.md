# Changelog

## 0.9.0 — 2026-12-30

### Added
- **Container/group context metadata & ambiguity guard (`models.py`, `uia_backend.py`, `replayer.py`):** adds `container_name`, `container_role`, and `container_automation_id` on `UIElement` and `UIAElementAnchor`, Win32 `BS_GROUPBOX` detection, `attach_container_context()`, `score_anchor_breakdown()`, `is_ambiguous_resolution()`, `[GRP:...]` badges in `gui_logic.py`, and opt-in `--strict-ambiguity` to pause instead of guessing between closely tied live controls.
- **Unified real-time pre-click verifier across all fallback lanes (`pre_click.py`, `replayer.py`):** verifies UIA, OCR, image-template, VLM, and coordinate clicks before execution; distinguishes intentional child-icon clicks (`×`, `⋮`, `Emoji`, `Send`) from unintended overlapping child blockers; learns `anchor.safe_click_rel` when dodging; blocks unexpected password/sensitive hits (`unexpected_sensitive_target`); preserves negative multi-monitor coordinates; and adds `ClickCircuitBreaker` for repeated target failures in loops.
- **Diacritic-safe Vietnamese/multilingual OCR & nested-container idempotent typing (`ocr_backend.py`, `verify.py`, `replayer.py`):** adds `has_explicit_diacritics()` and `rank_ocr_candidates()`, preserves ASCII `en-US` OCR tolerance (`"Đăng nhập"` ↔ `"dang nhap"`), penalizes conflicting explicit diacritics (`"Bản nháp"` vs `"Bàn nhập"`), reports offline installed OCR languages in `ocr_info()`, recognizes nested editable child focus inside input wrappers (`is_nested_editable_focus()`), and adds opt-in `--idempotent-typing`.
- **Read-only pre-flight rehearsal & target explanation (`rehearsal.py`, `cli.py`, `gui.py`):** adds `rehearse_macro()` and `explain_step_target()`, CLI `rehearse` and `explain` subcommands, and GUI **Rehearse** / **Explain Step** buttons. Never instantiates an input driver or clears `.paused.json`.
- **Persistent macro revision history & crash-safe resume (`storage.py`, `models.py`, `replayer.py`, `cli.py`, `gui.py`):** adds deterministic SHA-256 `compute_step_fingerprint()` and `compute_macro_revision()`; atomic secret-redacted `.versions.json` snapshots with `save_version`, `list_versions`, `get_version`, `diff_versions`, and `rollback_version` (plus corrupt-file quarantine); CLI `versions` / `diff` / `rollback` and GUI **Versions** button; per-replayer `_active_run_lock`; `macro_modified_since_pause` guard (`--allow-modified`); and `phase="dispatched"` in-flight interruption checkpoints (`inflight_verified_already_applied` / `uncertain_inflight_step`, `--retry-inflight`).

### Fixed
- `replay(..., dry_run=True)` no longer clears an existing `.paused.json` checkpoint on start or completion.
- `strict_ambiguity` and `explain_step_target` now consistently apply `role_ordinal` via `score_candidates_with_ordinals()` so ordinal-disambiguated controls are not flagged as ambiguous.
- Nested `If`/`Loop` step editing, moving, duplicating, deleting, dragging, and explaining in `gui.py` now operate on hierarchical `StepViewRow.path` tuples instead of raw Listbox indices; CLI `explain` adds `--path` (e.g. `2.then[1]`) and `--vars` / `--data-file` template preview on both `rehearse` and `explain`.
- Nested `If`/`Loop` mid-action interruptions now preserve `cursor_stack`, `variables`, and sanitized `step_dict`, and advance the nested cursor index rather than skipping past the loop when `inflight_verified_already_applied`.
- `render_step_for_execution()` now interpolates `anchor.automation_id`, `anchor.window_title`, `anchor.container_name`, and `anchor.container_automation_id`; `conditions.py` supports `container_name` / `container_automation_id` and tightened static validation for empty conditions and `safe_click_rel`.
- `attempt_self_heal()` and `_adapt_anchor()` now propagate container metadata and clear stale `safe_click_rel` when a target's width/height changes by more than 40%.
- `vision_backend.py` adds `match_arrays_multiscale()` fallback across Windows DPI scales (`0.8×`, `1.25×`, `0.67×`, `1.5×`) with proportional `image_offset` scaling.
- `diagnostics.py` surfaces container metadata in `inspect` plus `versions_exists`, `phase`, and `macro_modified_since_pause` in `doctor`; `export-exe` forwards the new `v0.9.0` policy flags.

### Tests
- Added `tests/test_v090_upgrades.py` covering container disambiguation, ambiguity pausing, `role_ordinal` consistency, nested GUI path helpers & CLI `explain --path`, nested loop in-flight crash recovery, template interpolation in containers/rehearsal, multi-scale DPI image matching, self-heal container sync & stale `safe_click_rel` clearing, validation hardening, `doctor()` diagnostics, all-lane pre-click password/blocker/intentional-child checks, negative multi-monitor coordinates, diacritic-safe Vietnamese OCR ranking, nested-container focus and idempotent typing, read-only `rehearse` / `explain` and `dry_run` checkpoint preservation, macro `versions` / `diff` / `rollback`, and corrupt `.versions.json` recovery.
- Added `test_live_windows_win32_groupbox_container_disambiguation` in `tests/test_live_windows_real.py` testing real native Win32 `BS_GROUPBOX` container disambiguation on Windows.

## 0.8.1 — 2026-12-29

### Fixed
- **COM bulk-cache password flag & empty layout filtering (`uia_backend.py`):** `_get_bulk_com_uia()` now caches `UIA_IsPasswordPropertyId` (`30019`) so `uia_bulk` elements accurately report `is_password=True` on native Win32/UIA password fields, and `_bulk_all_elements()` skips empty unnamed `pane`/`group`/`custom` layout nodes so `max_elements` slots are preserved for real controls.
- **Chromium/Electron `RootWebArea` focus classification (`models.py`, `uia_backend.py`, `replayer.py`):** adds `is_web_root_document()` so page-level `document` nodes (`AutomationId == "RootWebArea"` or URL values) are not misclassified as focused editable inputs during point probing or `type_text` replay.
- **Delayed focus-transfer polling & omnibox URL normalization (`replayer.py`, `verify.py`):** after a focusing click, `type_text` polls `focused_element()` up to 3 × 60 ms (breaking early once focus is valid) to handle delayed XAML/WinUI/browser focus transitions; `expected_value_matches()` normalizes `http(s)://` scheme and trailing `/` when verifying browser omnibox URLs while rejecting mismatched hosts or paths.
- **`TextPattern` fallback for rich editors (`uia_backend.py`):** `_read_value()` falls back to `TextPattern.DocumentRange.GetText(512)` when `ValuePattern` and `LegacyIAccessiblePattern` are empty, explicitly skipping password fields and `RootWebArea` documents.

### Tests
- Added `tests/test_live_windows_real.py` covering `is_web_root_document`, omnibox URL normalization, `TextPattern` privacy guards, delayed focus polling, bulk-cache `is_password`/empty-node filtering, and a live native Win32 (`EDIT` / `EDIT(ES_PASSWORD)` / `BUTTON`) Windows UIA + `NumpyTemplateBackend` check. (Note: Tkinter `Entry(show="*")` renders as a `TkChild` pane without native `ES_PASSWORD`, so the live password check uses a native Win32 `EDIT` control.)

## 0.8.0 — 2026-12-29

### Added
- **COM bulk-cache UIA reader & Win32 fallback (`uia_backend.py`):** `WindowsUIABackend.all_elements()` uses a thread-local `IUIAutomation::FindAllBuildCache` single-IPC fast path for deep web/Electron DOM trees, falling back smoothly to BFS traversal and legacy Win32 `EnumChildWindows` when UIA is sparse.
- **Top-level window obstruction check (`--check-obstruction`):** detects foreign covering windows via Win32 `WindowFromPoint` + `GetAncestor` and pauses/fails safely with `window_obstructed`.
- **Hover-to-reveal `move` action:** supports `move` across recording, validation, replay, GUI formatting, and Python codegen, and auto-synthesizes a preceding `move` step when clicking a newly revealed popup/menu icon (`detect_hover_reveal=True`).
- **Dynamic counter `family_key` matching (`models.py`, `uia_backend.py`):** normalizes variable numeric counters (e.g. `Like 999` ↔ `Like 2.4K`) while preserving opposite-polarity guards (`Like` vs `Dislike`/`Unlike`).
- **Idempotent toggles (`--idempotent-toggles`):** skips clicking toggle controls that already satisfy `post_condition.expected_toggle_after` and logs `already_satisfied`.
- **Upgraded Cross-Role Blocker Guard & 2D FFT aperture check:** expands `safe_click_point` to a 21-point interior grid, pauses/fails with `blocked_by_child_control` instead of blindly clicking a covering child button when no safe spot exists, and rejects pure 1D stripe/flat templates in `vision_backend.py` via `has_2d_structure`.
- **Corrupt pause checkpoint quarantine (`storage.py`, `replayer.py`):** `load_paused_state_checked()` quarantines broken `.paused.json` files to `.corrupt` and reports `corrupt_paused_state`.
- **Accidental secret redaction (`verify.py`, `recorder.py`):** masks common tokens/passwords accidentally typed into normal inputs before saving (`redact_secrets=True`), and records `heal_count` / `last_heal_source` on healed anchors.

## 0.7.0 — 2026-12-29

### Added
- **Offline Local VLM Fallback (`vlm_backend.py`):** opt-in (`--vlm`, default off) 4th fallback tier after UIA → OCR → image template. Supports local-only adapters (`omniparser`, `florence2`, `qwen_vl`/`llama_cpp`, `onnx`) via optional extras (`[vlm]`, `[vlm-onnx]`, `[vlm-gguf]`, `[vlm-transformers]`), local SHA-256 checksum verification, URL rejection, in-memory masking of sensitive UI regions, timeout cleanup, and natural-language `target_description` / `anchor.semantic_target`.
- **Data-Driven Control Flow Engine (schema v2):** `variables.py`, `data_table.py`, `conditions.py`, and `engine.py` add `If`/`Else If`/`Else`, `Loop` (`count`, `while`, `until`, `for_each_row` with mandatory `max_iterations`), `break`/`continue`, safe `${var}` / `${row.col}` / `${row[0]}` interpolation (no `eval`), CSV (`utf-8-sig`) and optional `.xlsx` (`[excel]` extra) table actions, automatic v1→v2 schema migration, and serializable pause/resume cursor checkpoints inside loops.
- **Self-Healing Locators (`self_heal.py`):** after a successful OCR/image/VLM fallback match, re-probes UIA at the resolved point and safely persists updated UIA anchors (`anchor_self_healed`) when role compatibility, polarity, container-size, and confidence gates pass; `--self-heal` / `--no-self-heal`.
- **Headless Architecture & Task Scheduler (`headless.py`):** `engine`, `cli`, and `headless` never import `tkinter`. Added `--headless`, `--quiet`, `--log-file`, `--json-output`, per-store `.run.lock` with dead-PID recovery, `export-exe` (optional PyInstaller), `export-schedule` (`.cmd`/`.ps1`/`.xml`), dual `UIAAnchor.exe` + `UIAAnchorCLI.exe` build script (`packaging/build_exe.ps1`), `packaging/headless_entry.py`, and `docs/task_scheduler_sample.xml`.
- GUI block controls (`+ If/Else`, `+ Loop`, `+ Data/Var`), indented nested view in `gui_logic.py`, `Self-heal` / `Local VLM` checkboxes, and `samples/data-driven-csv-demo.json` + `samples/customers-sample.csv`.
- **Opposite-polarity target guard:** whole-word English/Vietnamese polarity matching (`has_opposite_polarity`) rejects opposite controls (`Like`/`Dislike`, `Like`/`Unlike`, `Mute`/`Unmute`, `Thích`/`Bỏ thích`, `Expand`/`Collapse`, etc.) during anchor resolution while allowing polarity flips during post-condition checks when `runtime_id` matches.
- **Role-ordinal tie-breaking:** `resolve_anchor_live` now uses recorded `anchor.role_ordinal` in visual reading order to distinguish repeated identical controls even after moving across monitors.
- **Safe interior click aiming & motion settle:** captures `anchor.click_rel` (for wide controls) and avoids smaller overlapping siblings inside containers via `safe_click_point`; re-probes moving targets briefly before clicking (`target_settled` event).
- **Safer typing & Unicode paste:** promotes unfocused editable descendants inside generic wrappers, guards typing with pre-type focus editability checks (`non_editable_focus` / `sensitive_focus_blocked`), adds optional `MacroStep.clear_first` (`Ctrl+A` + `Backspace`), optional `--paste-text` Win32 Unicode clipboard paste (with clipboard save/restore and automatic fallback to keystrokes in terminal apps), and privacy-safe `UIAPostCondition.expected_value` verification.
- **Window-relative fallback & strict window guard:** records `anchor.window_bbox` to translate fallback search regions when windows move/resize across monitors; adds opt-in `--strict-window` app-context verification.
- **Modifier key-up safety:** `PynputInputDriver.release_all_keys()` releases tracked and modifier keys when replay pauses, stops, or fails.
- Exposed `clear_first` and Unicode paste checkbox in the GUI, `--paste-text` / `--strict-window` in CLI (`replay`, `resume`, `export-script`) and `macro_to_python_script`, and validation rules for `clear_first` and `click_rel`.
- README status badges (CI, latest release, downloads, license, Python).
- `samples/` with three importable macro templates (`search-demo`, `profile-form-demo`, `ocr-fallback-demo`) and usage README.
- Portable WinGet package manifest under `packaging/winget/manifests/m/minhchi002/UIAAnchor/0.8.0/` (with SHA-256 of `UIAAnchor.exe`).
- Launch kit in `docs/launch/`: Reddit/Show HN/Dev.to posts (English) and Facebook/Viblo posts (Vietnamese).
- `docs/PUBLISHING.md` covering GitHub Release assets, PyPI token/trusted-publishing instructions, and WinGet submission steps.

### Fixed / Improved
- Avoid false-positive `layout_drift` pauses on unmoved wide controls with `click_rel` offsets or overlap-nudged container targets by comparing both resolved point drift and bbox-center drift.
- Actually verify `UIAPostCondition.expected_window_title` in `verify_post_condition` (returning `window_title_mismatch` or `window_title_unavailable` instead of passing silently).
- Skip `scroll` events inside sensitive windows/controls in `MacroRecorder._record_scroll_step` (matching clicks and keystrokes) so sensitive window metadata is not written to macro JSON.
- Refresh live sibling `candidates` when `wait_for_element` finds a late-appearing target and reuse settled candidates without extra backend probes; click the safe interior `point` (instead of raw center) when focusing an input before typing.

## 0.6.0 — 2026-12-28

### Added
- **Windows executable distribution:** `UIAAnchor.exe` (PyInstaller, single-file windowed GUI bundling UIA, `pynput`, offline OCR `winocr`, and offline image-template matching with `numpy` + Pillow) attached to the GitHub Release.
- `packaging/windows_entry.py` (GUI by default; CLI args forwarded; hidden `--smoke-test OUTPUT.json` self-check) and `packaging/build_exe.ps1` reproducible build script.
- **Wheel and source distribution release assets:** `uia_anchor-0.6.0-py3-none-any.whl` and `uia_anchor-0.6.0.tar.gz`, validated with `twine check`.
- `docs/demo.gif` illustrative demo animation shown at the top of README, generated by `packaging/generate_demo_gif.py`.
- README download section for non-developers (`UIAAnchor.exe`, wheel instructions, SmartScreen note, build instructions).
- PEP 639 license metadata, project URLs, and `license-files` in `pyproject.toml`.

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
