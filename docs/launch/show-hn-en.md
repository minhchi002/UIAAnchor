# Show HN post

**Title:** Show HN: UIAAnchor – UIA-verified Windows macro recorder with offline OCR/image fallback

**Body:**

Hi HN,

I built UIAAnchor (MIT, Windows), a macro recorder/replayer that anchors clicks and keyboard steps to Windows UI Automation controls instead of raw coordinates.

The problem I wanted to solve: traditional macro tools break when a window moves, a dynamic panel opens, or the UI scales differently. UIAAnchor records semantic control metadata (`runtime_id`, `automation_id`, `name`, `role`, bounding box, pressed state) and re-grounds each step during replay. It can pause, relocate, or fail on drift, verify a post-action toggle/focus condition, and optionally adapt the stored anchor after a successful relocated step.

Two practical fallbacks are included for apps with poor UIA trees:

- Offline OCR fallback using Windows OCR (`winocr`) on a local screenshot crop.
- Offline image-template fallback using numpy FFT normalized cross-correlation on a small grayscale template captured around the click.

Everything is local: no AI provider, no API keys, no telemetry, no network calls. It also has a Tkinter drag-and-drop GUI (reorder steps, edit a step, undo/redo, filter macros, dry-run/replay/resume), CLI diagnostics (`doctor`, `inspect`, `validate`), JSON import/export, and a standalone Python replay-script export.

Try it without installing Python: download `UIAAnchor.exe` from https://github.com/minhchi002/UIAAnchor/releases/latest (unsigned, so SmartScreen may warn; More info → Run anyway). Wheel/sdist assets are in the same release.

Repo and full English README with an illustrative demo GIF: https://github.com/minhchi002/UIAAnchor

The repo has 76 tests, Windows CI on Python 3.10 and 3.12, and three sample macro templates. I would love feedback on where replay reliability breaks in real apps and what you would prioritize next.
