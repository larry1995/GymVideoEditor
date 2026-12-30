# Immich integration

## Existing Studio

The editor connects to [the loopback service](http://127.0.0.1:2284/) from Windows. The phone uses the current trusted Wi-Fi address on host port 2284. Keep container port 2283 and both existing host bindings. Never enter the editor's loopback URL on the phone. The server, PostgreSQL, Redis-compatible service and machine learning containers belong to the existing Docker Desktop deployment.

Use the [startup and health instructions](INSTALLATION.md#health-check) first. Do not run the release Compose file directly. Do not reset the account or initialize a second stack when authentication fails. The [phone checklist](iphone.md) covers trusted network access, camera permissions and the first upload. [Immich's mobile backup instructions](https://docs.immich.app/features/mobile-backup/) explain album synchronization and the limitations of iOS scheduling. A server login does not prove that a new original arrived.

## Connection and album identity

- Keep the existing saved connection in Windows Credential Manager. The current Windows account and resolved editor data directory matter. An explicit `IMMICH_URL` and `IMMICH_API_KEY` pair overrides that connection. Remove both overrides to use the stored connection again.
- Keep credential material off the command line, out of browser URLs, source control and screenshots. Enter the plain server URL only. Use the permissions required for album read, asset search, metadata, thumbnail and original access. Approved delivery additionally requires upload, duplicate checks and album membership changes.
- Bind a single private `Gym_Raw` and a separate private `Gym_Edited`. A name alone is insufficient. When either album is recreated, renamed, shared or duplicated, inspect the intended account and private albums before rebinding. Do not recreate a missing album to bypass an identity failure.
- Treat local USB, LocalSend and File Explorer imports as independent copies. Never configure an import folder inside the managed Immich library, editor working folders or exports.

## Transfer contract

The paths below are relative to `/api`. They were checked against the [Immich 3.4.2 OpenAPI specification](https://github.com/immich-app/immich/blob/v3.4.2/open-api/immich-openapi-specs.json). Consult the [official API reference](https://api.immich.app/) before changing server versions.

| Operation | Endpoint | Expected behavior |
| --- | --- | --- |
| Readiness | `GET /server/ping` and `GET /server/version` | Verify the actual endpoint independently of the mobile app. |
| Binding | `GET /albums` | Match the saved IDs against the private albums for this account. |
| Discovery | `POST /search/metadata` | Page through available video assets in the source. Exclude output media. |
| Registration | `GET /assets/{id}` | Retain source metadata separately from the video bytes. |
| Copy | `GET /assets/{id}/original?edited=false` | Resume with an HTTP byte range. Verify the returned range, length and Immich checksum before publishing the working copy. |
| Duplicate check | `POST /assets/bulk-upload-check` | Check for an existing server copy before a retry. |
| Approved return | `POST /assets` then `PUT /albums/{id}/assets` | Check the export identity, send a verified copy and confirm the private album link. |

The connector compares Immich's base64 SHA-1 checksum with the bytes received and uses SHA-256 for local content identity. A successful upload and a successful link are separate outcomes. If linking fails, preserve the local render and retry the transfer after checking the album. Never edit Immich's files or PostgreSQL directly. An approved server copy is separate from the preview cache. No social platform upload is performed.

## Diagnose an incomplete phone preview

Run this from the main checkout in PowerShell after an approved return.

```powershell
uv run --locked python -m videoeditor.check_returns
```

The check uses the saved Studio connection and samples the first page of available private output videos. It checks a short range from both the original and playback URLs. It verifies the thumbnail and preview images independently. It never uploads, changes an album, or queues a job. A zero exit means all four checks passed on the sampled page. Exit 1 means at least one check failed. Exit 2 means no video was available to sample. These checks do not establish full-file integrity, phone login or successful playback on a physical phone.

When both ranges pass and images are missing, keep the local export. Check thumbnail processing on the signed-in server. On the verified 3.4.2 web client, open an affected video and choose **More → Refresh thumbnails**. The album selection menu has no such command. An administrator can inspect **Administration → Job Queues → Generate Thumbnails**. Leave the library-wide **All** and **Missing** actions alone. Reload the album after processing and rerun the delivery check. Avoid re-uploading the movie or expanding the editor key to administer jobs. Immich documents the independent asset job and its required permission in the [3.4.2 API specification](https://github.com/immich-app/immich/blob/v3.4.2/open-api/immich-openapi-specs.json#L4041-L4091).

## Checks that affect real data

Use the read-only health command first. The opt-in live integration test requires a short disposable source and creates an export on the actual server. Do not run it against a personal clip. The [validation report](VALIDATION_REPORT.md) distinguishes dry runs, real byte verification, live delivery and physical playback. Keep the source until the original and the approved return have been independently checked.
