# Windows installation

## Start the existing studio

Use the Windows account that owns the private configuration. Open PowerShell 7 and run this from any directory.

```powershell
pwsh.exe -NoProfile -File D:\VideoEditor\scripts\Start-VideoEditor.ps1
```

Keep the terminal open. The launcher checks dependencies, prepares the dashboard and opens an authenticated local browser at [127.0.0.1:8731](http://127.0.0.1:8731/). A fresh browser tab may require another launch. Do not copy a launch URL into a chat or log. Close the terminal with Ctrl+C when work is idle. To resume the studio, use the same command.

The local editor and Immich have separate lifetimes. Keep the existing Docker Desktop backend and project settings. A healthy installation does not need provisioning or account setup again. The phone uses Immich's private Wi-Fi address on port 2284. See [Immich integration](IMMICH_INTEGRATION.md) for the distinction between editor copies and the server library.

## Prepare a fresh editor checkout

Use Git, PowerShell 7.2 or newer, uv, Python 3.12, Node.js with npm, FFmpeg and FFprobe on Windows. The observed host used uv 0.11.18, Node 26.14.0, npm 11.21.3 and FFmpeg 8.1.1. The exact Python and web package versions are pinned in `uv.lock` and `web/package-lock.json`. Keep enough free space for verified originals, temporary renders, final movies and optional companion copies. Neither an NVIDIA GPU nor an external paid service is required.

```powershell
Set-Location D:\VideoEditor
uv sync --locked --link-mode copy
npm.cmd ci --prefix web --no-fund --no-audit
npm.cmd run build --prefix web
```

Use an FFmpeg build with H.264 (libx264), AAC, Chromaprint, zscale, tonemap and libass. CPU HDR conversion uses FFmpeg's [linear-light filter chain](https://www.ffmpeg.org/ffmpeg-filters.html#tonemap). The hardware color path and the standalone gym worker use libplacebo with a Vulkan device. An encoder listing alone does not prove hardware availability.

The first setup needs package access unless the caches are populated. Keep project files local. The supplied `.env.example` describes optional settings. Never overwrite an existing `.env` or copy its contents into a ticket. Set `VIDEOEDITOR_REFRESH=off` and `VIDEOEDITOR_MUSICBRAINZ=off` for local-only music discovery. Store authorized music in `Music\Inbox`. Only the video import folder is for training videos.

Video analysis uses MediaPipe on this PC. [Google’s MediaPipe data terms](https://developers.google.com/edge/mediapipe/legal/tos) say that input video stays on the device. The SDK can send usage and performance metrics, general media characteristics and system information. An offline model cache does not disable those metrics. On this host the native library logged unsuccessful attempts to send metrics. This does not establish whether other attempts succeeded.

The pose model is verified against its pinned SHA-256. Preflight the multilingual CPU speech model with the following command. It validates existing files and retrieves only missing model resources. No personal media is transmitted.

```powershell
pwsh.exe -NoProfile -File .\scripts\Install-VideoEditorSpeechModel.ps1
```

For an offline machine, supply `-OfflineDirectory` pointing to the directory containing the four matching files listed in `videoeditor\speech_model.json`. The model directory is private and excluded from Git. Preserve it when moving to another machine.

## Health check

```powershell
pwsh.exe -NoProfile -File D:\VideoEditor\scripts\Test-VideoEditorHealth.ps1
```

The diagnostic checks local dependencies, web assets, encoders, space, the existing four Studio services, private port mapping, API ping and saved private albums. Exit 0 means the checks passed. Exit 1 indicates an editor prerequisite. Exit 2 means Immich is unverified. Keep local work separate from pending server transfers until connectivity returns. Use [recovery guidance](BACKUP_AND_RECOVERY.md) before replacing an existing environment.

## Validation tools

The normal check uses isolated fixtures. Chrome is needed for the browser option. The second browser command uses the project's Playwright WebKit build in an ignored folder and an iPhone viewport.

```powershell
Set-Location D:\VideoEditor
pwsh.exe -NoProfile -File .\scripts\Test-VideoEditor.ps1 -Browser
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.checks\pw-browsers'
.\web\node_modules\.bin\playwright.cmd install webkit
npm.cmd --prefix web test -- --config playwright.webkit.config.ts
```

See [the validation report](VALIDATION_REPORT.md) for the separate checks requiring local model files, a disposable Immich fixture or a physical device. The development team is optional for running the application. Its startup and recovery commands are in the [Orchestra runbook](ORCHESTRA_RUNBOOK.md).
