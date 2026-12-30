# Project audit

## Recovery point

The Windows checkout at `D:\VideoEditor` contained a working FastAPI, React and FFmpeg studio, pinned Immich deployment files, local application data and private media. The project had no recoverable Git commits, active worktrees or valid Orchestra plan at intake. The configured GitHub repository returned no branch heads from `git ls-remote --symref origin HEAD 'refs/heads/*'`. The preserved source snapshot is the local `main` commit `15d2d81`. Development uses `feature/videoeditor-autoedit`. Machine-specific settings, previous backups, generated files and personal data stay outside Git. The studio and its databases were retained.

The project instructions are in [AGENTS.md](../AGENTS.md) and the [local coding skill](../tools/ponytail/skills/ponytail/SKILL.md). The pre-existing [architecture](architecture.md), [phone guide](iphone.md), [music guide](navidrome.md), README, TASKS and project manifests describe the original workflow. No additional root CLAUDE.md or ve-start/RUN.md was present. The operational plan is [versioned separately](../scripts/VideoEditorPlan.md) from private run state.

## Verified on the host

These are observations from 2026-12-30 UTC. Repeat the diagnostics before relying on capacity or network status.

| Check | Evidence |
| --- | --- |
| Windows | PowerShell 7.6.9, Intel Core i9-13950HX, 32 logical processors, about 31.7 GiB usable RAM. Get-PSDrive showed 266 GiB free on C and 113 GiB on D during the audit. |
| Video | FFmpeg and FFprobe 8.1.1. NVIDIA RTX 4060 Laptop, 8188 MiB VRAM. The driver reported CUDA 13.2 support. Five-frame H.264 probes succeeded for NVENC, Intel Quick Sync and libx264. The AMF runtime was absent. Driver capability alone does not establish that a model runs on the GPU. |
| Application | Project Python 3.12.1, FastAPI 0.168.0, MediaPipe 0.10.35, NumPy 2.5.5 and SciPy 1.18.1. The project has uv.lock and web/package-lock.json. The previous desktop server was stopped. |
| Deployment | Docker Desktop context desktop-linux, Engine 29.9.3, Compose v5.7.0. The only Immich deployment found by container enumeration was the Studio stack. Server, PostgreSQL, Redis-compatible service and machine learning all reported healthy. No restart or backend change was required. |
| Network | Docker port inspection and Get-NetTCPConnection both found host TCP 2284 on loopback and the approved private address only. Both returned pong. The API reported Immich 3.4.2. API checks verified the two configured private album IDs for Gym_Raw and Gym_Edited. |
| Integrity | Upstream immich.release.yml SHA-256 `1455e3f474687cb96ecb2eab23a0a7268ac5515b094022c66f3902ceb7f0a564`. The release stays byte-preserved in Git. No managed Immich file, account, volume or database was changed during the audit. |
| Baseline checks | `pwsh -NoProfile -File .\scripts\Test-VideoEditor.ps1 -Browser` passed formatting, lint, strict mypy, web type checks and production build. Pytest passed four cases and skipped two opt-in cases. All three Playwright tests passed. The Orchestra baseline independently passed the non-browser checks. |
| Team | Herdr 0.9.5, herdr-orchestra 6.63.9, Codex CLI 0.180.0, Claude Code 2.1.358. Native Windows clients and the installed Orchestra distribution work without changing Docker Desktop or moving the checkout. The first synchronized plan passed with seven tasks. The new event manager confirmed delivery of M1 to the Codex backend engineer. |

## What the existing code actually provided

- `immich.py`, `immich_media.py` and `transfers.py` resolve albums, retrieve original bytes, verify hashes, resume partial transfers, keep SQLite history and return selected exports. A live end-to-end transfer was absent from the starting editor history. Phone sign-in was reported by the owner. Neither sign-in nor a test movie establishes a phone upload.
- `storage.py`, `jobs.py` and `api.py` serve the library and queue work. General render recovery, reliable video inbox transfers, cross-channel deduplication and session reassignment needed further work.
- `catalog.py`, `providers.py`, `matching.py`, `rhythm.py` and the existing music scanner handle local tracks and chart entries. Local availability, permissions and platform recommendations are separate. Online provider entitlements and the download test were outside the baseline.
- `pose.py`, `footage.py` and `editing.py` provide lift candidates, motion, cuts and FFmpeg mixing. A successful decode alone does not show that all attempts survived, that timing is accurate, or that camera motion was ignored.
- `web/src` already offered library, preferences, selection, sound comparison and exports. The baseline browser tests covered a scanned audio file, changing songs, two export modes, audio previews and a linked chart entry. Missing work included multi-clip editing, approval, richer job controls, captions, settings and mobile validation.

## Risks and resumption

The first independent review identified proxy handling for private requests, album privacy changes between checks and uploads, and replacement of a rendered file before upload. It also raised recovery, caching and timing concerns. Those issues require code and regression evidence. The audit starts M1 with those findings open. Use [implementation status](IMPLEMENTATION_STATUS.md) for current results. Automatic delivery, a completed process and complete milestone acceptance are separate checks.
