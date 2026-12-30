# Attach only to the already initialized Immich server's network namespace.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Push-Location -LiteralPath $PSScriptRoot
try {
    . .\Studio-Compose.ps1
    $config = Invoke-RestMethod 'http://127.0.0.1:2284/api/server/config' -MaximumRetryCount 3 -RetryIntervalSec 3
    if (-not $config.isInitialized) { throw 'Initialize the local Immich account first.' }
    $compose = $studioCompose + @('-f',(Join-Path $PSScriptRoot 'compose.tailscale.yml'))
    docker @compose up -d --no-deps immich-tailscale
    if ($LASTEXITCODE -ne 0) { throw 'Cannot start the optional private Tailscale node.' }
    $cli = $compose + @('exec','-T','immich-tailscale','tailscale')
    docker @cli up --hostname=videoeditor-immich-studio --accept-dns=false --accept-routes=false --timeout=5m
    if ($LASTEXITCODE -ne 0) { throw 'Tailscale sign-in failed. Verify authorization and rerun this launcher.' }
    docker @cli serve --bg http://127.0.0.1:2283
    if ($LASTEXITCODE -ne 0) { throw 'Private HTTPS setup failed. Check tailnet HTTPS settings.' }
    docker @cli serve status
    if ($LASTEXITCODE -ne 0) { throw 'Could not verify the private HTTPS endpoint.' }
} finally {
    Pop-Location
}
