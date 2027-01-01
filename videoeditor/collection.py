"""Reconcile the persistent inbox and tagged music library with a single local worker."""

import hashlib
import logging
import os
import sqlite3
from _thread import LockType
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from time import sleep
from typing import Literal

import httpx2 as httpx
from filelock import FileLock, Timeout
from pydantic import ValidationError

from . import beetlib, inbox, organize, shared
from .library import refresh_analyses
from .models import AudioAnalysis, Problem, Record, Song
from .network import retry_read
from .storage import database, now, verified_copy, verified_music_file

logger = logging.getLogger(__name__)
NAVIDROME = "http://127.0.0.1:4533/"


class AlreadyScanning(Problem):
    """Another process holds the per-library scan lock."""


class Issue(Record):
    name: str
    state: Literal["review", "error"]
    message: str


class Status(Record):
    enabled: bool
    automatic: bool
    musicbrainz: bool
    busy: bool
    updated: str | None
    navidrome_url: str | None
    ready: int
    duplicates: int
    review: int
    errors: int
    issues: tuple[Issue, ...]
    message: str | None


def automatic(root: Path) -> bool:
    return shared.enabled(root) and os.getenv("VIDEOEDITOR_MUSIC_AUTOSCAN", "on") == "on"


def navidrome(root: Path) -> str | None:
    """Check only the local health route. The editor never needs player credentials."""
    if root.resolve() != shared.PROJECT / "data":
        return None

    def ping() -> bytes:
        response = httpx.get(NAVIDROME + "ping", timeout=1.5, trust_env=False)
        return response.raise_for_status().content

    try:
        if retry_read(ping, "Navidrome /ping").strip() != b".":
            raise Problem("Unexpected response at the local Navidrome address.")
    except httpx.HTTPStatusError as exc:
        raise Problem(f"Navidrome /ping returned HTTP {exc.response.status_code}.") from exc
    except httpx.TransportError as exc:
        raise Problem(
            "Navidrome is offline. Start it to listen. Local editing remains available."
        ) from exc
    return NAVIDROME


def status(root: Path, busy: bool, player: str | None) -> Status:
    with database(root) as db:
        scan = db.execute("SELECT updated,message FROM music_scans WHERE id=1").fetchone()
        copies = db.execute(
            """SELECT m.path,m.digest,json_extract(p.publication,'$.file') AS file,
                      json_extract(p.publication,'$.sha256') AS sha256
               FROM music_publications p JOIN local_music m ON m.digest=p.digest
               WHERE p.publication IS NOT NULL"""
        ).fetchall()
        duplicates = db.execute(
            "SELECT count(*) FROM music_inputs WHERE state='duplicate'"
        ).fetchone()[0]
        problems = db.execute(
            """SELECT file AS name,state,message,updated FROM music_inputs
               WHERE state IN ('review','error') UNION ALL
               SELECT m.name,p.state,p.message,p.updated FROM music_publications p
               JOIN local_music m ON m.digest=p.digest WHERE p.state IN ('review','error')
               ORDER BY updated DESC"""
        ).fetchall()
    return Status(
        enabled=shared.enabled(root),
        automatic=automatic(root),
        musicbrainz=organize.online_metadata(),
        busy=busy,
        navidrome_url=player,
        updated=scan["updated"] if scan else None,
        message=scan["message"] if scan else None,
        ready=sum(
            verified_copy(root, row["file"], row["sha256"]) is not None
            and verified_music_file(root / row["path"], row["digest"])
            for row in copies
        ),
        duplicates=duplicates,
        review=sum(row["state"] == "review" for row in problems),
        errors=sum(row["state"] == "error" for row in problems),
        issues=tuple(
            Issue(name=row["name"], state=row["state"], message=row["message"])
            for row in problems[:20]
        ),
    )


def recording(root: Path, row: sqlite3.Row) -> organize.Recording:
    original = shared.below(root, row["path"])
    source = shared.below(root / "audio", row["preferred"]) if row["preferred"] else original
    return organize.Recording(
        source=source,
        original=original,
        digest=row["digest"],
        name=row["name"],
        song=Song.model_validate_json(row["tags"]),
        analysis=AudioAnalysis.model_validate_json(row["analysis"]),
        revision=f"{source.name}/{row['modified']}",
        previous=shared.Publication.model_validate_json(row["publication"])
        if row["publication"]
        else None,
    )


def intact(root: Path, item: organize.Recording) -> bool:
    copy = item.previous
    return (
        copy is not None
        and verified_copy(root, copy.file, copy.sha256) is not None
        and verified_music_file(item.original, item.digest)
        and verified_music_file(item.source, copy.source)
        and (
            not copy.cover or verified_music_file(shared.local_cover(root, copy.cover), copy.cover)
        )
    )


def save_result(
    root: Path,
    item: organize.Recording,
    copy: shared.Publication | None,
    state: str,
    message: str | None,
) -> None:
    with database(root) as db:
        db.execute(
            """INSERT INTO music_publications(digest,revision,publication,state,message,updated)
               VALUES(?,?,?,?,?,?) ON CONFLICT(digest) DO UPDATE SET
               revision=excluded.revision,publication=excluded.publication,state=excluded.state,
               message=excluded.message,updated=excluded.updated""",
            (
                item.digest,
                item.revision,
                copy.model_dump_json() if copy else None,
                state,
                message,
                now(),
            ),
        )
        if copy and item.previous and copy.file != item.previous.file:
            db.execute(
                "INSERT OR IGNORE INTO music_retired VALUES(?,?)",
                (item.previous.file, item.previous.sha256),
            )


def organize_library(root: Path, retry_before: datetime, stopped: Callable[[], bool]) -> None:
    with database(root) as db:
        rows = db.execute(
            """SELECT m.path,m.name,m.digest,m.tags,m.analysis,m.updated AS modified,
                      p.preferred,p.revision,p.publication,p.state,p.updated
               FROM local_music m LEFT JOIN music_publications p ON m.digest=p.digest
               ORDER BY m.updated DESC"""
        ).fetchall()
    for row in rows:
        if stopped():
            return
        item = recording(root, row)
        try:
            if row["revision"] == item.revision and not inbox.due(row, retry_before):
                if row["state"] != "ready":
                    continue
                if intact(root, item):
                    continue
            save_result(root, item, item.previous, "processing", None)
            result, issue = organize.publish(root, item)
            if issue:
                save_result(root, item, result, "error", "Local copy ready. " + issue)
            else:
                save_result(root, item, result, "ready", None)
        except ValidationError as exc:
            save_result(root, item, item.previous, "error", shared.invalid_tags(exc))
        except (Problem, OSError) as exc:
            state = "review" if not item.song.artist else "error"
            logger.warning(
                "music_organize_issue", extra={"digest": item.digest, "reason": type(exc).__name__}
            )
            save_result(root, item, item.previous, state, str(exc))


def retire_copies(root: Path) -> None:
    """Retire only our own, byte-verified derivatives after a successful upgrade or retag."""
    with database(root) as db:
        rows = db.execute("SELECT file,sha256 FROM music_retired").fetchall()
        for row in rows:
            path = shared.below(shared.library(root), row["file"])
            active = db.execute(
                "SELECT 1 FROM music_publications WHERE json_extract(publication,'$.file')=?",
                (row["file"],),
            ).fetchone()
            if not active and path.exists():
                if not verified_music_file(path, row["sha256"]):
                    raise Problem(
                        "A retired library copy was edited externally. Move it aside first."
                    )
                path.unlink()
            db.execute("DELETE FROM music_retired WHERE file=?", (row["file"],))


def catalog_database(root: Path) -> None:
    """A failed Beets rebuild retries next scan without repeating metadata or audio analysis."""
    with database(root) as db:
        recordings = tuple(
            shared.Publication.model_validate_json(row[0])
            for row in db.execute(
                """SELECT publication FROM music_publications
                   WHERE publication IS NOT NULL ORDER BY digest"""
            )
        )
        previous = db.execute("SELECT beets_revision FROM music_scans WHERE id=1").fetchone()
    copies = tuple(c for c in recordings if verified_copy(root, c.file, c.sha256) is not None)
    revision = hashlib.sha256("".join(c.sha256 + c.file for c in copies).encode()).hexdigest()
    if previous and previous[0] == revision and (root / "beets/library.db").is_file():
        return
    beetlib.build_index(root, copies)
    with database(root) as db:
        db.execute(
            """INSERT INTO music_scans(id,beets_revision) VALUES(1,?)
               ON CONFLICT(id) DO UPDATE SET beets_revision=excluded.beets_revision""",
            (revision,),
        )


def scan(
    root: Path, lock: LockType, retry_before: datetime, stopped: Callable[[], bool]
) -> str | None:
    """Scan once. The web scheduler and integration checks use this same boundary."""
    shared.setup(root)
    pending = inbox.ingest(root, lock, retry_before, stopped)
    if pending and not stopped():
        sleep(inbox.SETTLE_SECONDS)
        pending = inbox.ingest(root, lock, retry_before, stopped)
    refresh_analyses(root, stopped)
    organize_library(root, retry_before, stopped)
    if stopped():
        return "The scan was interrupted. Run another scan to resume."
    retire_copies(root)
    catalog_database(root)
    if pending:
        return (
            f"Waiting for {pending} recently changed file(s) to finish copying. Scan again shortly."
        )
    return None


def refresh(
    root: Path, lock: LockType, retry_before: datetime, stopped: Callable[[], bool]
) -> str | None:
    try:
        with FileLock(root / "music-scan.lock", timeout=0):
            return synchronize(root, lock, retry_before, stopped)
    except Timeout as exc:
        raise AlreadyScanning("Another music scan is already running.") from exc


def synchronize(
    root: Path, lock: LockType, retry_before: datetime, stopped: Callable[[], bool]
) -> str | None:
    message = None
    player = None
    try:
        message = scan(root, lock, retry_before, stopped)
        player = navidrome(root)
    except (Problem, OSError, sqlite3.Error) as exc:
        logger.warning("music_scan_error", extra={"reason": type(exc).__name__})
        message = " ".join(filter(None, (message, str(exc))))
    with database(root) as db:
        db.execute(
            """INSERT INTO music_scans(id,updated,message) VALUES(1,?,?)
               ON CONFLICT(id) DO UPDATE SET updated=excluded.updated,message=excluded.message""",
            (now(), message),
        )
    return player
