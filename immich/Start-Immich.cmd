@echo off
setlocal
cd /d "%~dp0"
title VideoEditor - local Immich
pwsh.exe -NoLogo -NoProfile -NonInteractive -File "%~dp0Start-Immich.ps1"
if errorlevel 1 (
    pause
    exit /b 1
)
start "" "http://127.0.0.1:2284"
