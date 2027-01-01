# LocalAI-Common.ps1
# Shared functions for the other scripts in this folder. Do not run it directly.
# Works in Windows PowerShell 5.1 and PowerShell 7.

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$script:ServiceName   = 'open-webui'
$script:ContainerName = 'open-webui'
$script:DataPath      = '/app/backend/data'
$script:ArchiveName   = 'open-webui-data.tar.gz'
$script:SumsName      = 'SHA256SUMS.txt'
$script:ScriptsVersion = '2'

function Write-Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Write-Good([string]$Text) { Write-Host "OK  $Text" -ForegroundColor Green }
function Write-Note([string]$Text) { Write-Host "!   $Text" -ForegroundColor Yellow }

function Invoke-Docker {
    # Runs docker and stops the script if docker reports a failure.
    param([Parameter(Mandatory)][string[]]$Arguments, [switch]$Capture)
    $ErrorActionPreference = 'Continue'
    if ($Capture) { $out = & docker @Arguments } else { & docker @Arguments | Out-Host; $out = $null }
    $code = $LASTEXITCODE
    if ($code -ne 0) {
        throw "docker $($Arguments[0]) $($Arguments[1]) failed with exit code $code. The message above says why."
    }
    if ($Capture) { return ($out -join "`n") }
}

function Assert-DockerRunning {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'The docker command was not found.' }
    try { $null = Invoke-Docker -Arguments 'version', '--format', '{{.Server.Version}}' -Capture }
    catch { throw 'Docker Desktop is not running. Start it, wait until it says it is running, then try again.' }
}

function Get-DockerNames([ValidateSet('volume', 'container', 'running')][string]$Kind) {
    switch ($Kind) {
        'volume'    { $text = Invoke-Docker -Arguments 'volume', 'ls', '--format', '{{.Name}}' -Capture }
        'container' { $text = Invoke-Docker -Arguments 'ps', '-a', '--format', '{{.Names}}' -Capture }
        'running'   { $text = Invoke-Docker -Arguments 'ps', '--format', '{{.Names}}' -Capture }
    }
    return @($text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Get-ComposeSetup {
    # Asks Docker Compose what the files really mean, instead of guessing from the text.
    param(
        [Parameter(Mandatory)][string]$ProjectDir,
        [Parameter(Mandatory)][string[]]$ComposeFiles,
        [Parameter(Mandatory)][string]$EnvFile
    )
    $a = @('compose', '--project-directory', $ProjectDir, '--env-file', $EnvFile)
    foreach ($f in $ComposeFiles) { $a += @('-f', $f) }
    $a += @('config', '--format', 'json')
    $cfg = (Invoke-Docker -Arguments $a -Capture) | ConvertFrom-Json
    $svc = $cfg.services.($script:ServiceName)
    $mounts = @($svc.volumes)
    $data = @($mounts | Where-Object { $_.target -eq $script:DataPath -and $_.type -eq 'volume' })
    if ($data.Count -ne 1) { throw "Expected exactly one volume at $($script:DataPath) in the compose file." }
    $key = $data[0].source
    $port = @($svc.ports)[0]
    [pscustomobject]@{
        Image      = $svc.image
        Container  = $svc.container_name
        VolumeKey  = $key
        VolumeName = $cfg.volumes.$key.name
        Port       = [int]$port.published
        HostIp     = $port.host_ip
        PortCount  = @($svc.ports).Count
        MountCount = $mounts.Count
    }
}

function Get-LiveSetup([string]$ProjectDir) {
    $compose = Join-Path $ProjectDir 'docker-compose.yml'
    $envFile = Join-Path $ProjectDir '.env'
    foreach ($f in $compose, $envFile) { if (-not (Test-Path -LiteralPath $f)) { throw "Missing file: $f" } }
    Get-ComposeSetup -ProjectDir $ProjectDir -ComposeFiles $compose -EnvFile $envFile
}

function Get-FreeBytes([string]$Path) {
    # Returns $null when the size cannot be read, for example for \\server\share paths.
    try { return (New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($Path))).AvailableFreeSpace } catch { return $null }
}

function Assert-FreeSpace([string]$Path, [double]$NeededBytes, [string]$Purpose) {
    $free = Get-FreeBytes $Path
    if ($null -eq $free) { Write-Note "Could not read the free space at $Path."; return }
    if ($free -lt $NeededBytes) {
        throw ('Not enough space at {0} for {1}: {2:N1} GB free, about {3:N1} GB needed.' -f $Path, $Purpose, ($free / 1GB), ($NeededBytes / 1GB))
    }
}

function Write-TextFile([string]$Path, [string]$Text) {
    # UTF-8 without a byte order mark in every PowerShell version.
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding $false))
}

function Wait-WebUI([int]$Port, [int]$TimeoutSec = 600) {
    $end = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $end) {
        try {
            $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 5
            if ($r.status -eq $true) { return $true }
        } catch { }
        Start-Sleep -Seconds 3
    }
    return $false
}

# Reads a data folder mounted at /data. It copies the databases to a temporary
# folder inside the container first, so it never writes to the mounted data.
# Only single quotes are used, because Windows PowerShell 5.1 mangles double quotes.
$script:InspectCode = @'
import sqlite3, json, os, shutil, glob
out = {'bytes': 0, 'files': 0, 'uploads': 0, 'integrity': {}, 'counts': {}}
for root, dirs, files in os.walk('/data'):
    for f in files:
        p = os.path.join(root, f)
        if os.path.islink(p): continue
        out['bytes'] += os.path.getsize(p)
        out['files'] += 1
        if root.startswith('/data/uploads'): out['uploads'] += 1
def look(label, src, tables):
    if not os.path.exists(src):
        out['integrity'][label] = 'missing'
        return
    d = '/tmp/check-' + label
    os.makedirs(d)
    for p in glob.glob(src + '*'): shutil.copy(p, d)
    c = sqlite3.connect(os.path.join(d, os.path.basename(src)))
    out['integrity'][label] = c.execute('PRAGMA integrity_check').fetchone()[0]
    have = set(r[0] for r in c.execute('select name from sqlite_master where type=?', ('table',)))
    for t in tables:
        if t in have: out['counts'][label + '.' + t] = c.execute('select count(*) from [' + t + ']').fetchone()[0]
    c.close()
look('webui', '/data/webui.db', ['user', 'chat', 'knowledge', 'file', 'model', 'config'])
look('vector', '/data/vector_db/chroma.sqlite3', ['collections', 'embeddings'])
print(json.dumps(out))
'@

function Get-VolumeReport([string]$Volume, [string]$Image) {
    # The volume is mounted read-only and the helper container has no network.
    if ((Get-DockerNames volume) -notcontains $Volume) { throw "Docker volume '$Volume' does not exist." }
    $code = $script:InspectCode -replace "`r", ''
    $json = Invoke-Docker -Capture -Arguments 'run', '--rm', '--network', 'none',
        '--mount', "type=volume,source=$Volume,target=/data,readonly",
        '--entrypoint', 'python', $Image, '-c', $code
    return $json | ConvertFrom-Json
}

function Assert-ReportHealthy($Report, [string]$What) {
    if ($Report.integrity.webui -ne 'ok') { throw "$What`: the main database check said '$($Report.integrity.webui)'." }
    if ($Report.integrity.vector -eq 'missing') { Write-Note "$What`: no search index found. That is normal only if no files were ever added." }
    elseif ($Report.integrity.vector -ne 'ok') { throw "$What`: the search index check said '$($Report.integrity.vector)'." }
}

function Get-CountText($Report) {
    return (@($Report.counts.PSObject.Properties | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ', ')
}

function Write-Checksums([string]$Folder) {
    $root = (Get-Item -LiteralPath $Folder).FullName.TrimEnd('\', '/')
    $lines = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force | Where-Object { $_.Name -ne $script:SumsName } | ForEach-Object {
        $rel = $_.FullName.Substring($root.Length + 1) -replace '\\', '/'
        (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower() + '  ' + $rel
    })
    Write-TextFile (Join-Path $root $script:SumsName) (($lines -join "`n") + "`n")
}

function Assert-Checksums([string]$Folder) {
    $sums = Join-Path $Folder $script:SumsName
    if (-not (Test-Path -LiteralPath $sums)) { throw "No $($script:SumsName) in $Folder, so this is not a finished backup." }
    $n = 0
    foreach ($line in [IO.File]::ReadAllLines($sums)) {
        if (-not $line) { continue }
        $file = Join-Path $Folder $line.Substring(66)
        if (-not (Test-Path -LiteralPath $file)) { throw "Backup is incomplete. Missing: $file" }
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLower() -ne $line.Substring(0, 64)) { throw "Backup is damaged. Changed file: $file" }
        $n++
    }
    Write-Good "$n files match their checksums"
}

function Resolve-Backup([string]$BackupPath, [string]$Destination) {
    if ($BackupPath) {
        if (-not (Test-Path -LiteralPath $BackupPath)) { throw "Backup folder not found: $BackupPath" }
        return (Get-Item -LiteralPath $BackupPath).FullName
    }
    if (-not (Test-Path -LiteralPath $Destination)) { throw "Backup location not found: $Destination" }
    $last = Get-ChildItem -LiteralPath $Destination -Directory | Where-Object { $_.Name -match '^\d{8}-\d{6}$' } | Sort-Object Name | Select-Object -Last 1
    if (-not $last) { throw "No finished backup in $Destination" }
    return $last.FullName
}

function New-Staging([string]$StagingRoot, [string]$Prefix) {
    $dir = Join-Path $StagingRoot ($Prefix + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    if (Test-Path -LiteralPath $dir) { throw "Staging folder already exists: $dir" }
    (New-Item -ItemType Directory -Path $dir -Force).FullName
}

function New-VolumeFromBackup {
    # Unpacks a backup into a NEW volume. It refuses to write into a volume that exists.
    param(
        [Parameter(Mandatory)][string]$BackupFolder,
        [Parameter(Mandatory)][string]$VolumeName,
        [Parameter(Mandatory)][string]$Image,
        [Parameter(Mandatory)][string]$Staging,
        [Parameter(Mandatory)][string]$Purpose
    )
    if ((Get-DockerNames volume) -contains $VolumeName) { throw "Volume '$VolumeName' already exists. Nothing was changed." }
    # Docker Desktop reads the archive from C:, not from the network drive.
    Write-Step 'Copying the archive to C: for unpacking'
    Copy-Item -LiteralPath (Join-Path $BackupFolder $script:ArchiveName) -Destination $Staging
    Write-Step "Unpacking into the new volume $VolumeName"
    $null = Invoke-Docker -Capture -Arguments 'volume', 'create', '--label', "local-ai.purpose=$Purpose", $VolumeName
    Invoke-Docker -Arguments 'run', '--rm', '--network', 'none',
        '--mount', "type=volume,source=$VolumeName,target=/data,volume-nocopy",
        '--mount', "type=bind,source=$Staging,target=/backup,readonly",
        '--entrypoint', 'tar', $Image, '--numeric-owner', '-xpzf', "/backup/$($script:ArchiveName)", '-C', '/data'
    Remove-Item -LiteralPath (Join-Path $Staging $script:ArchiveName)
}

function Assert-SameCounts($Expected, $Actual) {
    foreach ($p in $Expected.counts.PSObject.Properties) {
        $a = $Actual.counts.PSObject.Properties[$p.Name]
        if ($null -eq $a -or $a.Value -ne $p.Value) { throw "Restored data differs from the backup record: $($p.Name)." }
    }
    if ($Expected.files -ne $Actual.files) { throw "Restored data has $($Actual.files) files, the backup recorded $($Expected.files)." }
}

# Reads config.toml, or copies and checks the router's two databases.
# 'copy' uses SQLite's own backup function, which gives a complete copy even
# while the router is writing. It must run in Python on this computer, not in
# Docker, so that it respects the router's file locks.
$script:RouterCode = @'
import sys, json, os, sqlite3, shutil, tempfile
from contextlib import closing
TABLES = {'chats.db': ['chats', 'messages'], 'answers.db': ['answers']}
def check(path):
    with closing(sqlite3.connect(path)) as c:
        state = c.execute('PRAGMA integrity_check').fetchone()[0]
        if state != 'ok': sys.exit('The database check of ' + path + ' said: ' + state)
        return {t: c.execute('select count(*) from ' + t).fetchone()[0] for t in TABLES[os.path.basename(path)]}
action, src = sys.argv[1], sys.argv[2]
if action == 'config':
    import tomllib
    with open(src, encoding='utf-8-sig') as f: cfg = tomllib.loads(f.read())
    print(json.dumps({'data': os.path.abspath(os.path.join(os.path.dirname(src), cfg['paths']['data'])), 'port': cfg.get('server', {}).get('port', 8088)}))
    sys.exit()
out = {}
with tempfile.TemporaryDirectory() as tmp:
    dest = sys.argv[3] if action == 'copy' else tmp
    for name in TABLES:
        a, b = os.path.join(src, name), os.path.join(dest, name)
        if not os.path.exists(a): continue
        if action == 'copy':
            uri = __import__('pathlib').Path(a).resolve().as_uri() + '?mode=rw'
            with closing(sqlite3.connect(uri, uri=True, timeout=30)) as x, closing(sqlite3.connect(b)) as y: x.backup(y)
        else: shutil.copy(a, b)
        out[name] = check(b)
print(json.dumps(out))
'@

function Get-RouterSetup([string]$ProjectDir) {
    # Returns $null when the router is not installed.
    $dir = Join-Path $ProjectDir 'router'
    $config = Join-Path $dir 'config.toml'
    if (-not (Test-Path -LiteralPath $config)) { return $null }
    $python = @('.venv\Scripts\python.exe', '.venv/bin/python' | ForEach-Object { Join-Path $dir $_ } | Where-Object { Test-Path -LiteralPath $_ })
    if ($python.Count -eq 0) { throw "The router is in $dir but its Python (.venv) is missing. Follow the setup steps in the router's README, then try again." }
    $setup = [pscustomobject]@{ Dir = $dir; Config = $config; Python = $python[0]; Data = $null; Port = 0 }
    $c = Invoke-RouterCode $setup.Python 'config', $config
    $setup.Data = $c.data
    $setup.Port = [int]$c.port
    return $setup
}

function Invoke-RouterCode([string]$Python, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    $code = $script:RouterCode -replace "`r", ''
    $out = & $Python -I -c $code @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'Reading the router data failed. The message above says why.' }
    return ($out -join "`n") | ConvertFrom-Json
}

function Get-RouterText($Report) {
    $parts = foreach ($db in $Report.PSObject.Properties) { foreach ($t in $db.Value.PSObject.Properties) { "$($t.Name)=$($t.Value)" } }
    return (@($parts) -join ', ')
}

function Get-BackupRouterReport($Manifest) {
    # Backups made before version 2 of these scripts have no router data.
    if ($Manifest.PSObject.Properties['router']) { return $Manifest.router }
    return $null
}

function Assert-SameRouter($Expected, $Actual) {
    if ((Get-RouterText $Expected) -ne (Get-RouterText $Actual)) {
        throw "Router data differs from the backup record: expected $(Get-RouterText $Expected), found $(Get-RouterText $Actual)."
    }
}
