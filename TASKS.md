# VideoEditor acceptance

[Milestone status and assignment](docs/IMPLEMENTATION_STATUS.md) · [Reproducible checks and results](docs/VALIDATION_REPORT.md) · [Reviewed implementation plan](scripts/VideoEditorPlan.md)

## Phone and live delivery

- [x] The owner signed into Immich on iPhone and confirmed viewing, playback, scrubbing and download of three returned previews.
- [x] The editor discovered eight eligible training videos, verified the bytes, created decodable previews and retained the same job identities after a second scan.
- [x] Verify the three approved replacement videos and both image sizes using the [delivery check](docs/IMMICH_INTEGRATION.md#diagnose-an-incomplete-phone-preview).
- [ ] For a new capture, record a recognizable short video on the phone and add it to the selected `Gym_Raw` backup album. Confirm arrival, capture time, duration and **Verify original** in VideoEditor. The camera metadata on the existing files cannot prove that path.
- [ ] Check a new multi-clip final after preview selection, approval and explicit return. Verify all attempts, gym sound, display geometry, complete playback, seeking and download on the iPhone.

## Optional shared music checks

These checks apply to the separate Navidrome setup. They do not change access to the editor.

- [ ] Verify inbox ingestion, restart recovery, Chromaprint deduplication, preservation of originals, lossless upgrades, Beets tags and local editing from the organized library.
- [ ] Verify authenticated Navidrome playback from the PC and compare stream checksums with the published files.
- [ ] Verify MP3, WAV and FLAC downloads, separate original-file access and a one-entry lossless upgrade in a temporary library.
- [ ] Confirm Safari can reach the private Navidrome address from the iPhone. Play a track as the listener and verify an offline download in Amperfy. See [iPhone music access](docs/navidrome.md).

For local editing, use an authorized recording. For metadata-only selections use the separate platform suggestion. See [the source assessment](docs/PROJECT_AUDIT.md#component-selection-and-access) before enabling optional chart sources.
