@echo off
setlocal
cd /d "%~dp0"
title VideoEditor Music Downloads
uv run --frozen --link-mode copy python -X utf8 -m videoeditor.fetch_music
set "rc=%errorlevel%"
if /i not "%~1"=="--no-pause" pause
exit /b %rc%
