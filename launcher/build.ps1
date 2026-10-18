# Builds AgrocastLauncher.exe (one file, no Python needed on the laptop).
# Run from the repository root:   powershell -ExecutionPolicy Bypass -File launcher\build.ps1
$ErrorActionPreference = "Stop"
$py = ".venv\Scripts\python.exe"
& $py -m pip install --quiet pyinstaller
& $py -m PyInstaller --noconfirm --onefile --windowed --name AgrocastLauncher `
    --distpath launcher\dist --workpath launcher\build --specpath launcher\build `
    --paths launcher launcher\run_launcher.py
Write-Host "Built launcher\dist\AgrocastLauncher.exe"
Write-Host "Upload it to central (see docs/SETUP.md): clients then download it from their portal with their drone's settings built in."
