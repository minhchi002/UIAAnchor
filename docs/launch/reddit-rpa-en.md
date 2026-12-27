# Reddit post (r/RPA, r/automation, r/Windows, r/opensource)

**Title:** UIAAnchor – Windows UIA-verified macro recorder with drag-and-drop GUI, offline OCR & image fallback (no API keys)

**Body:**

I built UIAAnchor, an open-source Windows macro recorder/replayer that anchors each recorded step to Microsoft UI Automation (UIA) controls instead of plain screen coordinates.

What makes it different from coordinate-only macro tools:

- **UIA-first replay:** records `runtime_id`, `automation_id`, `name`, `role`, `bbox`, and toggle state (`pressed=on/off`), then re-locates the live control during replay.
- **Drift detection & policies:** if a target moved or disappeared, choose `relocate`, `pause`, or `fail`. Pause state is persisted, so `resume` works from a separate process.
- **Post-action verification:** checks toggle/focus expectations after clicks (`post_condition`), and writes adaptive updated anchors back to the macro with `--adapt`.
- **Offline OCR fallback:** when UIA cannot find a target, it uses Windows OCR (`winocr` + Pillow) on a local screenshot crop. No cloud service.
- **Offline image-template fallback:** if UIA and OCR both fail, it runs local numpy FFT normalized cross-correlation against a small grayscale template captured at record time. No AI API, no network calls.
- **Drag-and-drop GUI:** Tkinter manager with step reordering, edit-step dialog, undo/redo, macro filter, duplicate macro, dry-run/replay/resume, import/export JSON, and `.py` replay-script export.
- **Privacy guard:** skips password fields, password-manager/incognito windows, and masked values; typed text is not written to replay logs.
- **Completely local & key-free:** no AI provider, no API keys, no telemetry, no network requests. MIT licensed.

Quick try on Windows 10/11:

1. Download `UIAAnchor.exe` from the latest release and double-click it (no Python required):
   https://github.com/minhchi002/UIAAnchor/releases/latest
2. Click **Record Macro**, perform a few actions, stop with `Ctrl+C`, then try **Dry Run** and **Replay**.

Note: the `.exe` is unsigned, so SmartScreen may show a prompt — choose **More info → Run anyway**. Python users can download the wheel/sdist from the same release or install from source.

Repo + English docs + demo GIF:
https://github.com/minhchi002/UIAAnchor

I would appreciate feedback on real-world apps where UIA is weak (electron/web/custom-drawn controls) or on features you would want next. Issues and PRs are welcome.
