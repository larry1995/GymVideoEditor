#Requires -Version 7.2
[CmdletBinding()]
param([string]$OfflineDirectory)

# Pin the multilingual CTranslate2 files. No audio or private information leaves the computer.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$revision = '536b0662742c02347bc0e980a01041f333bce120'
$base = "https://huggingface.co/Systran/faster-whisper-small/resolve/$revision"
$hashes = [ordered]@{
    'config.json' = 'b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828'
    'tokenizer.json' = 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab'
    'vocabulary.txt' = '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913'
    'model.bin' = '3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671'
}
$folder = Split-Path -Parent $PSScriptRoot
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
