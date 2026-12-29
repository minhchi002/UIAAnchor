# UIAAnchor

[![tests](https://img.shields.io/github/actions/workflow/status/minhchi002/UIAAnchor/tests.yml?branch=main&label=tests)](https://github.com/minhchi002/UIAAnchor/actions/workflows/tests.yml)
[![release](https://img.shields.io/github/v/release/minhchi002/UIAAnchor)](https://github.com/minhchi002/UIAAnchor/releases/latest)
[![downloads](https://img.shields.io/github/downloads/minhchi002/UIAAnchor/total)](https://github.com/minhchi002/UIAAnchor/releases)
[![license](https://img.shields.io/github/license/minhchi002/UIAAnchor)](LICENSE)
[![python](https://img.shields.io/badge/python-3.10%2B-blue)](pyproject.toml)

**Record once. Replay reliably with real-time Windows UIA verification.**

![UIAAnchor live Windows UIA demo](docs/demo-live.gif)

*Real native Windows 11 Win32 window (`Order Desk — Invoice Entry`) captured side-by-side with Windows Command Prompt running `rehearse`, `replay --adapt --strict-ambiguity` (safe interior typing dodging the overlapping `×` button, `[Confirm] → Save` groupbox disambiguation, and live `+92 px` UIA relocation with `pressed=on` toggle verification), and `versions`. [Watch H.264 MP4 video](docs/demo-live.mp4).*

UIAAnchor is a standalone Windows macro recorder and replayer that anchors every recorded action to **Microsoft UI Automation (UIA)** semantics instead of relying only on raw screen coordinates. During playback it locates the live control again, checks state transitions such as `pressed=on/off`, and automatically relocates or pauses when the UI layout shifts.

> This is an independent, local-only project. It has no cloud AI service integration, no API keys, no telemetry, and makes no network calls. The optional local VLM fallback runs offline with local model files only.

**Version:** 0.9.0 · **License:** MIT · **Platform:** Windows 10/11 · **Python:** 3.10+

### Download for non-developers

- **Windows executables:** download `UIAAnchor.exe` (windowed drag-and-drop GUI + CLI) or `UIAAnchorCLI.exe` (console/headless CLI without Tkinter for scripts and Windows Task Scheduler) from the [latest GitHub Release](https://github.com/minhchi002/UIAAnchor/releases/latest). No Python installation is required.
- **What is included:** `UIAAnchor.exe` bundles the UIA backend, `pynput`, the drag-and-drop GUI, offline OCR (`winocr`), offline image-template matching (`numpy` + Pillow), and Excel `.xlsx` support (`openpyxl`). `UIAAnchorCLI.exe` bundles the same automation engine without Tkinter.
- **SmartScreen note:** executables are not code-signed (no paid signing certificate), so Windows may show a SmartScreen prompt. Choose **More info → Run anyway**.
- **Python package:** download the wheel/sdist assets (and verify via `SHA256SUMS.txt`) from the same Release, or install from source using the steps below.

---

## Table of contents

- [Why UIAAnchor](#why-uiaanchor)
- [Features](#features)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [CLI reference](#cli-reference)
- [Python API](#python-api)
- [Event input format](#event-input-format)
- [Macro file format](#macro-file-format)
- [Diagnostics: doctor and inspect](#diagnostics-doctor-and-inspect)
- [Replay behavior and policies](#replay-behavior-and-policies)
- [Security and privacy](#security-and-privacy)
- [Known limitations](#known-limitations)
- [Project structure](#project-structure)
- [Development and testing](#development-and-testing)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## Why UIAAnchor

Traditional macro tools replay fixed screen coordinates. If a window moves, a toolbar wraps, DPI scaling changes, or a dynamic panel opens, those macros click the wrong place.

UIAAnchor records the semantic identity of each target control using UI Automation:

- `name`, `role`, `automation_id`, `runtime_id`, `control_type_id`, `class_name`
- `app_name`, `window_title`, bounding box (`bbox`), pre-action toggle state (`pressed_before`)
- Optional post-action expectations such as `pressed=on/off` or focus target

When replaying, it searches the **live** UIA tree, scores candidates against the recorded anchor, detects layout drift, and verifies the expected state. If a control cannot be found or its state does not match, the replay can pause or fail instead of blindly clicking stale coordinates.

---

## Features

### Recording

- Captures mouse clicks, right-clicks, double-clicks, scroll events, typed text, special keys, and hotkeys.
- Anchors each step to live UIA metadata at record time.
- Reuses the typing anchor for an entire text buffer, avoiding a full UIA probe on every keystroke.
- Does not enumerate the full UIA tree on every click by default (optional `capture_role_ordinal=True`).
- Records natural pauses between steps (`wait_before_ms`), ignoring short gaps and capping long gaps.
- Coalesces two nearby left clicks into a double-click.
- Captures `Shift+Tab` and similar modified navigation keys as hotkeys.
- Supports a configurable stop hotkey (default `Ctrl+C` in CLI mode) that is not recorded as a macro step.
- Runs with `pynput` hooks on Windows and is also fully testable through normalized events without OS hooks.
- **Optional OCR fallback (v0.3):** when installed, captures nearby text with offline Windows OCR (`winocr` + Pillow) into `anchor.ocr_text` / `anchor.ocr_bbox` for use when UIA is unavailable.
- **Optional image-template fallback (v0.4):** when installed, captures a small grayscale PNG crop around each click into `anchor.image_template` / `anchor.image_bbox` / `anchor.image_offset` for icon/image re-location when UIA and OCR both fail.

### Replay and verification

- Re-grounds every step in the live UIA tree by `runtime_id`, `automation_id`, `name`, `role`, visual order, and bounding-box proximity.
- Detects target drift beyond a configurable pixel threshold.
- Supports policies: `relocate`, `pause`, or `fail`.
- Verifies recorded `pressed=on/off` transitions and expected focus state after actions.
- Auto-focuses the anchor control before typing when the target is an editable control that is not focused.
- Pauses on missing targets, disabled targets, drift (when configured), pre-state mismatches, non-editable focus during typing, foreground app mismatches (with `--strict-window`), or failed post-conditions.
- Guards against clicking opposite-polarity controls (e.g. `Like` vs `Dislike`/`Unlike`, `Mute` vs `Unmute`, `Thích` vs `Bỏ thích`) using whole-word bilingual polarity matching during target resolution, while still allowing polarity flips during post-condition verification when `runtime_id` matches.
- Uses recorded `role_ordinal` as a visual-order tie-breaker when identical repeated controls shift across the screen.
- Avoids smaller overlapping sibling badges inside containers and preserves wide-control interior click offsets (`anchor.click_rel`), plus settles briefly if a control's bounding box is mid-animation (`target_settled`).
- Promotes unfocused editable descendants when clicking generic wrapper containers, checks focus editability before typing (`non_editable_focus` / `sensitive_focus_blocked`), supports `clear_first` (`Ctrl+A` + `Backspace`), optional Unicode clipboard paste (`--paste-text`, auto-falling back to keystrokes in terminal windows and restoring prior clipboard text), and privacy-safe `post_condition.expected_value` verification.
- Tracks `anchor.window_bbox` to translate OCR/image fallback search regions proportionally when a window moves across monitors, supports optional `--strict-window` app-context verification, and sweeps held modifier keys on pause/stop/failure (`release_all_keys`).
- Persists paused replay state to disk so `resume` works from a new process.
- Resumes after a post-condition failure from the **next** step, avoiding duplicate clicks or double submits.
- Supports `dry_run=True`: resolves targets and reports planned click points without creating an input driver or sending any mouse/keyboard input.
- **Adaptive anchors (v0.5):** `adapt=True` / `--adapt` writes successful relocated target metadata (UIA bbox + identity, OCR bbox, or image-template bbox) back into the macro store and logs `anchor_adapted`, so later replays stay accurate after UI layout changes.
- **OCR fallback during replay (v0.3):** if the UIA target cannot be found and the anchor has `ocr_text`, searches the screen with offline Windows OCR and relocates the target to the matched text bounding box (logged as `ocr_fallback_used`).
- **Image-template fallback during replay (v0.4):** if UIA and OCR both fail and the anchor has `image_template`, performs local FFT normalized cross-correlation (`numpy`) on a screenshot region around the recorded location, then clicks the matched template position using the recorded offset (logged as `image_fallback_used`).
- **Offline Local VLM fallback (v0.7, opt-in):** `--vlm` enables a final offline vision-language tier (`omniparser`, `florence2`, `qwen_vl`/`llama_cpp`, `onnx`) using local model files only (no URLs, no API keys, no network calls, sensitive UI regions masked in memory), matching natural-language `target_description` / `anchor.semantic_target` strings and logging `vlm_fallback_used`.
- **Self-healing locators (v0.7):** when UIA misses but OCR, image-template, or local VLM finds the control, UIAAnchor probes UIA at the matched point and safely updates the anchor (`anchor_self_healed`) when role compatibility, polarity, container size, and confidence checks pass; subsequent replays hit the UIA fast path directly. Toggle with `--self-heal` / `--no-self-heal`.
- **Data-driven control flow (v0.7, schema v2):** supports nested `If` / `Else If` / `Else`, `Loop` (`count`, `while`, `until`, `for_each_row` with mandatory `max_iterations`), `break`/`continue`, safe `${var}` / `${row.col}` / `${row[0]}` template substitution (no `eval`), CSV (`utf-8-sig`) and optional `.xlsx` (`[excel]` extra) table actions, and serializable pause/resume cursor checkpoints inside loops.
- **Headless runner & Task Scheduler (v0.7):** `uia_anchor.engine`, `uia_anchor.cli`, and `uia_anchor.headless` import zero `tkinter`. Replay supports `--headless`, `--quiet`, `--log-file`, `--json-output`, per-store run lockfiles, `export-exe` (when PyInstaller is installed), and `export-schedule` (`.cmd`, `.ps1`, and Windows Task Scheduler `.xml`).
- **Deep UIA fast path & obstruction guard (v0.8):** thread-local COM `IUIAutomation::FindAllBuildCache` bulk reader with BFS + legacy Win32 fallback, plus optional `--check-obstruction` pause/fail when a foreign top-level window covers the click point (`window_obstructed`).
- **Hover-to-reveal & idempotent toggles (v0.8):** `move` action support with automatic hover-reveal `move` synthesis while recording, and `--idempotent-toggles` to skip toggle clicks whose state already matches `post_condition.expected_toggle_after`.
- **Cross-role blocker guard & 2D FFT aperture (v0.8):** 21-point safe interior click grid dodges child buttons overlapping large controls, pauses with `blocked_by_child_control` when fully covered, and rejects 1D stripe/flat image templates.
- **Secret redaction & checkpoint quarantine (v0.8):** accidental tokens/passwords typed into normal fields are redacted before saving (`redact_secrets=True`), and corrupt `.paused.json` checkpoints are quarantined (`corrupt_paused_state`).
- **Container-disambiguated anchors & ambiguity guard (v0.9):** captures enclosing named group/dialog context (`container_name`, `container_role`, `container_automation_id`, including Win32 `BS_GROUPBOX` controls) so identical controls like two `"Save"` buttons in separate groups stay distinct; `--strict-ambiguity` pauses instead of guessing when two live controls tie closely.
- **All-lane pre-click verification & intentional-child guard (v0.9):** live point verification runs across UIA, OCR, image-template, VLM, and coordinate clicks — preserving intentional clicks on child icons (`×`, `⋮`, `Emoji`), dodging unintended covering icons while learning `anchor.safe_click_rel`, blocking unexpected password/sensitive hits (`unexpected_sensitive_target`), preserving negative multi-monitor coordinates, and tripping `ClickCircuitBreaker` after repeated loop failures.
- **Diacritic-safe Vietnamese/multilingual OCR & idempotent typing (v0.9):** keeps ASCII `en-US` OCR matching tolerant while rejecting conflicting diacritics (e.g. `"Bản nháp"` vs `"Bàn nhập"`), validates nested editable child focus inside input wrappers, and adds `--idempotent-typing` to skip re-typing already-present text.
- **Read-only rehearsal & target explanation (v0.9):** `uia-anchor rehearse NAME` and `uia-anchor explain NAME --step N` (plus GUI **Rehearse** / **Explain Step** buttons) verify every step against live UIA with score breakdowns and runner-up margins without sending input or clearing `.paused.json` checkpoints.
- **Macro revision snapshots, diff, rollback & crash-safe resume (v0.9):** `MacroStore` keeps content-hashed, secret-redacted revisions (`.versions.json`) with `uia-anchor versions`, `diff`, and `rollback` (plus GUI **Versions** button), rejects stale resumes when a macro changed after pausing (`macro_modified_since_pause`), and persists `phase="dispatched"` checkpoints to avoid duplicate clicks after mid-action interruptions.
- Never replays steps marked sensitive or linked to password fields.

### Tooling and GUI

- **Drag-and-drop macro manager GUI (v0.3+):** `uia-anchor gui` opens a Tkinter window where you can search/filter macros, drag steps to reorder them (auto-saved on drop), move/duplicate/delete/edit steps (double-click a step), undo/redo edits (`Ctrl+Z` / `Ctrl+Y`), duplicate macros, validate, record, dry-run, replay, resume, adapt anchors, import/export JSON, and export a standalone Python replay script.
- **Standalone Python script export (v0.5):** `uia-anchor export-script NAME PATH` generates a runnable `.py` file embedding the macro and replay policy; the GUI has an **Export .py** button.
- `doctor`: checks environment, dependencies, DPI awareness, optional OCR/image/local-VLM fallback status, Excel availability, store health, paused state, and live UIA availability.
- `inspect`: read-only inspection of the focused control, a screen point, or a UIA search query.
- `validate`: validates a saved macro before replay (unknown actions, missing text/keys, zero scroll delta, sensitive steps, negative delays).
- `export` / `import`: share macros as JSON files.
- Atomic JSON storage with mtime-based reload for multiple store instances.
- Structured JSON logs for replay diagnostics (metadata only, typed text is not logged).
- **Zero AI/API keys:** no external AI provider, API key, or network call exists anywhere in the runtime.

---

## How it works

### Recording pipeline

```text
physical mouse/keyboard
        │
        ▼
pynput listeners / record_demonstration_event(...)
        │
        ▼
normalize event + sensitive-window check
        │
        ▼
UIA probe at click point or focused control
        │
        ▼
optional OCR crop around click (winocr + Pillow, local-only)
optional image template crop around click (Pillow + numpy, local-only)
        │
        ▼
UIAElementAnchor + post-condition + wait timing + ocr/image metadata
        │
        ▼
MacroStep list → UserMacro → atomic JSON MacroStore
```

### Replay pipeline

```text
UserMacro steps
        │
        ▼
resolve anchor in live UIA tree (score candidates)
        │
        ├─ UIA not found ──► offline OCR text search (if ocr_text recorded)
        │        │
        │        ├─ found OCR text ──► use OCR bbox center
        │        └─ not found
        │                │
        │                ▼
        │         image-template search (if image_template recorded)
        │                │
        │                ├─ found template ──► click matched bbox + offset
        │                └─ not found ──► pause or fail (per on_ui_change)
        │
        ▼
check pre-state (pressed=on/off) ──► pause/fail on mismatch
        │
        ▼
compute drift from recorded bbox
        │
        ├─ drift > threshold ──► relocate / pause / fail
        │
        ▼
dry_run? ──yes──► log dry_run_plan, skip input
        │no
        ▼
InputDriver (pynput): click / type / hotkey / scroll
        │
        ▼
verify post-condition (toggle/focus), retry briefly for animations
        │
        ├─ failed ──► pause after action (resume skips this step) or fail
        ▼
next step / completed
```

---

## Requirements

- Windows 10 or Windows 11
- Python 3.10+
- Runtime dependencies:
  - `uiautomation>=2.0.18` (Windows only)
  - `pynput>=1.7.6`
- Optional OCR fallback dependencies (`pip install -e ".[ocr]"`, Windows only):
  - `Pillow>=10.0` (screen crop capture)
  - `winocr>=0.0.15` (offline Windows OCR)
- Optional image-template fallback dependencies (`pip install -e ".[image]"`):
  - `Pillow>=10.0` (screen crop capture / PNG template)
  - `numpy>=1.26` (FFT normalized cross-correlation)
- Install both fallbacks at once: `pip install -e ".[vision]"`
- Run UIAAnchor at the same integrity level as the target application. To inspect or automate an elevated (Administrator) app, UIAAnchor must also run elevated; otherwise Windows UIPI blocks access to its UIA tree.
- UI Automation accessibility on Chromium-based apps is typically enabled automatically when a UIA client queries them.
- Tkinter (bundled with standard Windows Python) is required only for the `gui` command.

---

## Installation

### From a Release wheel (no Git required)

Download `uia_anchor-0.9.0-py3-none-any.whl` from the GitHub Release and run:

```bash
pip install path\to\uia_anchor-0.9.0-py3-none-any.whl
```

For OCR and image-template fallbacks on Windows, also install the extras:

```bash
pip install "uia_anchor-0.9.0-py3-none-any.whl[vision]"
```

### From source

```bash
git clone https://github.com/minhchi002/UIAAnchor.git
cd UIAAnchor
pip install -e .
```

Optional offline fallbacks and extras:

```bash
pip install -e ".[ocr]"              # OCR text fallback (Windows OCR)
pip install -e ".[image]"            # image-template fallback (Pillow + numpy)
pip install -e ".[vision]"           # both OCR + image fallbacks
pip install -e ".[excel]"            # .xlsx table support (openpyxl)
pip install -e ".[vlm-onnx]"         # local ONNX / OmniParser detector runtime
pip install -e ".[vlm-gguf]"         # local quantized Qwen-VL via llama-cpp-python
pip install -e ".[vlm-transformers]" # local Florence-2 directory via transformers + torch
pip install -e ".[packaging]"        # PyInstaller for export-exe / dual exe builds
```

Optional development dependencies:

```bash
pip install -e ".[dev]"
```

### With uv

```bash
uv sync
```

### Building `UIAAnchor.exe` yourself

```powershell
python -m venv .venv-build
.venv-build\Scripts\python.exe -m pip install -e ".[vision]" pyinstaller
powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
# output: dist\UIAAnchor.exe
```

The executable is built with PyInstaller (`--onefile --windowed`); double-clicking opens the GUI. A hidden `--smoke-test OUTPUT.json` flag runs a packaged environment self-check and is used to verify the frozen build.

### Verify the installation

```bash
uia-anchor --version
# or: python -m uia_anchor --version
```

Expected output:

```text
uia-anchor 0.9.0
```

---

## Quick start

### 1. Check the environment

```bash
uia-anchor doctor
```

This prints a JSON report with version, Python, platform, admin status, DPI awareness, dependency availability, optional OCR status, store location, paused state, foreground window, focused control, and live UIA status.

### 2. Inspect controls (read-only)

```bash
uia-anchor inspect --focused
uia-anchor inspect --point 420 310
uia-anchor inspect --query "Sign in" --role button --limit 5
```

### 3. Record a macro

```bash
uia-anchor record sign-in
```

Perform your actions on screen, then press `Ctrl+C` (or the configured stop hotkey) to stop and save. The recorded macro is stored in `~/.uia_anchor/macros.json`.

Example with custom options:

```bash
uia-anchor record sign-in --description "Sign in to the demo app"
uia-anchor record sign-in --stop-hotkey ctrl+alt+q
uia-anchor record sign-in --no-timing
uia-anchor record sign-in --min-gap-ms 120 --max-gap-ms 1500
uia-anchor record sign-in --no-ocr
uia-anchor record sign-in --no-image
```

When the `[ocr]` / `[image]` extras are installed, click steps also capture nearby OCR text (`anchor.ocr_text` / `anchor.ocr_bbox`) and a small grayscale image template (`anchor.image_template` / `anchor.image_bbox` / `anchor.image_offset`) using local screenshot crops. No network or API key is used.

### 4. Open the drag-and-drop GUI

```bash
uia-anchor gui
# or with a custom store:
uia-anchor --store D:\macros.json gui
```

The GUI lets you filter macros, drag top-level step rows to reorder them (saved on drop), move/duplicate/delete/edit both flat and nested `If`/`Loop` steps (double-click to edit), undo/redo (`Ctrl+Z` / `Ctrl+Y`), duplicate macros, validate, record, run read-only **Rehearse** and **Explain Step**, browse/rollback **Versions**, toggle **Adapt anchors**, **Paste Unicode**, **Self-heal**, and **Local VLM**, add `+ If/Else` / `+ Loop` / `+ Data/Var` blocks, import/export JSON, and export a standalone `.py` script.

### 5. List, show, and validate

```bash
uia-anchor list
uia-anchor show sign-in
uia-anchor validate sign-in
```

### 6. Rehearse, explain, and dry-run without touching input

```bash
# Read-only pre-flight verification across every step (including nested If/Loop)
uia-anchor rehearse sign-in

# Detailed score breakdown and runner-up margin for a single step (or nested path)
uia-anchor explain sign-in --step 1
uia-anchor explain data-flow --path 2.then[1] --vars query=invoice

# Plan a replay without creating an input driver
uia-anchor replay sign-in --dry-run
```

`rehearse`, `explain`, and `--dry-run` never send mouse/keyboard input and never clear an existing `<store>.paused.json` checkpoint. The `dry-run` output includes `dry_run: true` and `dry_run_plan` log entries with the resolved point, drift, anchor score, and whether post-condition verification would run.

### Sample macros

Ready-to-import templates live in [`samples/`](samples/README.md):

- `samples/search-demo.json` — click a search field, type a query, press Enter.
- `samples/profile-form-demo.json` — fill non-password form fields and save.
- `samples/ocr-fallback-demo.json` — click a button with OCR fallback metadata.

Import one through the GUI (**Import JSON**) or with `uia-anchor import samples/search-demo.json`; review and edit anchors before replaying against your own applications.

### 7. Replay for real

```bash
uia-anchor replay sign-in

# Pause instead of auto-relocating when the layout drifts
uia-anchor replay sign-in --on-ui-change pause --drift-px 48

# Resume after fixing the UI
uia-anchor resume
```

Replay exit codes:

| Code | Meaning |
|------|---------|
| `0` | Completed successfully |
| `2` | Paused by an automatic pause condition |
| `1` | Failed or invalid arguments/store |

---

## CLI reference

### Global options

| Option | Description |
|--------|-------------|
| `--version` | Print version and exit |
| `--store PATH` | Path to macro store JSON (default: `~/.uia_anchor/macros.json`, or `UIA_ANCHOR_STORE` env var) |

### `record NAME`

| Option | Default | Description |
|--------|---------|-------------|
| `-d, --description TEXT` | `""` | Optional macro description |
| `--no-hooks` | off | Do not attach OS input hooks (integration/testing mode) |
| `--duration SECONDS` | `0` | Stop automatically after N seconds; `0` waits for stop hotkey / Ctrl+C |
| `--stop-hotkey KEYS` | `ctrl+c` | Stop shortcut, e.g. `ctrl+c` or `ctrl+alt+q`; not recorded |
| `--no-timing` | off | Do not record pauses between steps |
| `--min-gap-ms MS` | `80` | Ignore pauses shorter than this |
| `--max-gap-ms MS` | `3000` | Cap recorded pauses at this value |
| `--no-ocr` | off | Disable optional offline OCR text fallback while recording |
| `--no-image` | off | Disable optional offline image-template fallback while recording |

### `gui`

Opens the Tkinter drag-and-drop macro manager. Supports `--no-ocr` and `--no-image` to disable the optional fallbacks for recording/replay inside the GUI.

### `list`, `show NAME`, `validate NAME`

- `list` prints macro summaries.
- `show NAME` prints the full macro JSON (name or macro id).
- `validate NAME` prints `{ok, macro_id, name, steps, issues}` and exits `1` if issues exist.

### `doctor`

Prints the environment and health report described in [Diagnostics](#diagnostics-doctor-and-inspect). Exits `0` if `ok` is `true`, otherwise `1`.

### `inspect`

| Option | Description |
|--------|-------------|
| `--focused` | Inspect the focused control (default if no option is given) |
| `--point X Y` | Probe the control at physical screen coordinates X Y |
| `--query TEXT` | Search live UIA controls by text |
| `--role ROLE` | Optional normalized role filter for `--query` (e.g. `button`, `edit`) |
| `--limit N` | Max search results (default `15`) |

All inspect operations are read-only. Non-toggle values are masked in summaries.

### `replay NAME`

| Option | Default | Description |
|--------|---------|-------------|
| `--on-ui-change POLICY` | `relocate` | `relocate`, `pause`, or `fail` |
| `--drift-px PIXELS` | `48` | Drift threshold in pixels |
| `--speed FACTOR` | `1.0` | Replay timing multiplier |
| `--start-step N` | `1` | Start at step index N (1-based) |
| `--no-verify` | off | Skip post-action verification |
| `--dry-run` | off | Resolve and plan only; no input is sent |
| `--no-ocr` | off | Disable optional offline OCR text fallback |
| `--no-image` | off | Disable optional offline image-template fallback |
| `--adapt` | off | Save adapted target metadata back into the macro after successful steps |
| `--paste-text` | off | Use Unicode clipboard paste for `type_text` steps (auto-falls back to typing in terminals) |
| `--strict-window` | off | Pause (or fail) if the foreground app differs from the recorded anchor app |

### `resume`

| Option | Description |
|--------|-------------|
| `--dry-run` | Resume in dry-run mode (plan only, no input) |
| `--no-ocr` | Disable optional offline OCR text fallback |
| `--no-image` | Disable optional offline image-template fallback |
| `--adapt` | Save adapted target metadata back into the macro after successful steps |
| `--paste-text` | Use Unicode clipboard paste for `type_text` steps (auto-falls back to typing in terminals) |
| `--strict-window` | Pause (or fail) if the foreground app differs from the recorded anchor app |

### `export-script NAME PATH`

Exports one macro as a standalone Python replay script embedding the macro JSON, `on_ui_change` policy, and `adapt` flag. Options: `--on-ui-change relocate|pause|fail` (default `relocate`), `--no-adapt`, `--paste-text`, `--strict-window`, `--no-self-heal`, `--vlm`, `--idempotent-toggles`, `--idempotent-typing`, `--strict-ambiguity`, `--check-obstruction`, plus headless output options.

### `export-exe NAME PATH`

Bundles one macro into a standalone console executable without Tkinter (requires the optional `[packaging]` extra / PyInstaller). Supports the same policy flags as `export-script` (`--on-ui-change`, `--no-adapt`, `--paste-text`, `--strict-window`, `--no-self-heal`, `--vlm`, `--idempotent-toggles`, `--idempotent-typing`, `--strict-ambiguity`, `--check-obstruction`).

### `export-schedule NAME OUTPUT_DIR`

Writes `run_<name>.cmd`, `run_<name>.ps1`, and `schedule_<name>.xml` for Windows Task Scheduler, printing the ready-to-run `schtasks /Create ...` command. Options: `--exe`, `--start-time`, `--schedule`, `--extra-args`. Always configure Task Scheduler with the same integrity/elevation level as the target application.

### Offline VLM, data-driven, and headless flags (`replay` / `resume`)

| Option | Description |
|--------|-------------|
| `--vlm` / `--no-vlm` | Opt-in offline local VLM fallback (default: off) |
| `--vlm-backend` | `auto`, `omniparser`, `florence2`, `qwen_vl`, `llama_cpp`, or `onnx` |
| `--vlm-model PATH` | Local filesystem path to weights (URLs are rejected) |
| `--vlm-device` | `auto`, `cpu`, `cuda`, or `dml` |
| `--vlm-min-confidence` | Minimum VLM confidence (`0.0`–`1.0`, default `0.55`) |
| `--vlm-timeout-ms` | Timeout for local VLM inference in ms (default `8000`) |
| `--self-heal` / `--no-self-heal` | Auto-heal UIA anchor after fallback match (default: on) |
| `--vars KEY=VALUE` | Initial variable for `${...}` templates (repeatable) |
| `--data-file PATH` | Load CSV or XLSX file into variable `rows` |
| `--sheet NAME` | Excel worksheet name for `--data-file` |
| `--row-range RANGE` | 1-based inclusive row range, e.g. `2-10` |
| `--max-iterations N` | Global safety cap for loop iterations |
| `--headless`, `--quiet` | Run headless without GUI state and suppress stdout |
| `--log-file PATH` | Append structured JSONL replay record |
| `--json-output PATH` | Write final replay result JSON atomically |
| `--no-lock` | Skip per-store `.run.lock` file acquisition |
| `--idempotent-toggles` | Skip toggle clicks already matching `expected_toggle_after` (logs `already_satisfied`) |
| `--idempotent-typing` | Skip typing when the target input already contains the exact text |
| `--strict-ambiguity` | Pause/fail with `ambiguous_target` when two live controls tie closely on score |
| `--allow-modified` | (`resume` only) Allow resuming even if the macro changed after pausing |
| `--retry-inflight` | (`resume` only) Force retrying a step interrupted mid-dispatch with unknown result |
| `--check-obstruction` | Pause/fail with `window_obstructed` when a foreign top-level window covers the click point |

Reads the persisted paused state next to the store. Exits `2` if paused again.

### `rehearse NAME` and `explain NAME`

Read-only pre-flight checks against live UIA (never creates an input driver and never clears `.paused.json`):

- `rehearse NAME [--drift-px N] [--strict-window] [--idempotent-toggles] [--idempotent-typing] [--no-obstruction] [--vars KEY=VALUE] [--data-file PATH] [--sheet NAME] [--row-range RANGE]`
- `explain NAME [--step N | --path 2.then[1]] [--drift-px N] [--vars KEY=VALUE] [--data-file PATH] [--sheet NAME] [--row-range RANGE]`

### `versions NAME`, `diff NAME`, and `rollback NAME`

- `versions NAME` lists secret-redacted revision snapshots saved in `.versions.json`.
- `diff NAME --from V [--to W]` diffs version `V` against version `W` (or current macro when `--to` is omitted).
- `rollback NAME --version V` snapshots the current macro (`pre_rollback`) and restores revision `V`.

### `delete NAME`, `export PATH [--name NAME]`, `import PATH [--overwrite]`

- `delete NAME` removes a macro.
- `export PATH` exports all macros, or only `--name`.
- `import PATH` imports a macro file (single macro object, `{macros: [...]}`, or a JSON list). Existing macro ids are preserved only with `--overwrite`; otherwise imported duplicates receive a new id.

---

## Python API

### Recording with OS hooks

```python
from uia_anchor import MacroRecorder, MacroStore

store = MacroStore()
recorder = MacroRecorder(
    store=store,
    stop_hotkey=("ctrl", "c"),
    capture_timing=True,
    min_gap_ms=80,
    max_gap_ms=3000,
)
recorder.start("demo")
# ... user performs actions ...
summary = recorder.stop(save=True)
print(summary["steps"], summary["saved"])
```

### Recording from normalized events (integration/testing)

```python
from uia_anchor import MacroRecorder, MacroStore

store = MacroStore()
rec = MacroRecorder(store=store, capture_hooks=False)
rec.start("demo", start_hooks=False)
rec.record_demonstration_event({"type": "click", "x": 420, "y": 310})
rec.record_demonstration_event({"type": "type_text", "text": "hello"})
rec.record_demonstration_event({"type": "press_key", "key": "enter"})
rec.stop(save=True)
```

### Replay, dry-run, and resume

```python
from uia_anchor import MacroReplayer, MacroStore

store = MacroStore()
macro = store.require("demo")
replayer = MacroReplayer(store=store)

# Plan only: no input driver is created
plan = replayer.replay(macro, dry_run=True)
print(plan.to_dict())

# Real replay
result = replayer.replay(
    macro,
    on_ui_change="relocate",
    drift_pause_threshold_px=48.0,
    verify_post_actions=True,
)
print(result.to_dict())

# Adaptive replay: persist updated anchor locations after each successful step
adapted = replayer.replay(macro, on_ui_change="relocate", adapt=True)
print(adapted.to_dict())

# Resume after automatic pause
if result.status == "paused":
    resumed = replayer.resume_paused_replay()
    print(resumed.to_dict())

# Resume in dry-run, or override the starting step
# resumed = replayer.resume_paused_replay(dry_run=True)
# resumed = replayer.resume_paused_replay(start_from_step=2)
```

### OCR fallback and GUI

```python
from uia_anchor import MacroRecorder, MacroReplayer, MacroStore

store = MacroStore()

# Recording: fallbacks are opt-in for library use and enabled by default in CLI/GUI.
recorder = MacroRecorder(store=store, ocr_fallback=True, image_fallback=True)
recorder.start("fallback-demo")

# Replay order: UIA → OCR text → image template.
replayer = MacroReplayer(store=store, ocr_fallback=True, image_fallback=True)

# Optional custom visual/OCR backends (also used by tests):
# replayer = MacroReplayer(store=store, ocr_backend=..., image_backend=...)

# Launch the drag-and-drop GUI from Python:
# from uia_anchor.gui import run_gui
# run_gui(ocr_fallback=True, image_fallback=True)
```

### Export a standalone Python replay script

```python
from uia_anchor import MacroStore
from uia_anchor.codegen import macro_to_python_script

macro = MacroStore().require("demo")
script = macro_to_python_script(macro, on_ui_change="relocate", adapt=True)
open("demo-replay.py", "w", encoding="utf-8").write(script)
```

### Pre-flight rehearsal, target explanation, and revision history

```python
from uia_anchor import MacroStore, explain_step_target, rehearse_macro
from uia_anchor.uia_backend import WindowsUIABackend

store = MacroStore()
macro = store.require("demo")
backend = WindowsUIABackend()

# Read-only readiness check across all flat and nested steps (no input sent)
report = rehearse_macro(macro, backend=backend, variables={"query": "invoice"})
print(report["ok"], report["counts"])

# Single-step candidate scoring, container context, and runner-up margin
detail = explain_step_target(backend, macro.steps[0])
print(detail["status"], detail["score"], detail["runner_up_margin"], detail["explanation"])

# Content-hashed revision snapshots (saved automatically on changes)
versions = store.list_versions(macro.macro_id)
diff = store.diff_versions(macro.macro_id, from_version=versions[-1]["version_id"])
print(diff["modified_steps"])
# store.rollback_version(macro.macro_id, version_id=1)
```

### Diagnostics and validation

```python
from uia_anchor import MacroStore
from uia_anchor.diagnostics import doctor, inspect_point, inspect_focused, inspect_query
from uia_anchor.validation import validate_macro
from uia_anchor.uia_backend import WindowsUIABackend

store = MacroStore()
print(doctor(store))

backend = WindowsUIABackend()
print(inspect_focused(backend))
print(inspect_point(backend, 420, 310))
print([el.name for el in inspect_query(backend, "Sign in", role="button", limit=5)])

macro = store.require("demo")
print(validate_macro(macro))
```

### Custom backend / driver for tests

`MacroRecorder` accepts `backend=...` and `ocr_backend=...`; `MacroReplayer` accepts `backend=...`, `driver=...`, and `ocr_backend=...`. See `tests/conftest.py` for `FakeBackend` / `FakeDriver` and `tests/test_ocr_and_gui.py` for `FakeOCRBackend`. The test suite runs without a real desktop.

---

## Event input format

`MacroRecorder.record_demonstration_event(event)` accepts dictionaries:

| `type` | Required fields | Optional fields | Resulting step |
|--------|-----------------|-----------------|----------------|
| `move` / `hover` | `x`, `y` | `record_step`, `ts` | `move` (when `record_step=True`), or tracks hover context for hover-reveal `move` synthesis |
| `click` | `x`, `y` | `button` (`left`/`right`/`middle`), `source` (`hook` enables double-click coalescing) | `click` (or `double_click` when coalesced) |
| `double_click` | `x`, `y` | `button` | `double_click` |
| `right_click` | `x`, `y` | — | `right_click` |
| `scroll` | `x`, `y`, `dx`/`dy` | — | `scroll` |
| `type_text` / `text` | `text` | `x`, `y` fallback for anchor probe | `type_text` |
| `char` / `type_char` | `char` or `text` | `x`, `y` | Appended to active `type_text` buffer |
| `press_key` / `key` / `special_key` | `key` | `x`, `y` | `press_key` |
| `hotkey` | `keys` (list) | `x`, `y` | `hotkey` |

Typing buffers are flushed automatically on clicks, scroll, special keys, hotkeys, and `stop()`. Events targeting password controls or sensitive windows are skipped and counted in `skipped_sensitive`.

---

## Macro file format

Default location: `~/.uia_anchor/macros.json` (override with `--store` or `UIA_ANCHOR_STORE`).

```json
{
  "schema_version": 2,
  "saved_at": 1798400000.0,
  "macros": [
    {
      "schema_version": 2,
      "macro_id": "a1b2c3d4e5f6",
      "name": "sign-in",
      "description": "Sign in to the demo app",
      "created_at": 1798400000.0,
      "updated_at": 1798400000.0,
      "steps": [
        {
          "step_index": 1,
          "action": "click",
          "x": 420,
          "y": 310,
          "button": "left",
          "text": "",
          "key": "",
          "keys": [],
          "scroll_dx": 0,
          "scroll_dy": 0,
          "wait_before_ms": 0,
          "post_delay_ms": 120,
          "anchor": {
            "name": "Sign in",
            "role": "button",
            "automation_id": "btnSignIn",
            "runtime_id": "r:42.12345.1",
            "control_type_id": 50000,
            "class_name": "Button",
            "app_name": "DemoApp",
            "window_title": "Demo",
            "role_ordinal": 0,
            "bbox": {"x": 360, "y": 290, "width": 120, "height": 40},
            "pressed_before": "",
            "is_password": false,
            "sensitive": false,
            "ocr_text": "Sign in",
            "ocr_bbox": {"x": 380, "y": 298, "width": 80, "height": 22},
            "image_template": "iVBORw0KGgoAAAANSUhEUg...",
            "image_bbox": {"x": 388, "y": 290, "width": 64, "height": 40},
            "image_offset": [32, 20],
            "click_rel": [0.5, 0.5],
            "window_bbox": {"x": 100, "y": 80, "width": 900, "height": 640},
            "semantic_target": "",
            "vlm_bbox": {"x": 0, "y": 0, "width": 0, "height": 0},
            "container_name": "Account",
            "container_role": "group",
            "container_automation_id": "grpAccount",
            "safe_click_rel": [],
            "heal_count": 0,
            "last_heal_source": ""
          },
          "post_condition": {
            "expected_toggle_after": "",
            "expected_focus_automation_id": "",
            "expected_focus_name": "",
            "expected_window_title": "",
            "expected_value": "",
            "note": ""
          },
          "sensitive": false,
          "clear_first": false,
          "meta": {"source": "demonstration"}
        }
      ],
      "meta": {"apps": ["DemoApp"], "skipped_sensitive": 0}
    }
  ]
}
```

Paused replay state is saved separately at `<store>.paused.json` (including `macro_revision`, `step_fingerprint`, and `phase`: `before_action`, `after_action`, or `dispatched`), so resuming from a new CLI process works safely; corrupt pause checkpoints are quarantined to `<store>.paused.json.corrupt`. Content-hashed, secret-redacted macro revision snapshots are stored at `<store>.versions.json` (with corrupt-file quarantine to `<store>.versions.json.corrupt`). If the main store file is corrupted, it is moved to `<store>.corrupt` and a `StoreError` is raised.

---

## Diagnostics: doctor and inspect

`uia-anchor doctor` returns a JSON object with:

- `ok`: boolean summary (UIA dependency present, live UIA accessible, store readable)
- `version`, `python`, `platform`, `is_windows`, `is_admin`, `dpi_awareness`
- `dependencies`: availability of `uiautomation` and `pynput`
- `ocr`: optional OCR backend availability/reason (`winocr` + `PIL`), installed offline `languages`, and `native_vietnamese` flag
- `image`: optional image-template backend availability/reason (`numpy` + `PIL`)
- `vlm`: optional offline local VLM backend availability and supported adapters
- `excel`: `.xlsx` availability (`openpyxl`)
- `store`: path, existence, macro count, `versions_exists`, paused replay flag and metadata (`phase`, `reason`, `macro_modified_since_pause`)
- `foreground`: foreground app name, window title, focused control summary
- `live_uia`: `{ok, error}`

`inspect` outputs a normalized element summary:

```json
{
  "role": "button",
  "name": "Sign in",
  "automation_id": "btnSignIn",
  "runtime_id": "r:42.12345.1",
  "control_type_id": 50000,
  "class_name": "Button",
  "bbox": {"x": 360, "y": 290, "width": 120, "height": 40},
  "enabled": true,
  "focused": false,
  "is_password": false,
  "value": "",
  "app_name": "DemoApp",
  "window_title": "Demo",
  "container_name": "Account",
  "container_role": "group",
  "container_automation_id": "grpAccount"
}
```

Non-toggle control values are intentionally masked in the diagnostic summary.

---

## Replay behavior and policies

### Policy `on_ui_change`

| Policy | Behavior |
|--------|----------|
| `relocate` (default) | Use the live target location when found by UIA even if drift exceeds threshold. If the target cannot be found at all, pause and persist state. |
| `pause` | Pause before acting if drift exceeds threshold, pre-state mismatches, target is missing/disabled, or a post-condition fails. |
| `fail` | Return `status: "failed"` with a reason for drift, missing/disabled target, pre-state mismatch, or post-condition failure. |

### Verification details

- **Anchor resolution:** candidates are scored by `runtime_id` → `automation_id` → `name` (with dynamic-counter `family_key` matching and bilingual opposite-polarity guard) → `role` → enclosing `container_name` / `container_automation_id` → `role_ordinal` → `class_name` / `control_type_id` → `window_bbox`-translated proximity. With `--strict-ambiguity`, two distinct controls tying closely on score pause (`ambiguous_target`) instead of guessing.
- **Unified pre-click verification (all lanes):** before executing `click`, `double_click`, `right_click`, or a focusing click in `type_text`, `pre_click.py` probes the target point across UIA, OCR, image-template, VLM, and coordinate lanes — preserving intentional child-icon clicks (`×`, `⋮`, `Emoji`, `Send`), dodging unintended overlapping child buttons while learning `anchor.safe_click_rel` (logging `cross_role_blocker_guarded` or pausing with `blocked_by_child_control`), blocking unexpected password/sensitive hits (`unexpected_sensitive_target`), preserving negative multi-monitor coordinates, and checking foreign covering windows when `--check-obstruction` is set (`window_obstructed`).
- **OCR fallback:** when UIA resolution fails (or an anchor has no UIA identity) and `anchor.ocr_text` exists, the replayer searches the screen with offline Windows OCR (`ocr_fallback_used`). Matching preserves ASCII `en-US` OCR tolerance (e.g. `"Đăng nhập"` ↔ `"dang nhap"`) while rejecting conflicting explicit diacritics (e.g. `"Bản nháp"` vs `"Bàn nhập"`).
- **Image-template fallback:** if UIA and OCR still fail and `anchor.image_template` exists, the replayer runs local numpy FFT normalized cross-correlation (fast-path `1.0×` within 600 px, minimum score 0.82, rejecting 1D stripe/flat templates), automatically retrying common Windows DPI scales (`0.8×`, `1.25×`, `0.67×`, `1.5×`) with proportional `image_offset` scaling (`image_fallback_used`).
- **Self-healing & circuit breaker:** after a confident OCR, image-template, or local VLM fallback match, `self_heal.py` re-probes UIA at the matched point and persists healed metadata including container context (`anchor_self_healed`). `ClickCircuitBreaker` trips (`circuit_breaker_tripped`) if the same target fails repeatedly inside loops.
- **Drift:** Euclidean distance between the recorded anchor reference point and the resolved target (for UIA anchors, uses the minimum of resolved point drift and bbox-center drift so wide-control `click_rel` offsets and overlap-avoiding nudges on unmoved controls do not trigger false drift). Default threshold is 48 px.
- **Pre-state & idempotency:** if `pressed_before` (`pressed=on`/`pressed=off`) mismatches the live toggle state, replay pauses (or fails under `fail`) unless `--idempotent-toggles` skips an already-satisfied toggle (`already_satisfied`). With `--idempotent-typing`, typing is skipped when a non-password input already contains the exact text.
- **Post-condition & nested focus:** after an action, verifies `expected_toggle_after` strictly, `expected_value` (with browser omnibox URL normalization and without logging contents), focus expectations (recognizing nested editable children inside wrapper containers via `is_nested_editable_focus`), and `expected_window_title`.
- **Crash-safe pause & resume:** pause state records `macro_revision`, `step_fingerprint`, and `phase` (`before_action`, `after_action`, or `dispatched` for mid-action interruptions including nested `If`/`Loop` cursors). Resuming refuses modified macros (`macro_modified_since_pause`) unless `--allow-modified` is passed; for `dispatched` checkpoints, it checks the post-condition first to skip duplicate clicks (`inflight_verified_already_applied`) or pauses with `uncertain_inflight_step` unless `--retry-inflight` is given.
- **Manual pause/stop:** `request_pause()`, `resume_manual()`, and `request_stop()` are available on `MacroReplayer`.

### Replay result

`ReplayResult.to_dict()` fields:

`ok`, `status` (`completed`/`paused`/`failed`), `macro_id`, `macro_name`, `steps_done`, `total_steps`, `paused_on_step`, `reason`, `dry_run`, `log`.

Example log events: `step_ok`, `dry_run_plan`, `drift_detected`, `target_settled`, `anchor_missing`, `target_disabled`, `ambiguous_target`, `pre_state_mismatch`, `already_satisfied`, `cross_role_blocker_guarded`, `blocked_by_child_control`, `window_obstructed`, `unexpected_sensitive_target`, `circuit_breaker_tripped`, `non_editable_focus`, `window_context_mismatch`, `post_condition_failed`, `anchor_adapted`, `anchor_self_healed`, `ocr_fallback_used`, `image_fallback_used`, `vlm_fallback_used`, `inflight_verified_already_applied`, `paused`, `failed`.

---

## Security and privacy

- **Password fields are never recorded:** UIA `IsPassword`, password-related names/automation ids, masked values (`•••`), and known password-manager/incognito window titles are skipped. Skipped events increment `skipped_sensitive`.
- **Sensitive steps cannot be replayed:** if an imported macro contains a step or anchor marked `sensitive` or `is_password`, replay fails with `sensitive_step_not_replayable`.
- **No typed text in replay logs:** log entries record action names, counts, points, scores, and timing metadata; not the typed string.
- **Diagnostics mask values:** `doctor` and `inspect` only expose toggle states (`pressed=on/off`), not arbitrary text values.
- **Local-only and key-free:** no cloud AI provider, API keys, environment credentials, telemetry, or network calls exist in the runtime. The optional OCR fallback uses only the offline Windows OCR engine (`winocr`) on a local screenshot crop; image-template fallback uses local `Pillow` + `numpy` math only; the optional VLM fallback accepts local model files only (URLs rejected, SHA-256 verification supported). Screenshot/template capture happens only for non-sensitive click steps after the sensitive-field guard passes, and sensitive UI regions are masked in memory before local VLM inference.
- **Local-only storage:** macro JSON files are stored in plaintext by default; protect your user profile/disk accordingly. `.env` and key files are excluded by `.gitignore`.
- **Review imported macros:** a macro is a sequence of input actions. Import macros only from sources you trust.
- **Privilege boundary:** UIAAnchor does not bypass Windows security controls. Elevated apps require an elevated process; UIPI restrictions still apply.
- **Stop hotkey is not recorded:** in CLI mode the stop shortcut triggers stop without adding a macro step.

---

## Known limitations

- Applications running elevated (Administrator) cannot be inspected or driven from a normal-integrity process due to UIPI.
- Canvas, remote desktop sessions, games, and owner-drawn controls may not expose a UIA tree; such steps fall back to recorded coordinates only.
- Virtualized web lists may reuse control instances; prefer stable text/`automation_id` anchors and validate before relying on long macros.
- Mixed-DPI multi-monitor setups can still have edge cases, although UIAAnchor enables per-monitor DPI awareness. UIA bounding rectangles are physical pixels.
- Windows-only runtime: `WindowsUIABackend` requires Windows and the `uiautomation` package. Tests run on any OS with fakes.
- UIA text extraction may be slow on very large trees; default recording does not walk the full tree per click, and replay searches are bounded.
- The macro store is not encrypted.
- OCR fallback is optional (needs the `[ocr]` extra on Windows) and uses Windows OCR, which works best on clearly rendered text; OCR quality depends on font size, contrast, language pack, and DPI.
- Image-template fallback is optional (needs `[image]`: Pillow + numpy). It is grayscale normalized cross-correlation with multi-scale DPI retry (`0.8×`, `1.25×`, `0.67×`, `1.5×`) for common Windows scaling transitions, not rotation-invariant AI vision: it works best for stable icons/small UI regions within 600 px of the recorded location under the same theme. Major theme inversions or animations may reduce match scores.
- If OCR and image matching are unavailable or find nothing, coordinate-only anchors are used when UIA identity is unavailable.
- Local VLM fallback is opt-in and requires the user to supply a compatible local model file/directory and optional runtime extra; no model weights are bundled with UIAAnchor. Inference speed and quality depend on the chosen model, quantization, image size, and CPU/GPU hardware.
- The Tkinter GUI is Windows-desktop friendly; headless sessions should use the CLI/API (`--headless` or `UIAAnchorCLI.exe`).

---

## Project structure

```text
uia-anchor/
├── .github/workflows/
│   ├── release.yml               # Windows tag release build + smoke-test + publish
│   └── tests.yml                 # Windows CI: ruff + pytest
├── CHANGELOG.md
├── LICENSE
├── README.md
├── pyproject.toml
├── docs/
│   ├── demo-live.gif             # live Win32 + Windows UIA demo animation (top of README)
│   ├── demo-live.mp4             # H.264 MP4 copy of the live Win32 + Windows UIA demo
│   ├── PUBLISHING.md             # PyPI + WinGet + GitHub Release publishing guide
│   ├── task_scheduler_sample.xml # sample Windows Task Scheduler definition
│   └── launch/                   # ready-to-adapt launch posts (EN + VI)
├── packaging/
│   ├── build_exe.ps1             # PyInstaller build script for UIAAnchor.exe + UIAAnchorCLI.exe
│   ├── generate_demo_gif.py      # records docs/demo-live.gif and docs/demo-live.mp4
│   ├── headless_entry.py         # console/headless exe entry point (no Tkinter)
│   ├── windows_entry.py          # GUI exe entry point (GUI by default, CLI args forwarded)
│   └── winget/                   # portable WinGet manifests for minhchi002.UIAAnchor
├── samples/                      # sample macro templates + CSV + README
├── src/uia_anchor/
│   ├── __init__.py               # public API exports + version
│   ├── __main__.py               # python -m uia_anchor
│   ├── cli.py                    # uia-anchor CLI commands
│   ├── codegen.py                # export macro as standalone Python replay script
│   ├── conditions.py             # safe declarative condition evaluator (no eval)
│   ├── data_table.py             # CSV (utf-8-sig) and optional Excel (.xlsx) helpers
│   ├── diagnostics.py            # doctor / inspect helpers
│   ├── engine.py                 # GUI-free stack-based data-driven workflow engine
│   ├── gui.py                    # Tkinter drag-and-drop macro manager
│   ├── gui_logic.py              # testable GUI step and nested block operations
│   ├── headless.py               # lockfile, JSONL logs, export-exe, Task Scheduler helpers
│   ├── input_driver.py           # PynputInputDriver playback abstraction
│   ├── models.py                 # schema v2 models, migration, anchors, steps, ReplayResult
│   ├── ocr_backend.py            # optional offline Windows OCR fallback (diacritic-safe ranking)
│   ├── pre_click.py              # all-lane pre-click verifier, child-intent guard, circuit breaker
│   ├── recorder.py               # MacroRecorder (hooks + normalized event API)
│   ├── rehearsal.py              # read-only pre-flight rehearsal and target explanation
│   ├── replayer.py               # MacroReplayer (UIA -> OCR -> Image -> VLM, self-heal, crash-safe)
│   ├── self_heal.py              # safe UIA anchor self-healing after fallback matches
│   ├── storage.py                # atomic MacroStore, paused state, revision snapshots/diff/rollback
│   ├── uia_backend.py            # Windows UIA backend, scoring, safe click, resolve/wait
│   ├── validation.py             # macro validation (flat and nested blocks)
│   ├── variables.py              # safe ${...} template rendering and TableRow
│   ├── verify.py                 # privacy checks, ordinal, post-condition verification
│   ├── vision_backend.py         # optional offline image-template matching (numpy FFT NCC)
│   └── vlm_backend.py            # optional offline local VLM adapters (no network/keys)
└── tests/
    ├── conftest.py               # FakeBackend, FakeDriver, element builder
    ├── test_adaptive_gui_codegen.py
    ├── test_anchor_and_scoring.py
    ├── test_data_driven_engine.py
    ├── test_headless_and_packaging.py
    ├── test_live_windows_real.py
    ├── test_ocr_and_gui.py
    ├── test_recorder.py
    ├── test_replayer.py
    ├── test_self_healing.py
    ├── test_smart_targeting_and_typing.py
    ├── test_storage_cli.py
    ├── test_upgrade_v02.py
    ├── test_v080_upgrades.py
    ├── test_v090_upgrades.py
    ├── test_vision_fallback.py
    └── test_vlm_fallback.py
```

Public exports from `uia_anchor`:

`BBox`, `MacroRecorder`, `MacroReplayer`, `MacroStep`, `MacroStore`, `ReplayResult`, `UIAElementAnchor`, `UIAPostCondition`, `UIElement`, `UserMacro`, `__version__`, `explain_step_target`, `rehearse_macro`.

---

## Development and testing

Run tests:

```bash
pytest
# or explicitly
PYTHONPATH=src python -m pytest
```

Run lint:

```bash
ruff check src tests
```

Current status: **140 tests passing**, `ruff check src tests packaging` clean.

CI workflow (`.github/workflows/tests.yml`) runs on `windows-latest` with Python 3.10 and 3.12:

1. `pip install -e ".[dev]"`
2. `ruff check src tests`
3. `pytest`

OCR and image-template integrations are tested with fake backends so CI does not need a live screen; `numpy` is included in the `dev` extra so the FFT matching math test runs in CI. Install `pip install -e ".[vision]"` for real OCR + image capture on Windows.

Environment variables:

| Variable | Description |
|----------|-------------|
| `UIA_ANCHOR_STORE` | Override default macro store path (`~/.uia_anchor/macros.json`) |

---

## Troubleshooting

- **`doctor` reports `live_uia.ok = false` or `is_admin = false`:**
  - Install dependencies with `pip install -e .`.
  - Run from an interactive Windows desktop session.
  - If targeting an Administrator app, launch your terminal/UIAAnchor as Administrator.
- **Replay pauses with `anchor_missing`:**
  - The recorded control is not in the live UIA tree. Inspect the current screen with `uia-anchor inspect --query ...` or `--point X Y`, then resume after fixing the UI.
- **Replay pauses with `layout_drift_paused`:**
  - The target moved further than `--drift-px`. Use `--on-ui-change relocate` to follow it automatically, or fix the layout and `resume`.
- **Replay fails with `toggle_mismatch`:**
  - The control did not reach the recorded expected state. Check whether the click actually applied, whether the control exposes a toggle pattern, and whether an animation needed a longer wait (`post_verify_timeout_ms` in API).
- **Replay pauses with `non_editable_focus`:**
  - Focus remained on a non-editable control (e.g. a toolbar button) after attempting to focus the input anchor. Click inside the target input field and `resume`, or disable `focus_before_type` only if intentional.
- **Replay fails with `sensitive_focus_blocked`:**
  - A password field or sensitive window gained focus before typing; typing is blocked by design.
- **Replay pauses or fails with `window_context_mismatch`:**
  - With `--strict-window`, the foreground application changed away from the recorded anchor's `app_name`. Restore the target window and `resume`, or omit `--strict-window`.
- **Replay fails with `window_title_mismatch` or `window_title_unavailable`:**
  - The post-condition's `expected_window_title` did not match the live foreground/control window title (or no title was exposed).
- **Replay pauses with `ambiguous_target`:**
  - With `--strict-ambiguity`, two distinct live controls scored nearly identically. Record/add `container_name`, `automation_id`, or `role_ordinal`, or inspect candidates via `uia-anchor explain NAME --step N`.
- **Replay pauses with `blocked_by_child_control` or `window_obstructed`:**
  - An overlapping child button fully covered the planned point with no safe interior point, or (with `--check-obstruction`) a foreign top-level window covered the click point. Uncover the target and `resume`.
- **Replay fails with `unexpected_sensitive_target`:**
  - A fallback or coordinate click landed unexpectedly on a password or sensitive control; replay stopped before sending input.
- **Resume fails with `macro_modified_since_pause` or pauses with `uncertain_inflight_step`:**
  - The macro changed after pausing (pass `--allow-modified` only after reviewing the diff via `uia-anchor diff`), or a prior run was interrupted mid-dispatch without a verifiable post-condition (verify the UI manually, then pass `--retry-inflight` only if the step did not apply).
- **Replay fails with `sensitive_step_not_replayable`:**
  - An imported macro contains a step marked sensitive/password; it will not be executed by design.
- **`resume` says `no_paused_replay`:**
  - No paused state exists next to the store being used. Check `--store` path / `UIA_ANCHOR_STORE`.
- **`import` reports duplicate/renamed macro:**
  - A macro with the same id already exists. Use `--overwrite` to replace it, or accept the new imported id.
- **OCR fallback is not active:**
  - Install the optional extra: `pip install -e ".[ocr]"` (Windows only), then check `uia-anchor doctor` → `ocr.available`. The CLI enables OCR by default when available; pass `--no-ocr` to disable it.
- **Image-template fallback is not active:**
  - Install `pip install -e ".[image]"`, then check `uia-anchor doctor` → `image.available`. Pass `--no-image` to disable template capture/matching; use `pip install -e ".[vision]"` for both fallbacks.
- **`uia-anchor gui` fails to open:**
  - Ensure Tkinter is present in the Python installation (standard on Windows Python). On a headless/remote session use CLI commands instead.

---

## License

MIT License. Copyright (c) 2026 minhchi002. See [LICENSE](LICENSE) for the full text.
