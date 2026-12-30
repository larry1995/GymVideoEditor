@echo off
setlocal
cd /d "%~dp0"
title VideoEditor - Private Immich Wi-Fi
pwsh.exe -NoLogo -NoProfile -NonInteractive -File "%~dp0infrastructure\immich\Set-ImmichFirewall.ps1"
set "rc=%errorlevel%"
pause
exit /b %rc%
