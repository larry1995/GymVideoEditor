# Connect an iPhone and check the first video

The PC runs two services. Immich receives your photos and videos. VideoEditor reads only the training album automatically. Use the same Immich account on the phone and PC.

## 1. Check the connection before signing in

1. Start [Immich](../infrastructure/immich/Start-Immich.cmd) and [VideoEditor](../VideoEditor.cmd) on the PC. Keep the PC awake. On the PC, [the local ping](http://127.0.0.1:2284/api/server/ping) should show `{"res":"pong"}`.
2. Put both devices on the same trusted, non-guest Wi-Fi. In [VideoEditor](http://127.0.0.1:8731), choose **Studio → Browse videos → Connect an iPhone**. Wait for the PC check. It verifies the current private Wi-Fi address, the dedicated Immich port bindings and the local service. Scan the QR with the iPhone Camera and open the link in Safari. The code is generated locally and contains only the test URL.
3. Look for `pong`. If it fails, resolve connectivity below before entering a password. The **server address** printed below the QR is the one to use in the app. It ends at `:2284`. Leave off `/api/server/ping` and `/api`. The PC's `127.0.0.1` address only works on the PC.
4. The direct Wi-Fi URL uses HTTP. Use it only on a private network you trust. For private HTTPS or access away from home, see [Tailscale](#optional-private-https-through-tailscale).

## 2. Sign in on both devices

1. On Windows, open [Immich-Login.cmd](../Immich-Login.cmd) and [Immich](http://127.0.0.1:2284). Use the owner email shown in the local dialog. Use the initial password shown in the local dialog. Complete the initial settings and change the password. Keep the updated password in a password manager.
2. Verify that your account has one **private** `Gym_Raw` and one **private** `Gym_Edited` album. Keep these names and privacy settings. Separate users have separate albums.
3. Install [Immich from the Apple App Store](https://apps.apple.com/us/app/immich/id1613945652). Enter the server address from the previous section. Sign in using that same email and your current password. The internal VideoEditor API key is unnecessary on iOS.
4. Allow **Local Network** (本地网络) and access to **Photos** (照片). Full photo access permits album discovery. If you use limited access, explicitly authorize the test video and confirm that the album is visible. Change these under **Settings → Apps → Immich** or **Privacy & Security** if needed.

## 3. Back up only the training album

1. In Apple Photos, create a personal album named exactly `Gym_Raw`. Use a regular album on your account. Start with one short, recognizable, untrimmed training video, ideally 5–15 seconds. Note the filename, capture time and duration in Photos.
2. In the Immich app, open **Backup** using the cloud icon and select the device albums to back up. Select **only Gym_Raw**. Clear broad selections such as Recents, Videos and Favorites. Avoid excluding a broader album that also contains your training clip. Leave `Gym_Edited` out of the input selection.
3. Enable **Album Sync** or **Backup album synchronization** in backup settings. This associates uploads with the matching private album. Keep mobile-data uploads off if you want Wi-Fi only. Review the selected file count before tapping **Enable Backup**. Everything selected can upload.
4. Keep Immich open and the iPhone powered for the initial transfer. Wait for the backup queue to clear. If this video was already backed up before you enabled album sync, use **Reorganize into album** once. Confirm it appears inside the web album, not just in the phone timeline.
5. For subsequent sessions, add new videos to the same Apple Photos album. Enable **Settings → General → Background App Refresh → Immich** for background uploads. iOS decides when to run them. Open Immich in the foreground for time-sensitive imports. iCloud-only videos may first need a download, network access and free space on the phone.

[Immich's mobile app guide](https://docs.immich.app/features/mobile-app/) explains exact-name merging and one-way album sync. Adding items to a matching shared album can expose them to others. Keep both training albums private. [Mobile backup](https://docs.immich.app/features/mobile-backup/) covers iOS scheduling and iCloud handling.

## 4. Confirm the original and return a test edit

| Check | Expected observation |
| --- | --- |
| Immich on the PC | The same clip appears **once** in `Gym_Raw`. Match its name, time, duration and orientation against Photos. |
| VideoEditor | Within about one minute of album visibility, or after **Browse videos → Sync now**, an import appears in **Transfer history**. Large files need additional download and analysis time. |
| Original integrity | Choose **Verify original**. **Matches Immich** means the editor re-read the local file, matched Immich's current checksum, and matched its recorded SHA-256. Check the displayed bytes, filename, timestamp and camera if available. This verifies the server-to-editor copy. Comparing directly with the phone requires a separately available unmodified phone original. |
| Duplicate protection | Run **Sync now** again. There should still be a single clip and a single successful import for this asset. |
| Return path | Open the clip, choose **Social video** with original sound, export, then select **Exports → Send to Gym_Edited**. Confirm **Saved in Gym_Edited** and find one playable video in that album in the iPhone Immich app. |

The output album lives on the server. To put an edited video in Apple Photos, download it from Immich on the iPhone. One-way album backup does not automatically add edits to Apple Photos. Keep your phone originals. Do not use **Free Up Space** as part of this test.

## If the ping fails

- **PC test blocked** — Windows denied the PC's own request to its Wi-Fi address (error 10013). The iPhone may see a different result. Test the QR in Safari and confirm `pong` before signing in. **Recheck Wi-Fi** clears the old QR and repeats the PC test. If the address or listener changed, the editor withholds the QR until the binding is verified again.
- **Local ping also fails** — check Docker Desktop is running Linux containers. Run [Start-Immich.cmd](../infrastructure/immich/Start-Immich.cmd) and wait for all services to be healthy.
- **Local ping works, phone fails** — check that both devices use the same trusted Wi-Fi, the phone has Local Network permission and the access point allows device communication. Wi-Fi isolation and managed VPN policies can prevent direct connections. Use a network approved for LAN access. Leave corporate routing and firewall policy intact.
- **PC changed networks** — rerun the launcher. Studio uses loopback only when the [approved Wi-Fi settings](../README.md#iphone-on-the-trusted-home-wi-fi) do not match. Return to that network and rerun the launcher before testing the QR code.
- **Upload complete, album empty** — check the account, spelling, privacy and Album Sync. Use the backfill option above. Do not create extra server albums with the same name.
- **Editor transfer error** — check available space and Immich connectivity, then click **Retry** on that entry. Leave partial files in place. If an album was replaced, restore the intended private albums and reconnect using the [account recovery steps](ARCHITECTURE.md#account-recovery).
- **No exposure to the public internet** — do not configure port forwarding, public tunnels, Tailscale Funnel, or a public dashboard to solve a failed ping.

## Optional private HTTPS through Tailscale

Use this only if permitted on your network. No Tailscale account is needed for local Wi-Fi access.

1. Start Immich first, then run [Enable-Tailscale.cmd](../infrastructure/immich/Enable-Tailscale.cmd) on the PC. Follow the Tailscale sign-in link printed in the terminal. Approve the new `videoeditor-immich-studio` device in your own tailnet if required. Complete any HTTPS enablement prompt for that tailnet.
2. Install [Tailscale on the iPhone](https://tailscale.com/download/ios), sign in to the same tailnet and connect. Restrict tailnet access to the intended devices or users.
3. Use the exact private `https://…` URL from **tailscale serve status**. Test that address with `/api/server/ping` in Safari, then use the base URL in Immich with the same account. The PC and Docker must stay online. Verify over cellular before relying on it away from home.
4. To pause this optional route, open PowerShell in `infrastructure/immich/` and run `. .\Studio-Compose.ps1` followed by `docker @studioCompose -f compose.tailscale.yml stop immich-tailscale`. To withdraw access, remove the device from the tailnet in its admin console. Keep the local Immich database and media intact.

[Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) proxies only Immich to your private tailnet. [Immich's remote access guide](https://docs.immich.app/guides/remote-access/) describes private access options. Enabling, authorizing and testing the remote connection requires your own account.
