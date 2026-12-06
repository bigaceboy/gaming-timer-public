#requires -Version 5.1
<#
.SYNOPSIS
  Zip dist\desktop-agent-bundle and push it to the child PC over Tailscale Funnel.

.EXAMPLE
  .\scripts\Push-GamingTimerUpdate.ps1 -TargetUrl https://your-child-pc.your-tailnet.ts.net -ChildNodePattern 'your-child-pc'

.NOTES
  Privacy: the hostnames, device names and names in this public copy are placeholders
  on purpose, to protect a child's privacy; set your own values in config/secrets.
  URL order: -TargetUrl, env CHILD_UPDATE_URL (or the Actions secret of that name),
  then childUpdateUrl in gitignored gaming-timer.local.json.
  Node match order: -ChildNodePattern, env GAMING_TIMER_CHILD_NODE_PATTERN,
  then childNodePattern in that same local file. See gaming-timer.local.json.example.
#>
param(
    [string]$TargetUrl = "",
    [string]$BundleDir = "",
    [string]$ChildNodePattern = ""
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$projectRoot = Split-Path -Parent $here
if (-not $BundleDir) {
    if (Test-Path -LiteralPath (Join-Path $here 'GamingTimerBackend.exe')) {
        $BundleDir = $here
    }
    else {
        $BundleDir = Join-Path $projectRoot 'dist\desktop-agent-bundle'
    }
}
if (-not (Test-Path -LiteralPath (Join-Path $BundleDir 'GamingTimerBackend.exe'))) {
    throw "Bundle not found at $BundleDir. Build the bundle first (Build-Desktop-Agent-Bundle.cmd)."
}

function Get-GamingTimerLocalConfig {
    param([string[]]$SearchRoots)
    foreach ($root in $SearchRoots) {
        if (-not $root) { continue }
        $path = Join-Path $root 'gaming-timer.local.json'
        if (-not (Test-Path -LiteralPath $path)) { continue }
        try {
            return Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        }
        catch {
            throw "Could not read ${path}: $($_.Exception.Message)"
        }
    }
    return $null
}

$localConfig = Get-GamingTimerLocalConfig -SearchRoots @($projectRoot, (Get-Location).Path)

if (-not $TargetUrl -and $env:CHILD_UPDATE_URL) {
    $TargetUrl = $env:CHILD_UPDATE_URL.Trim()
}
if (-not $TargetUrl -and $localConfig -and $localConfig.childUpdateUrl) {
    $TargetUrl = ([string]$localConfig.childUpdateUrl).Trim()
}

if (-not $ChildNodePattern -and $env:GAMING_TIMER_CHILD_NODE_PATTERN) {
    $ChildNodePattern = $env:GAMING_TIMER_CHILD_NODE_PATTERN.Trim()
}
if (-not $ChildNodePattern -and $localConfig -and $localConfig.childNodePattern) {
    $ChildNodePattern = ([string]$localConfig.childNodePattern).Trim()
}

if (-not $TargetUrl -and $ChildNodePattern) {
    try {
        $tailscaleExe = "C:\Program Files\Tailscale\tailscale.exe"
        if (Test-Path $tailscaleExe) {
            $statusJson = & $tailscaleExe status --json | ConvertFrom-Json
            $peers = @($statusJson.Peer.PSObject.Properties.Value)
            $child = $peers | Where-Object {
                $_.HostName -match $ChildNodePattern -or $_.DNSName -match $ChildNodePattern
            } | Select-Object -First 1
            if ($child -and $child.DNSName) {
                $TargetUrl = "https://$($child.DNSName.TrimEnd('.'))"
            }
        }
    }
    catch { }
}

if (-not $TargetUrl) {
    throw @"
No child update URL configured.
Set -TargetUrl, the CHILD_UPDATE_URL environment variable (GitHub Actions secret in CI),
or childUpdateUrl in gitignored gaming-timer.local.json.
To pick the child node from tailscale status, also set -ChildNodePattern,
GAMING_TIMER_CHILD_NODE_PATTERN, or childNodePattern in that file.
Example URL: https://your-child-pc.your-tailnet.ts.net
See gaming-timer.local.json.example. There is no built-in hostname.
"@
}

$zipPath = Join-Path $env:TEMP 'GamingTimer-desktop-agent-bundle.zip'
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }

Write-Host "Zipping $BundleDir ..." -ForegroundColor Cyan
Compress-Archive -Path (Join-Path $BundleDir '*') -DestinationPath $zipPath -Force
$zip = Get-Item $zipPath
Write-Host ("Zip size: {0:N1} MB" -f ($zip.Length / 1MB))
Write-Host "Uploading to $TargetUrl/api/control/apply-update ..." -ForegroundColor Cyan

# Multipart upload without extra modules
$boundary = [guid]::NewGuid().ToString('N')
$fileBytes = [System.IO.File]::ReadAllBytes($zipPath)
$head = [System.Text.Encoding]::UTF8.GetBytes(
    "--$boundary`r`nContent-Disposition: form-data; name=`"package`"; filename=`"desktop-agent-bundle.zip`"`r`nContent-Type: application/zip`r`n`r`n"
)
$tail = [System.Text.Encoding]::UTF8.GetBytes("`r`n--$boundary--`r`n")
$body = New-Object byte[] ($head.Length + $fileBytes.Length + $tail.Length)
[System.Buffer]::BlockCopy($head, 0, $body, 0, $head.Length)
[System.Buffer]::BlockCopy($fileBytes, 0, $body, $head.Length, $fileBytes.Length)
[System.Buffer]::BlockCopy($tail, 0, $body, $head.Length + $fileBytes.Length, $tail.Length)

try {
    $resp = Invoke-WebRequest -Uri "$TargetUrl/api/control/apply-update" -Method POST -ContentType "multipart/form-data; boundary=$boundary" -Body $body -TimeoutSec 300 -UseBasicParsing
    Write-Host "Status $($resp.StatusCode)" -ForegroundColor Green
    Write-Host $resp.Content
    Write-Host "Child PC will restart the timer by itself in about a minute." -ForegroundColor Green
}
catch {
    throw "Push failed: $($_.Exception.Message)"
}
