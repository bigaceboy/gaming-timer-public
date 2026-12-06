$ErrorActionPreference = 'SilentlyContinue'

$installDir = $PSScriptRoot
if ((Split-Path -Leaf $installDir) -eq 'scripts') {
    $installDir = Split-Path -Parent $installDir
}
$rootFile = Join-Path $installDir 'agent_project_root.txt'
if (Test-Path $rootFile) {
    $configuredRoot = (Get-Content $rootFile -Raw).Trim()
    if ($configuredRoot) {
        $installDir = $configuredRoot
    }
}

$runnerDir = Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent'
$agentLauncher = Join-Path $installDir 'Run-GamingTimer-Agent.cmd'
$backendLauncher = Join-Path $installDir 'Run-GamingTimer-Backend.cmd'
$runnerAgentScript = Join-Path $runnerDir 'start_desktop_agent.ps1'
$devAgentScript = Join-Path $installDir 'scripts\start_desktop_agent.ps1'
$runnerBackendScript = Join-Path $runnerDir 'start_backend.ps1'
$devBackendScript = Join-Path $installDir 'scripts\start_backend.ps1'
$agentExe = Join-Path $installDir 'GamingTimerDesktopAgent.exe'
$backendExe = Join-Path $installDir 'GamingTimerBackend.exe'
$lockPath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.lock'
$alivePath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.alive'
$stoppedPath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.stopped'

$logDir = Join-Path $installDir 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logFile = Join-Path $logDir 'watchdog.log'

function Write-WatchdogLog {
    param([string]$Message)
    $line = "[$((Get-Date).ToString('s'))] $Message"
    $line | Out-File -FilePath $logFile -Encoding utf8 -Append
}

function Test-AgentProcess {
    param([object]$Process)

    # Win32_Process.Name is typically 'GamingTimerDesktopAgent.exe' (with extension).
    # Older matching without '.exe' made the watchdog believe the agent was never
    # running, so it started a new copy every minute and each new copy killed the last.
    $name = [string]$Process.Name
    if ($name -match '^(?i)GamingTimerDesktopAgent(\.exe)?$') {
        return $true
    }
    if ($name -notin @('python.exe', 'pythonw.exe', 'python', 'pythonw')) {
        return $false
    }
    return ($Process.CommandLine -match 'desktop_agent\.main')
}

function Get-AgentHealthPython {
    $python = Join-Path $installDir '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        $python = 'python'
    }
    return $python
}

function Get-AgentAliveAgeSeconds {
    if (-not (Test-Path $alivePath)) {
        return $null
    }
    return ((Get-Date) - (Get-Item $alivePath).LastWriteTime).TotalSeconds
}

function Get-AgentWindowState {
    param([int]$ProcessId)

    $python = Get-AgentHealthPython
    $check = @"
import ctypes, ctypes.wintypes as wt, sys
pid = int(sys.argv[1])
user32 = ctypes.windll.user32
has_overlay = False
has_tray = False
ignored = {'IME', 'MSCTFIME UI', 'TtkMonitorClass'}
def cb(hwnd, _):
    global has_overlay, has_tray
    p = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
    if int(p.value) != pid:
        return True
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    name = cls.value or ''
    if name in ignored:
        return True
    if 'SystemTrayIcon' in name:
        has_tray = True
        return True
    if name:
        has_overlay = True
    return True
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
user32.EnumWindows(WNDENUMPROC(cb), 0)
if has_overlay:
    print('ok')
elif has_tray:
    print('zombie')
else:
    print('dead')
"@
    try {
        $windowState = & $python -c $check $ProcessId 2>$null
        if ($windowState) { return [string]$windowState.Trim() }
    }
    catch {
        # fall through
    }
    return 'dead'
}

function Get-AgentHealthState {
    param([int]$ProcessId)

    if ($ProcessId -le 0) {
        return 'dead'
    }

    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
    }
    catch {
        return 'dead'
    }

    # Fresh process: give it time to create the overlay and alive file.
    $startupAge = ((Get-Date) - $proc.StartTime).TotalSeconds
    if ($startupAge -le 120) {
        return 'ok'
    }

    # Alive file is the preferred health signal (written every tick / heartbeat thread).
    # Threshold is generous so a slow game scan or brief UI hitch does not cause a kill loop.
    $aliveAge = Get-AgentAliveAgeSeconds
    if ($null -ne $aliveAge) {
        if ($aliveAge -le 300) {
            return 'ok'
        }
        # Alive file is old — confirm via windows before declaring stale.
        # A frozen main thread can stop .alive updates while the process is still useful.
        $windowState = Get-AgentWindowState -ProcessId $ProcessId
        if ($windowState -eq 'ok') {
            Write-WatchdogLog "Agent pid $ProcessId alive file stale (${aliveAge}s) but overlay present; keeping."
            return 'ok'
        }
        if ($windowState -eq 'zombie') {
            return 'zombie'
        }
        return 'stale'
    }

    # No alive file yet (older builds or first write race) — use window enumeration.
    $windowState = Get-AgentWindowState -ProcessId $ProcessId
    if ($windowState -eq 'ok') {
        return 'ok'
    }
    if ($windowState -eq 'zombie') {
        return 'zombie'
    }
    return 'stale'
}

function Test-AgentRunning {
    $agents = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name='GamingTimerDesktopAgent.exe'" |
        Where-Object { Test-AgentProcess $_ })
    if ($agents.Count -eq 0) {
        return $false
    }

    $healthy = $false
    $newestStart = $null
    foreach ($agent in $agents) {
        try {
            $proc = Get-Process -Id $agent.ProcessId -ErrorAction Stop
            if ($null -eq $newestStart -or $proc.StartTime -gt $newestStart) {
                $newestStart = $proc.StartTime
            }
        }
        catch {
            continue
        }
    }

    # If anything agent-like started in the last 2 minutes, do not launch another copy.
    # Concurrent watchdog runs (scheduled task + phone restart + setup) used to spawn storms.
    if ($null -ne $newestStart -and (((Get-Date) - $newestStart).TotalSeconds -le 120)) {
        return $true
    }

    foreach ($agent in $agents) {
        $state = Get-AgentHealthState -ProcessId $agent.ProcessId
        if ($state -eq 'ok') {
            $healthy = $true
        }
        else {
            Write-WatchdogLog "Stopping unhealthy desktop agent pid $($agent.ProcessId) ($state)."
            Stop-Process -Id $agent.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    return $healthy
}

function Test-BackendRunning {
    $backends = @(Get-Process -Name 'GamingTimerBackend' -ErrorAction SilentlyContinue)
    if ($backends.Count -gt 0) {
        # Avoid restart storms while the backend is still booting.
        $newest = ($backends | Sort-Object StartTime -Descending | Select-Object -First 1).StartTime
        if (((Get-Date) - $newest).TotalSeconds -le 90) {
            return $true
        }
        try {
            $response = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -ge 200) {
                return $true
            }
        }
        catch {
            # Process exists but not answering yet — still treat as up for a while after start.
            if (((Get-Date) - $newest).TotalSeconds -le 180) {
                return $true
            }
            return $false
        }
        return $true
    }
    try {
        $response = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 3
        return $response.StatusCode -ge 200
    }
    catch {
        return $false
    }
}

function Clear-StaleAgentLock {
    if (-not (Test-Path $lockPath)) {
        return
    }
    try {
        $lockPid = [int](Get-Content $lockPath -ErrorAction Stop)
        if ($lockPid -gt 0 -and (Get-Process -Id $lockPid -ErrorAction SilentlyContinue)) {
            $state = Get-AgentHealthState -ProcessId $lockPid
            if ($state -eq 'ok') {
                return
            }
            Write-WatchdogLog "Stopping unhealthy lock-holder pid $lockPid ($state)."
            Stop-Process -Id $lockPid -Force -ErrorAction SilentlyContinue
        }
    }
    catch {
        # stale or unreadable lock
    }
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
    Write-WatchdogLog "Removed stale agent lock at $lockPath"
}

function Start-HiddenProcess {
    param(
        [string]$FilePath,
        [string]$Arguments = '',
        [string]$WorkingDirectory = $installDir
    )

    if ($FilePath -match '[\\/]' -and -not (Test-Path $FilePath)) {
        return $false
    }

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = $Arguments
    $psi.WorkingDirectory = $WorkingDirectory
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $started = [System.Diagnostics.Process]::Start($psi)
    if ($started) {
        Write-WatchdogLog "Started $FilePath $Arguments (pid $($started.Id))"
        return $true
    }
    return $false
}

function Start-Agent {
    Clear-StaleAgentLock
    Remove-Item $alivePath -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300

    if (Test-Path $agentLauncher) {
        return Start-HiddenProcess -FilePath 'cmd.exe' -Arguments "/c `"$agentLauncher`""
    }
    if (Test-Path $agentExe) {
        return Start-HiddenProcess -FilePath $agentExe
    }
    if (Test-Path $runnerAgentScript) {
        $args = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runnerAgentScript`""
        return Start-HiddenProcess -FilePath 'powershell.exe' -Arguments $args -WorkingDirectory $runnerDir
    }
    if (Test-Path $devAgentScript) {
        $args = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$devAgentScript`""
        return Start-HiddenProcess -FilePath 'powershell.exe' -Arguments $args -WorkingDirectory $installDir
    }
    return $false
}

function Start-Backend {
    if (Test-Path $backendLauncher) {
        return Start-HiddenProcess -FilePath 'cmd.exe' -Arguments "/c `"$backendLauncher`""
    }
    if (Test-Path $backendExe) {
        return Start-HiddenProcess -FilePath $backendExe
    }
    if (Test-Path $runnerBackendScript) {
        $args = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runnerBackendScript`""
        return Start-HiddenProcess -FilePath 'powershell.exe' -Arguments $args -WorkingDirectory $runnerDir
    }
    if (Test-Path $devBackendScript) {
        $args = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$devBackendScript`""
        return Start-HiddenProcess -FilePath 'powershell.exe' -Arguments $args -WorkingDirectory $installDir
    }
    return $false
}

if (Test-Path $stoppedPath) {
    if (-not (Test-AgentRunning)) {
        Write-WatchdogLog 'Agent stopped by parent; not restarting.'
    }
}
elseif (-not (Test-AgentRunning)) {
    Write-WatchdogLog 'Agent not running; starting.'
    if (-not (Start-Agent)) {
        Write-WatchdogLog 'Failed to start agent (launcher not found).'
    }
}

if (-not (Test-BackendRunning)) {
    Write-WatchdogLog 'Backend not running; starting.'
    if (-not (Start-Backend)) {
        Write-WatchdogLog 'Failed to start backend (launcher not found).'
    }
}