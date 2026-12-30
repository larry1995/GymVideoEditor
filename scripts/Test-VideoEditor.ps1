#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Browser)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$testEnvironment = @{
    PYTHONUTF8 = '1'
    VIDEOEDITOR_REFRESH = 'off'
    VIDEOEDITOR_IMMICH_SYNC = 'off'
    VIDEOEDITOR_MUSICBRAINZ = 'off'
    IMMICH_API_KEY = $null
    IMMICH_URL = $null
    VIDEOEDITOR_INCOMING = $null
    VIDEOEDITOR_DATA = $null
    VIDEOEDITOR_MUSIC_LIBRARY = 'off'
    VIDEOEDITOR_MUSIC_AUTOSCAN = 'off'
    UV_LINK_MODE = 'copy'
}
$previous = @{}
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $release = Get-FileHash 'infrastructure/immich/immich.release.yml' -Algorithm SHA256
    if ($release.Hash -ne '1455E3F474687CB96ECB2EAB23A0A7268AC5515B094022C66F3902CEB7F0A564') {
        throw 'The pinned Immich release differs from the audited bytes. Check the upstream release.'
    }
    if ($env:VIDEOEDITOR_TEST_ASSET_ID -or $env:VIDEOEDITOR_TEST_DOWNLOADS) {
        throw 'Clear live test overrides in this terminal. Automated checks require isolated fixtures.'
    }
    foreach ($key in $testEnvironment.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key)
        Set-Item -LiteralPath "Env:$key" -Value $testEnvironment[$key]
    }
    $pythonSources = @('videoeditor', 'tests', 'scripts/check_manager.py')
    & uv run --frozen ruff format --check @pythonSources
    if ($LASTEXITCODE) { throw 'Python format check failed.' }
    & uv run --frozen ruff check @pythonSources
    if ($LASTEXITCODE) { throw 'Python lint failed.' }
    & uv run --frozen mypy @pythonSources
    if ($LASTEXITCODE) { throw 'Python type check failed.' }
    & uv run --frozen pytest -q --tb=short
    if ($LASTEXITCODE) { throw 'Integration tests failed.' }
    & npm.cmd run check --prefix web
    if ($LASTEXITCODE) { throw 'Frontend type check failed.' }
    if ($Browser) {
        & npm.cmd test --prefix web
        if ($LASTEXITCODE) { throw 'Frontend build or browser verification failed.' }
    }
} finally {
    foreach ($key in $previous.Keys) {
        Set-Item -LiteralPath "Env:$key" -Value $previous[$key]
    }
    Pop-Location
}
