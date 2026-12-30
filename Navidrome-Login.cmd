@echo off
setlocal
cd /d "%~dp0"
call "infrastructure\navidrome\Navidrome.cmd" login
if errorlevel 1 (
    pause
    exit /b 1
)
