#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    & uv sync --frozen --link-mode copy
    if ($LASTEXITCODE) { throw 'Cannot install the locked Python environment.' }
    & npm.cmd ci --prefix web --no-fund --no-audit --prefer-offline
    if ($LASTEXITCODE) { throw 'Cannot install the locked web environment.' }
    $common = git rev-parse --path-format=absolute --git-common-dir
    if ($LASTEXITCODE) { throw 'Cannot locate the primary checkout for the validated public pose model.' }
    $source = Join-Path (Split-Path -Parent $common) 'data/models/pose_landmarker_lite.task'
    $target = Join-Path $root 'data/models/pose_landmarker_lite.task'
    if ((Test-Path -LiteralPath $source -PathType Leaf) -and -not (Test-Path -LiteralPath $target)) {
        if ((Get-FileHash -LiteralPath $source).Hash -ne '59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a') {
            throw 'The cached pose model has changed. Verify its provenance.'
        }
        New-Item -Path (Split-Path -Parent $target) -ItemType Directory -Force | Out-Null
        Copy-Item -LiteralPath $source -Destination $target
    }
} finally {
    Pop-Location
}
