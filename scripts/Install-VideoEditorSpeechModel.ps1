#Requires -Version 7.2
[CmdletBinding()]
param([string]$OfflineDirectory)

# Pin the multilingual CTranslate2 files. No audio or private information leaves the computer.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$folder = Split-Path -Parent $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $folder 'videoeditor/speech_model.json') -Raw | ConvertFrom-Json -AsHashtable
$revision = $manifest.revision
$hashes = $manifest.files
$expected = @('config.json', 'tokenizer.json', 'vocabulary.txt', 'model.bin')
if ($revision -cnotmatch '^[a-f0-9]{40}$' -or $hashes.Count -ne $expected.Count -or
    @($expected | Where-Object { $_ -cnotin $hashes.Keys -or $hashes[$_] -cnotmatch '^[a-f0-9]{64}$' }).Count) {
    throw 'Invalid speech model revision, file list or checksum in videoeditor/speech_model.json.'
}
$base = "https://huggingface.co/Systran/faster-whisper-small/resolve/$revision"
foreach ($component in 'data','models','faster-whisper-small') {
    $folder = Join-Path $folder $component
    $item = [IO.Directory]::CreateDirectory($folder)
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Use a local model directory. The model path contains a link or junction.'
    }
}
foreach ($file in $hashes.Keys) {
    $path = Join-Path $folder $file
    if (Test-Path -LiteralPath $path) {
        if (((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $hashes[$file]) {
            throw "Existing model file $file failed validation. Inspect it before installing."
        }
        continue
    }
    $candidate = "$path.$([guid]::NewGuid().ToString('N')).part"
    if ($OfflineDirectory) {
        Copy-Item -LiteralPath (Join-Path $OfflineDirectory $file) -Destination $candidate
    } else {
        Invoke-WebRequest -Uri "$base/$file" -OutFile $candidate -MaximumRetryCount 2 -RetryIntervalSec 3 -TimeoutSec 300
    }
    if ((Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash -ne $hashes[$file]) {
        throw "Model file $file failed checksum verification. The incomplete file was not installed."
    }
    [IO.File]::Move($candidate,$path)
}
Write-Host 'Verified all four local multilingual faster-whisper-small model files.'
