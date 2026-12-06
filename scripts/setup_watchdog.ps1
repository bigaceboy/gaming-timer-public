param(
    [switch]$Remove,
    [string]$InstallDir = ''
)

$ErrorActionPreference = 'Stop'
$watchdogTaskName = 'Gaming Timer Watchdog'
$agentTaskName = 'Gaming Timer Agent'
$backendTaskName = 'GamingTimer Backend AutoStart'

function Normalize-InstallDir {
    param([string]$PathValue)

    $path = [string]$PathValue
    if ($null -eq $path) { $path = '' }
    $path = $path.Trim()
    # Strip accidental surrounding quotes from bad argument parsing
    $path = $path.Trim('"').Trim("'").Trim()
    # Remove any remaining embedded quotes (illegal in Windows paths)
    $path = $path -replace '"', ''
    $path = $path.Trim()

    if (-not $path) {
        $path = Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent'
    }

    # Strip trailing slashes except bare drive root (C:\)
    while ($path.Length -gt 3 -and ($path.EndsWith('\') -or $path.EndsWith('/'))) {
        $path = $path.Substring(0, $path.Length - 1)
    }

    return $path
}

function Test-PathSafe {
    param([string]$PathValue)
    if ([string]::IsNullOrWhiteSpace($PathValue)) { return $false }
    try {
        return Test-Path -LiteralPath $PathValue
    }
    catch {
        return $false
    }
}

$InstallDir = Normalize-InstallDir -PathValue $InstallDir
if (-not $InstallDir) {
    throw "InstallDir resolved empty; cannot configure watchdog."
}

# When this script lives flat in the install folder (production), sources are next to it.
# When run from repo\scripts\, also look one level up under scripts\ (dev).
$scriptHome = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
$scriptHome = Normalize-InstallDir -PathValue $scriptHome

$scriptNames = @(
    'gaming_timer_watchdog.ps1',
    'start_desktop_agent.ps1',
    'start_backend.ps1',
    'run_watchdog_hidden.vbs'
)
foreach ($name in $scriptNames) {
    $candidates = @(
        (Join-Path $scriptHome $name),
        (Join-Path $scriptHome "scripts\$name"),
        (Join-Path (Split-Path -Parent $scriptHome) "scripts\$name")
    )
    $source = $candidates | Where-Object { Test-PathSafe $_ } | Select-Object -First 1
    if (-not $source) {
        continue
    }
    $dest = Join-Path $InstallDir $name
    try {
        if (-not (Test-PathSafe $InstallDir)) {
            New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
        }
        # Skip no-op self-copy when source already lives in the install folder
        $srcFull = [System.IO.Path]::GetFullPath($source)
        $dstFull = [System.IO.Path]::GetFullPath($dest)
        if ($srcFull -ieq $dstFull) {
            continue
        }
        Copy-Item -LiteralPath $source -Destination $dest -Force
    }
    catch {
        Write-Host "Warning: could not copy $name : $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

$watchdogScript = Join-Path $InstallDir 'gaming_timer_watchdog.ps1'
$vbsPath = Join-Path $InstallDir 'run_watchdog_hidden.vbs'
$agentLauncher = Join-Path $InstallDir 'Run-GamingTimer-Agent.cmd'
$backendLauncher = Join-Path $InstallDir 'Run-GamingTimer-Backend.cmd'

if (-not (Test-PathSafe $watchdogScript)) {
    throw "Missing watchdog script at $watchdogScript"
}

# Always restore the hidden launcher. Accidental renames (e.g. .disabled) previously
# left the scheduled task pointing at a missing file (Last Result 1 every minute).
$vbsBody = @'
' Launches the Gaming Timer watchdog with no visible console window.
Set shell = CreateObject("Wscript.Shell")
runnerDir = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\GamingTimerDesktopAgent"
scriptPath = runnerDir & "\gaming_timer_watchdog.ps1"
psCmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & scriptPath & """"
shell.Run psCmd, 0, False
'@
try {
    Set-Content -LiteralPath $vbsPath -Value $vbsBody -Encoding ASCII -Force
    foreach ($staleName in @(
        'run_watchdog_hidden.vbs.disabled',
        'run_watchdog_hidden.vbs.bak',
        'run_watchdog_hidden.disabled'
    )) {
        $stalePath = Join-Path $InstallDir $staleName
        if (Test-PathSafe $stalePath) {
            Remove-Item -LiteralPath $stalePath -Force -ErrorAction SilentlyContinue
        }
    }
}
catch {
    Write-Host "Warning: could not write watchdog VBS: $($_.Exception.Message)" -ForegroundColor Yellow
}

function Invoke-SchtasksSoft {
    param(
        [string[]]$Args,
        [string]$Label = 'schtasks'
    )
    $output = & schtasks.exe @Args 2>&1
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        return $true
    }
    $text = ($output | Out-String).Trim()
    Write-Host "Warning: $Label failed (exit $code): $text" -ForegroundColor Yellow
    return $false
}

function Ensure-ScheduledTask {
    param(
        [string]$TaskName,
        [string[]]$CreateArgs
    )
    $created = Invoke-SchtasksSoft -Args $CreateArgs -Label "Create $TaskName"
    $enabled = Invoke-SchtasksSoft -Args @('/Change', '/TN', $TaskName, '/ENABLE') -Label "Enable $TaskName"
    if ($created -or $enabled) {
        return $true
    }
    # Last resort: does the task already exist?
    $null = & schtasks.exe /Query /TN $TaskName 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  Task already exists: $TaskName" -ForegroundColor DarkYellow
        return $true
    }
    return $false
}

if ($Remove) {
    foreach ($taskName in @($watchdogTaskName, $agentTaskName, $backendTaskName)) {
        $null = Invoke-SchtasksSoft -Args @('/Delete', '/TN', $taskName, '/F') -Label "Delete $taskName"
        Write-Host "Removed scheduled task (if present): $taskName" -ForegroundColor Yellow
    }
    exit 0
}

try {
    $watchdogCommand = "wscript.exe //B `"$vbsPath`""
    $null = Ensure-ScheduledTask -TaskName $watchdogTaskName -CreateArgs @(
        '/Create', '/TN', $watchdogTaskName,
        '/TR', $watchdogCommand,
        '/SC', 'MINUTE',
        '/MO', '1',
        '/RL', 'LIMITED',
        '/F'
    )

    if (Test-PathSafe $agentLauncher) {
        $null = Ensure-ScheduledTask -TaskName $agentTaskName -CreateArgs @(
            '/Create', '/TN', $agentTaskName,
            '/TR', "`"$agentLauncher`"",
            '/SC', 'ONLOGON',
            '/RL', 'LIMITED',
            '/F'
        )
    }

    if (Test-PathSafe $backendLauncher) {
        $null = Ensure-ScheduledTask -TaskName $backendTaskName -CreateArgs @(
            '/Create', '/TN', $backendTaskName,
            '/TR', "`"$backendLauncher`"",
            '/SC', 'ONLOGON',
            '/RL', 'LIMITED',
            '/F'
        )
    }

    Write-Host "Installed persistence tasks in $InstallDir" -ForegroundColor Green
    Write-Host "  - $watchdogTaskName (every 1 minute)" -ForegroundColor Cyan
    if (Test-PathSafe $agentLauncher) {
        Write-Host "  - $agentTaskName (logon)" -ForegroundColor Cyan
    }
    if (Test-PathSafe $backendLauncher) {
        Write-Host "  - $backendTaskName (logon)" -ForegroundColor Cyan
    }
}
catch {
    Write-Host "Warning: watchdog setup encountered an error: $($_.Exception.Message)" -ForegroundColor Yellow
    Write-Host "Update/install can continue; tasks may already be configured." -ForegroundColor Yellow
}

# Always succeed so Update-GamingTimer does not treat re-enable as a hard failure
exit 0
