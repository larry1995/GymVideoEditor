#Requires -Version 7.2
#Requires -RunAsAdministrator
# Keep Docker's shared rules intact. Explicit blocks limit its existing broad allow.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$wifi = @(& (Join-Path $PSScriptRoot 'Get-ImmichWifi.ps1'))
if ($wifi.Count -ne 1) { throw 'Connect to the approved Private Wi-Fi before configuring Immich.' }
$address = $wifi[0].IPAddress
$octets = ([ipaddress]$address).GetAddressBytes()
$network = ([uint64]$octets[0] * 16777216) + ($octets[1] * 65536) + ($octets[2] * 256)
function ConvertTo-StudioAddress([uint64]$Number) {
    return ((24,16,8,0 | ForEach-Object { ($Number -shr $_) -band 255 }) -join '.')
}
$below = ConvertTo-StudioAddress ($network - 1)
$above = ConvertTo-StudioAddress ($network + 256)
$approvedSubnet = (ConvertTo-StudioAddress $network) + '/24'
$profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore)
if ($profiles.Count -ne 3 -or @($profiles | Where-Object {
    $_.Enabled -ne 'True' -or $_.AllowLocalFirewallRules -eq 'False'
}).Count -gt 0) {
    throw 'The effective firewall policy must be enabled and permit local rules. Check with the network administrator.'
}

$port = 2284
$backend = Join-Path $env:ProgramFiles 'Docker\Docker\resources\com.docker.backend.exe'
$request = @{
    NoProxy = $true
    MaximumRedirection = 0
    MaximumRetryCount = 2
    RetryIntervalSec = 1
    TimeoutSec = 5
}
$listeners = @(Get-NetTCPConnection -LocalPort $port -State Listen)
if ($listeners.Count -ne 2 -or $address -notin $listeners.LocalAddress -or '127.0.0.1' -notin $listeners.LocalAddress) {
    throw "Expected only loopback and the approved Wi-Fi address on TCP $port. Check Immich Studio."
}
foreach ($listener in $listeners) {
    if ((Get-Process -Id $listener.OwningProcess).Path -ne $backend) {
        throw "TCP $port does not belong to Docker Desktop. No firewall changes made."
    }
}
$config = Invoke-RestMethod @request -Uri "http://127.0.0.1:$port/api/server/config"
if ($config.isInitialized -ne $true) { throw "Finish owner setup on localhost port $port first." }

$group = 'VideoEditor Immich'
$scope = @{
    PolicyStore = 'PersistentStore'
    Enabled = 'True'
    Direction = 'Inbound'
    Program = $backend
    Protocol = 'TCP'
    LocalPort = $port
    LocalAddress = $address
    EdgeTraversalPolicy = 'Block'
}
$rules = @(
    @{ Name = 'VideoEditor-Immich-OtherProfiles'; Action = 'Block'; Profile = 'Domain,Public' }
    @{ Name = 'VideoEditor-Immich-OtherInterfaces'; Action = 'Block'; Profile = 'Private'
       InterfaceType = 'Wired,RemoteAccess' }
    @{ Name = 'VideoEditor-Immich-OutsideLAN'; Action = 'Block'; Profile = 'Private'
       RemoteAddress = @("0.0.0.0-$below", "$above-255.255.255.255") }
    @{ Name = 'VideoEditor-Immich-HomeWiFi'; Action = 'Allow'; Profile = 'Private'
       RemoteAddress = $approvedSubnet; InterfaceAlias = $wifi[0].InterfaceAlias }
)
$existing = @(Get-NetFirewallRule -PolicyStore PersistentStore | Where-Object { $_.Name -in $rules.Name })
if (@($existing | Where-Object { $_.Group -ne $group }).Count -gt 0) {
    throw 'A firewall rule name belongs to another group. No firewall changes made.'
}
foreach ($rule in $rules) {
    if ($existing | Where-Object { $_.Name -eq $rule.Name }) {
        Set-NetFirewallRule @scope @rule
    } else {
        New-NetFirewallRule @scope @rule -DisplayName $rule.Name -Group $group | Out-Null
    }
    $active = Get-NetFirewallRule -PolicyStore ActiveStore -Name $rule.Name
    if ($active.Enabled -ne 'True' -or $active.Action -ne $rule.Action -or $active.Direction -ne 'Inbound') {
        throw "Rule $($rule.Name) is not active. Check Windows firewall policy."
    }
    Write-Output "Verified $($active.Name) in the effective firewall policy."
}
$url = "http://${address}:$port/api/server/ping"
Write-Output "Checking the Wi-Fi address from Windows. An active VPN may block this request."
$ping = Invoke-RestMethod @request -Uri $url
if ($ping.res -ne 'pong') { throw "Unexpected response from $url." }
Write-Output "PC received pong. Test in iPhone Safari: $url"
