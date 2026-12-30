# Match the adapter and address the Studio launcher is allowed to publish.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$wifi = @(Get-NetConnectionProfile | Where-Object { $_.InterfaceAlias -eq 'Wi-Fi' -and $_.NetworkCategory -eq 'Private' })
if ($wifi.Count -eq 1) {
    Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4 -AddressState Preferred |
        Where-Object { $_.IPAddress -match '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' }
}
