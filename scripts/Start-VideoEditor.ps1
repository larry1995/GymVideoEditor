#Requires -Version 5.1
[CmdletBinding()]
param([ValidateSet('studio', 'music')][string]$Page)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    & uv sync --locked --link-mode copy
    if ($LASTEXITCODE) { throw 'Could not prepare the locked Python environment.' }
    if (-not (Test-Path -LiteralPath 'web/node_modules/.bin/vite.cmd' -PathType Leaf)) {
        & npm.cmd ci --prefix web --no-fund --no-audit --prefer-offline
        if ($LASTEXITCODE) { throw 'Could not install the locked web dependencies.' }
    }
    $index = Get-Item -LiteralPath 'web/dist/index.html' -ErrorAction SilentlyContinue
    $inputs = @('web/src', 'web/index.html', 'web/package-lock.json', 'web/vite.config.ts')
    if (Test-Path -LiteralPath 'web/public') { $inputs += 'web/public' }
    if (-not $index -or -not (Test-Path -LiteralPath 'web/dist/studio-worker.js' -PathType Leaf) -or
        (Get-ChildItem -LiteralPath $inputs -Recurse -File |
            Where-Object { $_.LastWriteTimeUtc -gt $index.LastWriteTimeUtc } | Select-Object -First 1)) {
        & npm.cmd run build --prefix web
        if ($LASTEXITCODE) { throw 'The dashboard build failed.' }
    }
    & (Join-Path $PSScriptRoot 'Test-VideoEditorHealth.ps1')
    if ($LASTEXITCODE -eq 1) { throw 'Resolve the local checks above before starting VideoEditor.' }
    if ($LASTEXITCODE -eq 2) { Write-Warning 'Immich is unverified. Check the connection before transferring media.' }
    $options = @('--open')
    if ($Page) { $options += $Page }
    & uv run --frozen --no-sync python -m videoeditor @options
    if ($LASTEXITCODE) { throw 'VideoEditor could not start. Check for another owner of the data folder.' }
} finally {
    Pop-Location
}
