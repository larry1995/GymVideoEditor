# Listen to the VideoEditor library on an iPhone

Navidrome streams the local audio files in `Music/Library`. A chart listing, streaming link or song suggestion alone cannot play here. Keep the PC awake with Docker Desktop running while streaming. For the gym, download tracks in Amperfy at home and test them in offline mode before leaving.

## On the Windows PC

Run these commands from the VideoEditor root in PowerShell 7. The launcher uses Docker Desktop's Linux engine. The optional QR generator reuses the packages installed by `npm ci --prefix web`.

| Command | Result |
| --- | --- |
| [Navidrome-WiFi.cmd](../Navidrome-WiFi.cmd) | On a trusted private network, double-click to start the music service if needed, enable Wi-Fi access and open the iPhone test QR code. Docker Desktop must be running. |
| `.\infrastructure\navidrome\Navidrome.cmd status` | Check local health, access controls and the active port bindings. In Wi-Fi mode it also tests the private address from the PC. |
| `.\infrastructure\navidrome\Navidrome.cmd start` | Start on [this PC](http://127.0.0.1:4533/) or switch back to PC-only access. This removes the Wi-Fi binding. |
| [Navidrome-Login.cmd](../Navidrome-Login.cmd) or `.\infrastructure\navidrome\Navidrome.cmd login` | Display the listener's initial sign-in details in a local Windows dialog. Use this account for playback. |
| `.\infrastructure\navidrome\Navidrome.cmd admin` | Display the separate initial administrator sign-in for managing the server on the PC. |
| `.\infrastructure\navidrome\Navidrome.cmd wifi` | Opt in on the current trusted private Wi-Fi after starting locally. Keep the PC address and bind one private IPv4 on port 4533. |
| `.\infrastructure\navidrome\Navidrome.cmd qr` | Verify the current Wi-Fi address and both listeners, then create `.checks/navidrome/phone.html` locally. Open that file on the PC. |

On a new installation, run **start** first. It sets up both accounts inside the container before publishing a port. Each initial password uses 128 random bits and is saved with [Windows DPAPI](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.security/convertfrom-securestring) under the ignored `data/navidrome/` folder. Use the same Windows account on this PC. Close the dialog after use and keep screenshots private. Save passwords in a password manager. If you change a password in the web UI, the dialog still shows its original value.

## On your home Wi-Fi

1. Connect the PC and iPhone to the same trusted, non-guest Wi-Fi. Direct access uses **unencrypted HTTP**. Only use it on a network you trust. Keep the administrator login on the PC. Never forward port 4533, bind to all interfaces or publish the server to the internet.
2. Double-click **Navidrome-WiFi.cmd**. Scan the QR with iPhone Camera and tap the Safari link. The QR contains just a health-test URL. A successful test shows one small dot (`.`) on an otherwise blank page. You can also enter the Wi-Fi test URL printed by **wifi** manually.
3. Use the server address displayed under the QR, ending at `:4533`. Remove `/ping` if you copied the test URL. The PC's `127.0.0.1` address works only on the PC. Never use an Immich password here.
4. **Safari playback** — open the server address, sign in with the listener details from **login**, open Songs or Albums and play a known track. You can add this site to the Home Screen from Safari's Share menu.
5. **Amperfy playback and offline access** — install [Amperfy Music](https://apps.apple.com/us/app/amperfy-music/id1530145038). Add the server as **Subsonic**, use the same base address including `http://`, and enter the listener details. Allow Local Network access and let the library sync. Play a track, download a permitted album or playlist within Amperfy, then switch Amperfy to offline mode and verify playback. New imports and uncached tracks require the server again.
6. Run **start** before leaving the trusted network to remove Wi-Fi access. Wi-Fi mode does not auto-restart after Docker restarts. Recheck the network and run **Navidrome-WiFi.cmd** when reconnecting. Update the app if the PC address changes.

## Check a connection or missing track

- **PC reports 10013** — Windows refused the PC's request to its own Wi-Fi address. This leaves the phone result unknown. Try the QR in Safari. If Safari works but Amperfy fails, check [Settings → Privacy & Security → Local Network](https://support.apple.com/en-us/102229) for the app. If both fail, verify the same Wi-Fi, client isolation and any managed network policy. Leave VPN, routing and firewall policies intact. Use PC-only mode when you cannot verify the network.
- **PC-only test fails** — check Docker Desktop is running Linux containers and port 4533 is available. Run **start** and **status**. The [health check](http://127.0.0.1:4533/ping) should return one dot and the [web player](http://127.0.0.1:4533/) should require authentication in a fresh browser session.
- **Library is empty** — verify that the actual audio file exists under `Music/Library`. Navidrome watches for changes with a five-second delay and performs an incremental scan every minute to catch events missed by Windows bind mounts. Allow the scan to finish, refresh the player and sync the client. If a folder timestamp did not change, request a full scan from the administrator's web UI.

## Storage and version

The [Compose files](../infrastructure/navidrome/compose.yml) pin the official [Navidrome release](https://github.com/navidrome/navidrome/releases/tag/v0.65.0) by image digest. The `videoeditor-navidrome` project mounts the library read-only at `/music` and keeps the index, accounts, playlists and cache in the Docker volume `videoeditor-navidrome_index` at `/data`. Preserve that volume when replacing the container. Never use `down -v` to restart it. External integrations, anonymous insights, Gravatar and public sharing are disabled. There is no dependency on an Immich account or a cloud login.

Use [Navidrome's Docker instructions](https://www.navidrome.org/docs/installation/docker/), [configuration reference](https://www.navidrome.org/docs/usage/configuration/options/), [administration CLI](https://www.navidrome.org/docs/usage/admin/cli/) and [iPhone client directory](https://www.navidrome.org/apps/?platform=ios) when upgrading. Docker [documents a localhost publishing caveat](https://docs.docker.com/engine/network/port-publishing/) for engines older than 28.0.0 on a shared network. Keep Docker up to date and leave authentication enabled.
