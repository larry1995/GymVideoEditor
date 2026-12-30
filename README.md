# VideoEditor

A local Windows studio for personal powerlifting videos. Immich receives phone originals. VideoEditor copies selected media through the Immich API, verifies the bytes, and prepares a local preview. You decide which finished MP4s go back to Immich.

**First phone upload** · [Connect an iPhone and verify a training clip](docs/iphone.md)

**Music on iPhone** · [Set up Navidrome and listen offline](docs/navidrome.md)

## Start on this PC

1. Run [Start-Immich.cmd](infrastructure/immich/Start-Immich.cmd). It starts Docker Desktop if needed, checks the pinned release and services, and opens [Immich on the PC](http://127.0.0.1:2284).
2. On the first setup, run [Immich-Login.cmd](Immich-Login.cmd) under the same Windows account. The local dialog shows the initial owner credentials. Sign in on the PC, finish any onboarding prompts, and change the password under account settings. Save the new password in your password manager. The dialog only knows the initial password.
3. Run [VideoEditor.cmd](VideoEditor.cmd) or open [the running editor](http://127.0.0.1:8731). A second launch reuses the running studio. Leave the editor running for automatic imports. Docker can receive phone backups when the editor is closed.
4. Choose **Studio → Gym_Raw → Browse videos**. Use **Connect an iPhone** for the Wi-Fi test. Under **Transfer history**, choose **Verify original** to compare a saved file with Immich again.

The editor is available only on the PC. Keep the PC awake while backing up or streaming. Do not forward any service port on the router.

## iPhone on the trusted home Wi-Fi

Use **Connect an iPhone** to show the address of the verified private listener. Keep port 2284 on the host and port 2283 inside the container.

1. Verify [local ping](http://127.0.0.1:2284/api/server/ping) and finish account setup. The launcher keeps new installations on loopback until an approved home network is saved.
2. On a trusted private Wi-Fi /24 network, record the approved PC IPv4 address and gateway as the JSON string fields `address` and `gateway` in `infrastructure/immich/studio/trusted-wifi.local`. Keep that file private. The launcher checks both against Windows on every start. Existing working installations need no network changes.
3. Follow the [phone checklist](docs/iphone.md). Never forward this port to the internet.

Keep **Start Docker Desktop when you sign in** enabled in Docker Desktop → Settings → General. Studio uses `unless-stopped`. After restarting Windows or WSL 2, sign in, wait for Docker's engine and repeat the tests. Manually stopped containers stay stopped. If Windows or the iPhone cannot reach the Wi-Fi URL while the PC check works, see [connection checks](docs/iphone.md#if-the-ping-fails).

## Shared music

1. Run [Download-Music.cmd](Download-Music.cmd) to choose a reviewed song by code. A code ending in **L** selects an available WAV or FLAC. It verifies the original, puts it in `Music/Inbox` and scans the library. You can also copy permitted MP3, WAV, FLAC, M4A or AAC files there. Use `Artist - Title` for untagged files. Give incomplete downloads a temporary extension.
2. While VideoEditor runs, the shared music worker checks for changes every 30 seconds. Open [Library](http://127.0.0.1:8731/#library) to scan immediately, inspect issues or search by artist, album or format. [Scan-Music.cmd](Scan-Music.cmd) runs a single scan even with the editor closed.
3. Beets organizes tagged copies in `Music/Library`. Leave that folder to VideoEditor. Files in Inbox remain untouched. If the same recording arrives as MP3 and lossless, the library can select the lossless copy while retaining the source MP3 and its receipt.
4. For playback on trusted home Wi-Fi, run [Navidrome-WiFi.cmd](Navidrome-WiFi.cmd) with Docker Desktop running. [Navidrome-Login.cmd](Navidrome-Login.cmd) displays the initial listener credentials locally. Follow the [Navidrome guide](docs/navidrome.md) for offline listening.

MusicBrainz receives track metadata and duration ranges or recording IDs. Cover Art Archive receives release IDs. Audio, fingerprints, and paths stay on this computer. Set `VIDEOEDITOR_MUSICBRAINZ=off` to use local tags and embedded pictures only. A listening or download license does not establish permission to publish a video with that song.

## Daily workflow

- Add selected videos to the personal `Gym_Raw` album in Apple Photos. Once they reach the matching Immich album, the editor checks for new videos every minute. **Sync now** runs an immediate scan. **All videos** supports manual selection outside the training album.
- Find a session by date or filename. New clips start at **Full clip**. Keep that setting for multiple exercises. Check every rep in each set before choosing a shorter target. Browser previews are separate files. The original bytes remain available at full quality.
- Open [Discover](http://127.0.0.1:8731/#discover) → **Full tracks**. Search for `lossless` to find reviewed WAV and FLAC versions. Choose a release, read its terms and select the download format. [Library](http://127.0.0.1:8731/#library) has the audio preview, beat analysis, credit and **Save original** links. If the list is empty, use **Data sources → Refresh enabled sources**. Refreshing the catalog never downloads audio.
- For a chart song marked **Metadata only**, link a permitted recording or add the song in the social platform's editor. The **Data sources** panel also links to artists' download options on Audius and NCS. Check usage terms for each song before embedding it.
- Choose **Social video** for a video with its original sound and a separate music timing guide. **Local mix** starts on **Local only** and recommends recordings long enough for the full set. Switch to **Downloadable** for other matching releases. Open the song to review the terms, download it, then confirm permission before mixing. Switching modes keeps your selected songs and cues. Nothing is published.
- In **Exports**, **Download mix** saves the video with music. **Original sound MP4** saves the same cut without the added track. Social videos already use the original sound. To return the selected version to Immich, choose **Send to Gym_Edited** and open the output album on the phone.

## Reproduce the environment

Use Windows PowerShell with Docker Desktop's existing Linux engine (`desktop-linux`), Docker Compose 2.24.4 or newer, PowerShell 7.2 or newer, `uv` with Python 3.12, a current Node.js version supported by Vite and npm, and FFmpeg with FFprobe, Chromaprint, H.264 and AAC enabled. The launchers use the project directory as their working directory. The PowerShell commands below prepare a fresh checkout.

```powershell
Set-Location -LiteralPath 'D:\VideoEditor'
uv sync --frozen --link-mode copy
npm ci --prefix web --no-audit --no-fund
npm run build --prefix web
.\infrastructure\immich\Start-Immich.cmd
.\VideoEditor.cmd
```

Initial installation needs internet access for images, dependencies, and the hash-checked pose model on first analysis. The editor can use local media without paid APIs. Chart refreshes and optional providers need their respective services. The template [at the project root](.env.example) describes optional settings. Set `VIDEOEDITOR_IMMICH_SYNC=off` in the root `.env` to keep only manual import, or `VIDEOEDITOR_REFRESH=off` to stop scheduled music lookups. Restart the editor after changing settings.

The separate Immich database settings live under `infrastructure/immich/studio/`. Keep its generated `.env` private and safe with your backups. Do not run the upstream Compose file by itself.

[Architecture, recovery and tests](docs/ARCHITECTURE.md) · [Verification and remaining tasks](TASKS.md)
