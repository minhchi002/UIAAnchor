# Build dist/UIAAnchor.exe (GUI) and dist/UIAAnchorCLI.exe (headless CLI, no Tkinter).
# Usage (from repo root, in a Python 3.10-3.13 venv with the project installed):
#   powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Get-Command python -ErrorAction Stop

& $python.Source -m PyInstaller `
    --noconfirm --clean --onefile --windowed `
    --name UIAAnchor `
    --paths "$root\src" `
    --collect-all uiautomation `
    --collect-all comtypes `
    --collect-all pynput `
    --collect-all winocr `
    --collect-submodules winrt `
    --collect-submodules openpyxl `
    --hidden-import tkinter `
    --hidden-import tkinter.ttk `
    --hidden-import numpy `
    --hidden-import PIL.ImageGrab `
    --distpath "$root\dist" `
    --workpath "$root\build\pyinstaller\gui" `
    --specpath "$root\build\pyinstaller\gui" `
    "$root\packaging\windows_entry.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $python.Source -m PyInstaller `
    --noconfirm --clean --onefile --console `
    --name UIAAnchorCLI `
    --paths "$root\src" `
    --exclude-module tkinter `
    --collect-all uiautomation `
    --collect-all comtypes `
    --collect-all pynput `
    --collect-all winocr `
    --collect-submodules winrt `
    --collect-submodules openpyxl `
    --hidden-import numpy `
    --hidden-import PIL.ImageGrab `
    --distpath "$root\dist" `
    --workpath "$root\build\pyinstaller\cli" `
    --specpath "$root\build\pyinstaller\cli" `
    "$root\packaging\headless_entry.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Built $root\dist\UIAAnchor.exe and $root\dist\UIAAnchorCLI.exe"
