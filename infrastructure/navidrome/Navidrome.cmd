@echo off
pwsh.exe -NoLogo -NoProfile -NonInteractive -File "%~dp0Navidrome.ps1" "%~1"
exit /b %errorlevel%
