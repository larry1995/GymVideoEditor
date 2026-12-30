# Only the approved home network may publish an Immich port.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$profilePath = Join-Path $PSScriptRoot 'studio/trusted-wifi.local'
if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) { return }
$trusted = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
$wifi = @(& (Join-Path $PSScriptRoot 'Get-PrivateWifi.ps1'))
if ($wifi.Count -ne 1 -or $wifi[0].IPAddress -ne $trusted.address -or $wifi[0].PrefixLength -ne 24) {
    return
}
$gateways = @(Get-NetRoute -InterfaceIndex $wifi[0].InterfaceIndex -AddressFamily IPv4 |
    Where-Object { $_.DestinationPrefix -eq '0.0.0.0/0' })
if ($gateways.Count -eq 1 -and $gateways[0].NextHop -eq $trusted.gateway) {
    $wifi[0]
}
