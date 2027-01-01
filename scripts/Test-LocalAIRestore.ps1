<#
.SYNOPSIS
  Proves that a backup works, using a separate volume, container and port.
.DESCRIPTION
  Unpacks the backup into a new volume named open-webui-restoretest-<time>,
  compares it with the backup's own record, checks a copy of the router's chats
  and saved answers in the same way, and starts a test copy on port 3010.
  The live container and volume and the router are not stopped, changed or deleted.
  The only volumes it can delete are its own test volumes.
.EXAMPLE
  .\Test-LocalAIRestore.ps1
.EXAMPLE
  .\Test-LocalAIRestore.ps1 -CleanupOnly
#>
[CmdletBinding()]
param(
    [string]$BackupPath,
    [string]$ProjectDir  = 'C:\dev\local-ai',
    [string]$Destination = 'Z:\Backups\local-ai',
    [string]$StagingRoot = 'C:\dev\local-ai-staging',
    [int]$Port = 3010,
    [switch]$NoPrompt,
    [switch]$CleanupOnly
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')
$testName = 'open-webui-restoretest'

function Remove-TestCopy {
    # Deletes only things that carry the test name, and volumes also need the test label.
    if ((Get-DockerNames container) -contains $testName) {
        $null = Invoke-Docker -Capture -Arguments 'rm', '--force', $testName
    }
    $labelled = @((Invoke-Docker -Capture -Arguments 'volume', 'ls', '--filter', 'label=local-ai.purpose=restore-test', '--format', '{{.Name}}') -split "`n" | Where-Object { $_ })
    foreach ($v in $labelled) {
        if ($v -match '^open-webui-restoretest-\d{8}-\d{6}$') {
            $null = Invoke-Docker -Capture -Arguments 'volume', 'rm', $v
            Write-Good "Removed test volume $v"
        }
    }
    if ((Invoke-Docker -Capture -Arguments 'network', 'ls', '--format', '{{.Name}}') -split "`n" -contains "${testName}_default") {
        $null = Invoke-Docker -Capture -Arguments 'network', 'rm', "${testName}_default"
    }
}

Assert-DockerRunning
if ($CleanupOnly) { Remove-TestCopy; Write-Good 'Test copy removed'; return }

$backup = Resolve-Backup $BackupPath $Destination
Write-Step "Testing backup $backup"
if ((Get-DockerNames container) -contains $testName) { throw 'An earlier test copy is still there. Run this script with -CleanupOnly first.' }
Assert-Checksums $backup
$manifest = [IO.File]::ReadAllText((Join-Path $backup 'manifest.json')) | ConvertFrom-Json
Assert-FreeSpace $StagingRoot (2 * $manifest.report.bytes + 5GB) 'the test copy'

$staging = New-Staging $StagingRoot 'restoretest'
$volume = $testName + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$passed = $false
try {
    New-VolumeFromBackup -BackupFolder $backup -VolumeName $volume -Image $manifest.image -Staging $staging -Purpose 'restore-test'
    $report = Get-VolumeReport $volume $manifest.image
    Assert-ReportHealthy $report 'Restored data'
    Assert-SameCounts $manifest.report $report
    Write-Good "Restored data matches the backup: $(Get-CountText $report)"

    $routerReport = Get-BackupRouterReport $manifest
    if ($null -eq $routerReport) { Write-Note 'This backup has no router data.' }
    else {
        $routerCopy = Join-Path $staging 'router'
        Copy-Item -LiteralPath (Join-Path $backup 'router') -Destination $routerCopy -Recurse -Force
        $code = $script:RouterCode -replace "`r", ''
        $json = Invoke-Docker -Capture -Arguments 'run', '--rm', '--network', 'none',
            '--mount', "type=bind,source=$routerCopy,target=/router,readonly",
            '--entrypoint', 'python', $manifest.image, '-I', '-c', $code, 'check', '/router'
        Assert-SameRouter $routerReport ($json | ConvertFrom-Json)
        Write-Good "Router data opens and matches the backup: $(Get-RouterText $routerReport)"
    }

    # Use the backed-up compose file and .env, changing only the name, port and volume.
    Copy-Item -LiteralPath (Join-Path $backup 'docker-compose.yml'), (Join-Path $backup '.env') -Destination $staging -Force
    $compose = Join-Path $staging 'docker-compose.yml'
    $envFile = Join-Path $staging '.env'
    $override = Join-Path $staging 'override.yml'
    $key = (Get-ComposeSetup -ProjectDir $staging -ComposeFiles $compose -EnvFile $envFile).VolumeKey
    Write-TextFile $override @"
services:
  open-webui:
    container_name: $testName
    restart: "no"
    ports: !override
      - "127.0.0.1:${Port}:8080"
    environment:
      CORS_ALLOW_ORIGIN: "http://127.0.0.1:${Port};http://localhost:${Port}"
volumes:
  ${key}:
    name: $volume
    external: true
"@
    $plan = Get-ComposeSetup -ProjectDir $staging -ComposeFiles $compose, $override -EnvFile $envFile
    if ($plan.VolumeName -ne $volume -or $plan.Container -ne $testName -or $plan.Port -ne $Port -or
        $plan.HostIp -ne '127.0.0.1' -or $plan.PortCount -ne 1 -or $plan.MountCount -ne 1) {
        throw 'Safety check failed: the test copy would not be separate from the live one. It was not started.'
    }

    Write-Step "Starting the test copy on port $Port"
    Invoke-Docker -Arguments 'compose', '--project-name', $testName, '--project-directory', $staging, '--env-file', $envFile,
        '-f', $compose, '-f', $override, 'up', '-d'
    if (-not (Wait-WebUI $Port)) {
        Invoke-Docker -Arguments 'logs', '--tail', '40', $testName
        throw 'The test copy did not start properly. Its last log lines are above.'
    }
    $passed = $true
    Write-Good "The test copy is running at http://127.0.0.1:$Port"
    if (-not $NoPrompt) {
        Write-Host ''
        Write-Host "Open http://127.0.0.1:$Port, sign in with your usual account, and check that:"
        Write-Host '  1. your old chats are listed'
        Write-Host '  2. your knowledge collection lists its files'
        Write-Host '  3. a question from your notes shows the right source'
        Write-Host 'Changes made in the test copy are thrown away.'
        $null = Read-Host 'Press Enter here to remove the test copy'
    }
}
finally {
    Write-Step 'Removing the test copy'
    try { Remove-TestCopy }
    finally { if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force } }
}
if ($passed) { Write-Good 'Restore test passed. The live copy was not touched.' }
