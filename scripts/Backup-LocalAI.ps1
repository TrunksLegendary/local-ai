<#
.SYNOPSIS
  Backs up Open WebUI's data, the router's chats and saved answers, the
  compose file, .env and the notes folder.
.DESCRIPTION
  Open WebUI is stopped while its data is copied, then started again.
  The router can stay open.
  The live volume is only ever mounted read-only. Nothing is deleted except
  this script's own temporary folder on C:.
  The last line of output is the folder of the finished backup.
.EXAMPLE
  .\Backup-LocalAI.ps1
#>
[CmdletBinding()]
param(
    [string]$ProjectDir  = 'C:\dev\local-ai',
    [string]$Destination = 'Z:\Backups\local-ai',
    [string]$StagingRoot = 'C:\dev\local-ai-staging',
    [string]$OllamaUrl   = 'http://127.0.0.1:11434'
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')

# --- Checks. Nothing is stopped until these pass. ---
Write-Step "Checking (backup scripts version $($script:ScriptsVersion))"
Assert-DockerRunning
$root = [IO.Path]::GetPathRoot($Destination)
if (-not (Test-Path -LiteralPath $root)) {
    throw "$root is not available. Connect the network drive first. A PowerShell window opened as administrator often cannot see it, so use a normal window."
}
$live = Get-LiveSetup $ProjectDir
$volume = $live.VolumeName
if ((Get-DockerNames container) -contains $script:ContainerName) {
    $mounts = (Invoke-Docker -Capture -Arguments 'inspect', $script:ContainerName, '--format', '{{json .Mounts}}') | ConvertFrom-Json
    $used = @($mounts | Where-Object { $_.Destination -eq $script:DataPath } | ForEach-Object { $_.Name })
    if ($used -notcontains $volume) { throw "The container uses volume '$used' but the compose file says '$volume'. Sort that out first." }
}
$router = Get-RouterSetup $ProjectDir
$wasRunning = (Get-DockerNames running) -contains $script:ContainerName

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$final = Join-Path $Destination $stamp
$partial = "$final.partial"
$null = New-Item -ItemType Directory -Path $Destination -Force
$staging = New-Staging $StagingRoot 'backup'

try {
    $size = Get-VolumeReport $volume $live.Image
    $notes = Join-Path $ProjectDir 'notes'
    $notesBytes = 0
    if (Test-Path -LiteralPath $notes) {
        foreach ($f in Get-ChildItem -LiteralPath $notes -Recurse -File -Force) { $notesBytes += $f.Length }
    }
    Assert-FreeSpace $StagingRoot ($size.bytes + $notesBytes + 2GB) 'the temporary copy'
    Assert-FreeSpace $Destination ($size.bytes + $notesBytes + 1GB) 'the backup'
    Write-Good ('Volume {0} holds {1:N2} GB' -f $volume, ($size.bytes / 1GB))

    # --- The router's chats and saved answers. The router can keep running. ---
    $routerReport = $null
    if ($null -eq $router) { Write-Note "No router in $(Join-Path $ProjectDir 'router'), so no router data was backed up." }
    else {
        Write-Step 'Copying the router chats and saved answers'
        $routerCopy = (New-Item -ItemType Directory -Path (Join-Path $staging 'router')).FullName
        $routerReport = Invoke-RouterCode $router.Python 'copy', $router.Data, $routerCopy
        foreach ($n in 'chats.db', 'answers.db') {
            if (-not $routerReport.PSObject.Properties[$n]) { Write-Note "The router has no $n yet, so it is not in this backup." }
        }
        Copy-Item -LiteralPath $router.Config -Destination $routerCopy
        $myPage = Join-Path $router.Dir 'my-page'
        if (Test-Path -LiteralPath $myPage) { Copy-Item -LiteralPath $myPage -Destination $routerCopy -Recurse -Force }
    }

    # --- Copy the data while Open WebUI is stopped. ---
    try {
        if ($wasRunning) {
            Write-Step 'Stopping Open WebUI. The chat page is offline until the copy is done.'
            $null = Invoke-Docker -Capture -Arguments 'stop', '--timeout', '60', $script:ContainerName
        }
        $report = Get-VolumeReport $volume $live.Image
        Assert-ReportHealthy $report 'Live data'
        Write-Step 'Copying the volume'
        Invoke-Docker -Arguments 'run', '--rm', '--network', 'none',
            '--mount', "type=volume,source=$volume,target=/data,readonly",
            '--mount', "type=bind,source=$staging,target=/backup",
            '--entrypoint', 'tar', $live.Image, '--numeric-owner', '-czf', "/backup/$($script:ArchiveName)", '-C', '/data', '.'
    }
    finally {
        if ($wasRunning) {
            Write-Step 'Starting Open WebUI again'
            $null = Invoke-Docker -Capture -Arguments 'start', $script:ContainerName
        }
    }

    # --- Settings, notes and a record of what was installed. ---
    Write-Step 'Copying settings and notes'
    Copy-Item -LiteralPath (Join-Path $ProjectDir 'docker-compose.yml'), (Join-Path $ProjectDir '.env') -Destination $staging -Force
    Get-ChildItem -LiteralPath $ProjectDir -File -Filter 'Modelfile*' | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $staging }
    if (Test-Path -LiteralPath $notes) { Copy-Item -LiteralPath $notes -Destination $staging -Recurse -Force }
    else { Write-Note "No notes folder at $notes, so none was backed up." }

    $ollamaVersion = $null
    $models = @()
    try {
        $ollamaVersion = (Invoke-RestMethod "$OllamaUrl/api/version" -TimeoutSec 10).version
        $models = @((Invoke-RestMethod "$OllamaUrl/api/tags" -TimeoutSec 10).models | ForEach-Object {
            [pscustomobject]@{ name = $_.name; digest = $_.digest; size = $_.size }
        })
    } catch { Write-Note 'Ollama did not answer, so its version and model list are not in this backup.' }

    $manifest = [pscustomobject]@{
        created       = (Get-Date).ToString('o')
        image         = $live.Image
        volume        = $volume
        report        = $report
        router        = $routerReport
        ollamaVersion = $ollamaVersion
        ollamaModels  = $models
    }
    Write-TextFile (Join-Path $staging 'manifest.json') ($manifest | ConvertTo-Json -Depth 6)
    Write-Checksums $staging

    # --- Copy to the destination, then check every file there. ---
    Write-Step "Copying to $Destination"
    Copy-Item -LiteralPath $staging -Destination $partial -Recurse -Force
    Assert-Checksums $partial
    Rename-Item -LiteralPath $partial -NewName $stamp
}
finally {
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}

if ($wasRunning) {
    if (Wait-WebUI $live.Port) { Write-Good "Open WebUI is back at http://localhost:$($live.Port)" }
    else { Write-Note 'The backup is finished, but Open WebUI has not answered yet. See D4 in the troubleshooting guide.' }
}
Write-Good "Recorded: $(Get-CountText $report)"
if ($null -ne $routerReport) { Write-Good "Recorded from the router: $(Get-RouterText $routerReport)" }
Write-Note 'This backup holds your secret key, chats and notes. Keep the folder private.'
Write-Good 'Backup finished:'
$final
