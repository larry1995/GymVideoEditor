# Plan: Local automatic training video studio
Branch: feature/videoeditor-autoedit
Base: main
Mode: full
Check command: pwsh.exe -NoProfile -NonInteractive -File ./scripts/Test-VideoEditor.ps1
Setup command: pwsh.exe -NoProfile -NonInteractive -File ./scripts/Initialize-VideoEditorWorktree.ps1
Isolation: worktree
Max parallel: 4
Scope: warn
Estimate: 10h
Lead: ve-lead (codex: gpt-6.3-astra@max)
Lead mode: events
Workers: ve-codex-backend (codex: gpt-6.3-astra@max), ve-codex-frontend (codex: gpt-6.3-astra@max), ve-claude-backend (claude: claude-opus-5-6), ve-claude-frontend (claude: claude-opus-5-6)
Reviewer: ve-codex-reviewer (codex: gpt-6.3-astra@max)
Auto dispatch: on
Parallel checks: 1
Branch check: always
Commits: per-milestone

## Global instructions
Read AGENTS.md and the local Ponytail skill. Use Windows PowerShell and native paths. Translate MSYS /d/ paths to D:/ for Windows commands. Work only in your own checkout. Shared data and the real Immich deployment are off limits to workers. Use isolated tests and synthetic fixtures. No private metadata, secrets, databases, logs, media, downloaded tracks, service disruption or external uploads. No global changes or new agents. No pushes or PRs. Orchestra integrates reviewed code on the feature branch. The operator publishes verified changes. Persist only code, tests and sanitized project guidance. Communicate via the native result and review files. Do not bypass checks or permissions. For audio, use permitted user files or synthetic non-musical test pulses only. Preserve original timing, every attempt, setup and an identical OriginalSound companion for every mix. Keep existing controls and APIs compatible.
The operator launches Claude with maximum effort in Herdr. The independent second reviewer ve-claude-reviewer handles architecture, media and UX in a separate Herdr tab. The lead coordinates both reviews before accepting any milestone. Block on serious findings, record remaining physical checks explicitly. No automatic finish, public post or change to the default branch.

## Feature breakdown
- M1 and M2 establish safe ingestion. M3, M4 and M6 can then run independently. M5 joins audio and vision. M7 verifies the integrated product.

## Glossary additions
- Gym_Raw is the private source album. Gym_Edited is the private destination for approved exports.
- A preview is a local candidate. A final is a separately approved deliverable. Neither is a source.

## [x] M1: Infrastructure, private connections and Windows startup
Depends on: none
Why separate: Protect the current local studio and validate it without re-provisioning anything. Make the existing app reliable to start and diagnose.
Plain: Infrastructure, private connections and Windows startup
Prefer: ve-codex-backend
Model: gpt-6.3-astra@max
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 45m
Role: Backend and media engineer
Review: yes
Likely files: videoeditor/network.py, videoeditor/immich.py, videoeditor/immich_media.py, videoeditor/immich_setup.py, videoeditor/api.py, videoeditor/jobs.py, scripts/Start-VideoEditor.ps1, scripts/Test-VideoEditorHealth.ps1, tests/test_safety.py
Goal: Protect the current local studio and validate it without re-provisioning anything. Make the existing app reliable to start and diagnose.
Why: Infrastructure, private connections and Windows startup is required for reliable personal use.
Acceptance criteria:
- Add a Windows one-command PowerShell startup and a read-only diagnostic. Check locked dependencies, web build, FFmpeg, FFprobe, storage, Docker Desktop containers and published 2284, API ping and configured private album IDs. Preserve the existing launch path and use loopback only. No changes to Docker, VPN, firewall, or account.
- Close reviewer findings. Private HTTP must ignore proxy environment variables, never forward credentials via redirects or URL userinfo, never log personal identifiers, paths, or secrets to a job or response. Bound retries on idempotent transient failures. Require authenticated same-origin access to private media, verify existing origin and host checks and keep trusted local startup usable.
- Revalidate both private albums immediately before any upload and link. Verify exported bytes against a persisted render digest, reject exchanged files, links, junction escapes and unverified old exports safely. Enforce one live owner per resolved data root before recovery. Preserve browser/API compatibility and test the failure cases with isolated real services.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Expose GET /api/system with free_bytes, total_bytes, encoders, immich_online, subtitles and settings. PUT /api/system validates persisted settings {concurrency, encoder (auto/cpu/nvenc/qsv/amf), resolution (1080p/4k), background, reserve_gb}. Coordinate additive Edit fields sha256 and original_sha256. Document the actual contract for the other engineers.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M2: Durable Immich, phone and watched folder ingestion
Depends on: M1 (trusted transport, lifecycle and persisted settings)
Why separate: Converge Immich, browser import and a stable local Windows video inbox while keeping the originals immutable.
Plain: Durable Immich, phone and watched folder ingestion
Prefer: ve-codex-backend
Model: gpt-6.3-astra@max
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 75m
Role: Backend and media engineer
Review: yes
Likely files: videoeditor/transfers.py, videoeditor/immich_media.py, videoeditor/storage.py, videoeditor/jobs.py, videoeditor/api.py, videoeditor/models.py, videoeditor/inbox.py, tests/test_ingestion.py
Goal: Converge Immich, browser import and a stable local Windows video inbox while keeping the originals immutable.
Why: Durable Immich, phone and watched folder ingestion is required for reliable personal use.
Acceptance criteria:
- Auto-poll Gym_Raw by ID, validate asset scope, membership and bytes immediately before import, support explicit manual library selection. Exclude Gym_Edited, returned IDs and checksums permanently. No duplicate jobs for identical content or repeated polls. Verify private albums after retry. Preserve metadata and group by capture time with manual reassignment.
- Add configurable VIDEOEDITOR_INCOMING defaulting to a separate VideoInbox. Require stable complete unchanged transfers for Explorer, USB and LocalSend. Reject unsafe links or overlap with working/output folders. Verify hashes and valid decodes. Handle MOV, MP4, M4V, H.264, HEVC, VFR, portrait, HDR, slow motion and 4K without transcoding originals.
- Persist work and bounded retries across failure/restart with atomic publication and disk reserve. Implement jobs with actual progress, retry and cooperative cancellation. Add end-to-end tests including duplicates across channels, changes during copy, interrupted downloads, malformed media, bad credentials, low space and output loops.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Clip adds captured_at, session, source. PUT /api/clips/{id}/session {session:string|null} returns Clip. GET /api/clips/{id}/thumbnail and /original. GET and PUT /api/video/inbox {folder:string|null,automatic:boolean}, POST /api/video/inbox/scan. GET /api/jobs returns Job[] with kind, retryable, cancelable, cancelled status. POST /api/jobs/{id}/retry and /cancel. Provide durable rendering queue extension points for M5.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M3: Music analysis, local availability and recommendations
Depends on: M2 (session inputs and durable library)
Why separate: Complete the music metadata and local audio experience behind the existing API. Maintain backward compatibility.
Plain: Music analysis, local availability and recommendations
Prefer: ve-claude-frontend
Model: claude-opus-5-6
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 70m
Role: Studio and integration engineer
Review: yes
Likely files: videoeditor/music.py, videoeditor/audio.py, videoeditor/matching.py, videoeditor/catalog.py, videoeditor/models.py, videoeditor/api.py, tests/test_music.py
Goal: Complete the music metadata and local audio experience behind the existing API. Maintain backward compatibility.
Why: Music analysis, local availability and recommendations is required for reliable personal use.
Acceptance criteria:
- Support favorites, previously used tracks, availability per platform, release date, genre, artist, language, trend and popularity, local availability and preferences. Include Brazilian Phonk, Trap, Industrial Techno and existing genres. Use permitted metadata only. Keep production usable offline.
- Verify cached analysis of user-provided MP3/WAV/FLAC/AAC/M4A with BPM, beat times, onset, energy, transitions, drops, usable sections, loudness and supported downbeat confidence. Keep metadata-only songs separate from playable files. Do not obtain protected music. No invented features.
- Return at least five explainable ranked recommendations given sufficient data. Account for preset, atmosphere, target duration, exercise, speed, intensity, popularity, preference and past use. Show a platform suggestion and allow music-free export if unavailable. Replacing audio never redoes vision analysis. Test real fixture analysis and ranking.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Extend existing Track and matches contracts additively. Keep storage migrations additive and separate from M4. Coordinate any changed fields with the UI via a short contract note. Leave web/ to M6.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M4: Conservative lifting analysis and full-set highlights
Depends on: M2 (stable clip identities and cache)
Why separate: Preserve complete attempts and detect useful segments with the existing local pose model, motion and camera evidence.
Plain: Conservative lifting analysis and full-set highlights
Prefer: ve-claude-backend
Model: claude-opus-5-6
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 90m
Role: Backend and media engineer
Review: yes
Likely files: videoeditor/footage.py, videoeditor/cuts.py, videoeditor/vision.py, videoeditor/models.py, tests/test_lifting.py
Goal: Preserve complete attempts and detect useful segments with the existing local pose model, motion and camera evidence.
Why: Conservative lifting analysis and full-set highlights is required for reliable personal use.
Acceptance criteria:
- Return confidence, setup, active intervals, rep candidates with phases where reliable, rest, camera motion, lockout, end reaction and suggested bounds with motion and highlight scores per clip. Cover squat, bench press, deadlift, Romanian deadlift, overhead press, dumbbell, accessory and general training. Report uncertainty for ambiguous exercise or bar motion. Never invent reps, loads, RPE or PRs.
- Fix partial preview writes and stale caches using verified atomic media plus source/version keys. Preserve all attempts, pauses and setup. No trimming based on speech, a guessed count or unreliable pose. Default to the full clip on uncertainty or missing model and keep an actionable explanation. Allow explicit user corrections with validation.
- Test representative videos, static and moving camera, incomplete landmarks, changed sources and cache reuse. Avoid missing slow attempts, cropping the bar or cutting mid-rep. Verify portrait rotation and display geometry.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Extend Footage, Rep and Exercise additively. Preserve existing CutSettings and plan_cut callers, allow custom target lengths and validated keep_start/keep_end. Expose analysis data on Clip. Avoid M3 music classes and web files.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M5: Multi-clip previews, captions and approved final renders
Depends on: M3 (audio features and selection), M4 (safe boundaries and geometry)
Why separate: Create reliable automatic multi-variant edits with paired original audio, source-aware FFmpeg delivery and deliberate approval.
Plain: Multi-clip previews, captions and approved final renders
Prefer: ve-claude-backend
Model: claude-opus-5-6
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 150m
Role: Backend and media engineer
Review: yes
Likely files: videoeditor/render.py, videoeditor/models.py, videoeditor/api.py, videoeditor/jobs.py, videoeditor/storage.py, videoeditor/captions.py, videoeditor/sequence.py, pyproject.toml, uv.lock, tests/test_render.py
Goal: Create reliable automatic multi-variant edits with paired original audio, source-aware FFmpeg delivery and deliberate approval.
Why: Multi-clip previews, captions and approved final renders is required for reliable personal use.
Acceptance criteria:
- Implement cinematic, phonk, log, documentary and social presets with distinct grading, typography, ordering and transitions. Default to chronological complete sets at real speed. Preserve every rep. Align audio beats, drops and energy to complete lift accents. Slow motion or speed ramps only on optional additional replays. Include verified metadata overlays, thumbnails and covers. Never manufacture user values.
- Target 15, 30, 60, 90 or custom seconds without losing attempts. 9:16, 16:9, 4:5, 1:1 and source framing without cropping lifter or bar. 1080x1920 default H.264 AAC MP4 faststart. Optional 4K and NVENC, Quick Sync, AMF with verified CPU fallback. Correct rotation, HDR to SDR, silent input, VFR and slow motion. Verify full decodes, sync, display geometry, no black frames and matching picture of the OriginalSound pair.
- Real original volume, impact ducking, music level, loudness, optional local faster-whisper with English and Chinese timed editable subtitles, safe missing-model behavior. No speech or music required. No remote inference. Cache analysis and captions, reuse clips. Durable cancellable jobs, interrupted render recovery, reserve space, atomic verified files, download and history. Only an explicitly approved verified final can be returned. Preserve legacy API safely.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- POST /api/previews {inputs:[{clip_id,settings,overlay}],presets:[cinematic|phonk|log|documentary|social],aspect:source|portrait|landscape|feed|square,resolution:1080p|4k,target:int|null,track_id:string|null,permission:bool,music_volume:number,original_volume:number,duck:bool,subtitles:off|auto|en|zh,captions:[{start,end,text}]} returns Job. POST /api/exports/{id}/approve returns Job. Edit adds stage (preview/final), preset, clip_ids, parent_id, resolution. GET /api/exports/{id}/cover and /recipe. Coordinate M6 additions.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M6: Responsive studio, library, refinement and settings
Depends on: M2 (authenticated local API, sessions and jobs)
Why separate: Build a polished dark mobile-first dashboard and refinement workflow using the existing React studio. Keep the existing tested features.
Plain: Responsive studio, library, refinement and settings
Prefer: ve-codex-frontend
Model: gpt-6.3-astra@max
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 150m
Role: Studio and integration engineer
Review: yes
Likely files: web/src/, web/tests/, web/public/, web/package.json, web/package-lock.json
Goal: Build a polished dark mobile-first dashboard and refinement workflow using the existing React studio. Keep the existing tested features.
Why: Responsive studio, library, refinement and settings is required for reliable personal use.
Acceptance criteria:
- Real dashboard session browser, new footage, statuses, free storage, health and errors. Media library with filter, sort, date, exercise, thumbnails, duration, playback, session reassignment and multi-select. Expose existing Immich setup and explicit file imports. Clear access/login flow. No fake metrics, dead controls or external uploads.
- Automatic editor with all five presets, ratios, custom duration, clip order/bounds, local and platform music, favorites, audition, original volume, captions and hardware quality. Compare multiple previews, adjust timed captions and highlights, regenerate and approve. Show progress, cancel, retry, history, download final and gym-sound version, explicit approved return to Gym_Edited. Settings for albums, inbox, music folders, storage, processing and hardware.
- Preserve the legacy editor while backend dependencies land. Use the concrete M3/M4/M5 interfaces in scripts/VideoEditorPlan.md, no pretend backend. Test real available flows at desktop and iPhone layouts, accessible controls and media compatibility. Record remaining integration checks for M7.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Read all milestone API contracts in scripts/VideoEditorPlan.md. Use the backend's authenticated requests, relative paths and native HTML5 video with range and playsInline. No changes outside web/. M7 handles final cross-stack wiring and tests.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.

## [x] M7: Production integration, recovery and end-to-end validation
Depends on: M5 (approved renders), M6 (complete interactive workflow)
Why separate: Close every frontend/backend contract gap with real end-to-end tests and clear operator guidance.
Plain: Production integration, recovery and end-to-end validation
Prefer: ve-claude-frontend
Model: claude-opus-5-6
Tier: any
Needs: reasoning, coding, tool-use
Model why: The user selected the named engineer and the exact model for this responsibility.
Estimate: 120m
Role: Studio and integration engineer
Review: yes
Likely files: videoeditor/, web/src/, web/tests/, tests/, docs/USER_GUIDE.md, docs/TROUBLESHOOTING.md
Goal: Close every frontend/backend contract gap with real end-to-end tests and clear operator guidance.
Why: Production integration, recovery and end-to-end validation is required for reliable personal use.
Acceptance criteria:
- Run the entire private fixture workflow from raw import to analysis, music ranking, editing decisions, multiple previews, approval, final playback, download, return and exclusion from ingest. Verify desktop and mobile WebKit where available. Preserve all prior browser checks. Document precise operator controls and recovery/errors in USER_GUIDE and TROUBLESHOOTING.
- Exercise MOV/MP4, HEVC/H.264, portrait/landscape, 4K, VFR, HDR, slow motion, silent/no speech and missing files/models. Exercise empty album, duplicates, interrupted transfer/render, app restart, simulated Docker outage, GPU failure, disk space, credentials, upload failures and concurrency. Use isolated fixtures. Resolve actual defects and record what was and was not tested.
- Provide evidence and flag any unmet checks as open. Real device, real workout and live Immich validation are coordinated separately by the operator. Never infer physical iPhone success. Do not self-certify M7, which requires independent reviews and essential validation.
Constraints:
- Keep private data local, preserve originals and the existing application. No configuration outside your worktree.
Interfaces:
- Keep schema migrations additive, existing workflows and audit safety constraints intact. The operator owns team scripts, Git publication and other docs. Share precise test outcomes and unresolved limitations.
Context:
- See scripts/VideoEditorPlan.md for the shared contracts. Provide real test and review evidence and remaining limitations.
Out of scope:
- Team administration, Docker changes, live uploads, publication and deployment.
Open questions:
- none
Notes from user:
- Keep every full set in training order at normal speed. Never infer physical phone success.
