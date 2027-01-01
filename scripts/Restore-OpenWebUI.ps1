<#
.SYNOPSIS
  The way back: runs Open WebUI from a backup, in a new volume.
.DESCRIPTION
  Unpacks the backup into a NEW volume, then switches docker-compose.yml to it,
  with the Open WebUI version the backup was made with.
  The current volume is left exactly as it is, so this can be undone too.
  The router's chats and saved answers are not changed; Restore-RouterData.ps1
  brings those back.
  Chats made after the backup stay in the old volume and will not be shown.
.EXAMPLE
  .\Restore-OpenWebUI.ps1 -BackupPath 'Z:\Backups\local-ai\20261228-180000'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BackupPath,
    [string]$ProjectDir  = 'C:\dev\local-ai',
    [string]$StagingRoot = 'C:\dev\local-ai-staging',
    [switch]$Yes
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')
Assert-DockerRunning
$backup = Resolve-Backup $BackupPath ''
Assert-Checksums $backup
$manifest = [IO.File]::ReadAllText((Join-Path $backup 'manifest.json')) | ConvertFrom-Json
Assert-FreeSpace $StagingRoot (2 * $manifest.report.bytes + 5GB) 'the restored copy'

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$newVolume = "open-webui-restored-$stamp"
$compose = Join-Path $ProjectDir 'docker-compose.yml'
$envFile = Join-Path $ProjectDir '.env'
$saved = Join-Path $ProjectDir "before-restore-$stamp"

Write-Host "Backup:      $backup (made $($manifest.created))"
Write-Host "Version:     $($manifest.image)"
Write-Host "New volume:  $newVolume"
Write-Host 'The current volume is kept. Chats made after this backup will not be shown.'
if (-not $Yes -and (Read-Host 'Type RESTORE to continue') -cne 'RESTORE') { Write-Note 'Nothing was changed.'; return }

$staging = New-Staging $StagingRoot 'restore'
try {
    # 1. Build and check the new volume while the current one keeps running.
    New-VolumeFromBackup -BackupFolder $backup -VolumeName $newVolume -Image $manifest.image -Staging $staging -Purpose 'restored'
    $report = Get-VolumeReport $newVolume $manifest.image
    Assert-ReportHealthy $report 'Restored data'
    Assert-SameCounts $manifest.report $report
    Write-Good "Restored data matches the backup: $(Get-CountText $report)"

    # 2. Prepare the compose file: the backup's own, pointed at the new volume.
    # external: true means Docker Compose never deletes this volume, even with down -v.
    $text = [IO.File]::ReadAllText((Join-Path $backup 'docker-compose.yml'))
    $pattern = '(?m)^volumes:[ \t]*\r?\n  open-webui:[ \t]*\r?\n    name:[ \t]*\S+[ \t]*(\r?\n    external:[ \t]*true[ \t]*)?'
    if ([regex]::Matches($text, $pattern).Count -ne 1) { throw 'The volumes section of the backed-up compose file is not in the expected form. The live setup was not changed.' }
    $text = [regex]::Replace($text, $pattern, "volumes:`n  open-webui:`n    name: $newVolume`n    external: true")
    $newCompose = Join-Path $staging 'docker-compose.yml'
    Write-TextFile $newCompose $text
    Copy-Item -LiteralPath (Join-Path $backup '.env') -Destination $staging -Force
    $plan = Get-ComposeSetup -ProjectDir $staging -ComposeFiles $newCompose -EnvFile (Join-Path $staging '.env')
    if ($plan.VolumeName -ne $newVolume -or $plan.Image -ne $manifest.image) { throw 'Safety check failed. The live setup was not changed.' }

    # 3. Keep the current settings, then switch.
    $null = New-Item -ItemType Directory -Path $saved
    foreach ($f in $compose, $envFile) { if (Test-Path -LiteralPath $f) { Copy-Item -LiteralPath $f -Destination $saved -Force } }
    Copy-Item -LiteralPath $newCompose -Destination $compose -Force
    Copy-Item -LiteralPath (Join-Path $staging '.env') -Destination $envFile -Force
    Write-Step 'Starting Open WebUI from the restored volume'
    Invoke-Docker -Arguments 'compose', '--project-directory', $ProjectDir, '--env-file', $envFile, '-f', $compose, 'up', '-d'
}
finally {
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}

if (Wait-WebUI $plan.Port) { Write-Good "Open WebUI is running from the backup at http://localhost:$($plan.Port)" }
else { Write-Note "Open WebUI has not answered yet. Look at: docker logs $($script:ContainerName) --tail 40" }
if (-not (Test-Path -LiteralPath (Join-Path $saved 'docker-compose.yml'))) { return }   # new computer: nothing to go back to
Write-Host ''
Write-Host 'To undo this restore and return to the previous volume, run:'
Write-Host "  Copy-Item '$(Join-Path $saved 'docker-compose.yml')', '$(Join-Path $saved '.env')' '$ProjectDir' -Force"
Write-Host "  docker compose --project-directory '$ProjectDir' up -d"
Write-Note "The folder $saved holds a copy of your secret key. Notes were not changed; the backup's copy is in $backup."
