param(
    [string]$OutputExe = "dist\GamingTimerDesktopAgent.exe"
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host 'Missing virtual environment. Run:' -ForegroundColor Red
    Write-Host '  python -m venv .venv' -ForegroundColor Yellow
    Write-Host '  .\.venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
    exit 1
}

& $python -m pip install pyinstaller --quiet
& $python -m PyInstaller `
    --noconfirm `
    --onefile `
    --windowed `
    --name GamingTimerDesktopAgent `
    desktop_agent/main.py

$built = Join-Path $projectRoot 'dist\GamingTimerDesktopAgent.exe'
if (-not (Test-Path $built)) {
    throw 'PyInstaller did not produce dist\GamingTimerDesktopAgent.exe'
}

Write-Host "Built: $built" -ForegroundColor Green