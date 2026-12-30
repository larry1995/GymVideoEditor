# Project directory also controls how the release's service env_file and bind paths resolve.
$studioDirectory = Join-Path $PSScriptRoot 'studio'
$studioEnvironment = Join-Path $studioDirectory '.env'
$studioProject = 'videoeditor-immich-studio'
$studioCompose = @(
    '--context', 'desktop-linux', 'compose',
    '--project-name', $studioProject,
    '--project-directory', $studioDirectory,
    '--env-file', $studioEnvironment,
    '-f', (Join-Path $PSScriptRoot 'immich.release.yml'),
    '-f', (Join-Path $PSScriptRoot 'compose.windows.yml'),
    '-f', (Join-Path $studioDirectory 'compose.loopback.yml')
)
