param(
    [switch]$Remove,
    [string]$InstallDir = ''
)

$ErrorActionPreference = 'Stop'
$agentTaskName = 'Gaming Timer Agent'
$startupShortcutName = 'Gaming Timer Agent.cmd'

function Normalize-InstallDir {
    param([string]$PathValue)

    $path = [string]$PathValue
    if ($null -eq $path) { $path = '' }
    $path = $path.Trim()
    $path = $path.Trim('"').Trim("'").Trim()
    $path = $path -replace '"', ''
    $path = $path.Trim()

    if (-not $path) {
        $path = Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent'
    }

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
    throw "InstallDir resolved empty; cannot configure agent autostart."
}

$agentLauncher = Join-Path $InstallDir 'Run-GamingTimer-Agent.cmd'
$startupDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
$startupShortcut = Join-Path $startupDir $startupShortcutName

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

if ($Remove) {
    $null = Invoke-SchtasksSoft -Args @('/Delete', '/TN', $agentTaskName, '/F') -Label "Delete $agentTaskName"
    Write-Host "Removed scheduled task (if present): $agentTaskName" -ForegroundColor Yellow

    if (Test-PathSafe $startupShortcut) {
        try {
            Remove-Item -LiteralPath $startupShortcut -Force
            Write-Host "Removed startup shortcut: $startupShortcut" -ForegroundColor Yellow
        }
        catch {
            Write-Host "Warning: could not remove startup shortcut: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    exit 0
}

if (-not (Test-PathSafe $agentLauncher)) {
    Write-Host "Warning: Missing agent launcher at $agentLauncher" -ForegroundColor Yellow
    Write-Host "Agent autostart skipped (non-fatal)." -ForegroundColor Yellow
    exit 0
}

try {
    $created = Invoke-SchtasksSoft -Args @(
        '/Create', '/TN', $agentTaskName,
        '/TR', "`"$agentLauncher`"",
        '/SC', 'ONLOGON',
        '/RL', 'HIGHEST',
        '/F'
    ) -Label "Create $agentTaskName"
    $enabled = Invoke-SchtasksSoft -Args @('/Change', '/TN', $agentTaskName, '/ENABLE') -Label "Enable $agentTaskName"
    if (-not ($created -or $enabled)) {
        $null = & schtasks.exe /Query /TN $agentTaskName 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Host "Agent task already exists: $agentTaskName" -ForegroundColor DarkYellow
        }
        else {
            Write-Host "Warning: could not fully register agent task (non-fatal)." -ForegroundColor Yellow
        }
    }

    New-Item -ItemType Directory -Path $startupDir -Force | Out-Null
    $startupContent = @"
@echo off
call "$agentLauncher"
"@
    Set-Content -LiteralPath $startupShortcut -Value $startupContent -Encoding ASCII

    Write-Host "Installed agent autostart in $InstallDir" -ForegroundColor Green
    Write-Host "  - $agentTaskName (logon, highest privileges)" -ForegroundColor Cyan
    Write-Host "  - Startup shortcut: $startupShortcut" -ForegroundColor Cyan
}
catch {
    Write-Host "Warning: agent autostart setup error: $($_.Exception.Message)" -ForegroundColor Yellow
}

# Always succeed so Update-GamingTimer does not treat re-enable as a hard failure
exit 0
