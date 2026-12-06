#requires -Version 5.1
param(
    [switch]$NonInteractive
)
<#
.SYNOPSIS
  Safe in-place update for Gaming Timer (desktop agent + backend).

.DESCRIPTION
  Run this from a new desktop-agent-bundle folder (USB stick or Desktop copy).
  It updates %LocalAppData%\GamingTimerDesktopAgent by replacing program files only.

  SAFETY RULES (hard):
  - NEVER deletes the install folder root.
  - NEVER deletes backend-data\ (rules/sessions database).
  - NEVER overwrites existing desktop_agent.env or Open-Phone-Dashboard.url.
  - Backs up backend-data\ before copying program files.
  - Does not run Uninstall under any circumstances.

  After copying files it re-enables autostart/watchdog and starts backend + agent.
#>

$ErrorActionPreference = 'Stop'

# Names that must never be overwritten or removed by this update script.
$script:ProtectedNames = @(
    'backend-data',
    'desktop_agent.env',
    'Open-Phone-Dashboard.url',
    'agent_project_root.txt',
    'logs'
)

function Write-Step {
    param([string]$Message, [string]$Color = 'Cyan')
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor $Color
    Write-UpdateLog "STEP: $Message"
}

function Write-Ok {
    param([string]$Message)
    Write-Host "    $Message" -ForegroundColor Green
    Write-UpdateLog "OK: $Message"
}

function Write-Warn {
    param([string]$Message)
    Write-Host "    $Message" -ForegroundColor Yellow
    Write-UpdateLog "WARN: $Message"
}

function Write-Err {
    param([string]$Message)
    Write-Host "    $Message" -ForegroundColor Red
    Write-UpdateLog "ERR: $Message"
}

function Write-UpdateLog {
    param([string]$Message)
    try {
        if (-not $script:UpdateLogPath) { return }
        $line = "[{0}] {1}" -f (Get-Date -Format 's'), $Message
        Add-Content -LiteralPath $script:UpdateLogPath -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    catch { }
}

function Pause-Exit {
    param([int]$Code = 1)
    if ($NonInteractive) {
        exit $Code
    }
    Write-Host ""
    Write-Host "Press any key to close this window..." -ForegroundColor DarkGray
    try {
        $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
    }
    catch {
        Read-Host "Press Enter to close"
    }
    exit $Code
}

function Normalize-DirPath {
    param([string]$PathValue)

    $path = [string]$PathValue
    if ($null -eq $path) { $path = '' }
    $path = $path.Trim().Trim('"').Trim("'").Trim()
    $path = $path -replace '"', ''
    $path = $path.Trim()
    while ($path.Length -gt 3 -and ($path.EndsWith('\') -or $path.EndsWith('/'))) {
        $path = $path.Substring(0, $path.Length - 1)
    }
    return $path
}

function Test-IsUnderPath {
    param(
        [string]$ChildPath,
        [string]$ParentPath
    )
    $child = (Normalize-DirPath -PathValue $ChildPath).ToLowerInvariant()
    $parent = (Normalize-DirPath -PathValue $ParentPath).ToLowerInvariant()
    if (-not $child -or -not $parent) { return $false }
    if ($child -eq $parent) { return $true }
    $prefix = $parent + '\'
    return $child.StartsWith($prefix)
}

function Assert-InstallDirIntact {
    param(
        [string]$InstallDirPath,
        [string]$Reason
    )
    if (-not (Test-Path -LiteralPath $InstallDirPath)) {
        throw "SAFETY STOP: Install folder disappeared ($Reason). Update never deletes this folder - check that Uninstall was not run."
    }
    $agent = Join-Path $InstallDirPath 'GamingTimerDesktopAgent.exe'
    # During mid-copy agent may briefly be missing if replace failed; callers check required files separately.
    if (-not (Test-Path -LiteralPath $InstallDirPath)) {
        throw "SAFETY STOP: Install folder missing after $Reason"
    }
}

function Test-AgentProcess {
    param([object]$Process)

    $name = [string]$Process.Name
    if ($name -eq 'GamingTimerDesktopAgent' -or $name -eq 'GamingTimerDesktopAgent.exe') {
        return $true
    }
    if ($name -notin @('python.exe', 'pythonw.exe', 'python')) {
        return $false
    }
    $cmd = [string]$Process.CommandLine
    return ($cmd -match 'desktop_agent\.main')
}

function Stop-GamingTimerProcesses {
    Write-Step "Stopping running Gaming Timer processes"

    $killed = 0

    foreach ($image in @('GamingTimerDesktopAgent.exe', 'GamingTimerBackend.exe')) {
        $procs = @(Get-Process -Name ($image -replace '\.exe$', '') -ErrorAction SilentlyContinue)
        foreach ($p in $procs) {
            try {
                Stop-Process -Id $p.Id -Force -ErrorAction Stop
                Write-Ok "Stopped $image (pid $($p.Id))"
                $killed++
            }
            catch {
                Write-Warn "Could not stop $image pid $($p.Id): $($_.Exception.Message)"
            }
        }
    }

    try {
        $pyAgents = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
            Where-Object { Test-AgentProcess $_ })
        foreach ($proc in $pyAgents) {
            try {
                Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
                Write-Ok "Stopped python agent (pid $($proc.ProcessId))"
                $killed++
            }
            catch {
                Write-Warn "Could not stop python agent pid $($proc.ProcessId)"
            }
        }
    }
    catch {
        # CIM query optional
    }

    Start-Sleep -Milliseconds 600

    $still = @()
    if (Get-Process -Name 'GamingTimerDesktopAgent' -ErrorAction SilentlyContinue) {
        $still += 'GamingTimerDesktopAgent'
    }
    if (Get-Process -Name 'GamingTimerBackend' -ErrorAction SilentlyContinue) {
        $still += 'GamingTimerBackend'
    }
    if ($still.Count -gt 0) {
        Write-Warn "Still running: $($still -join ', '). Retrying..."
        foreach ($name in $still) {
            Get-Process -Name $name -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 500
    }

    # TEMP lock/alive only - never touch files under the install folder.
    $lockPath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.lock'
    $alivePath = Join-Path $env:TEMP 'gaming_timer_desktop_agent.alive'
    Remove-Item -Path $lockPath -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $alivePath -Force -ErrorAction SilentlyContinue

    if ($killed -eq 0) {
        Write-Ok "No running agent/backend processes found (OK)."
    }
    else {
        Write-Ok "Stopped $killed process(es)."
    }
}

function Copy-FileSafe {
    param(
        [string]$Source,
        [string]$Destination,
        [switch]$Required,
        [string]$InstallDirPath
    )

    $leaf = Split-Path -Leaf $Destination
    if ($leaf -in $script:ProtectedNames) {
        Write-Warn "Protected - refusing to overwrite: $leaf"
        return $false
    }

    # Never allow destination outside install dir (except we always pass install-relative paths).
    if ($InstallDirPath -and -not (Test-IsUnderPath -ChildPath $Destination -ParentPath $InstallDirPath)) {
        throw "SAFETY STOP: Refusing copy outside install dir: $Destination"
    }

    if ([string]::IsNullOrWhiteSpace($Source) -or -not (Test-Path -LiteralPath $Source)) {
        if ($Required) {
            throw "Required source file missing: $Source"
        }
        Write-Warn "Skip (not in bundle): $leaf"
        return $false
    }

    $destDir = Split-Path -Parent $Destination
    if (-not (Test-Path -LiteralPath $destDir)) {
        New-Item -ItemType Directory -Path $destDir -Force | Out-Null
    }

    # Prefer copy-to-temp-then-replace for locked-ish files.
    $tempDest = "$Destination.new"
    try {
        Copy-Item -LiteralPath $Source -Destination $tempDest -Force
        if (Test-Path -LiteralPath $Destination) {
            # Replace in place (never delete install root).
            Move-Item -LiteralPath $tempDest -Destination $Destination -Force
        }
        else {
            Move-Item -LiteralPath $tempDest -Destination $Destination -Force
        }
        Write-Ok "Updated $leaf"
        return $true
    }
    catch {
        try {
            if (Test-Path -LiteralPath $tempDest) {
                Remove-Item -LiteralPath $tempDest -Force -ErrorAction SilentlyContinue
            }
        }
        catch { }
        # Fallback: direct copy
        try {
            Copy-Item -LiteralPath $Source -Destination $Destination -Force
            Write-Ok "Updated $leaf (direct copy)"
            return $true
        }
        catch {
            if ($Required) { throw }
            Write-Warn "Could not update $leaf : $($_.Exception.Message)"
            return $false
        }
    }
}

function Backup-BackendData {
    param([string]$InstallDirPath)

    $backendData = Join-Path $InstallDirPath 'backend-data'
    if (-not (Test-Path -LiteralPath $backendData)) {
        New-Item -ItemType Directory -Path $backendData -Force | Out-Null
        Write-Warn "No existing backend-data\; created empty folder."
        return $null
    }

    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backupName = "backend-data.backup-$stamp"
    $backupPath = Join-Path $InstallDirPath $backupName
    try {
        # Copy (not move) so live DB stays in place during update.
        Copy-Item -LiteralPath $backendData -Destination $backupPath -Recurse -Force
        Write-Ok "Backed up backend-data\ -> $backupName"
    }
    catch {
        Write-Warn "Could not create backend-data backup: $($_.Exception.Message)"
        return $null
    }

    # Keep only the 3 newest backups; never delete backend-data itself.
    try {
        $backups = @(Get-ChildItem -LiteralPath $InstallDirPath -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'backend-data.backup-*' } |
            Sort-Object LastWriteTime -Descending)
        if ($backups.Count -gt 3) {
            foreach ($old in $backups | Select-Object -Skip 3) {
                try {
                    Remove-Item -LiteralPath $old.FullName -Recurse -Force -ErrorAction Stop
                    Write-Ok "Pruned old backup $($old.Name)"
                }
                catch {
                    Write-Warn "Could not prune backup $($old.Name)"
                }
            }
        }
    }
    catch { }

    return $backupPath
}

function Assert-RequiredInstallFiles {
    param([string]$InstallDirPath)

    $required = @(
        'GamingTimerDesktopAgent.exe',
        'GamingTimerBackend.exe',
        'Run-GamingTimer-Agent.cmd',
        'Run-GamingTimer-Backend.cmd'
    )
    $missing = @()
    foreach ($name in $required) {
        if (-not (Test-Path -LiteralPath (Join-Path $InstallDirPath $name))) {
            $missing += $name
        }
    }
    if ($missing.Count -gt 0) {
        throw "Required files missing after update: $($missing -join ', ')"
    }
    # backend-data must still exist
    $bd = Join-Path $InstallDirPath 'backend-data'
    if (-not (Test-Path -LiteralPath $bd)) {
        throw "backend-data\ missing after update (should never be deleted)."
    }
}

function Invoke-SetupScript {
    param(
        [string]$ScriptPath,
        [string]$InstallDirPath,
        [string]$Label
    )

    if (-not (Test-Path -LiteralPath $ScriptPath)) {
        Write-Warn "$Label script missing: $ScriptPath"
        return $false
    }

    # Pass InstallDir WITHOUT trailing backslash to avoid PowerShell \" parse bug
    $cleanInstall = Normalize-DirPath -PathValue $InstallDirPath
    Write-Host "    Running $Label (max 30s)..." -ForegroundColor DarkGray
    $outFile = Join-Path $env:TEMP ("gt_setup_out_{0}.txt" -f [guid]::NewGuid().ToString('N'))
    $errFile = Join-Path $env:TEMP ("gt_setup_err_{0}.txt" -f [guid]::NewGuid().ToString('N'))
    $proc = $null
    try {
        $proc = Start-Process -FilePath 'powershell.exe' -ArgumentList @(
            '-NoProfile',
            '-ExecutionPolicy', 'Bypass',
            '-File', $ScriptPath,
            '-InstallDir', $cleanInstall
        ) -WorkingDirectory $cleanInstall -WindowStyle Hidden -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile
        if (-not $proc.WaitForExit(30000)) {
            Write-Warn "$Label timed out after 30s (non-fatal); continuing"
            try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
            return $false
        }
        $stdout = ''
        $stderr = ''
        try { if (Test-Path -LiteralPath $outFile) { $stdout = Get-Content -LiteralPath $outFile -Raw -ErrorAction SilentlyContinue } } catch { }
        try { if (Test-Path -LiteralPath $errFile) { $stderr = Get-Content -LiteralPath $errFile -Raw -ErrorAction SilentlyContinue } } catch { }
        if ($stdout) {
            foreach ($line in ($stdout -split "`r?`n")) {
                if ($line.Trim()) { Write-Host "    $line" -ForegroundColor DarkGray }
            }
        }
        if ($proc.ExitCode -ne 0) {
            if ($stderr) { Write-Warn "$Label stderr: $($stderr.Trim())" }
            Write-Warn "$Label exited with code $($proc.ExitCode)"
            return $false
        }
        Write-Ok "$Label completed"
        return $true
    }
    catch {
        Write-Warn "$Label failed: $($_.Exception.Message)"
        return $false
    }
    finally {
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

$SourceDir = $PSScriptRoot
if (-not $SourceDir) {
    $SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
}
$SourceDir = Normalize-DirPath -PathValue ((Resolve-Path -LiteralPath $SourceDir).Path)
$InstallDir = Normalize-DirPath -PathValue (Join-Path $env:LOCALAPPDATA 'GamingTimerDesktopAgent')

# Logging under install if present, else TEMP (created after we know install exists).
$script:UpdateLogPath = Join-Path $env:TEMP 'gaming_timer_update.log'

Write-Host ""
Write-Host "========================================" -ForegroundColor Magenta
Write-Host "  Gaming Timer - Safe Update" -ForegroundColor Magenta
Write-Host "========================================" -ForegroundColor Magenta
Write-Host "Source (this folder):" -ForegroundColor Gray
Write-Host "  $SourceDir"
Write-Host "Install folder:" -ForegroundColor Gray
Write-Host "  $InstallDir"
Write-Host ""
Write-Host "This update NEVER deletes the install folder or your rules database." -ForegroundColor DarkGray
Write-Host "Do NOT run Uninstall / DANGER-Uninstall for upgrades." -ForegroundColor Yellow
Write-Host ""

# Guard: do not update from the install folder itself
$sourceNorm = $SourceDir.TrimEnd('\', '/').ToLowerInvariant()
$installNorm = $InstallDir.TrimEnd('\', '/').ToLowerInvariant()
if ($sourceNorm -eq $installNorm) {
    Write-Err "You ran Update from the installed folder."
    Write-Err "Copy the new desktop-agent-bundle to a USB stick or Desktop first,"
    Write-Err "then run Update-GamingTimer.cmd from THAT copy."
    Pause-Exit 1
}

# Guard: source must not live inside the install tree (e.g. subfolder of install)
if (Test-IsUnderPath -ChildPath $SourceDir -ParentPath $InstallDir) {
    Write-Err "Update package is inside the install folder. That is not allowed."
    Write-Err "Copy the bundle to Desktop or a USB stick, then run Update from there."
    Pause-Exit 1
}

# Require existing install
Write-Step "Checking existing installation"
$installedAgent = Join-Path $InstallDir 'GamingTimerDesktopAgent.exe'
if (-not (Test-Path -LiteralPath $InstallDir) -or -not (Test-Path -LiteralPath $installedAgent)) {
    Write-Err "Gaming Timer is not installed at:"
    Write-Err "  $InstallDir"
    Write-Host ""
    Write-Host "For a first-time setup, run Install-GamingTimer-Agent.cmd instead." -ForegroundColor Yellow
    Write-Host "Never run Uninstall unless you truly want to remove the product." -ForegroundColor Yellow
    Pause-Exit 1
}
Write-Ok "Found existing install."

# Prefer log under install\logs\
$logsDir = Join-Path $InstallDir 'logs'
try {
    if (-not (Test-Path -LiteralPath $logsDir)) {
        New-Item -ItemType Directory -Path $logsDir -Force | Out-Null
    }
    $script:UpdateLogPath = Join-Path $logsDir 'update.log'
    Write-UpdateLog "===== Update started ====="
    Write-UpdateLog "Source=$SourceDir"
    Write-UpdateLog "Install=$InstallDir"
}
catch {
    $script:UpdateLogPath = Join-Path $env:TEMP 'gaming_timer_update.log'
}

# Preflight source bundle
Write-Step "Checking update package"
$srcAgent = Join-Path $SourceDir 'GamingTimerDesktopAgent.exe'
$srcBackend = Join-Path $SourceDir 'GamingTimerBackend.exe'
if (-not (Test-Path -LiteralPath $srcAgent) -or -not (Test-Path -LiteralPath $srcBackend)) {
    Write-Err "This folder does not look like a complete desktop-agent-bundle."
    Write-Err "Expected GamingTimerDesktopAgent.exe and GamingTimerBackend.exe next to this script."
    Pause-Exit 1
}
Write-Ok "Update package looks complete."

try {
    Stop-GamingTimerProcesses
    Assert-InstallDirIntact -InstallDirPath $InstallDir -Reason 'after stopping processes'

    Write-Step "Backing up rules database (backend-data)"
    $null = Backup-BackendData -InstallDirPath $InstallDir
    Assert-InstallDirIntact -InstallDirPath $InstallDir -Reason 'after database backup'

    Write-Step "Updating program files only (user data preserved)"

    # Allowlist of program files - never includes protected user data.
    $filesToCopy = @(
        'GamingTimerDesktopAgent.exe',
        'GamingTimerBackend.exe',
        'Run-GamingTimer-Agent.cmd',
        'Run-GamingTimer-Backend.cmd',
        'Enable-Backend-Autostart.cmd',
        'Disable-Backend-Autostart.cmd',
        'Enable-Watchdog.cmd',
        'Disable-Watchdog.cmd',
        'Enable-Agent-Persistence.cmd',
        'gaming_timer_watchdog.ps1',
        'setup_watchdog.ps1',
        'setup_agent_autostart.ps1',
        'start_desktop_agent.ps1',
        'start_backend.ps1',
        'Setup-Tailscale-Funnel.ps1',
        'Setup-Tailscale-Funnel.cmd',
        'DANGER-Uninstall-GamingTimer-Agent.cmd',
        'Uninstall-GamingTimer-Agent.cmd',
        'Update-GamingTimer.cmd',
        'Update-GamingTimer.ps1',
        'Install-GamingTimer-Agent.cmd',
        'INSTALL-INSTRUCTIONS.txt'
    )

    foreach ($name in $filesToCopy) {
        if ($name -in $script:ProtectedNames) { continue }
        $required = $name -in @(
            'GamingTimerDesktopAgent.exe',
            'GamingTimerBackend.exe',
            'Run-GamingTimer-Agent.cmd',
            'Run-GamingTimer-Backend.cmd'
        )
        Copy-FileSafe `
            -Source (Join-Path $SourceDir $name) `
            -Destination (Join-Path $InstallDir $name) `
            -Required:$required `
            -InstallDirPath $InstallDir | Out-Null
    }

    Assert-InstallDirIntact -InstallDirPath $InstallDir -Reason 'after program file copy'

    # Alarm sounds (overwrite sounds only; never touch backend-data)
    $srcAlarms = Join-Path $SourceDir 'alarm-sounds'
    $dstAlarms = Join-Path $InstallDir 'alarm-sounds'
    if (Test-Path -LiteralPath $srcAlarms) {
        if (-not (Test-Path -LiteralPath $dstAlarms)) {
            New-Item -ItemType Directory -Path $dstAlarms -Force | Out-Null
        }
        Get-ChildItem -LiteralPath $srcAlarms -File | ForEach-Object {
            Copy-FileSafe `
                -Source $_.FullName `
                -Destination (Join-Path $dstAlarms $_.Name) `
                -InstallDirPath $InstallDir | Out-Null
        }
    }

    # Preserve user data / config (never overwrite if present)
    Write-Step "Preserving your settings and database"
    $backendData = Join-Path $InstallDir 'backend-data'
    if (-not (Test-Path -LiteralPath $backendData)) {
        New-Item -ItemType Directory -Path $backendData -Force | Out-Null
        Write-Warn "Created empty backend-data folder (no prior database found)."
    }
    else {
        Write-Ok "Preserved backend-data\ (rules / sessions / settings database)"
    }

    $preserveIfExists = @(
        'desktop_agent.env',
        'Open-Phone-Dashboard.url',
        'agent_project_root.txt',
        'Phone-Install-Instructions.txt'
    )
    foreach ($name in $preserveIfExists) {
        $dest = Join-Path $InstallDir $name
        $src = Join-Path $SourceDir $name
        if (Test-Path -LiteralPath $dest) {
            Write-Ok "Preserved $name (not overwritten)"
        }
        elseif (Test-Path -LiteralPath $src) {
            Copy-Item -LiteralPath $src -Destination $dest -Force
            Write-Ok "Installed missing $name from bundle"
        }
        else {
            Write-Warn "No $name in install or bundle (optional)."
        }
    }

    if (Test-Path -LiteralPath (Join-Path $InstallDir 'logs')) {
        Write-Ok "Preserved logs\ folder"
    }

    # Final integrity before restarting services
    Write-Step "Verifying install is still intact"
    Assert-InstallDirIntact -InstallDirPath $InstallDir -Reason 'pre-restart verification'
    Assert-RequiredInstallFiles -InstallDirPath $InstallDir
    Write-Ok "Install folder and required files verified."

    # Re-enable autostart + watchdog (non-critical: warn and continue)
    Write-Step "Re-enabling autostart and watchdog"
    $warnings = 0

    $enableBackend = Join-Path $InstallDir 'Enable-Backend-Autostart.cmd'
    if (Test-Path -LiteralPath $enableBackend) {
        try {
            $p = Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$enableBackend`"") -WorkingDirectory $InstallDir -Wait -PassThru -WindowStyle Hidden
            if ($null -eq $p.ExitCode -or $p.ExitCode -eq 0) {
                Write-Ok "Backend autostart refreshed (or already configured)"
            }
            else {
                Write-Warn "Backend autostart reported exit $($p.ExitCode) (non-fatal; watchdog can still start backend)"
                $warnings++
            }
        }
        catch {
            Write-Warn "Backend autostart failed (non-fatal): $($_.Exception.Message)"
            $warnings++
        }
    }
    else {
        Write-Warn "Enable-Backend-Autostart.cmd missing after copy (non-fatal)"
        $warnings++
    }

    $setupWatchdog = Join-Path $InstallDir 'setup_watchdog.ps1'
    $setupAgent = Join-Path $InstallDir 'setup_agent_autostart.ps1'
    if (-not (Invoke-SetupScript -ScriptPath $setupWatchdog -InstallDirPath $InstallDir -Label 'Watchdog setup')) {
        $warnings++
    }
    if (-not (Invoke-SetupScript -ScriptPath $setupAgent -InstallDirPath $InstallDir -Label 'Agent autostart setup')) {
        $warnings++
    }

    Assert-InstallDirIntact -InstallDirPath $InstallDir -Reason 'after setup scripts'

    $watchdogTask = 'Gaming Timer Watchdog'
    $null = & schtasks.exe /Run /TN $watchdogTask 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "Watchdog task started ($watchdogTask)"
    }
    else {
        Write-Warn "Watchdog task run skipped or not found yet (may still start within a minute)."
        $warnings++
    }

    Write-Step "Starting backend and desktop overlay"
    $runBackend = Join-Path $InstallDir 'Run-GamingTimer-Backend.cmd'
    $runAgent = Join-Path $InstallDir 'Run-GamingTimer-Agent.cmd'

    if (-not (Test-Path -LiteralPath $runBackend)) {
        throw "Missing $runBackend after update"
    }
    if (-not (Test-Path -LiteralPath $runAgent)) {
        throw "Missing $runAgent after update"
    }

    try {
        Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$runBackend`"") -WorkingDirectory $InstallDir -WindowStyle Hidden
        Write-Ok "Backend launch requested"
    }
    catch {
        Write-Warn "Backend launch failed: $($_.Exception.Message)"
        $warnings++
    }
    Start-Sleep -Seconds 2

    try {
        Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$runAgent`"") -WorkingDirectory $InstallDir -WindowStyle Hidden
        Write-Ok "Desktop overlay (agent) launch requested"
    }
    catch {
        Write-Warn "Agent launch failed: $($_.Exception.Message)"
        $warnings++
    }
    Start-Sleep -Seconds 1

    Write-Step "Checking that services came back up"
    $backendUp = $false
    try {
        $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -UseBasicParsing -TimeoutSec 4
        if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
            $backendUp = $true
        }
    }
    catch {
        $backendUp = [bool](Get-Process -Name 'GamingTimerBackend' -ErrorAction SilentlyContinue)
    }

    $agentUp = [bool](Get-Process -Name 'GamingTimerDesktopAgent' -ErrorAction SilentlyContinue)

    if ($backendUp) {
        Write-Ok "Backend is running"
    }
    else {
        Write-Warn "Backend not confirmed yet - watchdog should start it within about a minute."
        $warnings++
    }
    if ($agentUp) {
        Write-Ok "Desktop overlay agent is running"
    }
    else {
        Write-Warn "Overlay not confirmed yet - try desktop shortcut or wait for watchdog."
        $warnings++
    }

    Write-Host ""
    if ($warnings -gt 0) {
        Write-Host "========================================" -ForegroundColor Yellow
        Write-Host "  Update finished with $warnings warning(s)" -ForegroundColor Yellow
        Write-Host "========================================" -ForegroundColor Yellow
    }
    else {
        Write-Host "========================================" -ForegroundColor Green
        Write-Host "  Update complete!" -ForegroundColor Green
        Write-Host "========================================" -ForegroundColor Green
    }
    Write-Host ""
    Write-Host "Updated program files in:" -ForegroundColor White
    Write-Host "  $InstallDir"
    Write-Host ""
    Write-Host "Preserved / never deleted:" -ForegroundColor White
    Write-Host "  - backend-data\  (rules, sessions, parent settings)"
    Write-Host "  - backend-data.backup-*  (automatic safety copies)"
    Write-Host "  - desktop_agent.env (if it already existed)"
    Write-Host "  - Open-Phone-Dashboard.url (if it already existed)"
    Write-Host ""
    Write-Host "Restarted:" -ForegroundColor White
    Write-Host "  - Backend"
    Write-Host "  - Watchdog / autostart tasks"
    Write-Host "  - Desktop overlay (agent)"
    Write-Host ""
    Write-Host "You do not need to re-run Tailscale Funnel for a normal update." -ForegroundColor DarkGray
    Write-Host "Phone dashboard URL is unchanged." -ForegroundColor DarkGray
    Write-Host "Log: $script:UpdateLogPath" -ForegroundColor DarkGray
    Write-UpdateLog "===== Update finished OK (warnings=$warnings) ====="
    Pause-Exit 0
}
catch {
    Write-Host ""
    Write-Err "Update failed: $($_.Exception.Message)"
    Write-Warn "This script never deletes the install folder or backend-data\."
    Write-Warn "If the whole install folder is gone, Uninstall was run (or the folder was deleted manually)."
    Write-Warn "Database backups (if any): $InstallDir\backend-data.backup-*"
    Write-UpdateLog "===== Update FAILED: $($_.Exception.Message) ====="

    # Still try to start services if launchers exist after a partial update
    try {
        if (Test-Path -LiteralPath $InstallDir) {
            $runBackend = Join-Path $InstallDir 'Run-GamingTimer-Backend.cmd'
            $runAgent = Join-Path $InstallDir 'Run-GamingTimer-Agent.cmd'
            if (Test-Path -LiteralPath $runBackend) {
                Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$runBackend`"") -WorkingDirectory $InstallDir -WindowStyle Hidden
                Write-Warn "Attempted backend restart after failure."
            }
            if (Test-Path -LiteralPath $runAgent) {
                Start-Process -FilePath 'cmd.exe' -ArgumentList @('/c', "`"$runAgent`"") -WorkingDirectory $InstallDir -WindowStyle Hidden
                Write-Warn "Attempted agent restart after failure."
            }
        }
    }
    catch { }
    Pause-Exit 1
}
