# Project audit

## Recovery point

The Windows checkout at `D:\VideoEditor` contained a working FastAPI, React and FFmpeg studio, pinned Immich deployment files, local application data and private media. The project had no recoverable Git commits, active worktrees or valid Orchestra plan at intake. The configured GitHub repository returned no branch heads from `git ls-remote --symref origin HEAD 'refs/heads/*'`. The preserved source snapshot is the local `main` commit `15d2d81`. Development uses `feature/videoeditor-autoedit`. Machine-specific settings, previous backups, generated files and personal data stay outside Git. The studio and its databases were retained.

The project instructions are in [AGENTS.md](../AGENTS.md) and the [local coding skill](../tools/ponytail/skills/ponytail/SKILL.md). The pre-existing [architecture](ARCHITECTURE.md), [phone guide](iphone.md), [music guide](navidrome.md), README, TASKS and project manifests describe the original workflow. No additional root CLAUDE.md or ve-start/RUN.md was present. The operational plan is [versioned separately](../scripts/VideoEditorPlan.md) from private run state.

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

## Component selection and access

The following decisions use upstream documentation and GitHub repository metadata inspected on 2026-12-30 UTC. The dates are observed pushes, which may be documentation updates. None of the projects in the table was archived at inspection. Only components with a stated local test have been exercised here. Repository licenses do not grant rights to songs, models or example footage.

| Upstream | License and most recent push | Fit for this application |
| --- | --- | --- |
| [beat-synced-edit](https://github.com/ZiadAbdelkarim/beat-synced-edit) | MIT · 2026-08-08 | Python and FFmpeg CLI for scene changes aligned with beats. Useful for assessing cuts. A scene change can occur inside a rep, so lift protection must take precedence. |
| [beatsync-engine](https://github.com/Antiarin/beatsync-engine) | MIT · 2026-04-20 | Python 3.12, FFmpeg and libsndfile. Bass accents and beat selection are useful comparisons. The editor keeps its own local analysis and avoids adding a second renderer. |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | MIT · 2026-12-21 | CTranslate2 inference on CPU with int8 weights. English and Chinese Windows voices were transcribed locally. Direct filename decoding raised a PyAV 19.1 keyword error with faster-whisper 1.2.1. Passing the studio's mono 16 kHz float32 samples worked. |
| [MediaPipe](https://github.com/google-ai-edge/mediapipe) | Apache-2.0 · 2026-12-30 | The existing 0.10.35 integration runs the [Pose Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/pose_landmarker/python) on local frames. Landmark visibility and coverage constrain reliable classifications. |
| [MakeMyClip editor](https://github.com/MakeMyClip/editor) | MIT · 2026-12-30 | Local transcript-oriented editing and whisper.cpp are relevant for interviews. Silence cannot identify idle time during a lift. |
| [Cutstorm](https://github.com/vorniches/cutstorm) | MIT · 2026-12-27 | Docker and FFmpeg/Whisper editing stack. Adopting a second service would duplicate storage, authentication and job recovery. |
| [OpenCV](https://github.com/opencv/opencv) | Apache-2.0 · 2026-12-30 | [Optical flow](https://docs.opencv.org/4.x/d4/dee/tutorial_optical_flow.html) helps separate background motion from limb motion. Panning, blur and occlusion require a conservative confidence check. |
| [Squat angle example](https://github.com/Pradnya1208/Squats-angle-detection-using-OpenCV-and-mediapipe_v1) | MIT · 2022-01-03 | A useful squat-angle baseline. A single angle threshold cannot reliably label different exercises, partial visibility or failed attempts. |
| [MoveNet in TensorFlow.js](https://github.com/tensorflow/tfjs-models/tree/master/pose-detection) | Apache-2.0 · 2026-06-23 | Alternative keypoints and a browser runtime. Replacing the existing local landmark pipeline would require calibration and regression footage. |
| [Detectron2](https://github.com/facebookresearch/detectron2) | Apache-2.0 · 2026-12-22 | General object detection framework. A reliable barbell estimate still requires relevant training data and validation of the tracked object. No general detector is treated as a weight reader. |

Optional local vision-language models can supply candidate descriptions. They do not establish frame-accurate rep boundaries, loads, PRs or exertion. No remote visual inference or mandatory GPU model is needed. The automatic cut must retain uncertain footage and unconfirmed labels must stay editable.

### Music discovery

Chart position, playlist membership and local audio are independent facts. A ranking source never authorizes downloading, extracting, embedding or publishing a recording. Cache source and region with actual observations. No audio-derived metric belongs on a metadata-only entry. Use the studio's platform suggestion with a gym-only video when the user has no permitted local file.

| Source | Access decision |
| --- | --- |
| [TikTok Commercial Music Library](https://developers.tiktok.com/docs/en/content-posting-api-reference-get-popular-tracks) | The documented popular-track endpoint requires approved `discovery.cml.read` access. Its scope is the commercial library. Creative Center trends outside that scope need a user-supplied entry. |
| [Instagram Reels](https://about.fb.com/news/2023/04/instagram-reels-trending-audio-and-gifts-updates/) | Instagram offers in-app audio discovery. No supported public trending feed was verified for this project. Accept track details or an authorized CSV. |
| [Spotify Charts](https://charts.spotify.com/) | Use an authorized export or manual entry. The [Web API playlist rules](https://developer.spotify.com/business/documentation/web-api/concepts/playlists) do not supply a general chart download permission. |
| [Apple Music charts](https://developer.apple.com/documentation/applemusicapi/charts) | Public catalog metadata may be available through the configured Apple feeds. Official Music API requests use developer access. Treat each storefront as a separate sample. |
| [Billboard via Luminate](https://docs.luminatedata.com/reference/get-charts) | Use [authorized credentials](https://docs.luminatedata.com/docs/authentication) and an entitled chart. Keep the connector off without that access. |
| [YouTube](https://developers.google.com/youtube/v3/docs/videos/list) | The Data API's popular video list can be filtered to a region and music category with API access. Label it as music videos. Import actual YouTube Music chart rankings separately when authorized. |
| [Fitness playlists](https://developer.apple.com/documentation/applemusicapi/get-a-catalog-playlist) | Use approved catalog playlist metadata or a user-provided list. Membership is a signal of style and curation. It provides no audio file or observed play count. |

No paid integration is required. Provider HTTP errors and missing access should be visible to the operator without leaking request bodies, credentials or personal search terms.
