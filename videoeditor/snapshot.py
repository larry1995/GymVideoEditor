"""Make a verified, private SQLite checkpoint without modifying the running editor."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from dotenv import load_dotenv

from .models import Problem
from .storage import editor_root


def verify(connection: sqlite3.Connection) -> None:
    tables = {
        row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }
    if not {"jobs", "edits", "clips", "immich_originals"}.issubset(tables):
        raise Problem("Expected an existing VideoEditor studio database. Check VIDEOEDITOR_DATA.")
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise Problem(
            "SQLite integrity check failed. Preserve the source and use an earlier backup."
        )
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise Problem("The backup contains invalid references. Inspect the source before use.")


def snapshot(root: Path) -> Path:
    """Include committed WAL records and publish a new file only after reopening it read-only."""
    source = root / "studio.sqlite3"
    folder = root / "recovery"
    for item in (
        source,
        folder,
        *(root / (source.name + suffix) for suffix in ("-wal", "-shm", "-journal")),
    ):
        if (
            item.resolve() != item
            or item.is_symlink()
            or item.is_junction()
            or (item.is_file() and item.stat().st_nlink != 1)
        ):
            raise Problem("Use direct local files for the studio and recovery folder. Check links.")
    if not source.is_file():
        raise Problem("The editor database is missing. Verify VIDEOEDITOR_DATA before backing up.")
    folder.mkdir(exist_ok=True)
    stem = f"studio-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:12]}"
    target = folder / (stem + ".sqlite3")
    pending = folder / (stem + ".part")
    deadline = monotonic() + 120

    def limit(status: int, remaining: int, total: int) -> None:
        if monotonic() > deadline:
            raise Problem("The backup timed out. Pause active imports and renders before retrying.")

    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        pending.touch(exist_ok=False)
        with closing(sqlite3.connect(pending)) as copy:
            db.backup(copy, pages=256, progress=limit)
            copy.execute("PRAGMA journal_mode=DELETE").fetchone()
    with closing(sqlite3.connect(pending.as_uri() + "?mode=ro", uri=True)) as check:
        verify(check)
    return pending.rename(target)


def main() -> None:
    load_dotenv(Path(".env"))
    try:
        saved = snapshot(editor_root())
    except Problem as error:
        raise SystemExit(str(error)) from None
    except (sqlite3.Error, OSError) as error:
        raise SystemExit(
            f"Backup failed ({type(error).__name__}). Check free space, locks and database permissions."
        ) from None
    print(f"Verified editor database in the private recovery folder: {saved.name}")


if __name__ == "__main__":
    main()
