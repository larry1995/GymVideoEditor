"""Consume stable files once, including downloads copied by another process on Windows."""

import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Lock
from time import time
from typing import NamedTuple

from pydantic import ValidationError

from . import beetlib, shared
from .library import index_recording, tags_from
from .media import InputFile, discard_upload, stage_audio
from .models import MusicSource, Problem, Song
from .releases import RELEASES, origin
from .storage import SUFFIXES, database, now

logger = logging.getLogger(__name__)
KNOWN = {(entry.sha256, ".mp3"): entry for entry in RELEASES} | {
    (entry.lossless.sha256, "." + entry.lossless.format.lower()): entry
    for entry in RELEASES
    if entry.lossless
}
SETTLE_SECONDS = 4


class Unidentified(Problem):
    """This input needs a usable artist tag, recording ID or filename."""


class Incoming(NamedTuple):
    file: str
    revision: str
    state: str
    digest: str | None
    message: str | None


def revision(path: Path) -> str:
    info = path.stat()
    return f"{info.st_ino}-{info.st_mtime_ns}-{info.st_ctime_ns}-{info.st_size}"


def walk_error(exc: OSError) -> None:
    raise Problem(f"Cannot list the music inbox: {exc.strerror}.") from exc


def sources(folder: Path) -> Iterator[Path]:
    """Ignore partial, hidden and linked trees. A supported file extension is still probed."""
    for directory, subdirs, names in os.walk(folder, onerror=walk_error):
        parent = Path(directory)
        subdirs[:] = sorted(
            name
            for name in subdirs
            if not name.startswith(".")
            and not (parent / name).is_symlink()
            and not (parent / name).is_junction()
        )
        for name in sorted(names):
            path = parent / name
            if (
                not name.startswith(".")
                and path.suffix.lower() in SUFFIXES["audio"]
                and not path.is_symlink()
                and path.is_file()
            ):
                yield path


def identity(upload: InputFile) -> tuple[Song | None, MusicSource | None]:
    """Only exact reviewed files can inherit a publisher's credit."""
    release = KNOWN.get((upload.digest, upload.temp.suffix))
    if release:
        return release.song, origin(release)
    fields = None if upload.temp.suffix == ".aac" else beetlib.read(upload.temp)
    names = tags_from(
        upload.name, {"artist": fields.artist, "title": fields.title} if fields else {}
    )
    if not names.artist and not (fields and fields.recording_id):
        raise Unidentified("Add an artist tag or rename the file to Artist - Title, then rescan.")
    return names, None


def store(root: Path, entry: Incoming) -> None:
    with database(root) as db:
        db.execute(
            """INSERT OR REPLACE INTO music_inputs(file,revision,state,digest,message,updated)
               VALUES(?,?,?,?,?,?)""",
            (*entry, now()),
        )


def consume(root: Path, key: str, version: str, lock: Lock) -> Incoming:
    path = shared.below(shared.inbox(root), key)
    with path.open("rb") as source:
        upload = stage_audio(root, path.name, iter(partial(source.read, 1024 * 1024), b""))
    try:
        if revision(path) != version:
            raise Problem("The file changed while copying. Finish the download, then rescan.")
        with lock:
            result = index_recording(root, upload, identity)
        return Incoming(
            key, version, "duplicate" if result.duplicate else "ready", upload.digest, None
        )
    finally:
        discard_upload(upload)


def due(row: sqlite3.Row, retry_before: datetime) -> bool:
    return row["state"] in ("pending", "processing") or (
        row["state"] in ("error", "review")
        and datetime.fromisoformat(row["updated"]) < retry_before
    )


def ingest(root: Path, lock: Lock, retry_before: datetime, stopped: Callable[[], bool]) -> int:
    """Leave originals untouched. Interrupted copies replay through the same deduplication path."""
    folder = shared.inbox(root)
    with database(root) as db:
        previous = {row["file"]: row for row in db.execute("SELECT * FROM music_inputs")}
    seen: set[str] = set()
    pending = 0
    for path in sources(folder):
        if stopped():
            return pending
        key = path.relative_to(folder).as_posix()
        seen.add(key)
        version = ""
        try:
            version = revision(path)
            row = previous.get(key)
            if row and row["revision"] == version and not due(row, retry_before):
                continue
            if time() - path.stat().st_mtime < SETTLE_SECONDS:
                pending += 1
                continue
            store(root, Incoming(key, version, "processing", None, None))
            entry = consume(root, key, version, lock)
        except Unidentified as exc:
            entry = Incoming(key, version, "review", None, str(exc))
        except ValidationError as exc:
            entry = Incoming(key, version, "review", None, shared.invalid_tags(exc))
        except (OSError, Problem) as exc:
            logger.warning("music_inbox_error", extra={"reason": type(exc).__name__})
            entry = Incoming(key, version, "error", None, str(exc))
        store(root, entry)
    with database(root) as db:
        db.executemany(
            "DELETE FROM music_inputs WHERE file=?", [(k,) for k in previous.keys() - seen]
        )
    return pending
