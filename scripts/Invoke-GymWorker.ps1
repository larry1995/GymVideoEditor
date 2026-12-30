#Requires -Version 7.2
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position=0)]
    [string]$Command,
    [Parameter(Position=1)]
    [string]$Session
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($Command -notin 'status','start','now','regenerate','progress' -or
    ($Command -eq 'regenerate') -ne $PSBoundParameters.ContainsKey('Session') -or
    ($Command -eq 'regenerate' -and $Session -cnotmatch '^[a-f0-9]{12}$')) {
    [Console]::Error.WriteLine('Use status, start, now, progress or regenerate followed by the 12-character session ID.')
    exit 2
}
$directory = Split-Path -Parent $PSScriptRoot
$python = Join-Path $directory '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Start VideoEditor once to prepare its locked Python environment.'
}
if (-not (Test-Path -LiteralPath (Join-Path $directory 'videoeditor/gym_worker.py') -PathType Leaf)) {
    throw 'The gym worker module is missing from this checkout. Verify the installed feature branch.'
}
$parameters = @('-m','videoeditor.gym_worker',$Command.ToLowerInvariant())
if ($Session) { $parameters += $Session }
Push-Location -LiteralPath $directory
try {
    & $python @parameters
    if ($LASTEXITCODE) {
        $result = $LASTEXITCODE
        if ($result -eq 3) { [Console]::Error.WriteLine('The gym worker is busy. Check progress.') }
        else { [Console]::Error.WriteLine("Gym worker $Command failed. Check worker progress.") }
        exit $result
    }
} finally {
    Pop-Location
}
