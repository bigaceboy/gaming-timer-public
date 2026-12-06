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

$logDir = Join-Path $projectRoot 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logFile = Join-Path $logDir 'backend.log'

$backendExe = Join-Path $projectRoot 'GamingTimerBackend.exe'
$backendLauncher = Join-Path $projectRoot 'Run-GamingTimer-Backend.cmd'
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$useDevPython = (Test-Path $python)

function Test-BackendHealthy {
    try {
        $response = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -ge 200
    }
    catch {
        return $false
    }
}

if (Test-BackendHealthy) {
    Write-Host 'Backend already running on http://127.0.0.1:8000' -ForegroundColor Green
    exit 0
}

Get-Process -Name 'GamingTimerBackend' -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }

Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'uvicorn.+backend\.main' } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }

if ($useDevPython) {
    if (-not (Test-Path $pythonw)) {
        $pythonw = $python
    }

    $started = Start-Process `
        -FilePath $pythonw `
        -ArgumentList @('-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', '8000') `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
elseif (Test-Path $backendLauncher) {
    $started = Start-Process `
        -FilePath 'cmd.exe' `
        -ArgumentList @('/c', "`"$backendLauncher`"") `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
elseif (Test-Path $backendExe) {
    $started = Start-Process `
        -FilePath $backendExe `
        -WorkingDirectory $projectRoot `
        -WindowStyle Hidden `
        -PassThru
}
else {
    Write-Host "No backend launcher found in $projectRoot" -ForegroundColor Red
    exit 1
}

"[$((Get-Date).ToString('s'))] Launched backend pid=$($started.Id)" | Out-File -FilePath $logFile -Encoding utf8 -Append
Write-Host "Backend started (pid $($started.Id))." -ForegroundColor Green