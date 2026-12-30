"""Each read or transaction owns its connection. Media and the database share one data root."""

import hashlib
import os
import sqlite3
import stat
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal

from . import shared
from .models import (
    AudioAnalysis,
    Clip,
    Edit,
    Job,
    Missing,
    Preferences,
    Problem,
    PublicProblem,
    Song,
)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS listings (
    source TEXT NOT NULL,
    song_id TEXT NOT NULL,
    entry TEXT NOT NULL,
    updated TEXT NOT NULL,
    PRIMARY KEY(source, song_id)
);
CREATE INDEX IF NOT EXISTS by_song ON listings(song_id);
CREATE TABLE IF NOT EXISTS refreshes (
    source TEXT PRIMARY KEY,
    refreshed TEXT,
    attempted TEXT NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS local_music (
    song_id TEXT PRIMARY KEY,
    digest TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    fingerprint BLOB NOT NULL,
    tags TEXT NOT NULL,
    analysis TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_receipts (
    digest TEXT PRIMARY KEY, origin TEXT NOT NULL, downloaded TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_inputs (
    file TEXT PRIMARY KEY, revision TEXT NOT NULL, state TEXT NOT NULL,
    digest TEXT, message TEXT, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_publications (
    digest TEXT PRIMARY KEY, preferred TEXT, revision TEXT, publication TEXT,
    state TEXT NOT NULL, message TEXT, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_metadata (
    identity TEXT PRIMARY KEY, result TEXT, checked TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_retired (
    file TEXT PRIMARY KEY, sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS music_scans (
    id INTEGER PRIMARY KEY CHECK (id=1), updated TEXT, message TEXT, beets_revision TEXT
);
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY CHECK (id=1), value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY, path TEXT NOT NULL, report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS edits (
    id TEXT PRIMARY KEY, clip_id TEXT NOT NULL, song_id TEXT, record TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_usage ON edits(song_id, created);
CREATE TABLE IF NOT EXISTS suggestions (
    clip_id TEXT NOT NULL, song_id TEXT NOT NULL, presented TEXT NOT NULL,
    PRIMARY KEY (clip_id, song_id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS immich_transfers (
    job_id TEXT PRIMARY KEY,
    server TEXT NOT NULL,
    album_id TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('import','return')),
    resource TEXT NOT NULL, name TEXT NOT NULL, attempts INTEGER NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL,
    UNIQUE(server,album_id,direction,resource)
);
CREATE TABLE IF NOT EXISTS immich_originals (
    server TEXT NOT NULL, asset_id TEXT NOT NULL, checksum TEXT NOT NULL,
    digest TEXT NOT NULL, path TEXT NOT NULL, metadata TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY(server,asset_id)
);
CREATE INDEX IF NOT EXISTS by_immich_checksum ON immich_originals(server,checksum);
CREATE TABLE IF NOT EXISTS immich_scans (
    album_id TEXT PRIMARY KEY, checked TEXT NOT NULL, error TEXT, found INTEGER
);
"""


def editor_root() -> Path:
    """Never allow an editor configuration to target the managed Immich library."""
    root = Path(os.getenv("VIDEOEDITOR_DATA", "data")).resolve()
    data = Path(__file__).resolve().parents[1] / "data"
    if any(root.is_relative_to((data / name).resolve()) for name in ("immich", "immich-studio")):
        raise Problem("Choose VIDEOEDITOR_DATA outside the managed Immich storage folders.")
    return root


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def song_key(song: Song) -> str:
    identity = normalized(song.artist or "") + "\n" + normalized(song.title)
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


@contextmanager
def database(root: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(root / "studio.sqlite3", timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def prepare_storage(root: Path) -> None:
    """Create storage without touching jobs owned by a running studio."""
    for directory in ("audio", "video", "previews", "exports", "models", "incoming", "transfers"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    with database(root) as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT OR IGNORE INTO preferences VALUES(1, ?)",
            (
                Preferences(
                    artists=(), genres=(), blocked=(), popularity_weight=0.7
                ).model_dump_json(),
            ),
        )


def initialize(root: Path) -> None:
    prepare_storage(root)
    with database(root) as db:
        db.execute(
            """UPDATE jobs SET record=json_set(record, '$.status', 'error',
               '$.message', 'Interrupted by a restart. Please retry.')
               WHERE json_extract(record,'$.status') IN ('queued','running')
               AND id NOT IN (SELECT job_id FROM immich_transfers)"""
        )


def preferences(root: Path) -> Preferences:
    with database(root) as db:
        raw = db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
    return Preferences.model_validate_json(raw["value"])


def save_preferences(root: Path, value: Preferences) -> Preferences:
    with database(root) as db:
        db.execute("UPDATE preferences SET value=? WHERE id=1", (value.model_dump_json(),))
    return value


@lru_cache(maxsize=512)
def recording_digest(path: Path, revision: tuple[int, int, int, int]) -> str:
    """Hash once per file revision so catalog searches don't reread all the recordings."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def audio_digest(path: Path) -> str:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise PublicProblem("Expected a regular audio file.")
    return recording_digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def verified_music_file(path: Path, digest: str) -> bool:
    try:
        return audio_digest(path) == digest
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PublicProblem(
            "Could not read the recording. Check the file and permissions."
        ) from exc


def verified_copy(root: Path, file: str, sha256: str) -> Path | None:
    """An indexed path alone does not establish that the organized song is playable."""
    path = shared.below(shared.library(root), file)
    return path if verified_music_file(path, sha256) else None


def original_audio(root: Path, song_id: str) -> tuple[Path, AudioAnalysis]:
    with database(root) as db:
        row = db.execute(
            "SELECT path,analysis,digest FROM local_music WHERE song_id=?",
            (song_id,),
        ).fetchone()
    if not row or not (root / row["path"]).is_file():
        raise Missing("No local audio. Import a permitted copy or use social export.")
    if not verified_music_file(root / row["path"], row["digest"]):
        raise PublicProblem("The original recording has changed. Restore it or use social export.")
    return root / row["path"], AudioAnalysis.model_validate_json(row["analysis"])


def published(root: Path, song_id: str) -> shared.Publication | None:
    with database(root) as db:
        row = db.execute(
            """SELECT p.publication FROM local_music m JOIN music_publications p
               ON p.digest=m.digest WHERE m.song_id=?""",
            (song_id,),
        ).fetchone()
    if not row or not row["publication"]:
        return None
    return shared.Publication.model_validate_json(row["publication"])


def get_audio(root: Path, song_id: str) -> tuple[Path, AudioAnalysis]:
    """Keep the source available while processing. Published mixes use the same file as Navidrome."""
    path, analysis = original_audio(root, song_id)
    copy = published(root, song_id)
    if not copy:
        return path, analysis
    tagged = verified_copy(root, copy.file, copy.sha256)
    if tagged is None:
        raise PublicProblem(
            "The organized music file changed or is missing. Scan the music library again."
        )
    return tagged, copy.analysis or analysis


def save_clip(root: Path, clip: Clip, path: Path) -> None:
    with database(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO clips VALUES(?,?,?)",
            (clip.id, str(path.relative_to(root)), clip.model_dump_json()),
        )


def find_clip(root: Path, clip_id: str) -> tuple[Path, Clip] | None:
    with database(root) as db:
        row = db.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
    if row is None:
        return None
    return root / row["path"], Clip.model_validate_json(row["report"])


def get_clip(root: Path, clip_id: str) -> tuple[Path, Clip]:
    cached = find_clip(root, clip_id)
    if not cached or not cached[0].is_file():
        raise Missing("Clip missing. Import the original video again.")
    return cached


def clips(root: Path) -> list[Clip]:
    with database(root) as db:
        rows = db.execute("SELECT report FROM clips ORDER BY rowid DESC").fetchall()
    return [Clip.model_validate_json(row["report"]) for row in rows]


def edits(root: Path) -> list[Edit]:
    with database(root) as db:
        rows = db.execute("SELECT record FROM edits ORDER BY rowid DESC").fetchall()
    return [Edit.model_validate_json(row["record"]) for row in rows]


def get_edit(root: Path, edit_id: str) -> Edit:
    with database(root) as db:
        row = db.execute("SELECT record FROM edits WHERE id=?", (edit_id,)).fetchone()
    if row is None:
        raise Missing("Export not found.")
    return Edit.model_validate_json(row["record"])


def get_job(root: Path, job_id: str) -> Job:
    with database(root) as db:
        row = db.execute("SELECT record FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise Missing("Job not found.")
    return Job.model_validate_json(row["record"])


def save_job(root: Path, job: Job) -> Job:
    with database(root) as db:
        db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
        db.execute("UPDATE immich_transfers SET updated=? WHERE job_id=?", (now(), job.id))
    return job


def update_progress(root: Path, job_id: str, amount: float, message: str) -> None:
    save_job(root, Job(id=job_id, status="running", progress=amount, message=message))


type Media = Literal["audio", "video"]
SUFFIXES: dict[Media, frozenset[str]] = {
    "audio": frozenset({".mp3", ".flac", ".m4a", ".wav", ".aac"}),
    "video": frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}),
}


def check_extension(name: str, media: Media) -> str:
    extension = Path(name).suffix.lower()
    if extension not in SUFFIXES[media]:
        supported = ", ".join(sorted(SUFFIXES[media]))
        raise PublicProblem(f"Unsupported {media} file. Choose one of {supported}.")
    return extension
