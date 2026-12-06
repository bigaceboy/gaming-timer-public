param(
  [string]$OutputDir = "dist\desktop-agent-bundle",
  [string]$ApiBaseUrl = "",
  [string]$DeviceId = "child-pc"
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

# Privacy: the hostnames, device names and names in this public copy are placeholders
# on purpose, to protect a child's privacy; set your own values in config/secrets.
# Example API base URL: https://your-parent-pc.your-tailnet.ts.net
# (gaming-timer.local.json apiBaseUrl, or GAMING_TIMER_API_BASE_URL). No built-in hostname.
function Get-GamingTimerLocalConfig {
  param([string]$Root)
  if (-not $Root) { return $null }
  $path = Join-Path $Root 'gaming-timer.local.json'
  if (-not (Test-Path -LiteralPath $path)) { return $null }
  try {
    return Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
  }
  catch {
    throw "Could not read ${path}: $($_.Exception.Message)"
  }
}

if (-not $ApiBaseUrl) {
  if ($env:GAMING_TIMER_API_BASE_URL) {
    $ApiBaseUrl = $env:GAMING_TIMER_API_BASE_URL
  }
  else {
    $localConfig = Get-GamingTimerLocalConfig -Root $projectRoot
    if ($localConfig -and $localConfig.apiBaseUrl) {
      $ApiBaseUrl = ([string]$localConfig.apiBaseUrl).Trim()
    }
    else {
      try {
        $tailscaleExe = "C:\Program Files\Tailscale\tailscale.exe"
        if (Test-Path $tailscaleExe) {
          $statusJson = & $tailscaleExe status --json | ConvertFrom-Json
          $dnsName = ($statusJson.Self.DNSName -replace '\.$', '')
          if ($dnsName) {
            $ApiBaseUrl = "https://$dnsName"
          }
        }
      }
      catch {
        # Optional. The child agent still talks to localhost.
      }
    }
  }
}

$AgentApiBaseUrl = "http://127.0.0.1:8000"

$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) {
        $python = $cmd.Source
        Write-Host "Using system Python: $python" -ForegroundColor Yellow
    }
    else {
        Write-Host "Missing virtual environment Python at: $python" -ForegroundColor Red
        Write-Host "Create it first: python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt" -ForegroundColor Yellow
        exit 1
    }
}

$alarmSoundFiles = @(
  "mixkit-ambulance-siren-us-1642.wav",
  "soundreality-civil-defense-siren-128262.mp3",
  "ribhavagrawal-alarm-siren-sound-effect-type-01-294194.mp3",
  "11325622-air-raid-siren-sound-effect-241383.mp3"
)

& $python -m pip install pyinstaller
& $python -m PyInstaller --noconfirm --onefile --windowed --name GamingTimerDesktopAgent desktop_agent/main.py
& $python -m PyInstaller --noconfirm --onefile --console --name GamingTimerBackend `
    --paths $projectRoot `
    --hidden-import backend `
    --hidden-import backend.main `
    --hidden-import backend.time_status `
    --hidden-import backend.agent_stop `
    --hidden-import python_multipart `
    --hidden-import multipart `
    scripts/backend_entrypoint.py

$builtExePath = Join-Path $projectRoot "dist\GamingTimerDesktopAgent.exe"
$builtBackendExePath = Join-Path $projectRoot "dist\GamingTimerBackend.exe"
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $builtExePath) -or -not (Test-Path $builtBackendExePath)) {
  throw "PyInstaller failed to produce required executables."
}

$bundlePath = Join-Path $projectRoot $OutputDir
New-Item -ItemType Directory -Path $bundlePath -Force | Out-Null
$alarmBundlePath = Join-Path $bundlePath "alarm-sounds"
New-Item -ItemType Directory -Path $alarmBundlePath -Force | Out-Null

Copy-Item -Path $builtExePath -Destination (Join-Path $bundlePath "GamingTimerDesktopAgent.exe") -Force
Copy-Item -Path $builtBackendExePath -Destination (Join-Path $bundlePath "GamingTimerBackend.exe") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\gaming_timer_watchdog.ps1") -Destination (Join-Path $bundlePath "gaming_timer_watchdog.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\setup_watchdog.ps1") -Destination (Join-Path $bundlePath "setup_watchdog.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\setup_agent_autostart.ps1") -Destination (Join-Path $bundlePath "setup_agent_autostart.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\start_desktop_agent.ps1") -Destination (Join-Path $bundlePath "start_desktop_agent.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\start_backend.ps1") -Destination (Join-Path $bundlePath "start_backend.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\Update-GamingTimer.ps1") -Destination (Join-Path $bundlePath "Update-GamingTimer.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\Update-GamingTimer.cmd") -Destination (Join-Path $bundlePath "Update-GamingTimer.cmd") -Force
Copy-Item -Path (Join-Path $projectRoot "scripts\Push-GamingTimerUpdate.ps1") -Destination (Join-Path $bundlePath "Push-GamingTimerUpdate.ps1") -Force
Copy-Item -Path (Join-Path $projectRoot "Push-GamingTimerUpdate.cmd") -Destination (Join-Path $bundlePath "Push-GamingTimerUpdate.cmd") -Force

foreach ($alarmSound in $alarmSoundFiles) {
  $sourcePath = Join-Path $projectRoot $alarmSound
  if (-not (Test-Path $sourcePath)) {
    throw "Missing alarm sound file: $sourcePath"
  }
  Copy-Item -Path $sourcePath -Destination (Join-Path $alarmBundlePath $alarmSound) -Force
}

$envTemplate = @'
# URL the desktop agent on the child's PC should talk to.
# For the standard "everything on the child's PC" distribution this is localhost
# (the backend is also installed and autostarted on the same machine).
GAMING_TIMER_API_BASE_URL={API_BASE_URL}

# Friendly device id shown in the phone dashboard (change per child if you have multiple)
GAMING_TIMER_DEVICE_ID={DEVICE_ID}

# Fallback alarm file used if the backend is unreachable
GAMING_TIMER_ALARM_SOUND_FILE=alarm-sounds\{ALARM_SOUND_FILE}
'@
$envTemplate = $envTemplate.Replace("{API_BASE_URL}", $AgentApiBaseUrl).Replace("{DEVICE_ID}", $DeviceId).Replace("{ALARM_SOUND_FILE}", $alarmSoundFiles[0])
Set-Content -Path (Join-Path $bundlePath "desktop_agent.env") -Value $envTemplate -Encoding UTF8

$runCmd = @'
@echo off
setlocal
REM Keep desktop_agent.env next to this file.
set GAMING_TIMER_API_BASE_URL=
set GAMING_TIMER_DEVICE_ID=
if exist "%~dp0desktop_agent.env" (
  for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0desktop_agent.env") do (
    if not "%%A"=="" if not "%%A:~0,1%%"=="#" set "%%A=%%B"
  )
)
"%~dp0GamingTimerDesktopAgent.exe"
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Run-GamingTimer-Agent.cmd") -Value $runCmd -Encoding ASCII

$runBackendCmd = @'
@echo off
setlocal
set "INSTALL_DIR=%~dp0"
set "BACKEND_DATA_DIR=%INSTALL_DIR%backend-data"
if not exist "%BACKEND_DATA_DIR%" mkdir "%BACKEND_DATA_DIR%"
set "GAMING_TIMER_DB_PATH=%BACKEND_DATA_DIR%\gaming_timer.sqlite3"
"%INSTALL_DIR%GamingTimerBackend.exe"
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Run-GamingTimer-Backend.cmd") -Value $runBackendCmd -Encoding ASCII

$enableBackendAutostartCmd = @'
@echo off
setlocal
set "TASK_NAME=GamingTimer Backend AutoStart"
REM Prefer launcher next to this script (install folder); fall back to LocalAppData.
set "RUN_CMD=%~dp0Run-GamingTimer-Backend.cmd"
if not exist "%RUN_CMD%" set "RUN_CMD=%LocalAppData%\GamingTimerDesktopAgent\Run-GamingTimer-Backend.cmd"

if not exist "%RUN_CMD%" (
  echo Warning: Missing backend launcher: %RUN_CMD%
  echo Backend autostart skipped (non-fatal).
  exit /b 0
)

schtasks /Create /TN "%TASK_NAME%" /TR "%RUN_CMD%" /SC ONLOGON /RL LIMITED /F >nul 2>nul
if errorlevel 1 (
  REM Task may already exist or policy blocked create — try enable only.
  schtasks /Change /TN "%TASK_NAME%" /ENABLE >nul 2>nul
  schtasks /Query /TN "%TASK_NAME%" >nul 2>nul
  if errorlevel 1 (
    echo Warning: Could not register backend autostart task (non-fatal).
    echo Backend can still be started manually or by the watchdog.
    exit /b 0
  )
  echo Backend autostart task already present / enabled.
  exit /b 0
)

echo Backend autostart enabled.
endlocal
exit /b 0
'@
Set-Content -Path (Join-Path $bundlePath "Enable-Backend-Autostart.cmd") -Value $enableBackendAutostartCmd -Encoding ASCII

$disableBackendAutostartCmd = @'
@echo off
setlocal
set "TASK_NAME=GamingTimer Backend AutoStart"
schtasks /Delete /TN "%TASK_NAME%" /F >nul 2>nul
echo Backend autostart removed (if it existed).
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Disable-Backend-Autostart.cmd") -Value $disableBackendAutostartCmd -Encoding ASCII

$enableWatchdogCmd = @'
@echo off
setlocal
REM %~dp0 always ends with \; strip it so PowerShell does not treat \" as an escaped quote.
set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_watchdog.ps1" -InstallDir "%INSTALL_DIR%"
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Enable-Watchdog.cmd") -Value $enableWatchdogCmd -Encoding ASCII

$disableWatchdogCmd = @'
@echo off
setlocal
set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_watchdog.ps1" -InstallDir "%INSTALL_DIR%" -Remove
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Disable-Watchdog.cmd") -Value $disableWatchdogCmd -Encoding ASCII

$enableAgentPersistenceCmd = @'
@echo off
setlocal
REM Strip trailing backslash from install dir before passing to PowerShell (-InstallDir "path\" is broken).
set "INSTALL_DIR=%~dp0"
if "%INSTALL_DIR:~-1%"=="\" set "INSTALL_DIR=%INSTALL_DIR:~0,-1%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_watchdog.ps1" -InstallDir "%INSTALL_DIR%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_agent_autostart.ps1" -InstallDir "%INSTALL_DIR%"
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Enable-Agent-Persistence.cmd") -Value $enableAgentPersistenceCmd -Encoding ASCII

$setupTailscalePs1 = @'
param(
  [int]$LocalPort = 8000,
  [switch]$OpenEnablePage
)

$ErrorActionPreference = 'Stop'
$installDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$tailscaleCandidates = @(
  "C:\Program Files\Tailscale\tailscale.exe",
  "C:\Program Files (x86)\Tailscale\tailscale.exe"
)

$tailscaleExe = $tailscaleCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $tailscaleExe) {
  Write-Host "Tailscale not found. Attempting install via winget..." -ForegroundColor Yellow
  try {
    winget install --id Tailscale.Tailscale -e --accept-package-agreements --accept-source-agreements
  }
  catch {
    Write-Host "Automatic Tailscale install failed. Install Tailscale manually, then run Setup-Tailscale-Funnel.cmd." -ForegroundColor Red
    exit 1
  }
  $tailscaleExe = $tailscaleCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
  if (-not $tailscaleExe) {
    Write-Host "Tailscale still not found after install attempt." -ForegroundColor Red
    exit 1
  }
}

$statusJson = & $tailscaleExe status --json | ConvertFrom-Json
if (-not $statusJson.Self) {
  Write-Host "Tailscale not logged in yet. Launching login flow..." -ForegroundColor Yellow
  & $tailscaleExe up
  $statusJson = & $tailscaleExe status --json | ConvertFrom-Json
}

$dnsName = ($statusJson.Self.DNSName -replace '\.$', '')
if (-not $dnsName) {
  Write-Host "Could not determine node DNS name from Tailscale status." -ForegroundColor Red
  exit 1
}

$funnelOutput = & $tailscaleExe funnel --bg --yes $LocalPort 2>&1
$funnelText = ($funnelOutput | Out-String)

if ($funnelText -match 'Funnel is not enabled on your tailnet') {
  $enableUrl = "https://login.tailscale.com/f/funnel?node=$($statusJson.Self.ID)"
  Write-Host "Funnel is disabled for your tailnet." -ForegroundColor Yellow
  Write-Host "Enable it once here, then rerun Setup-Tailscale-Funnel.cmd:" -ForegroundColor Yellow
  Write-Host "  $enableUrl" -ForegroundColor Cyan
  if ($OpenEnablePage) {
    Start-Process $enableUrl | Out-Null
  }
  exit 2
}

$publicUrl = "https://$dnsName"
Set-Content -Path (Join-Path $installDir "Open-Phone-Dashboard.url") -Value ("[InternetShortcut]`r`nURL={0}`r`n" -f $publicUrl) -Encoding ASCII

$phoneInstallTxt = @"
Phone setup (iPhone):
1) On iPhone Safari, open: $publicUrl
2) Tap Share -> Add to Home Screen
3) Open the new home-screen app icon
"@
Set-Content -Path (Join-Path $installDir "Phone-Install-Instructions.txt") -Value $phoneInstallTxt -Encoding UTF8

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "Tailscale Funnel configured successfully for local port $LocalPort." -ForegroundColor Green
Write-Host ""
Write-Host "PUBLIC PHONE DASHBOARD URL (give this to the iPhones):" -ForegroundColor Green
Write-Host "  $publicUrl" -ForegroundColor Cyan
Write-Host ""
Write-Host "The files Open-Phone-Dashboard.url and Phone-Install-Instructions.txt" -ForegroundColor Green
Write-Host "in this install folder have been updated automatically with the URL above." -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host ""
exit 0
'@
Set-Content -Path (Join-Path $bundlePath "Setup-Tailscale-Funnel.ps1") -Value $setupTailscalePs1 -Encoding UTF8

$setupTailscaleCmd = @'
@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-Tailscale-Funnel.ps1" -OpenEnablePage
if errorlevel 2 (
  echo.
  echo Complete Funnel enable in the browser, then run this setup again.
)
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Setup-Tailscale-Funnel.cmd") -Value $setupTailscaleCmd -Encoding ASCII

$installCmd = @'
@echo off
setlocal

set "SRC=%~dp0"
set "INSTALL_DIR=%LocalAppData%\GamingTimerDesktopAgent"
set "STARTUP_DIR=%AppData%\Microsoft\Windows\Start Menu\Programs\Startup"
set "DESKTOP=%UserProfile%\Desktop"
set "IS_UPDATE=0"
if exist "%INSTALL_DIR%\GamingTimerDesktopAgent.exe" set "IS_UPDATE=1"

echo.
echo ========================================
echo   Gaming Timer - Install
echo ========================================
echo Install folder:
echo   %INSTALL_DIR%
echo.
if "%IS_UPDATE%"=="1" (
  echo NOTE: Gaming Timer is already installed.
  echo For a normal version upgrade that keeps rules and the phone URL,
  echo prefer Update-GamingTimer.cmd from the new bundle folder.
  echo Install never deletes the install folder or backend-data.
  echo Continuing with Install anyway in 5 seconds...
  timeout /t 5 /nobreak >nul
)

echo Stopping any running Gaming Timer processes...
taskkill /IM GamingTimerDesktopAgent.exe /F >nul 2>nul
taskkill /IM GamingTimerBackend.exe /F >nul 2>nul
timeout /t 1 /nobreak >nul

if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"

echo Copying program files...
copy /Y "%SRC%GamingTimerDesktopAgent.exe" "%INSTALL_DIR%\GamingTimerDesktopAgent.exe" >nul
if errorlevel 1 echo ERROR: Could not copy GamingTimerDesktopAgent.exe
copy /Y "%SRC%GamingTimerBackend.exe" "%INSTALL_DIR%\GamingTimerBackend.exe" >nul
if errorlevel 1 echo ERROR: Could not copy GamingTimerBackend.exe
copy /Y "%SRC%Run-GamingTimer-Agent.cmd" "%INSTALL_DIR%\Run-GamingTimer-Agent.cmd" >nul
copy /Y "%SRC%Run-GamingTimer-Backend.cmd" "%INSTALL_DIR%\Run-GamingTimer-Backend.cmd" >nul
copy /Y "%SRC%Enable-Backend-Autostart.cmd" "%INSTALL_DIR%\Enable-Backend-Autostart.cmd" >nul
copy /Y "%SRC%Disable-Backend-Autostart.cmd" "%INSTALL_DIR%\Disable-Backend-Autostart.cmd" >nul
copy /Y "%SRC%gaming_timer_watchdog.ps1" "%INSTALL_DIR%\gaming_timer_watchdog.ps1" >nul
copy /Y "%SRC%setup_watchdog.ps1" "%INSTALL_DIR%\setup_watchdog.ps1" >nul
copy /Y "%SRC%setup_agent_autostart.ps1" "%INSTALL_DIR%\setup_agent_autostart.ps1" >nul
copy /Y "%SRC%start_desktop_agent.ps1" "%INSTALL_DIR%\start_desktop_agent.ps1" >nul
copy /Y "%SRC%start_backend.ps1" "%INSTALL_DIR%\start_backend.ps1" >nul
copy /Y "%SRC%Enable-Watchdog.cmd" "%INSTALL_DIR%\Enable-Watchdog.cmd" >nul
copy /Y "%SRC%Enable-Agent-Persistence.cmd" "%INSTALL_DIR%\Enable-Agent-Persistence.cmd" >nul
copy /Y "%SRC%Disable-Watchdog.cmd" "%INSTALL_DIR%\Disable-Watchdog.cmd" >nul
copy /Y "%SRC%Setup-Tailscale-Funnel.ps1" "%INSTALL_DIR%\Setup-Tailscale-Funnel.ps1" >nul
copy /Y "%SRC%Setup-Tailscale-Funnel.cmd" "%INSTALL_DIR%\Setup-Tailscale-Funnel.cmd" >nul
if exist "%SRC%DANGER-Uninstall-GamingTimer-Agent.cmd" copy /Y "%SRC%DANGER-Uninstall-GamingTimer-Agent.cmd" "%INSTALL_DIR%\DANGER-Uninstall-GamingTimer-Agent.cmd" >nul
if exist "%SRC%Uninstall-GamingTimer-Agent.cmd" copy /Y "%SRC%Uninstall-GamingTimer-Agent.cmd" "%INSTALL_DIR%\Uninstall-GamingTimer-Agent.cmd" >nul
copy /Y "%SRC%Update-GamingTimer.cmd" "%INSTALL_DIR%\Update-GamingTimer.cmd" >nul
copy /Y "%SRC%Update-GamingTimer.ps1" "%INSTALL_DIR%\Update-GamingTimer.ps1" >nul
copy /Y "%SRC%Install-GamingTimer-Agent.cmd" "%INSTALL_DIR%\Install-GamingTimer-Agent.cmd" >nul
if exist "%SRC%INSTALL-INSTRUCTIONS.txt" copy /Y "%SRC%INSTALL-INSTRUCTIONS.txt" "%INSTALL_DIR%\INSTALL-INSTRUCTIONS.txt" >nul

REM NEVER wipe install folder. Preserve config / phone URL / database on re-install.
if not exist "%INSTALL_DIR%\desktop_agent.env" (
  copy /Y "%SRC%desktop_agent.env" "%INSTALL_DIR%\desktop_agent.env" >nul
) else (
  echo Preserved existing desktop_agent.env
)
if not exist "%INSTALL_DIR%\Open-Phone-Dashboard.url" (
  copy /Y "%SRC%Open-Phone-Dashboard.url" "%INSTALL_DIR%\Open-Phone-Dashboard.url" >nul
) else (
  echo Preserved existing Open-Phone-Dashboard.url
)
if not exist "%INSTALL_DIR%\alarm-sounds" mkdir "%INSTALL_DIR%\alarm-sounds"
if not exist "%INSTALL_DIR%\backend-data" mkdir "%INSTALL_DIR%\backend-data"
echo Preserved backend-data if it already existed.
for %%F in ("mixkit-ambulance-siren-us-1642.wav" "soundreality-civil-defense-siren-128262.mp3" "ribhavagrawal-alarm-siren-sound-effect-type-01-294194.mp3" "11325622-air-raid-siren-sound-effect-241383.mp3") do copy /Y "%SRC%alarm-sounds\%%~F" "%INSTALL_DIR%\alarm-sounds\%%~F" >nul

>"%STARTUP_DIR%\Gaming Timer Agent.cmd" echo @echo off
>>"%STARTUP_DIR%\Gaming Timer Agent.cmd" echo call "%%LocalAppData%%\GamingTimerDesktopAgent\Run-GamingTimer-Agent.cmd"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=New-Object -ComObject WScript.Shell; $lnk=$s.CreateShortcut(\"$env:UserProfile\Desktop\Gaming Timer Agent.lnk\"); $lnk.TargetPath=\"$env:LocalAppData\GamingTimerDesktopAgent\Run-GamingTimer-Agent.cmd\"; $lnk.WorkingDirectory=\"$env:LocalAppData\GamingTimerDesktopAgent\"; $lnk.IconLocation=\"$env:LocalAppData\GamingTimerDesktopAgent\GamingTimerDesktopAgent.exe,0\"; $lnk.Save()" >nul 2>nul

echo Enabling backend autostart, agent autostart, and watchdog...
call "%INSTALL_DIR%\Enable-Backend-Autostart.cmd" >nul 2>nul
call "%INSTALL_DIR%\Enable-Agent-Persistence.cmd" >nul 2>nul

REM Also create a scheduled task with highest privileges so the agent can perform
REM admin actions (firewall rules for internet block, etc.) even if the Windows
REM user account is a standard/limited user (recommended for the child's PC).
schtasks /Create /TN "Gaming Timer Agent" /TR "\"%INSTALL_DIR%\Run-GamingTimer-Agent.cmd\"" /SC ONLOGON /RL HIGHEST /F >nul 2>nul
schtasks /Run /TN "Gaming Timer Watchdog" >nul 2>nul

echo.
echo Installed successfully.
echo - Desktop shortcut: Gaming Timer Agent
echo - Auto-start enabled at Windows login for agent (via Startup + scheduled task with highest privileges)
echo - Backend autostart enabled at Windows login (local backend + dashboard)
echo - Watchdog enabled (restarts agent/backend after sleep or if they stop)
echo - Backend + overlay will start now
echo.
if "%IS_UPDATE%"=="0" (
  echo First install: Tailscale/Funnel setup is launching...
  echo After the Funnel setup window finishes successfully, look for the
  echo green "PUBLIC PHONE DASHBOARD URL" line. That is the address to
  echo open in Safari on the iPhones (then Add to Home Screen).
  echo The Open-Phone-Dashboard.url file in the install folder will also
  echo have been updated with the correct address.
  echo.
  start "" "%INSTALL_DIR%\Setup-Tailscale-Funnel.cmd"
) else (
  echo Existing install updated. Skipping Funnel setup so your phone URL stays intact.
  echo For future upgrades prefer Update-GamingTimer.cmd from the new bundle.
  echo.
)
echo The agent is configured to run with highest privileges so it can
echo manage firewall rules (internet block) without the child account
echo needing to be an Administrator.
echo.
echo To fully remove later ^(NOT for upgrades^): run
echo   %INSTALL_DIR%\DANGER-Uninstall-GamingTimer-Agent.cmd
echo That requires typing YES and backs up backend-data first.
echo For upgrades always use Update-GamingTimer.cmd instead.
echo.
echo Starting backend and desktop overlay...
start "" "%INSTALL_DIR%\Run-GamingTimer-Backend.cmd"
timeout /t 2 /nobreak >nul
start "" "%INSTALL_DIR%\Run-GamingTimer-Agent.cmd"
echo.
echo Done. You can close this window.
pause
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "Install-GamingTimer-Agent.cmd") -Value $installCmd -Encoding ASCII

# Hardened uninstall: confirmation + always backup backend-data before any delete.
# Primary name is deliberately scary so it is hard to confuse with Update.
$uninstallCmd = @'
@echo off
setlocal EnableExtensions

set "INSTALL_DIR=%LocalAppData%\GamingTimerDesktopAgent"
set "BACKUP_ROOT=%LocalAppData%\GamingTimerDesktopAgent-DataBackup"
set "STARTUP_ITEM=%AppData%\Microsoft\Windows\Start Menu\Programs\Startup\Gaming Timer Agent.cmd"
set "DESKTOP_LNK=%UserProfile%\Desktop\Gaming Timer Agent.lnk"

echo.
echo ============================================================
echo   DANGER: Gaming Timer FULL UNINSTALL
echo ============================================================
echo.
echo This is NOT an update.
echo For upgrades use Update-GamingTimer.cmd from a new bundle folder.
echo.
echo This will:
echo   1. Stop Gaming Timer processes
echo   2. Remove startup tasks and shortcuts
echo   3. Back up backend-data (rules database) to:
echo        %BACKUP_ROOT%
echo   4. Remove program files under:
echo        %INSTALL_DIR%
echo.
echo Your rules database will be copied to the backup folder first.
echo.
set /p "CONFIRM=Type YES in capital letters to uninstall (anything else cancels): "
if /I not "%CONFIRM%"=="YES" (
  echo.
  echo Cancelled. Nothing was removed.
  pause
  exit /b 1
)

echo.
echo Backing up backend-data before any delete...
if not exist "%BACKUP_ROOT%" mkdir "%BACKUP_ROOT%"
set "STAMP=%DATE:~-4%%DATE:~4,2%%DATE:~7,2%-%TIME:~0,2%%TIME:~3,2%%TIME:~6,2%"
set "STAMP=%STAMP: =0%"
set "STAMP=%STAMP:/=-%"
set "STAMP=%STAMP::=-%"
if exist "%INSTALL_DIR%\backend-data" (
  xcopy "%INSTALL_DIR%\backend-data" "%BACKUP_ROOT%\backend-data-%STAMP%\" /E /I /H /Y >nul
  if errorlevel 1 (
    echo ERROR: Could not back up backend-data. Aborting uninstall to protect your data.
    pause
    exit /b 1
  )
  echo Backup saved to: %BACKUP_ROOT%\backend-data-%STAMP%
) else (
  echo No backend-data folder found to back up.
)

if exist "%STARTUP_ITEM%" del /F /Q "%STARTUP_ITEM%"
if exist "%DESKTOP_LNK%" del /F /Q "%DESKTOP_LNK%"

taskkill /IM GamingTimerDesktopAgent.exe /F >nul 2>nul
taskkill /IM GamingTimerBackend.exe /F >nul 2>nul

set "BACKEND_TASK=GamingTimer Backend AutoStart"
schtasks /Delete /TN "%BACKEND_TASK%" /F >nul 2>nul

set "AGENT_TASK=Gaming Timer Agent"
schtasks /Delete /TN "%AGENT_TASK%" /F >nul 2>nul

set "WATCHDOG_TASK=Gaming Timer Watchdog"
schtasks /Delete /TN "%WATCHDOG_TASK%" /F >nul 2>nul

echo Removing program files (database already backed up if present)...
if exist "%INSTALL_DIR%" (
  rem Prefer deleting known files first; then remove remaining tree.
  rem NEVER run this from Update. Update never calls this script.
  rmdir /S /Q "%INSTALL_DIR%"
)

echo.
echo Gaming Timer Desktop Agent has been uninstalled.
echo Database backup (if any): %BACKUP_ROOT%
echo.
pause
endlocal
'@
Set-Content -Path (Join-Path $bundlePath "DANGER-Uninstall-GamingTimer-Agent.cmd") -Value $uninstallCmd -Encoding ASCII
# Compatibility shim: old name redirects to the confirmed uninstall (still requires YES).
$uninstallShim = @'
@echo off
echo.
echo NOTE: Uninstall was renamed to DANGER-Uninstall-GamingTimer-Agent.cmd
echo so it is harder to confuse with Update.
echo.
if exist "%~dp0DANGER-Uninstall-GamingTimer-Agent.cmd" (
  call "%~dp0DANGER-Uninstall-GamingTimer-Agent.cmd"
  exit /b %ERRORLEVEL%
)
echo ERROR: DANGER-Uninstall-GamingTimer-Agent.cmd not found next to this file.
pause
exit /b 1
'@
Set-Content -Path (Join-Path $bundlePath "Uninstall-GamingTimer-Agent.cmd") -Value $uninstallShim -Encoding ASCII

# --- Generate initial helper files for the bundle ---
# These explain the "backend runs on the child's PC" model.
# The Setup-Tailscale-Funnel script (run automatically on first install on the child's machine)
# will discover that PC's Tailscale DNS name, enable Funnel for port 8000, and OVERWRITE
# Open-Phone-Dashboard.url + Phone-Install-Instructions.txt with the real public URL for phones.
# This means you (the parent) do not need to know the child's future Tailscale name ahead of time.

$initialPhoneUrl = @"
[InternetShortcut]
URL=about:blank
"@
Set-Content -Path (Join-Path $bundlePath "Open-Phone-Dashboard.url") -Value $initialPhoneUrl -Encoding ASCII

$initialPhoneInstallTxt = @"
Phone setup (iPhone) - IMPORTANT
================================

The final public dashboard URL is NOT known at build time.

1. After the installer finishes on the child's PC it will automatically launch
   "Setup-Tailscale-Funnel.cmd".

2. That script will (if needed) install Tailscale, guide login, and publish
   the backend that is now running on the child's PC.

3. When it succeeds it automatically rewrites:
   - Open-Phone-Dashboard.url   (in the install folder)
   - Phone-Install-Instructions.txt

4. Open the rewritten Open-Phone-Dashboard.url (or the instructions file)
   on any PC, or type the printed https://... address into Safari on the iPhone,
   then Share > Add to Home Screen.

After first setup you normally never need to run the Funnel script again
(unless the child's Tailscale node name or Funnel status changes).

Connection reliability tip:
- The child's PC must be on and Tailscale logged in (with Funnel enabled)
  for the phone dashboard to be reachable.
- On the iPhone, if Safari says it cannot connect securely, open the Tailscale
  app on the iPhone and try again.
"@
Set-Content -Path (Join-Path $bundlePath "Phone-Install-Instructions.txt") -Value $initialPhoneInstallTxt -Encoding UTF8

$installInstructions = @"
Gaming Timer install guide (Child PC)
=====================================

This bundle installs BOTH the desktop agent (game timer/overlay/alarms)
AND the backend (rules database + the phone/web dashboard) onto the child's PC.

Intended model
--------------
- Backend + SQLite database + full phone dashboard run on the child's PC.
- The desktop agent on the same PC talks to it locally (localhost).
- On first install, Tailscale Funnel is configured on the child's PC so
  that your iPhones can reach the dashboard at a stable public https URL
  without your (parent) PC needing to be the server.
- Communication after setup: iPhones <-> child's PC only.

What the installer does on the child PC
---------------------------------------
1. Installs everything into %LocalAppData%\GamingTimerDesktopAgent
2. Creates a desktop shortcut ("Gaming Timer Agent")
3. Enables auto-start for the agent at Windows login (Startup folder + scheduled task with "highest privileges" so the agent can do admin-required work like internet firewall blocks)
4. Enables auto-start for the local backend at Windows login (scheduled task)
5. Enables a watchdog (restarts agent/backend after sleep or if they stop)
6. Launches Setup-Tailscale-Funnel.cmd automatically (first time)
7. Launches the agent and backend right away

Install steps on the child's PC (first time only)
-------------------------------------------------
1. Copy this entire folder (or just the .exe from the installer build) to the child PC.
2. Double-click Install-GamingTimer-Agent.cmd (or the GamingTimerDesktopAgent-Setup-....exe).
3. If Windows SmartScreen appears: More info -> Run anyway.
4. Let it finish. Backend + desktop overlay start automatically. A Funnel setup window appears on first install.
5. Complete any Tailscale login / Funnel enable prompts (it can auto-install Tailscale via winget).
6. When the Funnel setup prints a green "Phone dashboard URL: https://..." line,
   note that address (or open the Open-Phone-Dashboard.url that it just updated
   in the install folder).
7. On your iPhone(s): open that https:// address in Safari, Share > Add to Home Screen.

Later upgrades: use Update-GamingTimer.cmd (not Install) so rules and the phone URL stay intact.
The update script also restarts backend, watchdog, and the overlay for you.

After the first successful Funnel setup the phone URL is stable for that child's
Tailscale identity. You usually do not need to re-run Funnel setup on updates.

Updating the child PC later (recommended)
-----------------------------------------
On your (parent) PC after making agent/backend changes:
1. Run Build-Desktop-Agent-Bundle.cmd (or Build-Desktop-Agent-Installer.cmd for a single .exe)
2. Copy the new desktop-agent-bundle folder to the child's PC (USB stick or Desktop is fine).
3. Double-click Update-GamingTimer.cmd (do NOT run it from the already-installed folder).

Update-GamingTimer.cmd will:
- Stop the running desktop overlay and backend
- Copy ONLY program files into %LocalAppData%\GamingTimerDesktopAgent
- NEVER delete the install folder
- Back up backend-data\ to backend-data.backup-* before copying
- Preserve backend-data\, desktop_agent.env, and Open-Phone-Dashboard.url
- Re-enable watchdog + autostart tasks
- Automatically restart backend, watchdog, and the desktop overlay

You do not need to re-run Tailscale Funnel for a normal update.

IMPORTANT: Do NOT run Uninstall or DANGER-Uninstall for upgrades.
Uninstall permanently removes the product (after typing YES and backing up data).

Alternative: re-run Install-GamingTimer-Agent.cmd (also stops processes and preserves
env/phone URL/backend-data if present). Prefer Update-GamingTimer.cmd for day-to-day upgrades.

Manual file replacement (if you only changed certain things):
- GamingTimerDesktopAgent.exe + GamingTimerBackend.exe (most common)
- alarm-sounds\* (if you added/replaced sirens)

Uninstall later (NOT for updates)
---------------------------------
On the child's PC run: DANGER-Uninstall-GamingTimer-Agent.cmd
You must type YES. It backs up backend-data to
%LocalAppData%\GamingTimerDesktopAgent-DataBackup before removing program files.
(Uninstall-GamingTimer-Agent.cmd is a redirect to the same confirmed script.)

Important operational note
--------------------------
Because the backend lives on the child's PC, the phone dashboard is only reachable
when the child's PC is powered on and Tailscale is logged in with Funnel active
for the backend port. If the child turns the PC off, parents cannot view logs
or change rules from the phone until the PC is back on.

If you prefer the backend to live on a parent's PC instead (so phone control
works whenever the parent machine is on), let me know — we can produce a
"remote backend" distribution that points the agent at a known public URL
and skips forcing the local backend on the child.
"@
Set-Content -Path (Join-Path $bundlePath "INSTALL-INSTRUCTIONS.txt") -Value $installInstructions -Encoding UTF8

Write-Host "Desktop agent bundle created at: $bundlePath" -ForegroundColor Green
Write-Host "First install on child: $(Join-Path $bundlePath 'Install-GamingTimer-Agent.cmd')" -ForegroundColor Green
Write-Host "Later updates on child:  $(Join-Path $bundlePath 'Update-GamingTimer.cmd')" -ForegroundColor Green
Write-Host "Single-file installer build: use Build-Desktop-Agent-Installer.cmd" -ForegroundColor Cyan
Write-Host ""
if ($ApiBaseUrl) {
  Write-Host "API base URL hint (child agent still uses http://127.0.0.1:8000): $ApiBaseUrl" -ForegroundColor DarkGray
}
else {
  Write-Host "No API base URL configured. Example: https://your-parent-pc.your-tailnet.ts.net" -ForegroundColor Yellow
}
Write-Host "Note: The initial phone URL files are placeholders." -ForegroundColor Yellow
Write-Host "Setup-Tailscale-Funnel (auto-launched on first child install) will discover the" -ForegroundColor Yellow
Write-Host "child PC's Tailscale name and automatically write the real public phone URL." -ForegroundColor Yellow
