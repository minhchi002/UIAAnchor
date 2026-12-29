# Publishing guide

This document covers distributing UIAAnchor through GitHub Releases, PyPI, and WinGet.

## 1. GitHub Release assets

Current release: https://github.com/minhchi002/UIAAnchor/releases/tag/v0.9.0

Pushing a `v*` tag triggers `.github/workflows/release.yml`, which runs `ruff`, `pytest`, builds both executables (`UIAAnchor.exe` and `UIAAnchorCLI.exe`), smoke-tests them, builds the wheel and sdist, generates `SHA256SUMS.txt`, and publishes the GitHub Release automatically.

Artifacts:

- `UIAAnchor.exe` — single-file windowed GUI built with PyInstaller (`packaging/build_exe.ps1`).
- `UIAAnchorCLI.exe` — single-file console/headless CLI built without Tkinter (`packaging/build_exe.ps1`).
- `uia_anchor-0.9.0-py3-none-any.whl` — Python wheel.
- `uia_anchor-0.9.0.tar.gz` — source distribution.
- `SHA256SUMS.txt` — SHA-256 checksums for all release assets.

Rebuild Python artifacts:

```bash
python -m build --outdir dist
python -m twine check dist/*.whl dist/*.tar.gz
```

Rebuild the executable in a clean Windows venv that has Python 3.10–3.13:

```powershell
python -m venv .venv-build
.venv-build\Scripts\python.exe -m pip install -e ".[vision,excel,packaging]"
powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
```

Smoke-check both frozen executables:

```powershell
.\dist\UIAAnchor.exe --smoke-test .\smoke-gui.json
.\dist\UIAAnchorCLI.exe --smoke-test .\smoke-cli.json
# smoke-gui.json: ok=true, frozen=true, ocr.available=true, image.available=true, excel.available=true, live_uia.ok=true
# smoke-cli.json: ok=true, frozen=true, tkinter_loaded=false
```

Pushing a `v*` tag publishes the Release automatically (two executables, wheel, sdist, and `SHA256SUMS.txt`). The executables are currently unsigned, so the release notes and README mention the Windows SmartScreen prompt.

## 2. PyPI

The distribution name `uia-anchor` is available on PyPI as of this release (no project registered yet). Publishing requires a PyPI account and API token or trusted publishing configuration; no credentials are stored in this repository.

### Option A — API token (manual upload)

Build and check first:

```bash
python -m pip install build twine
python -m build --outdir dist
python -m twine check dist/*.whl dist/*.tar.gz
```

Then configure your PyPI API token locally in your own environment or `~/.pypirc` (never store credentials in this repository) and upload:

```bash
python -m twine upload dist/uia_anchor-0.9.0-py3-none-any.whl dist/uia_anchor-0.9.0.tar.gz
```

### Option B — PyPI Trusted Publishing (GitHub Actions)

1. Create a PyPI account and add a pending trusted publisher for project `uia-anchor`:
   - Owner: `minhchi002`
   - Repository: `UIAAnchor`
   - Workflow: `publish-pypi.yml`
   - Environment: `pypi`
2. Add a workflow that builds the package and calls `pypa/gh-action-pypi-publish@release/v1` with `id-token: write` permission.
3. Run the workflow after setting up trusted publishing.

Once published, update README to mention `pip install uia-anchor`.

## 3. WinGet

A ready-to-submit portable package manifest is included at:

```text
packaging/winget/manifests/m/minhchi002/UIAAnchor/0.9.0/
  minhchi002.UIAAnchor.yaml
  minhchi002.UIAAnchor.installer.yaml
  minhchi002.UIAAnchor.locale.en-US.yaml
```

It references the v0.9.0 `UIAAnchor.exe` Release asset and its SHA-256:

`F00BF20D32D40D622AE791BFB72D702879473845FE59AE9DA978D7B96B98BA69`

Submission steps (requires a GitHub account and `winget` tools):

1. Fork `microsoft/winget-pkgs`.
2. Copy the `manifests/m/minhchi002/UIAAnchor/0.9.0/` folder into the fork at the same path.
3. Validate with `winget validate --manifest <path>` and `winget install --manifest <path>`.
4. Open a Pull Request against `microsoft/winget-pkgs`.

Do not claim `winget install minhchi002.UIAAnchor` works in README until the package is accepted into the WinGet repository.

When publishing a new version, update `PackageVersion`, `InstallerUrl`, `InstallerSha256`, and `ReleaseNotesUrl` in the manifest and add a new version folder.

## 4. Launch kit

Ready-to-adapt launch posts are in `docs/launch/`:

- `reddit-rpa-en.md`
- `show-hn-en.md`
- `devto-en.md`
- `facebook-vi.md`
- `viblo-vi.md`
