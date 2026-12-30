# Backup and recovery

## Protect the existing installation

A Git clone contains source and tests. Keep the editor database, original media, output files, device credentials and machine settings private. An editor snapshot on the same disk is useful before an upgrade but cannot protect against disk loss.

### Editor

Run from the primary checkout after installing the locked environment.

```powershell
Set-Location D:\VideoEditor
uv run --locked --no-sync python -m videoeditor.snapshot
```

The command opens the configured `studio.sqlite3` in read-only mode and uses the [SQLite backup API](https://sqlite.org/backup.html). It includes committed changes that may still be in the write-ahead log. It reopens the copy, checks the expected tables, integrity and foreign keys, and publishes a unique `recovery\studio-*.sqlite3` inside the editor data folder. A failed or interrupted copy may leave a `.part` file. Only a verified `.sqlite3` is a recovery point.

For a consistent full backup, let jobs finish and close the editor and its media workers first. Keep a separate, access-controlled copy of the snapshot and the matching editor-owned `video`, `audio`, `exports`, `gym-worker`, `transfers` and `captions` directories when present. Include the user's music inbox and watched source folder separately. Retain local models for offline operation. Preserve private settings in protected storage. Avoid copying the whole `data` tree since it also contains the live Immich mount. Windows Credential Manager entries are tied to the user and location.

### Immich

Use the server's [official backup and restore guide](https://docs.immich.app/administration/backup-and-restore/) for the deployed version. Check the most recent successful database backup in Administration. Arrange a consistent independent backup of the managed files and database using the supported server procedure. The automatic database backup alone cannot restore originals. Preserve the private Compose environment and deployment settings. Do not run the upstream Compose file by itself, browse the mounted library through the editor, or replace a running database. A container restart is not a restore test.

## Recover after interruption

1. Keep the existing data directories in place. Start Docker Desktop if needed. Check the four Studio services and private albums using the project health command. Do not create a second deployment to resolve a failed ping.
2. Start the editor once. Check the same configured data folder and port. Never remove a lock to force a second owner. Keep the transfer fragments for resume. Inspect failed jobs before retrying. After a delivery timeout, check the private destination for the exact output before sending again.
3. For a damaged editor database, stop the editor and media workers. Preserve the current database and its WAL and SHM sidecars together. Test the verified copy and matching editor-owned files under a new private data directory. Give the copy the name `studio.sqlite3`. Do not combine it with older sidecars. Keep Immich sync, music scanning and chart refresh off for this isolated check. Inspect the library, history and a known original before selecting the restored folder for normal operation. Reconnect the existing account in the studio if credentials are unavailable at that path.
4. Restore Immich only with the version-specific procedure and a separate verified backup. Resolve server issues before reconnecting the editor. Never treat a missing API key as a reason to recreate the account or database.
5. For development, preserve the Git worktrees and private `.orchestrate` directory. Follow the [team runbook](ORCHESTRA_RUNBOOK.md) to resume the same conversations. The event manager cannot run while the PC is powered off.

A full disaster-recovery exercise requires a separate restore environment. This procedure does not authorize modifying the existing deployment.
