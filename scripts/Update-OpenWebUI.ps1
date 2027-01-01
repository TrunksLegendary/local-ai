<#
.SYNOPSIS
  Updates Open WebUI to a version you name, after making a backup.
.DESCRIPTION
  Downloads the new version, runs Backup-LocalAI.ps1, changes the version in
  docker-compose.yml and starts it. The data volume stays the same.
  If anything goes wrong it prints the exact command for the way back.
.EXAMPLE
  .\Update-OpenWebUI.ps1 -Version v0.14.4
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^v\d+\.\d+\.\d+$')][string]$Version,
    [string]$ProjectDir  = 'C:\dev\local-ai',
    [string]$Destination = 'Z:\Backups\local-ai',
    [string]$StagingRoot = 'C:\dev\local-ai-staging',
    [string]$OllamaUrl   = 'http://127.0.0.1:11434'
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')
Assert-DockerRunning
$live = Get-LiveSetup $ProjectDir
if ($live.Image -notmatch '^ghcr\.io/open-webui/open-webui:v(\d+\.\d+\.\d+)$') { throw "Unexpected image in the compose file: $($live.Image)" }
$old = [version]$Matches[1]
$new = [version]$Version.TrimStart('v')
if ($new -eq $old) { Write-Good "Already on $Version. Nothing to do."; return }
if ($new -lt $old) { throw "$Version is older than v$old. An older version may not read newer data, so go back with Restore-OpenWebUI.ps1 instead." }

$image = "ghcr.io/open-webui/open-webui:$Version"
Assert-FreeSpace $StagingRoot 15GB 'the new version'
if (((Invoke-Docker -Capture -Arguments 'images', '--format', '{{.Repository}}:{{.Tag}}') -split "`n") -notcontains $image) {
    Write-Step "Downloading $image"
    Invoke-Docker -Arguments 'pull', $image
}

Write-Step 'Backing up first'
$backup = & (Join-Path $PSScriptRoot 'Backup-LocalAI.ps1') -ProjectDir $ProjectDir -Destination $Destination -StagingRoot $StagingRoot -OllamaUrl $OllamaUrl | Select-Object -Last 1
if (-not $backup -or -not (Test-Path -LiteralPath (Join-Path $backup 'manifest.json'))) { throw 'No finished backup, so the update was not started.' }
$before = ([IO.File]::ReadAllText((Join-Path $backup 'manifest.json')) | ConvertFrom-Json).report
$wayBack = "& '$(Join-Path $PSScriptRoot 'Restore-OpenWebUI.ps1')' -BackupPath '$backup' -ProjectDir '$ProjectDir' -StagingRoot '$StagingRoot'"

$compose = Join-Path $ProjectDir 'docker-compose.yml'
$original = [IO.File]::ReadAllText($compose)
$pattern = '(?m)^(\s*image:\s*ghcr\.io/open-webui/open-webui:)v\d+\.\d+\.\d+'
if ([regex]::Matches($original, $pattern).Count -ne 1) { throw 'Could not find exactly one Open WebUI image line. The compose file was not changed.' }
Write-TextFile $compose ([regex]::Replace($original, $pattern, ('${1}' + $Version)))
$check = $null
try { $check = Get-LiveSetup $ProjectDir } catch { }
if ($null -eq $check -or $check.Image -ne $image -or $check.VolumeName -ne $live.VolumeName) {
    Write-TextFile $compose $original
    throw 'The changed compose file did not pass its check, so the original was put back. Nothing was updated.'
}

try {
    Write-Step "Starting Open WebUI $Version. The first start can take several minutes."
    Invoke-Docker -Arguments 'compose', '--project-directory', $ProjectDir, '--env-file', (Join-Path $ProjectDir '.env'), '-f', $compose, 'up', '-d'
    if (-not (Wait-WebUI $live.Port 900)) {
        Invoke-Docker -Arguments 'logs', '--tail', '40', $script:ContainerName
        throw 'Open WebUI did not answer within 15 minutes.'
    }
    $running = (Invoke-RestMethod "http://127.0.0.1:$($live.Port)/api/version" -TimeoutSec 15).version
    if ($running -ne $Version.TrimStart('v')) { throw "Expected $Version but version $running is running." }
    $after = Get-VolumeReport $live.VolumeName $image
    Assert-ReportHealthy $after 'Updated data'
    foreach ($n in 'webui.user', 'webui.chat', 'webui.knowledge', 'webui.file', 'vector.embeddings') {
        $b = $before.counts.PSObject.Properties[$n]
        $a = $after.counts.PSObject.Properties[$n]
        if ($null -ne $b -and ($null -eq $a -or $a.Value -lt $b.Value)) { throw "There are fewer '$n' records than before the update." }
    }
}
catch {
    Write-Host ''
    Write-Note "The update did not pass: $($_.Exception.Message)"
    Write-Host 'Nothing was deleted. To go back to the backup made a moment ago, run:'
    Write-Host "  $wayBack"
    throw 'Update not completed.'
}
Write-Good "Open WebUI $Version is running with your data: $(Get-CountText $after)"
Write-Host 'Now go through the re-check list in README.md. If something is wrong, go back with:'
Write-Host "  $wayBack"
