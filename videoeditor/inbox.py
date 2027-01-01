"""Consume stable files once, including downloads copied by another process on Windows."""

import hashlib
import logging
import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from pathlib import Path
from threading import Lock
from time import time
from typing import NamedTuple

from pydantic import ValidationError

from . import beetlib, footage, jobs, media, shared
from .library import index_recording, tags_from
from .media import InputFile, discard_upload, stage_audio
from .models import Job, Missing, MusicSource, Problem, PublicProblem, Song, VideoInbox
from .releases import RELEASES, origin
from .storage import SUFFIXES, EditorOutput, database, get_clip, get_job, now, reserve_video_space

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


def video_folder(root: Path, value: str | None) -> Path:
    """Never walk a managed tree, its parent, or an alias of either."""
    folder = Path(value or os.getenv("VIDEOEDITOR_INCOMING") or root.parent / "VideoInbox")
    if not folder.is_absolute() or folder.drive.startswith("\\\\") or ".." in folder.parts:
        raise PublicProblem("Choose an absolute local video inbox path.")
    if any(p.is_symlink() or p.is_junction() for p in (folder, *folder.parents)):
        raise PublicProblem("Choose a video inbox without links or junctions.")
    resolved = folder.resolve()
    protected = (
        root,
        shared.music_root(root),
        *(
            shared.PROJECT / name
            for name in ("data", "Music", "exports", "OriginalSound", "immich")
        ),
    )
    if resolved != folder or any(
        resolved.is_relative_to(p) or p.is_relative_to(resolved) for p in protected
    ):
        raise PublicProblem("Choose a separate video inbox outside editor and library folders.")
    if folder.exists() and not folder.is_dir():
        raise PublicProblem("Select a folder for incoming videos.")
    return folder


def video_settings(root: Path) -> VideoInbox:
    with database(root) as db:
        row = db.execute("SELECT value FROM video_settings WHERE id=1").fetchone()
    if row:
        return VideoInbox.model_validate_json(row["value"])
    return VideoInbox(folder=None, automatic=True)


def configure_video(root: Path, value: VideoInbox) -> VideoInbox:
    folder = video_folder(root, value.folder)
    folder.mkdir(parents=True, exist_ok=True)
    with database(root) as db:
        db.execute("INSERT OR REPLACE INTO video_settings VALUES(1,?)", (value.model_dump_json(),))
    return value


def video_files(folder: Path) -> Iterator[Path]:
    """Ignore temporary names and refuse to descend into junctions or editor outputs."""
    for directory, subdirs, names in os.walk(folder, onerror=video_walk_error):
        parent = Path(directory)
        subdirs[:] = sorted(
            name
            for name in subdirs
            if not name.startswith(".")
            and name.casefold()
            not in {"exports", "originalsound", "previews", "incoming", "transfers"}
            and not (parent / name).is_symlink()
            and not (parent / name).is_junction()
        )
        for name in sorted(names):
            path = parent / name
            if (
                name.casefold().startswith((".", "~", "videoeditor-"))
                or path.suffix.lower() not in SUFFIXES["video"]
                or path.stem.casefold().endswith((".part", ".partial", ".tmp", ".crdownload"))
            ):
                continue
            info = path.lstat()
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_size
                and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            ):
                yield path


def video_walk_error(error: OSError) -> None:
    raise PublicProblem("Cannot list the video inbox. Check folder access.") from error


def copy_video(root: Path, path: Path, version: str) -> InputFile:
    """Keep a read share across copy and rehash, even for writers preserving timestamps."""
    with media.checked_media(path) as source:
        info = os.fstat(source.fileno())
        with reserve_video_space(root, info.st_size):
            upload = media.stage(root, path.name, iter(partial(source.read, 1024 * 1024), b""))
        accepted = False
        try:
            source.seek(0)
            if (
                upload.identity.st_size != info.st_size
                or hashlib.file_digest(source, "sha256").hexdigest() != upload.digest
                or revision(path) != version
                or not os.path.samestat(info, path.lstat())
            ):
                raise PublicProblem(
                    "Video changed during copy. Finish the transfer and scan again."
                )
            accepted = True
            return upload
        finally:
            if not accepted:
                discard_upload(upload)


def revisit(root: Path, pool: ThreadPoolExecutor, row: sqlite3.Row, job: Job) -> Job | None:
    """Verify changed cache files once, without hashing a whole library every four seconds."""
    if job.status != "done":
        return None
    path, clip = get_clip(root, job.results[0])
    if not footage.current_analysis(clip):
        return jobs.ensure_current(root, pool, job)
    preview = footage.preview_path(root, clip)
    if not preview.exists():
        return jobs.ensure_current(root, pool, job)
    stamp = f"{revision(path)}-{revision(preview)}-{clip.analysis.preview_sha256}"
    if row["verified"] != stamp:
        current = jobs.ensure_current(root, pool, job)
        if current.status != "done":
            return current
        with database(root) as db:
            db.execute(
                "UPDATE video_inputs SET verified=? WHERE file=? AND revision=?",
                (stamp, row["file"], row["revision"]),
            )
    return None


def scan_video(root: Path, pool: ThreadPoolExecutor) -> list[Job]:
    """Require two observations separated by a quiet interval before copying any bytes."""
    folder = video_folder(root, video_settings(root).folder)
    if not folder.exists():
        folder.mkdir(parents=True, exist_ok=True)
    queued: list[Job] = []
    with media.staging_directory(folder):
        for path in video_files(folder):
            try:
                version = revision(path)
                with database(root) as db:
                    row = db.execute(
                        "SELECT * FROM video_inputs WHERE file=?", (str(path),)
                    ).fetchone()
                    if not row or row["revision"] != version:
                        db.execute(
                            "INSERT OR REPLACE INTO video_inputs(file,revision,observed) VALUES(?,?,?)",
                            (str(path), version, time()),
                        )
                        continue
                    if (
                        row["excluded"]
                        or time() - max(row["observed"], path.stat().st_mtime) < SETTLE_SECONDS
                    ):
                        continue
                previous = get_job(root, row["job_id"]) if row["job_id"] else None
                # A stable observation can outlive a failed remote restoration of its bytes.
                if previous and not jobs.can_resume_locally(previous):
                    refreshed = revisit(root, pool, row, previous)
                    if refreshed:
                        queued.append(refreshed)
                    continue
                upload = copy_video(root, path, version)
                try:
                    job = jobs.queue_video(root, pool, upload, "inbox")
                except EditorOutput:
                    with database(root) as db:
                        db.execute(
                            "UPDATE video_inputs SET excluded=1 WHERE file=? AND revision=?",
                            (str(path), version),
                        )
                    logger.warning("editor_output_skipped")
                    continue
                with database(root) as db:
                    db.execute(
                        "UPDATE video_inputs SET job_id=? WHERE file=? AND revision=?",
                        (job.id, str(path), version),
                    )
                queued.append(job)
            except (FileNotFoundError, PermissionError) as exc:
                logger.warning("video_inbox_busy", extra={"reason": type(exc).__name__})
            except (Missing, PublicProblem) as exc:
                logger.warning("video_inbox_unavailable", extra={"reason": type(exc).__name__})
    return queued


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
