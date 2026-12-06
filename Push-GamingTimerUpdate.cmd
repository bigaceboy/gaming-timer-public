@echo off
setlocal
REM Privacy: the hostnames, device names and names in this public copy are placeholders
REM on purpose, to protect a child's privacy; set your own values in config/secrets.
REM Example URL: https://your-child-pc.your-tailnet.ts.net
title Push Gaming Timer update to the child PC
cd /d "%~dp0"

echo.
echo ========================================
echo   Push Gaming Timer update
echo ========================================
echo This zips the latest bundle and sends it
echo to the child PC over Tailscale.
echo No Remote Desktop needed.
echo Set CHILD_UPDATE_URL or gaming-timer.local.json
echo before running. Example:
echo   https://your-child-pc.your-tailnet.ts.net
echo.

set "PS1=%~dp0scripts\Push-GamingTimerUpdate.ps1"
if not exist "%PS1%" set "PS1=%~dp0Push-GamingTimerUpdate.ps1"
if not exist "%PS1%" (
  echo Could not find Push-GamingTimerUpdate.ps1
  echo Expected next to this file or in scripts\
  echo.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%"
set "ERR=%ERRORLEVEL%"
echo.
if "%ERR%"=="0" (
  echo Done. The timer should restart in about a minute.
  echo Refresh the phone dashboard after that.
) else (
  echo Push failed. The child PC must already have the Tailscale
  echo receiver update installed, and Tailscale Funnel must
  echo be up. See the message above.
)
echo.
pause
endlocal & exit /b %ERR%
