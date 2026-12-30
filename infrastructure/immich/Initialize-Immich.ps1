$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'Studio-Compose.ps1')
$envFile = $studioEnvironment
$compose = Join-Path $PSScriptRoot 'immich.release.yml'
if ((Get-FileHash -LiteralPath $compose -Algorithm SHA256).Hash -ne '1455E3F474687CB96ECB2EAB23A0A7268AC5515B094022C66F3902CEB7F0A564') {
    throw 'Unexpected Immich release file. Verify v3.4.2 against its official SHA-256.'
}
if (-not (Test-Path -LiteralPath $envFile)) {
    $volumes = docker --context desktop-linux volume ls --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop in Linux mode before initializing Immich.' }
    if ($volumes -contains "${studioProject}_pgdata") {
        throw 'The Studio PostgreSQL volume already exists. Restore studio/.env before continuing.'
    }
    $password = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    $template = Get-Content -LiteralPath (Join-Path $studioDirectory '.env.example') -Raw
    $settings = $template.Replace('DB_PASSWORD=', "DB_PASSWORD=$password")
    New-Item -ItemType File -Path $envFile -Value $settings | Out-Null
}

# The shell environment can override Compose settings. Reject accidental reuse of the other stack.
$layout = docker @studioCompose config --format json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Could not resolve the Immich Studio deployment.' }
$server = $layout.services.'immich-server'
$expectedMedia = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\data\immich-studio'))
if ($layout.name -ne $studioProject -or $server.container_name -ne 'videoeditor_immich_studio_server' -or
    $server.ports.Count -ne 1 -or $server.ports[0].host_ip -ne '127.0.0.1' -or
    $server.ports[0].published -ne '2284' -or $server.ports[0].target -ne 2283) {
    throw 'Unexpected Studio name or port. Verify studio/.env and the Windows Compose overlay.'
}
if ($server.volumes.Count -ne 1 -or $server.volumes[0].type -ne 'bind' -or
    $server.volumes[0].target -ne '/data' -or $server.volumes[0].source -ne $expectedMedia -or
    $layout.volumes.pgdata.name -ne "${studioProject}_pgdata" -or
    $layout.services.database.volumes[0].type -ne 'volume' -or
    $layout.services.database.volumes[0].source -ne 'pgdata') {
    throw 'Studio must use data/immich-studio and its dedicated PostgreSQL volume. Check storage settings.'
}
if (-not $server.environment.DB_PASSWORD -or
    $server.environment.DB_PASSWORD -cne $layout.services.database.environment.POSTGRES_PASSWORD) {
    throw 'The Studio database configuration is inconsistent. Check studio/.env and shell overrides.'
}
