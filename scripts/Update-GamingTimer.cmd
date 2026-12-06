@echo off
setlocal
cd /d "%~dp0"
title Gaming Timer Safe Update
echo.
echo ========================================
echo   Gaming Timer - SAFE UPDATE
echo ========================================
echo This only replaces program files.
echo It NEVER deletes the install folder or your rules database.
echo.
echo For upgrades: use THIS script only.
echo Do NOT run Uninstall or DANGER-Uninstall for updates.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Update-GamingTimer.ps1"
set "ERR=%ERRORLEVEL%"
endlocal & exit /b %ERR%
