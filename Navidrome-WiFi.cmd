@echo off
setlocal
cd /d "%~dp0"
title VideoEditor Music - Trusted Wi-Fi
call "infrastructure\navidrome\Navidrome.cmd" phone
if errorlevel 1 (
    pause
    exit /b 1
)
start "" "%~dp0.checks\navidrome\phone.html"
