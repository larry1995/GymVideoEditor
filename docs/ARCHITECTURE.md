# VideoEditor architecture

## Data flow and boundaries

```text
iPhone Photos / Gym_Raw
    │  Immich iOS backup and one-way Album Sync
    ▼
Private Immich server · host TCP 2284 → container TCP 2283
    ├─ PostgreSQL on a Linux Docker volume
    ├─ Immich-managed files, Valkey and machine learning
    │
    │  authenticated API, original bytes and metadata
    ▼
VideoEditor · 127.0.0.1:8731
    ├─ SQLite transfer queue and original metadata
    ├─ verified copies → local analysis → browser previews
    ├─ chart metadata + permitted local audio → music recommendations
    └─ FFmpeg export → explicit send → Immich / Gym_Edited
```

The iPhone handles camera access and upload scheduling. VideoEditor calls the [Immich API](https://api.immich.app/) over loopback on this deployment. The React dashboard talks only to the editor's local FastAPI service. The phone uses Immich directly. The editor does not expose a LAN control interface. It restricts allowed hostnames and checks browser origins on writes. No social publishing credentials or posting actions are involved.

### Browser playback

The Windows launcher creates a one-use login for the loopback origin. Its fragment is exchanged in the browser and removed from the address. The editor checks session and origin before exposing the library, originals or controls. An open player can obtain a short-lived, read-only grant for one verified recording. A different origin or a request for a different recording must authenticate independently. The main session stays in the signed-in tab. Closing a player releases its view.

### Camera timeline

The camera clock starts at the first displayed frame. `media.camera_input` translates it to the container’s seek origin. `room_filter` accounts for late audio with leading silence. A tail probe for reordered variable-rate streams checks the last display timestamp against duration metadata. Music cues retain their own track-relative clock. `color.video_filter` converts HDR once for display. The video cache version separates older results. A new soundtrack copies the cut picture without trimming it again.

## Deployment

The [official Docker Compose procedure](https://docs.immich.app/install/docker-compose/) is implemented under `infrastructure/immich/`. The upstream [v3.4.2 release](https://github.com/immich-app/immich/releases/tag/v3.4.2) is stored as `immich.release.yml`. The initializer checks the upstream SHA-256, creates a random database password once and refuses to regenerate a missing environment file for an existing database volume.

| Layer | Responsibility |
| --- | --- |
| `Studio-Compose.ps1` | Selects project `videoeditor-immich-studio`, project directory `studio/` and its private environment file. Both service environment paths and the media mount resolve relative to that directory. |
| `compose.windows.yml` | Keeps release images and health checks, removes published ports, replaces the Linux timezone bind with `TZ`, applies the instance-specific container names and declares `pgdata`. |
| `studio/compose.loopback.yml` | Publishes the Studio host port on loopback for local owner setup and the editor. |
| `compose.wifi.yml` | Adds the approved private Wi-Fi IP after localhost owner setup succeeds. No wildcard or VPN adapter binding. The last launch address is written to ignored `studio/wifi.local` for the QR code. |
| `compose.tailscale.yml` | Optional userspace Tailscale sidecar, sharing the Immich server's network namespace. Only the server's local port is proxied with Serve. Persistent node identity lives on a separate Docker volume. The host's routes and DNS settings are left alone. |
| `Start-Immich.ps1` | Targets Docker Desktop's Linux engine, initializes on loopback, validates account and private albums, applies the selected overlays and checks readiness. The older `immich/Start-Immich.cmd` forwards here. |

The compose overlays require support for `!override`. Running the upstream file alone would publish a wildcard port. Use the supplied launcher and [private Wi-Fi setup](../README.md#iphone-on-the-trusted-home-wi-fi). The launcher does not modify the firewall, VPN or Windows startup tasks.

## Storage and credentials

| Location | Owner and use |
| --- | --- |
| `data/immich-studio/` | Immich's exclusive `/data` mount. All original lookups and album changes go through its API. No editor reads, moves, indexes or writes files inside this directory. |
| `videoeditor-immich-studio_pgdata` | Docker's Linux-managed PostgreSQL volume. Immich's [filesystem requirements](https://docs.immich.app/install/requirements/) are why live database files stay off NTFS. |
| `data/studio.sqlite3` | Editor-owned SQLite in WAL mode. Includes job state, import hashes, original asset metadata, local library, music listings, preferences, analysis and edit history. |
| `data/transfers/` | Incomplete, resumable API downloads only. Kept after interruptions. |
| `data/video/` | Verified local originals. Budget for a second full copy of each imported video. |
| `data/previews/` and `data/exports/` | Derived previews and renders. Sending an export creates a further server copy unless the exact bytes are already present. |
| `data/audio/` and `data/models/` | Imported and downloaded audio originals and local analysis models. |
| `Music/Inbox/` | User-supplied originals. The private `.incoming` directory holds incomplete browser uploads and reviewed downloads. |
| `Music/Library/` | Managed playback copies grouped by album artist and album. Unassigned tracks use a `_Singles` directory. The Navidrome mount is read-only. |
| `data/beets/library.db` and `data/covers/` | Rebuildable Beets index and verified JPEG artwork. Manage recording identities through the editor. |
| `data/navidrome/` and `videoeditor-navidrome_index` | Windows-protected initial passwords and Navidrome's separate Docker-managed database. Keep both private and back up the volume to preserve playback state. |
| `data/immich-url.txt` and `data/immich-albums.json` | Server URL and expected album identifiers. Private, no keys. |
| Windows Credential Manager | Initial owner password and restricted API key, scoped to the Windows user and resolved editor data directory. |
| `infrastructure/immich/studio/.env` | Private service configuration and database password. The project root `.env` controls only the editor. |

Do not run volume pruning, tear down the stack with `-v`, or share resolved Compose output. Follow [Immich's backup and restore procedure](https://docs.immich.app/administration/backup-and-restore/) for a matching database backup and all managed media on independent storage. Keep the service environment file protected. Back up editor data separately with the editor stopped or use SQLite's backup API. Never replace a database while services are using it.

### Account recovery

The original server is stopped. Its existing container retains its previous port mapping, so manually starting that container would reopen host port 2283. The Windows Compose overlay publishes no ports for the original stack. Preserve its `data/immich/`, original environment file and separate database. The editor uses Studio on port 2284. Run `Immich-Login.cmd` for the Studio owner. Keep each instance's backups together and never mount one instance's files into the other.

The local bootstrap signs out after provisioning the owner, the two private albums and one connector key. The connector requests only `asset.read`, `asset.view`, `asset.download`, `asset.upload`, `album.read` and `albumAsset.create`. It has no delete or administration rights. These permissions are account-wide. The application limits its automatic scan and return destination using saved album IDs. Use a dedicated owner for this project if access to other media is a concern.

Changing the owner password does not update the first-login dialog. After a project move, a change of Windows user or key revocation, create a new restricted key in Immich's account settings. In VideoEditor, go to **Preferences → Immich**, disconnect the old connection if needed, enter the base address and new key, then **Test and connect → Link training albums**. The two named private albums must exist exactly once. Relink after an intentional album replacement. Revoke an obsolete connector key in Immich. Setting both `IMMICH_URL` and `IMMICH_API_KEY` in the editor environment overrides interactive connection settings.

## Transfers and interruption recovery

- `immich.py` validates responses, resolves private album names and checks the saved IDs. A renamed, shared, missing or ambiguous album stops sync. Automatic search follows the cursor over available videos in `Gym_Raw`. Explicit **All videos** selection can import other videos. `Gym_Edited` is never scanned as an automatic input.
- `transfers.py` reserves a persistent job in a SQLite transaction keyed by server, album, direction and resource. One media worker processes jobs. The browser shows the newest 100 transfers with unfinished jobs first. Startup requeues interrupted transfers using the original job IDs. Missing editor originals and previews are rebuilt on a subsequent scan.
- `immich_media.py` requests the unedited original. A partial file is tied to the server, asset ID and source checksum. A matching HTTP 206 range appends to it. HTTP 200 starts a fresh copy and invalid data is never installed as an original. The downloader verifies Immich's base64 SHA-1, identifies content by SHA-256, preserves the modification time and installs the verified bytes atomically. SQLite retains the asset response including available EXIF fields, original name and dates. **Verify original** re-reads the retained file and compares both hashes against the current server identity and recorded digest.
- Local analysis reads a separate editor copy. Browser previews and exported MP4s are encoded derivatives. The current analysis pipeline supports clips from 0.5 seconds to 30 minutes. If analysis fails, the verified original and metadata remain available for retry. Existing analysis can be reused when music changes.
- Sending an edit checks for an exact remote duplicate, uploads through the documented asset endpoint when needed, validates the checksum, then adds the asset to `Gym_Edited`. The API accepts whole-file uploads. When interrupted, an unaccepted upload restarts from the beginning. If Immich already accepted the bytes, recovery completes only the remaining steps. The editor never empties trash or silently restores a deleted asset.
- Transient requests are retried with warnings. After retries are exhausted, the error stays visible. Restore connectivity or disk space, then use **Transfer history → Retry**. Automatic scans and music refreshes run only while VideoEditor runs. A scan interval is separate from any delay in iOS background delivery.

## Music and rendering

The folder scanner and one-shot command share a file lock. Inbox records persist in SQLite, indexed by relative path and file revision. Newly changed files get a four-second settling period and one recheck before a scan ends. The worker checks for changes during copying, skips incomplete files and links, and retries interrupted entries. An unchanged inbox entry is never re-imported after completion. Removing the inbox source does not erase an indexed recording.

Content hashes and aligned Chromaprint fingerprints identify duplicates. Local analysis estimates BPM, beats, energy, candidate hooks and drops. Genre comes from tags, reviewed catalog data or MusicBrainz. A lack of evidence leaves the field empty. [MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API) lookups are rate limited and cached. An embedded recording ID must agree with duration. Text matches must agree on title, artist and duration. Conflicting editions do not supply a guessed release ID. Local cover art takes precedence over [Cover Art Archive](https://musicbrainz.org/doc/Cover_Art_Archive/API). A failed enrichment appears in Library, independently of local playback. Failed lookups are retried after an hour or on a manual scan.

[Beets](https://beets.readthedocs.io/en/stable/dev/library.html) reads and writes metadata on working copies. Raw ADTS AAC is remuxed to M4A without re-encoding. The publisher compares full decoded audio hashes before installing any copy. A verified lossless upgrade keeps the song ID, user preferences, original and receipt. The original-file endpoint returns the original bytes. The editor uses the organized file for mixes and generates a separate MP3 browser preview. The Beets database is rebuilt atomically when published files change. Only verified, superseded derivatives are removed. A user-modified file at a managed destination requires review.

The default data directory uses the project-level `Music` tree. Other data directories have an isolated `Music` tree and require `VIDEOEDITOR_MUSIC_LIBRARY=on` to enable it. `VIDEOEDITOR_MUSIC_AUTOSCAN=off` retains manual scanning. [Navidrome](navidrome.md) manages playback and accounts independently. The editor probes only its loopback health endpoint.

`providers.py` defines metadata feeds, refresh intervals and opt-in credentials. Chart positions and the weekly availability checks for reviewed releases are separate. A manual entry, chart or preview URL cannot authorize a download. [Audius API terms](https://audius.co/documents/ApiTerms.pdf) restrict caching to the current session. [NCS terms](https://ncs.io/usage-policy/terms) restrict automated downloading. Both are manual links.

`releases.json` records the exact artist, version, duration and SHA-256 of each reviewed recording. `releases.py` checks the publisher again at download time. `downloads.py` limits transfer size, restricts redirects to the publisher's delivery hosts and rejects changed files. Only the public release page is retained. A replacement recording needs a new review. `library.py` checks decoded duration and reuses local deduplication and rhythm analysis. SQLite stores source and license information against the audio digest. Downloaded releases retain their ID across tag edits. The catalog rechecks the digest when a file changes and excludes missing or changed audio from local mixes. Local exports require the user's permission confirmation and include the credit in the saved guide.

`rhythm.py` measures energy, onset strength, loudness, beat times, candidate downbeats and changes in a local recording. A tempo needs consistent support from detected onsets. When a strong bar accent suggests half speed, the detector compares support across three periods. Analysis version 6 lets a later import refresh older estimates without recomputing video motion. `matching.py` combines sound and catalog availability with the selected exercise, visual pace, duration, preset, preferences and history. Scores explain the recommendation. Only a recording with verified bytes can be embedded. A catalog suggestion can accompany an original-sound export. ACE-Step suggestions are excluded. Generation requires an explicitly configured local service and manual action.

`pose.py` and `footage.py` measure motion and propose protected lifting intervals. `editing.py` uses FFmpeg to render an original-sound or permitted local version. Review rhythm and movement estimates before export.

## Validation

Run the [isolated checks](INSTALLATION.md#validation-tools) from the project root. Python exercises actual media and FFmpeg. The browser suite starts a temporary studio on a random loopback port with private Immich connections and network discovery disabled. [Additional validation](VALIDATION_REPORT.md#reproduce-the-additional-local-checks) covers the optional local speech, camera, GPU and service restart cases.

The live Immich test is opt-in. Use a disposable 0.5–30 second video already in `Gym_Raw` on the managed local server and its UUID from Immich. This test reads a real source and creates an original-sound MP4 in `Gym_Edited`. It uses a temporary editor database, exercises a genuine interrupted download, reopens the application after upload acceptance, and checks deduplication, metadata and output. Review any disposable fixtures in Immich afterwards. Never use personal footage for an unattended test.

```powershell
$env:VIDEOEDITOR_TEST_ASSET_ID = '<UUID of the disposable clip>'
try {
    uv run --frozen pytest -q tests/test_immich.py
} finally {
    Remove-Item -LiteralPath Env:VIDEOEDITOR_TEST_ASSET_ID
}
```

See [the phone acceptance checklist](iphone.md#4-confirm-the-original-and-return-a-test-edit) for the real iOS upload. Neither API fixtures nor browser emulation prove that a phone can reach the server.
