# VideoEditor status

## Phase 1 · Immich and phone ingestion

The source tree includes the private-album connector, persistent SQLite transfers, local audio indexing, motion analysis, FFmpeg and the web editor. Verify actual machine state using the project health check. Never infer device acceptance from a successful API call.

### Manual acceptance

- [ ] Confirm the iPhone sees `pong` on the approved network or an authorized private Tailscale connection.
- [ ] Sign in, select only the personal `Gym_Raw` album for backup, enable Album Sync and upload one recognizable original.
- [ ] Compare filename, time and duration on the phone and server. In VideoEditor, run **Verify original** and verify a repeat scan keeps one copy.
- [ ] Send an original-sound test edit to `Gym_Edited` and play it in Immich on the iPhone.
- [ ] If remote access is needed, authorize the optional private node and check from the phone away from Wi-Fi.

## Later phases

Retain existing functionality and develop with isolated fixtures while device acceptance remains open.

### Shared music acceptance

- [ ] Verify inbox ingestion, restart recovery, Chromaprint deduplication, preservation of originals, lossless upgrades, Beets tags and local editing from the organized library.
- [ ] Verify authenticated Navidrome playback from the PC and compare stream checksums with the published files.
- [ ] Verify MP3, WAV and FLAC downloads, separate original-file access and a one-entry lossless upgrade in a temporary library.
- [ ] Confirm Safari can reach the private Navidrome address from the iPhone. Play a track as the listener and verify an offline download in Amperfy. See [iPhone music access](docs/navidrome.md).

| Phase | Already available | Remaining or conditional |
| --- | --- | --- |
| 2 · Music | Chart discovery, CSV import, local and downloadable suggestions, integrity checks and rhythm analysis. Live downloads verified on TheFatRat, Elektronomia, GMXMusic, Internet Archive and Creative Commons. | Full downloads cover a reviewed selection. Instagram Reels and Spotify Charts use manual input. TikTok CML, YouTube music videos, Apple playlists and licensed Billboard data require provider access. Verify each with an authorized account before treating it as live. |
| 3 · Editing | Local pose and motion estimates, protected sets, beat alignment, ducking, source-aspect and portrait FFmpeg exports. | Validate on representative iPhone lifts, review open-source alternatives, evaluate multi-angle accuracy, subtitles, training overlays, four style presets and explicit landscape reframing. |
| 4 · Dashboard | Responsive local browsing, session date filtering, previews, version selection, downloads and explicit Immich return. | The editor is loopback-only. Authenticate any future remote editor interface before exposing it to trusted mobile devices. Verify the final workflow on physical iOS hardware. |
