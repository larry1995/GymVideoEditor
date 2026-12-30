# Managed deployment for Windows, with a loopback-only first start.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Push-Location -LiteralPath $PSScriptRoot
try {
    docker --context desktop-linux info --format '{{.ServerVersion}}' 2>$null
    if ($LASTEXITCODE -ne 0) {
        $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
        Start-Process -FilePath $desktop -WindowStyle Hidden
        $deadline = (Get-Date).AddMinutes(3)
        do {
            Start-Sleep -Seconds 4
            docker --context desktop-linux info --format '{{.ServerVersion}}' 2>$null
        } while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $deadline)
        if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop Linux engine did not start within three minutes.' }
    }
    & .\Initialize-Immich.ps1
    . .\Studio-Compose.ps1
    $base = $studioCompose
    $existing = docker @base ps -q immich-server
    if ($LASTEXITCODE -ne 0) { throw 'Cannot check the Immich service.' }
    $addresses = @(& .\Get-ImmichWifi.ps1)
    if (-not $existing) {
        docker @base up --detach --wait --wait-timeout 300
        if ($LASTEXITCODE -ne 0) { throw 'Local Immich startup failed. See docker compose logs.' }
    }
    Push-Location -LiteralPath (Join-Path $PSScriptRoot '..\..')
    try {
        uv run --frozen --link-mode copy python -m videoeditor.setup_immich initialize
        if ($LASTEXITCODE -ne 0) { throw 'Local account or album setup failed. Verify the owner and API key.' }
    } finally { Pop-Location }
    $config = Invoke-RestMethod 'http://127.0.0.1:2284/api/server/config' -MaximumRetryCount 3 -RetryIntervalSec 3
    if (-not $config.isInitialized) { throw 'The owner account must be created locally before using Wi-Fi.' }
    $active = $base
    if ($addresses.Count -eq 1) {
        $env:VIDEOEDITOR_WIFI_ADDRESS = $addresses[0].IPAddress
        $active += @('-f',(Join-Path $PSScriptRoot 'compose.wifi.yml'))
    } else {
        Write-Warning 'The approved private Wi-Fi address or gateway is unavailable. Studio will listen on loopback only.'
    }
    $tailscale = docker --context desktop-linux ps --filter "label=com.docker.compose.project=$studioProject" --filter label=com.docker.compose.service=immich-tailscale --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Cannot check the optional private node.' }
    if ($tailscale) { $active += @('-f',(Join-Path $PSScriptRoot 'compose.tailscale.yml')) }
    docker @active up --detach --wait --wait-timeout 300
    if ($LASTEXITCODE -ne 0) { throw 'Immich services are not healthy. Review Docker logs for this project.' }
    $ping = Invoke-RestMethod 'http://127.0.0.1:2284/api/server/ping' -MaximumRetryCount 3 -RetryIntervalSec 3
    if ($ping.res -ne 'pong') { throw 'Unexpected local Immich response.' }
    Write-Output 'Immich is available on this PC at http://127.0.0.1:2284'
    $wifiFile = Join-Path $studioDirectory 'wifi.local'
    if ($addresses.Count -eq 1) {
        $address = $addresses[0].IPAddress
        Set-Content -LiteralPath $wifiFile -Value $address -Encoding ascii -NoNewline
        Write-Output "Test on the iPhone over trusted Wi-Fi at http://${address}:2284/api/server/ping"
    } elseif (Test-Path -LiteralPath $wifiFile) {
        Remove-Item -LiteralPath $wifiFile
    }
} finally { Pop-Location }
