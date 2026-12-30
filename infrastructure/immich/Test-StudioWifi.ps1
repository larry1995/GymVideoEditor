# Validate the saved address against the current private network and the managed server.
param(
    [Parameter(Mandatory)][string]$Address,
    [Parameter(Mandatory)][UInt16]$Port
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'Studio-Compose.ps1')
$wifi = @(& (Join-Path $PSScriptRoot 'Get-ImmichWifi.ps1'))
if ($wifi.Count -ne 1 -or $Address -ne ('http://{0}:{1}' -f $wifi[0].IPAddress, $Port)) {
    exit 2
}
$server = @(docker --context desktop-linux ps --filter "label=com.docker.compose.project=$studioProject" --filter 'label=com.docker.compose.service=immich-server' --format '{{.Names}}')
if ($LASTEXITCODE -ne 0) { throw 'Cannot check Docker Desktop.' }
if ($server.Count -ne 1 -or $server[0] -ne 'videoeditor_immich_studio_server') { exit 3 }

$published = @(docker --context desktop-linux port $server[0] 2283/tcp)
if ($LASTEXITCODE -ne 0) { throw 'Cannot check the managed Immich port.' }
$listeners = @([System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -eq $Port } | ForEach-Object { $_.ToString() })
$expected = @("127.0.0.1:$Port", ('{0}:{1}' -f $wifi[0].IPAddress, $Port))
if ($published.Count -ne $expected.Count) { exit 4 }
foreach ($binding in $expected) {
    if ($binding -notin $published -or $binding -notin $listeners) { exit 4 }
}
