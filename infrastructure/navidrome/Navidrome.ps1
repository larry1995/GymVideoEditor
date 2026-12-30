# Only the requested local Windows dialog may display a password.
param([Parameter(Mandatory)][ValidateSet('start','login','admin','wifi','qr','status','phone')][string]$Action)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$private = Join-Path $root 'data/navidrome'
$base = @('--context','desktop-linux','compose','--project-name','videoeditor-navidrome',
    '--project-directory',$PSScriptRoot,'-f',(Join-Path $PSScriptRoot 'compose.yml'))
$local = $base + @('-f',(Join-Path $PSScriptRoot 'compose.local.yml'))
$url = 'http://127.0.0.1:4533'

function Get-InitialCredential([string]$Role) {
    $path = Join-Path $private "$Role.dpapi"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'No initial sign-in saved here. Use the Windows account that completed setup.'
    }
    $secret = Get-Content -Raw -LiteralPath $path | ConvertTo-SecureString
    return [pscredential]::new($Role, $secret)
}

function New-InitialCredential([string]$Role) {
    $path = Join-Path $private "$Role.dpapi"
    if (-not (Test-Path -LiteralPath $path)) {
        $null = [IO.Directory]::CreateDirectory($private)
        $secret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
        $encrypted = ConvertFrom-SecureString (ConvertTo-SecureString $secret -AsPlainText -Force)
        $file = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
        try { $file.Write([Text.Encoding]::ASCII.GetBytes($encrypted)) } finally { $file.Dispose() }
    }
    return Get-InitialCredential $Role
}

function Show-InitialCredential([string]$Role) {
    $login = Get-InitialCredential $Role
    Add-Type -AssemblyName System.Windows.Forms
    $message = "User    $Role`nPassword    $($login.GetNetworkCredential().Password)`n`n"
    $message += 'Initial password only. Use your current password if you changed it.'
    $null = [System.Windows.Forms.MessageBox]::Show($message, 'VideoEditor - Navidrome')
}

function Start-MusicService([string[]]$Compose) {
    docker @Compose up --detach --wait --wait-timeout 90
    if ($LASTEXITCODE -ne 0) { throw 'Navidrome startup failed. Check Docker Desktop, the library folder and port 4533.' }
}

function Get-MusicUsers {
    $output = docker @base exec -T navidrome /app/navidrome user list --format json --nobanner
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect Navidrome users. Run Navidrome.cmd start.' }
    try { $output | ConvertFrom-Json } catch [ArgumentException] { throw 'Invalid Navidrome user list.' }
}

function Invoke-SetupRequest([string]$Endpoint, [hashtable]$Body, [string]$Token) {
    # Send JSON and any authorization header through stdin, never argv, files or Docker environment.
    $json = ConvertTo-Json $Body -Compress
    $config = @('header = "Content-Type: application/json"', ('data-binary = ' + (ConvertTo-Json $json -Compress)))
    if ($Token) { $config += 'header = ' + (ConvertTo-Json "X-ND-Authorization: Bearer $Token" -Compress) }
    $reply = $config | docker @base exec -T navidrome curl --silent --show-error --fail --max-time 8 --retry 2 --retry-delay 1 --config - "$url/$Endpoint"
    if ($LASTEXITCODE -ne 0) { throw "Local Navidrome request failed at /$Endpoint. Existing users were not reset." }
    try { $reply | ConvertFrom-Json } catch [ArgumentException] { throw "Unexpected Navidrome response at /$Endpoint." }
}

function Confirm-LocalLogin([pscredential]$Login) {
    $body = @{ username = $Login.UserName; password = $Login.GetNetworkCredential().Password }
    $reply = Invoke-SetupRequest 'auth/login' $body ''
    if ($reply.username -cne $Login.UserName -or $reply.isAdmin -ne ($Login.UserName -eq 'admin') -or -not $reply.token) {
        throw 'Unexpected Navidrome login or role. Check users locally before continuing.'
    }
    return $reply.token
}

function Initialize-MusicUsers {
    $users = @(Get-MusicUsers)
    if ($users.Count -eq 0) {
        # Even an externally started empty server must have no published ports during setup.
        Start-MusicService $base
        $owner = New-InitialCredential 'admin'
        $null = Invoke-SetupRequest 'auth/createAdmin' @{ username = $owner.UserName; password = $owner.GetNetworkCredential().Password } ''
    } elseif (Test-Path -LiteralPath (Join-Path $private 'listener.dpapi')) {
        # Preserve an intentionally removed or renamed listener.
        return
    }
    if (-not ($users | Where-Object { $_.username -eq 'listener' })) {
        $token = Confirm-LocalLogin (Get-InitialCredential 'admin')
        $listener = New-InitialCredential 'listener'
        $body = @{ userName = $listener.UserName; name = 'Music'; password = $listener.GetNetworkCredential().Password; isAdmin = $false }
        $null = Invoke-SetupRequest 'api/user' $body $token
        $null = Confirm-LocalLogin $listener
    }
}

function Assert-MusicUsers {
    $users = @(Get-MusicUsers)
    if (-not ($users | Where-Object { $_.admin -eq $true }) -or
        -not ($users | Where-Object { $_.username -eq 'listener' -and $_.admin -eq $false -and $_.libraries.Count -gt 0 })) {
        throw 'A local admin and a non-admin listener with library access are required.'
    }
}

function Get-ActiveMusicService {
    $service = docker @base ps --status running --quiet navidrome
    if ($LASTEXITCODE -ne 0) { throw 'Start Docker Desktop with Linux containers before running Navidrome.' }
    return $service
}

function Get-MusicPorts {
    $service = Get-ActiveMusicService
    if (-not $service) { throw 'Navidrome is not running.' }
    docker --context desktop-linux port $service 4533/tcp
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect the private Navidrome port.' }
}

function Assert-MusicBindings([string[]]$Addresses) {
    $ports = @(Get-MusicPorts)
    $expected = @($Addresses | ForEach-Object { "$($_):4533" })
    if (Compare-Object $expected $ports) {
        throw 'Docker port 4533 does not match the requested addresses. Check Navidrome startup mode.'
    }
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 4533 | Select-Object -ExpandProperty LocalAddress)
    if (Compare-Object $Addresses $listeners) { throw 'Unexpected Windows listeners for port 4533.' }
}

function Test-LocalService {
    $ping = Invoke-WebRequest "$url/ping" -NoProxy -MaximumRedirection 0 -TimeoutSec 5 -MaximumRetryCount 2 -RetryIntervalSec 1
    if ($ping.StatusCode -ne 200 -or $ping.Content -ne '.') { throw 'Unexpected Navidrome response at localhost:4533/ping.' }
    $check = Invoke-WebRequest "$url/api/song" -NoProxy -MaximumRedirection 0 -TimeoutSec 5 -SkipHttpErrorCheck
    if ($check.StatusCode -ne 401) { throw 'Navidrome must require sign-in to access songs.' }
    Assert-MusicUsers
    Write-Output "Navidrome is healthy at $url with protected songs and separate admin and listener roles."
}

function Start-LocalService {
    $library = Join-Path $root 'Music/Library'
    $null = [IO.Directory]::CreateDirectory($library)
    if (-not (Get-ActiveMusicService)) { Start-MusicService $base }
    Initialize-MusicUsers
    if (-not (Get-MusicUsers | Where-Object { $_.admin -eq $true })) {
        throw 'No Navidrome administrator found. Refusing to publish a port.'
    }
    Start-MusicService $local
    Assert-MusicBindings @('127.0.0.1')
    Test-LocalService
}

function Get-MusicWifi {
    $addresses = @(& (Join-Path $PSScriptRoot '../immich/Get-PrivateWifi.ps1'))
    if ($addresses.Count -ne 1) { throw 'A single trusted private Wi-Fi IPv4 address is required.' }
    return $addresses[0].IPAddress
}

function Show-MusicStatus {
    Test-LocalService
    if (@(Get-MusicPorts).Count -eq 1) {
        Assert-MusicBindings @('127.0.0.1')
        Write-Output 'PC only. Use Navidrome.cmd wifi on trusted private Wi-Fi to connect an iPhone.'
        return
    }
    $address = Get-MusicWifi
    Assert-MusicBindings @('127.0.0.1', $address)
    try {
        $ping = Invoke-WebRequest "http://$($address):4533/ping" -NoProxy -MaximumRedirection 0 -TimeoutSec 3 -MaximumRetryCount 2 -RetryIntervalSec 1
        if ($ping.StatusCode -ne 200 -or $ping.Content -ne '.') { throw 'Unexpected Wi-Fi health response.' }
        Write-Output 'The PC reached its private Wi-Fi endpoint. Test the phone separately with Navidrome.cmd qr.'
    } catch [System.Net.Http.HttpRequestException] {
        $cause = $_.Exception.GetBaseException()
        if ($cause -isnot [System.Net.Sockets.SocketException] -or $cause.NativeErrorCode -ne 10013) { throw }
        Write-Warning 'Windows denied the PC Wi-Fi self-test (10013). Both ports are bound. Test the phone with Navidrome.cmd qr.'
    }
}

function Enable-PrivateWifi([string]$Address) {
    Test-LocalService
    if ($Address -ne (Get-MusicWifi)) { throw 'The private Wi-Fi address changed. Verify the connection first.' }
    $env:NAVIDROME_PRIVATE_WIFI = $Address
    $verified = $false
    try {
        Start-MusicService ($local + @('-f',(Join-Path $PSScriptRoot 'compose.wifi.yml')))
        Test-LocalService
        Assert-MusicBindings @('127.0.0.1', $Address)
        if ($Address -ne (Get-MusicWifi)) { throw 'The private Wi-Fi address changed during setup.' }
        $verified = $true
    } finally {
        if (-not $verified) { Start-MusicService $local }
    }
    Write-Output "Test from iPhone Safari on the same trusted Wi-Fi at http://$($Address):4533/ping"
}

function New-MusicPhonePage {
    Test-LocalService
    $address = Get-MusicWifi
    Assert-MusicBindings @('127.0.0.1', $address)
    node (Join-Path $PSScriptRoot 'phone.cjs') $address
    if ($LASTEXITCODE -ne 0) { throw 'Phone QR generation failed. Check Node.js and the installed web dependencies.' }
}

function Connect-MusicPhone {
    # Only an explicit Wi-Fi launch may publish the current private address.
    $address = Get-MusicWifi
    if (-not (Get-ActiveMusicService)) { Start-LocalService }
    if ("$($address):4533" -notin @(Get-MusicPorts)) { Enable-PrivateWifi $address }
    New-MusicPhonePage
}

switch ($Action) {
    'start' { Start-LocalService }
    'status' { Show-MusicStatus }
    'login' { Show-InitialCredential 'listener' }
    'admin' { Show-InitialCredential 'admin' }
    'wifi' { Enable-PrivateWifi (Get-MusicWifi) }
    'qr' { New-MusicPhonePage }
    'phone' { Connect-MusicPhone }
}
