@echo off
setlocal
cd /d "%~dp0"
title VideoEditor
set "BUILD_DASHBOARD="
if not exist "web\dist\index.html" set "BUILD_DASHBOARD=1"
if not exist "web\dist\studio-worker.js" set "BUILD_DASHBOARD=1"
if defined BUILD_DASHBOARD (
    if not exist "web\node_modules\.bin\vite.cmd" (
        call npm ci --prefix web --no-audit --no-fund
        if errorlevel 1 goto failed
    )
    call npm run build --prefix web
    if errorlevel 1 goto failed
)
set "PAGE=studio"
if /i "%~1"=="music" set "PAGE=music"
uv run --frozen --link-mode copy python -m videoeditor --open %PAGE%
if errorlevel 1 goto failed
exit /b 0

:failed
echo Check the error above. VideoEditor needs uv and FFmpeg with Chromaprint.
echo Installing the dashboard also needs Node.js and npm.
pause
exit /b 1
