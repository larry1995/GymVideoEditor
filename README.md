# VideoEditor

A local Windows studio for personal powerlifting videos. Immich receives phone originals. VideoEditor copies selected media through the Immich API, verifies the bytes, and prepares a local preview. You decide which finished MP4s go back to Immich.

**First phone upload** · [Connect an iPhone and verify a training clip](docs/iphone.md)

**Music on iPhone** · [Set up Navidrome and listen offline](docs/navidrome.md)

## Start on this PC

Open PowerShell 7 and run the launcher. It prepares the editor and opens a signed-in browser tab.

~~~powershell
pwsh.exe -NoProfile -File D:\VideoEditor\scripts\Start-VideoEditor.ps1
~~~

Use the same command to reopen the dashboard. A second launch reuses the running service at [127.0.0.1:8731](http://127.0.0.1:8731/). Private media requires the launcher sign-in. Keep its tab and terminal open while editing. [VideoEditor.cmd](VideoEditor.cmd) remains available for a prepared installation.

Keep the current [Immich Studio](http://127.0.0.1:2284/) installation. When its containers are stopped, use the [existing Studio launcher](infrastructure/immich/Start-Immich.cmd) with the original account and Docker Desktop setup. An existing library needs no additional provisioning. [Installation and diagnostics](docs/INSTALLATION.md) cover dependencies and service checks.

Immich can receive phone backups while the editor is closed. Automatic editing work runs while the editor is open and the PC is awake. Keep the editor on loopback and never forward a service port on the router.

## iPhone on the trusted home Wi-Fi

Use **Connect an iPhone** to show the address of the verified private listener. Keep port 2284 on the host and port 2283 inside the container.

1. Verify [local ping](http://127.0.0.1:2284/api/server/ping) and finish account setup. The launcher keeps new installations on loopback until an approved home network is saved.
2. On a trusted private Wi-Fi /24 network, record the approved PC IPv4 address and gateway as the JSON string fields `address` and `gateway` in `infrastructure/immich/studio/trusted-wifi.local`. Keep that file private. The launcher checks both against Windows on every start. Existing working installations need no network changes.
3. Follow the [phone checklist](docs/iphone.md). Never forward this port to the internet.

After restarting Windows, sign in and wait for the existing Docker Desktop engine. Manually stopped containers stay stopped. If only the PC can reach Immich, see [connection checks](docs/iphone.md#if-the-ping-fails).

## Shared music

1. Run [Download-Music.cmd](Download-Music.cmd) to choose a reviewed song by code. A code ending in **L** selects an available WAV or FLAC. It verifies the original, puts it in `Music/Inbox` and scans the library. You can also copy permitted MP3, WAV, FLAC, M4A or AAC files there. Use `Artist - Title` for untagged files. Give incomplete downloads a temporary extension.
2. While VideoEditor runs, the shared music worker checks for changes every 30 seconds. Open **Library** in the signed-in tab to scan immediately, inspect issues or search by artist, album or format. [Scan-Music.cmd](Scan-Music.cmd) runs a single scan even with the editor closed.
3. Beets organizes tagged copies in `Music/Library`. Leave that folder to VideoEditor. Files in Inbox remain untouched. If the same recording arrives as MP3 and lossless, the library can select the lossless copy while retaining the source MP3 and its receipt.
4. For playback on trusted home Wi-Fi, run [Navidrome-WiFi.cmd](Navidrome-WiFi.cmd) with Docker Desktop running. [Navidrome-Login.cmd](Navidrome-Login.cmd) displays the initial listener credentials locally. Follow the [Navidrome guide](docs/navidrome.md) for offline listening.

MusicBrainz receives track metadata and duration ranges or recording IDs. Cover Art Archive receives release IDs. Audio, fingerprints, and paths stay on this computer. Set `VIDEOEDITOR_MUSICBRAINZ=off` to use local tags and embedded pictures only. A listening or download license does not establish permission to publish a video with that song.

## Daily workflow

- Add selected videos to the personal `Gym_Raw` album in Apple Photos. Once they reach the matching Immich album, the editor checks for new videos every minute. **Sync now** runs an immediate scan. **All videos** supports manual selection outside the training album.
- Find a session by date or filename. New clips start at **Full clip**. Keep that setting for multiple exercises. Check every rep in each set before choosing a shorter target. Browser previews are separate files. The original bytes remain available at full quality.
- Open **Discover** → **Full tracks**. Search for `lossless` to find reviewed WAV and FLAC versions. Choose a release, read its terms and select the download format. **Library** has the audio preview, beat analysis, credit and **Save original** links. If the list is empty, use **Data sources → Refresh enabled sources**. Refreshing the catalog never downloads audio.
- For a chart song marked **Metadata only**, link a permitted recording or add the song in the social platform's editor. The **Data sources** panel also links to artists' download options on Audius and NCS. Check usage terms for each song before embedding it.
- Choose **Social video** for a video with its original sound and a separate music timing guide. **Local mix** starts on **Local only** and recommends recordings long enough for the full set. Switch to **Downloadable** for other matching releases. Open the song to review the terms, download it, then confirm permission before mixing. Switching modes keeps your selected songs and cues. Nothing is published.
- In **Exports**, **Download mix** saves the video with music. **Original sound MP4** saves the same cut without the added track. Social videos already use the original sound. To return the selected version to Immich, choose **Send to Gym_Edited** and open the output album on the phone.

## Operations

- [Windows installation and diagnostics](docs/INSTALLATION.md)
- [Immich transfers and phone preview checks](docs/IMMICH_INTEGRATION.md)
- [Storage and service architecture](docs/ARCHITECTURE.md)
- [Backup and recovery](docs/BACKUP_AND_RECOVERY.md)
- [Start or resume the development team](docs/ORCHESTRA_RUNBOOK.md)
- [Project audit](docs/PROJECT_AUDIT.md), [milestone status](docs/IMPLEMENTATION_STATUS.md) and [validation evidence](docs/VALIDATION_REPORT.md)

To pause polling, set `VIDEOEDITOR_IMMICH_SYNC=off` in the existing private editor configuration, then restart the editor. Local manual imports remain available. The separate Immich deployment settings live under `infrastructure/immich/studio/`. Keep its generated `.env` private and include it in protected backups.
