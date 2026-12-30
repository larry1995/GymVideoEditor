@echo off
setlocal
cd /d "%~dp0"
title VideoEditor Music
uv run --frozen --link-mode copy python -X utf8 -m videoeditor.scan_music
set "rc=%errorlevel%"
if /i not "%~1"=="--no-pause" pause
exit /b %rc%
