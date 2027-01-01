<#
.SYNOPSIS
  Brings back the router's chats and saved answers from a backup.
.DESCRIPTION
  Close the router first. The current files are moved to a folder named
  before-restore-<time> inside the router's data folder, not deleted.
  Open WebUI, your notes and the router's settings are not changed.
.EXAMPLE
  .\Restore-RouterData.ps1 -BackupPath 'Z:\Backups\local-ai\20261230-180000'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$BackupPath,
    [string]$ProjectDir = 'C:\dev\local-ai',
    [switch]$Yes
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')

function Assert-RouterClosed {
    $client = New-Object Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $router.Port); $open = $true } catch { $open = $false } finally { $client.Close() }
    if ($open) { throw "The router is running on port $($router.Port). Press Ctrl+C in its window, then try again. Nothing was changed." }
}

$backup = Resolve-Backup $BackupPath ''
Assert-Checksums $backup
$manifest = [IO.File]::ReadAllText((Join-Path $backup 'manifest.json')) | ConvertFrom-Json
$expected = Get-BackupRouterReport $manifest
$names = @(if ($null -ne $expected) { $expected.PSObject.Properties | ForEach-Object { $_.Name } })
if ($names.Count -eq 0) { throw 'This backup has no router chats or saved answers.' }
$router = Get-RouterSetup $ProjectDir
if ($null -eq $router) { throw "The router is not installed in $(Join-Path $ProjectDir 'router'). Install it first." }
Assert-RouterClosed

Write-Host "Backup:  $backup (made $($manifest.created))"
Write-Host "Holds:   $(Get-RouterText $expected)"
Write-Host 'Chats and answers saved after this backup will not be shown. The current files are kept.'
if (-not $Yes -and (Read-Host 'Type RESTORE to continue') -cne 'RESTORE') { Write-Note 'Nothing was changed.'; return }
Assert-RouterClosed

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$new = Join-Path $router.Data "restoring-$stamp"
$saved = Join-Path $router.Data "before-restore-$stamp"
$null = New-Item -ItemType Directory -Path $new, $saved -Force

# Copy and check first, then swap. Both folders are on the same drive, so the swap only renames.
foreach ($n in $names) { Copy-Item -LiteralPath (Join-Path (Join-Path $backup 'router') $n) -Destination $new }
Assert-SameRouter $expected (Invoke-RouterCode $router.Python 'check', $new)
try {
    foreach ($n in $names) {
        # A -journal file belongs to the old database and must move with it.
        foreach ($f in $n, "$n-journal", "$n-wal", "$n-shm") {
            $path = Join-Path $router.Data $f
            if (Test-Path -LiteralPath $path) { Move-Item -LiteralPath $path -Destination $saved }
        }
        Move-Item -LiteralPath (Join-Path $new $n) -Destination $router.Data
    }
}
catch {
    Write-Note "The swap stopped halfway. Your earlier files are in $saved, and the backup's are in $new or already in place."
    throw
}
Remove-Item -LiteralPath $new
Write-Good "Router data restored: $(Get-RouterText $expected)"
Write-Host "The files from before are in $saved. To undo, close the router and copy them back to $($router.Data)."
Write-Host 'Now start the router and check your chats.'
