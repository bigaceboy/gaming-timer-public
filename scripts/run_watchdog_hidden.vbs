' Launches the Gaming Timer watchdog with no visible console window.
Set shell = CreateObject("Wscript.Shell")
runnerDir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\GamingTimerDesktopAgent"
scriptPath = runnerDir & "\gaming_timer_watchdog.ps1"
psCmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & scriptPath & """"
shell.Run psCmd, 0, False