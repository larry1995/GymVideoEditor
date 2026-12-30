@echo off
setlocal
cd /d "%~dp0"
set "action=login"
if /i "%~1"=="previous" set "action=previous-login"
uv run --frozen --link-mode copy python -m videoeditor.setup_immich %action%
if errorlevel 1 (
    pause
    exit /b 1
)
