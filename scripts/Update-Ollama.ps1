<#
.SYNOPSIS
  Installs a named version of Ollama on Windows, after making a backup.
.DESCRIPTION
  Downloads OllamaSetup.exe from Ollama's official GitHub release, checks its
  checksum and signature, installs it and tests both models.
  Models are not deleted. To go back, run it with the old version and -AllowOlder.
.EXAMPLE
  .\Update-Ollama.ps1 -Version 0.40.27
.EXAMPLE
  .\Update-Ollama.ps1 -Version 0.40.26 -AllowOlder
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version,
    [switch]$AllowOlder,
    [string]$ProjectDir  = 'C:\dev\local-ai',
    [string]$Destination = 'Z:\Backups\local-ai',
    [string]$StagingRoot = 'C:\dev\local-ai-staging',
    [string]$OllamaUrl   = 'http://127.0.0.1:11434',
    [string]$ChatModel   = 'qwen3.5:9b-q4_K_M',
    [string]$EmbedModel  = 'nomic-embed-text'
)
. (Join-Path $PSScriptRoot 'LocalAI-Common.ps1')

function Get-OllamaVersion {
    try { return (Invoke-RestMethod "$OllamaUrl/api/version" -TimeoutSec 5).version } catch { return $null }
}
function Get-OllamaModels {
    $list = @{}
    foreach ($m in (Invoke-RestMethod "$OllamaUrl/api/tags" -TimeoutSec 15).models) { $list[$m.name] = $m.digest }
    return $list
}

$current = Get-OllamaVersion
if (-not $current) { throw 'Ollama is not answering. Start it from the Start menu, then try again.' }
if ($current -eq $Version) { Write-Good "Already on $Version. Nothing to do."; return }
if ([version]$Version -lt [version]$current -and -not $AllowOlder) { throw "$Version is older than $current. Add -AllowOlder if you mean to go back." }
$modelsBefore = Get-OllamaModels
$appDir = Join-Path $env:LOCALAPPDATA 'Programs\Ollama'
if (-not (Test-Path -LiteralPath $appDir)) { throw "Ollama is not in its default folder, $appDir. Update it with its own installer instead." }
Assert-FreeSpace $StagingRoot 10GB 'the Ollama installer'

# --- Download and check before stopping anything. ---
$staging = New-Staging $StagingRoot 'ollama'
try {
    $base = "https://github.com/ollama/ollama/releases/download/v$Version"
    $setup = Join-Path $staging 'OllamaSetup.exe'
    $sums = Join-Path $staging 'sha256sum.txt'
    Write-Step "Downloading Ollama $Version (about 2 GB)"
    foreach ($pair in @(@("$base/sha256sum.txt", $sums), @("$base/OllamaSetup.exe", $setup))) {
        & curl.exe --fail --location --retry 3 --output $pair[1] $pair[0]
        if ($LASTEXITCODE -ne 0) { throw "Download failed: $($pair[0])" }
    }
    $line = @([IO.File]::ReadAllLines($sums) | Where-Object { $_ -match '^[0-9a-fA-F]{64}\s+\*?(\./)?OllamaSetup\.exe\s*$' })
    if ($line.Count -ne 1) { throw 'The release has no checksum for OllamaSetup.exe. It was not installed.' }
    if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash -ne $line[0].Substring(0, 64)) { throw 'The installer does not match its checksum. It was not installed.' }
    $sig = Get-AuthenticodeSignature -LiteralPath $setup
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch '(^|, )O=Ollama Inc\.?(,|$)') { throw "The installer's signature is not a valid Ollama one. It was not installed." }
    Write-Good 'Checksum and signature are right'

    Write-Step 'Backing up first'
    $backup = & (Join-Path $PSScriptRoot 'Backup-LocalAI.ps1') -ProjectDir $ProjectDir -Destination $Destination -StagingRoot $StagingRoot -OllamaUrl $OllamaUrl | Select-Object -Last 1
    if (-not $backup -or -not (Test-Path -LiteralPath (Join-Path $backup 'manifest.json'))) { throw 'No finished backup, so the update was not started.' }

    # Give the restarted Ollama your saved settings, even if this window is older than they are.
    foreach ($n in 'OLLAMA_HOST', 'OLLAMA_NO_CLOUD', 'OLLAMA_CONTEXT_LENGTH', 'OLLAMA_MODELS') {
        $v = [Environment]::GetEnvironmentVariable($n, 'User')
        if ($v) { [Environment]::SetEnvironmentVariable($n, $v, 'Process') }
    }

    Write-Step 'Stopping Ollama and installing'
    # Only programs inside Ollama's own folder are stopped, so LM Studio is left alone.
    Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith("$appDir\", [StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force
    # Wait for the installer only. Start-Process -Wait would also wait for Ollama itself.
    $p = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT', '/NORESTART', '/SUPPRESSMSGBOXES' -PassThru
    $null = $p.Handle
    $p.WaitForExit()
    if ($p.ExitCode -ne 0) { throw "The installer ended with code $($p.ExitCode). Ollama may need to be started from the Start menu." }
}
finally {
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
}

# --- Check the result. ---
$goBack = "& '$(Join-Path $PSScriptRoot 'Update-Ollama.ps1')' -Version $current"
if ([version]$current -lt [version]$Version) { $goBack += ' -AllowOlder' }
try {
    Write-Step 'Checking the new version'
    $started = $false
    for ($i = 0; $i -lt 40 -and -not (Get-OllamaVersion); $i++) {
        if ($i -eq 10 -and -not $started) { Start-Process -FilePath (Join-Path $appDir 'ollama app.exe'); $started = $true }
        Start-Sleep -Seconds 3
    }
    $now = Get-OllamaVersion
    if ($now -ne $Version) { throw "Expected $Version, but Ollama reports '$now'." }

    $open = @(Get-NetTCPConnection -LocalPort 11434 -State Listen | Where-Object { $_.LocalAddress -ne '127.0.0.1' })
    if ($open.Count -gt 0) { throw "Ollama is listening on $($open[0].LocalAddress), not only on this computer. See O2 in the troubleshooting guide." }

    $modelsAfter = Get-OllamaModels
    foreach ($n in $modelsBefore.Keys) { if ($modelsAfter[$n] -ne $modelsBefore[$n]) { throw "Model $n is missing or changed." } }

    $body = @{ model = $ChatModel; stream = $false; think = $false; options = @{ num_predict = 60 }
               messages = @(@{ role = 'user'; content = 'Say hello in one sentence.' }) } | ConvertTo-Json -Depth 5
    $r = Invoke-RestMethod "$OllamaUrl/api/chat" -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 300
    if (-not $r.message.content) { throw "$ChatModel gave an empty answer." }
    Write-Good ('{0} answered at {1:N1} tokens/s' -f $ChatModel, ($r.eval_count / ($r.eval_duration / 1e9)))

    $loaded = @((Invoke-RestMethod "$OllamaUrl/api/ps" -TimeoutSec 15).models | Where-Object { $_.name -eq $ChatModel })
    if ($loaded.Count -eq 1) {
        if ($loaded[0].context_length -ne 8192) { Write-Note "Context is $($loaded[0].context_length), not 8192. See O1 in the troubleshooting guide." }
        if ($loaded[0].size_vram -lt $loaded[0].size) { Write-Note 'The model is not fully on the graphics card. See O4 in the troubleshooting guide.' }
    }

    $body = @{ model = $EmbedModel; input = 'test' } | ConvertTo-Json
    $e = Invoke-RestMethod "$OllamaUrl/api/embed" -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 120
    if (@($e.embeddings).Count -lt 1) { throw "$EmbedModel returned nothing." }
    Write-Good "$EmbedModel works"
}
catch {
    Write-Host ''
    Write-Note "The new version did not pass: $($_.Exception.Message)"
    Write-Host 'Your models and chats were not deleted. To go back, run:'
    Write-Host "  $goBack"
    throw 'Update not completed.'
}
Write-Good "Ollama $Version is working, and all $($modelsBefore.Count) models are still there"
Write-Host 'Now go through the re-check list in README.md. If something is wrong, go back with:'
Write-Host "  $goBack"
