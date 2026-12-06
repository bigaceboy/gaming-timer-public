param(
    [string]$ApiBaseUrl = "",
    [string]$DeviceId = "",
    [switch]$ForceRestart
)

$ErrorActionPreference = 'Stop'

$installDir = $PSScriptRoot
if ((Split-Path -Leaf $installDir) -eq 'scripts') {
    $installDir = Split-Path -Parent $installDir
}

$projectRoot = $installDir
$rootFile = Join-Path $installDir 'agent_project_root.txt'
if (Test-Path $rootFile) {
    $configuredRoot = (Get-Content $rootFile -Raw).Trim()
    if ($configuredRoot) {
        $projectRoot = $configuredRoot
    }
}
Set-Location $projectRoot

if ($ApiBaseUrl) {
    $env:GAMING_TIMER_API_BASE_URL = $ApiBaseUrl
}
if ($DeviceId) {
    $env:GAMING_TIMER_DEVICE_ID = $DeviceId
}

$logDir = Join-Path $projectRoot 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logFile = Join-Path $logDir 'desktop_agent.log'
$alivePath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.alive'
$lockPath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.lock'
$stoppedPath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.stopped'

$agentExe = Join-Path $projectRoot 'GamingTimerDesktopAgent.exe'
$agentLauncher = Join-Path $projectRoot 'Run-GamingTimer-Agent.cmd'
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$useDevPython = (Test-Path $python)

function Test-AgentAlreadyRunning {
    if (Get-Process -Name 'GamingTimerDesktopAgent' -ErrorAction SilentlyContinue) {
        return $true
    }
    return [bool](Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -match 'desktop_agent\.main' } |
        Select-Object -First 1)
}

function Stop-ExistingAgents {
    Get-Process -Name 'GamingTimerDesktopAgent' -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }

    Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -match 'desktop_agent\.main' } |
        ForEach-Object {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

if ($ForceRestart) {
    Remove-Item $stoppedPath -Force -ErrorAction SilentlyContinue
}

if (-not $ForceRestart) {
    if (Test-Path $stoppedPath) {
        Write-Host 'Desktop agent was stopped by a parent; not starting. Use -ForceRestart or Restart desktop app.' -ForegroundColor Yellow
        exit 0
    }
    if (Test-AgentAlreadyRunning) {
        Write-Host 'Desktop agent already running.' -ForegroundColor Green
        exit 0
    }
}

if (Test-Path $lockPath) {
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
}
Remove-Item $alivePath -Force -ErrorAction SilentlyContinue
Remove-Item $stoppedPath -Force -ErrorAction SilentlyContinue
Stop-ExistingAgents
Start-Sleep -Milliseconds 300

if ($useDevPython) {
    if (-not (Test-Path $pythonw)) {
        $pythonw = $python
    }

    $started = Start-Process `
        -FilePath $pythonw `
        -ArgumentList @('-u', '-m', 'desktop_agent.main') `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
elseif (Test-Path $agentLauncher) {
    $started = Start-Process `
        -FilePath 'cmd.exe' `
        -ArgumentList @('/c', "`"$agentLauncher`"") `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
elseif (Test-Path $agentExe) {
    $started = Start-Process `
        -FilePath $agentExe `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
else {
    Write-Host "No desktop agent launcher found in $projectRoot" -ForegroundColor Red
    exit 1
}

"[$((Get-Date).ToString('s'))] Launched desktop agent pid=$($started.Id)" | Out-File -FilePath $logFile -Encoding utf8 -Append
Write-Host "Desktop agent started (pid $($started.Id))." -ForegroundColor Green