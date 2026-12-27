# Building a Windows macro recorder that verifies UI Automation state

**Tags:** windows, automation, python, opensource

Most macro tools record `(x, y)` coordinates and replay them. That works until a window moves, a toolbar wraps, a panel opens, or DPI scaling changes.

I built **UIAAnchor** to take a different approach: record human actions, anchor each step to Windows UI Automation (UIA) controls, and verify the live UI state during replay.

## What a step stores

At record time a click step captures the target's UIA identity and geometry:

- `name`, `role`, `automation_id`, `runtime_id`, `control_type_id`, `class_name`
- `app_name`, `window_title`, bounding box
- `pressed_before` (`pressed=on` / `pressed=off`) for toggleable controls
- optional `post_condition` learned after the action

It also captures optional fallback metadata from local screenshot crops:

- `ocr_text` / `ocr_bbox` via offline Windows OCR (`winocr` + Pillow)
- `image_template` / `image_bbox` / `image_offset` via Pillow grayscale PNG

## Replay pipeline

1. Resolve the live control in the UIA tree by scoring candidates against the recorded anchor.
2. If UIA fails, try OCR text matching; if that fails, try image-template matching using numpy FFT normalized cross-correlation.
3. Check recorded pre-state (`pressed=on/off`).
4. Detect layout drift against the recorded reference point. Policy is one of `relocate`, `pause`, or `fail`.
5. Execute the input via `pynput` (or stop here in `dry_run`).
6. Verify post-action toggle/focus expectations.
7. With `--adapt`, update the stored anchor metadata with the live target and persist it.

Pause conditions are persisted next to the macro store, so `resume` works from a new CLI process. If a post-condition failed after an action already ran, resume starts from the next step to avoid duplicate clicks.

## Privacy and local-only design

- Password fields (`IsPassword`), password-manager/incognito titles, and masked values are skipped.
- Typed text is not logged during replay (only action metadata/points/scores/timing).
- No AI provider, no API keys, no telemetry, no network calls.
- The macro store is local JSON.

## Interfaces

- **Drag-and-drop Tkinter GUI:** `uia-anchor gui` — reorder steps, edit a step by double-clicking, undo/redo (`Ctrl+Z` / `Ctrl+Y`), filter macros, duplicate macro, dry-run/replay/resume, adapt checkbox, import/export JSON, export a standalone `.py` replay script.
- **CLI:** `record`, `list`, `show`, `validate`, `doctor`, `inspect`, `replay`, `resume`, `gui`, `delete`, `export`, `export-script`, `import`.
- **Single-file Windows executable:** `UIAAnchor.exe` in Releases, built with PyInstaller, bundling UIA + OCR + image fallbacks.

## Try it

- Repo: https://github.com/minhchi002/UIAAnchor
- Latest release: https://github.com/minhchi002/UIAAnchor/releases/latest
- README has an illustrative demo GIF, macro file schema, CLI reference, and Python API examples.
- Sample macro templates live in `samples/`.

Feedback is welcome, especially examples where UIA trees are sparse and OCR/image matching matters.
