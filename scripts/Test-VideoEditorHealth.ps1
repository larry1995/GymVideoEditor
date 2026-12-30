#Requires -Version 5.1
<#
.SYNOPSIS
Read-only readiness checks. Exit 1 for local failures, 2 for unavailable Immich, 0 for ready.
No setup, synchronization, album creation or device/network changes are performed.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Show-Readiness {
    param([string]$Name, [bool]$Passed, [string]$Advice)
    if ($Passed) { Write-Host "[OK] $Name" }
    else { Write-Host "[FAIL] $Name - $Advice" }
}

function Invoke-ReadinessProbe {
    param([scriptblock]$Probe)
    # Windows PowerShell 5.1 treats redirected native stderr (including uv status) as errors.
    # Keep stdout separate and let each caller check the native exit code.
    $ErrorActionPreference = 'Continue'
    & $Probe 2>$null
}

Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $python = '.venv/Scripts/python.exe'
    $locked = $false
    if ((Get-Command uv -ErrorAction SilentlyContinue) -and (Test-Path -LiteralPath $python)) {
        Invoke-ReadinessProbe { & uv sync --locked --check --offline --no-cache } > $null
        $locked = $LASTEXITCODE -eq 0
    }
    Show-Readiness 'Locked Python environment' $locked 'Check uv, Python 3.12 and uv sync --locked.'

    $web = $false
    $build = $false
    if ((Get-Command node -ErrorAction SilentlyContinue) -and (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
        $dependencyCheck = @'
const assert = require("node:assert/strict");
const pkg = require("./web/package.json");
const lock = require("./web/package-lock.json").packages;
const installed = require("./web/node_modules/.package-lock.json").packages;
for (const key of ["dependencies", "devDependencies"]) assert.deepEqual(pkg[key], lock[""][key]);
for (const [dir, spec] of Object.entries(lock)) {
  if (!dir || (spec.optional && !installed[dir])) continue;
  assert.equal(spec.integrity, installed[dir].integrity);
  assert.equal(spec.version, require("./web/" + dir + "/package.json").version);
}
'@
        Invoke-ReadinessProbe { $dependencyCheck | & node - } > $null
        $web = $LASTEXITCODE -eq 0
        $assetCheck = @'
const fs = require("node:fs");
if (!fs.readFileSync("web/dist/studio-worker.js").equals(fs.readFileSync("web/public/studio-worker.js"))) process.exit(1);
const html = fs.readFileSync("web/dist/index.html", "utf8");
const files = [...html.matchAll(/(?:src|href)="\/(assets\/[\w.-]+)"/g)].map(match => match[1]);
if (!files.some(file => file.endsWith(".js")) || files.some(file => !fs.statSync("web/dist/" + file).size)) process.exit(1);
'@
        Invoke-ReadinessProbe { $assetCheck | & node - } > $null
        $build = $LASTEXITCODE -eq 0
    }
    Show-Readiness 'Locked web dependencies' $web 'Check Node, npm and npm ci --prefix web.'
    Show-Readiness 'Dashboard and built assets' $build 'Run npm run build --prefix web.'

    $ffmpeg = $false
    $ffprobe = $false
    if (Get-Command ffmpeg -ErrorAction SilentlyContinue) {
        $encoders = Invoke-ReadinessProbe { & ffmpeg -hide_banner -encoders }
        $codecs = $LASTEXITCODE -eq 0 -and ($encoders -match '\blibx264\b') -and ($encoders -match '\baac\b')
        $muxers = Invoke-ReadinessProbe { & ffmpeg -hide_banner -muxers }
        $ffmpeg = $codecs -and $LASTEXITCODE -eq 0 -and ($muxers -match '\bchromaprint\b')
    }
    if (Get-Command ffprobe -ErrorAction SilentlyContinue) {
        Invoke-ReadinessProbe { & ffprobe -version } > $null
        $ffprobe = $LASTEXITCODE -eq 0
    }
    Show-Readiness 'FFmpeg H.264, AAC and Chromaprint' $ffmpeg 'Install the required FFmpeg build on PATH.'
    Show-Readiness 'FFprobe' $ffprobe 'Check ffprobe on PATH.'

    $storage = $false
    if ($locked) {
        $storageCheck = @'
from pathlib import Path
from shutil import disk_usage
from dotenv import load_dotenv
from videoeditor.api import system_settings
from videoeditor.storage import editor_root
load_dotenv(Path(".env"))
root = editor_root()
usage = disk_usage(root if root.exists() else root.parent)
raise SystemExit(0 if (not root.exists() or root.is_dir()) and usage.free > (system_settings(root).reserve_gb << 30) else 1)
'@
        Invoke-ReadinessProbe { $storageCheck | & $python -B - } > $null
        $storage = $LASTEXITCODE -eq 0
    }
    Show-Readiness 'Editor storage above reserve' $storage 'Check VIDEOEDITOR_DATA and free disk space.'

    $containers = $false
    $port = $false
    if (Get-Command docker -ErrorAction SilentlyContinue) {
        $prefix = 'videoeditor_immich_studio'
        $names = @(Invoke-ReadinessProbe {
            & docker --context desktop-linux ps --filter 'label=com.docker.compose.project=videoeditor-immich-studio' --filter 'health=healthy' --format '{{.Names}}'
        })
        $containers = $LASTEXITCODE -eq 0
        foreach ($service in @('server', 'machine_learning', 'redis', 'postgres')) {
            $containers = $containers -and ("$($prefix)_$service" -in $names)
        }
        if ("$($prefix)_server" -in $names) {
            $published = @(Invoke-ReadinessProbe { & docker --context desktop-linux port "$($prefix)_server" 2283/tcp })
            $port = $LASTEXITCODE -eq 0 -and '127.0.0.1:2284' -in $published
            if ($published.Count -gt 1) {
                $wifi = @(& './infrastructure/immich/Get-ImmichWifi.ps1')
                $port = $port -and $published.Count -eq 2 -and $wifi.Count -eq 1 -and
                    ('{0}:2284' -f $wifi[0].IPAddress) -in $published
            }
        }
    }
    Show-Readiness 'Docker Desktop Studio containers' $containers 'Check desktop-linux and all four existing service health checks.'
    Show-Readiness 'Private 2284 to 2283 publication' $port 'Check the Studio loopback mapping and any approved Wi-Fi binding.'

    $ping = $false
    $albums = $false
    if ($locked -and $port) {
        $albumCheck = @'
from pathlib import Path
from dotenv import load_dotenv
from videoeditor import immich, phone
from videoeditor.storage import editor_root
load_dotenv(Path(".env"))
if phone.ping(immich.MANAGED_ADDRESS)[0] != "pong":
    raise SystemExit(2)
print("pong", flush=True)
root = editor_root()
if immich.status(root).address != immich.MANAGED_ADDRESS:
    raise SystemExit(3)
immich.checked_albums(root, immich.connect(root))
'@
        $probe = Invoke-ReadinessProbe { $albumCheck | & $python -B - }
        $ping = $probe -contains 'pong'
        $albums = $ping -and $LASTEXITCODE -eq 0
    }
    Show-Readiness 'Immich loopback API ping' $ping 'Check the Docker port and local API.'
    Show-Readiness 'Saved private Gym_Raw and Gym_Edited IDs' $albums 'Check the configured Studio address, credential and album links.'
    if (-not ($locked -and $web -and $build -and $ffmpeg -and $ffprobe -and $storage)) { exit 1 }
    if (-not ($containers -and $port -and $ping -and $albums)) { exit 2 }
    exit 0
} finally {
    Pop-Location
}
