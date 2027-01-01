"""Each read or transaction owns its connection. Media and the database share one data root."""

import hashlib
import logging
import os
import sqlite3
import stat
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from shutil import disk_usage
from typing import Literal

from filelock import FileLock, Timeout
from pydantic import ValidationError

from . import media, shared
from .models import (
    AudioAnalysis,
    Clip,
    Edit,
    GymReceipt,
    Job,
    Missing,
    Preferences,
    Problem,
    PublicProblem,
    Song,
    SystemSettings,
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
CREATE TABLE IF NOT EXISTS media_work (
    job_id TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS video_inputs (
    file TEXT PRIMARY KEY, revision TEXT NOT NULL, observed REAL NOT NULL,
    job_id TEXT, excluded INTEGER NOT NULL DEFAULT 0, verified TEXT
);
CREATE TABLE IF NOT EXISTS video_settings (
    id INTEGER PRIMARY KEY CHECK (id=1), value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS video_content (
    checksum TEXT PRIMARY KEY, digest TEXT UNIQUE, job_id TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS render_publications (
    filename TEXT PRIMARY KEY, staged TEXT NOT NULL, digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS video_outputs (
    digest TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS pending_previews (
    clip_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS excluded_assets (
    server TEXT NOT NULL, asset_id TEXT NOT NULL, checksum TEXT NOT NULL,
    PRIMARY KEY(server,asset_id,checksum)
);
CREATE INDEX IF NOT EXISTS excluded_checksum ON excluded_assets(checksum);
CREATE TABLE IF NOT EXISTS partial_downloads (
    name TEXT PRIMARY KEY, identity TEXT NOT NULL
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


def remember_preview(db: sqlite3.Connection, path: Path) -> str:
    """Reserve a preview's bytes before publication, independently of the clip transaction."""
    with media.checked_media(path) as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    db.execute("INSERT OR IGNORE INTO video_outputs VALUES(?)", (digest,))
    return digest


def remember_legacy_preview(db: sqlite3.Connection, root: Path, key: str) -> None:
    path = shared.below(root / "previews", f"{key}.mp4")
    if path.is_file():
        remember_preview(db, path)
        db.execute("DELETE FROM pending_previews WHERE clip_id=?", (key,))


def index_pending_previews(db: sqlite3.Connection, root: Path) -> None:
    """Only retry previews that could not be fingerprinted at startup."""
    for legacy in db.execute("SELECT clip_id FROM pending_previews").fetchall():
        try:
            remember_legacy_preview(db, root, legacy["clip_id"])
        except (OSError, Problem) as exc:
            logging.getLogger(__name__).warning(
                "legacy_preview_unavailable", extra={"reason": type(exc).__name__}
            )


def fill_capture(db: sqlite3.Connection, digest: str | None) -> None:
    """Fill missing camera fields from a verified copy. A stored null is an explicit ungrouping."""
    db.execute(
        """WITH originals AS (
             SELECT digest,path,json_extract(metadata,'$.fileCreatedAt') AS captured,
                    json_extract(metadata,'$.localDateTime') AS local_time,
                    row_number() OVER (PARTITION BY digest ORDER BY updated DESC,asset_id) AS priority
             FROM immich_originals WHERE (:digest IS NULL OR digest=:digest)
               AND json_valid(metadata)
               AND json_type(metadata,'$.fileCreatedAt')='text'
               AND julianday(json_extract(metadata,'$.fileCreatedAt')) IS NOT NULL
           )
           UPDATE clips SET report=json_set(report,
             '$.source',CASE WHEN COALESCE(json_extract(report,'$.source'),'legacy')='legacy'
               THEN 'immich' ELSE json_extract(report,'$.source') END,
             '$.captured_at',COALESCE(json_extract(report,'$.captured_at'),captured),
             '$.session',CASE WHEN json_type(report,'$.session') IS NULL
              THEN substr(CASE WHEN julianday(local_time) IS NOT NULL THEN local_time ELSE captured END,1,10)
              ELSE json_extract(report,'$.session') END)
           FROM originals WHERE priority=1 AND digest=clips.id
             AND replace(originals.path,char(92),'/')=replace(clips.path,char(92),'/')
             AND (COALESCE(json_extract(report,'$.source'),'legacy')='legacy'
               OR json_extract(report,'$.captured_at') IS NULL OR json_type(report,'$.session') IS NULL)""",
        {"digest": digest},
    )


def initialize(root: Path) -> None:
    prepare_storage(root)
    with database(root) as db:
        db.execute(
            """INSERT OR IGNORE INTO pending_previews SELECT id FROM clips
               WHERE json_extract(report,'$.analysis.preview_sha256') IS NULL"""
        )
        index_pending_previews(db, root)
        db.execute(
            """INSERT OR IGNORE INTO video_outputs SELECT json_extract(report,'$.analysis.preview_sha256')
               FROM clips WHERE json_extract(report,'$.analysis.preview_sha256') IS NOT NULL"""
        )
        fill_capture(db, None)
        db.execute(
            """UPDATE jobs SET record=json_set(record,'$.kind',direction,'$.attempt',attempts,
                 '$.retryable',json(CASE WHEN json_extract(record,'$.status')='error' THEN 'true' ELSE 'false' END))
               FROM immich_transfers WHERE job_id=jobs.id
                 AND COALESCE(json_extract(record,'$.kind'),'legacy')='legacy'"""
        )
        db.execute(
            """INSERT OR IGNORE INTO excluded_assets
               SELECT t.server,r.value,COALESCE(o.checksum,'') FROM immich_transfers t
               JOIN jobs j ON j.id=t.job_id JOIN json_each(j.record,'$.results') r
               LEFT JOIN immich_originals o ON o.server=t.server AND o.asset_id=r.value
               WHERE t.direction='return'"""
        )
        db.execute(
            """INSERT OR IGNORE INTO video_content
               SELECT o.checksum,o.digest,t.job_id FROM immich_transfers t
               JOIN immich_originals o ON o.server=t.server AND t.resource=o.asset_id
               WHERE t.direction='import' ORDER BY t.created"""
        )
        db.execute(
            """UPDATE jobs SET record=json_set(record, '$.status', 'error',
               '$.message', 'Interrupted by a restart. Please retry.')
               WHERE json_extract(record,'$.status') IN ('queued','running')
               AND id NOT IN (SELECT job_id FROM immich_transfers)
               AND id NOT IN (SELECT job_id FROM media_work)"""
        )


def system_settings(root: Path) -> SystemSettings:
    path = root / "system-settings.json"
    if not path.exists():
        return SystemSettings(
            concurrency=1, encoder="auto", resolution="1080p", background=True, reserve_gb=5
        )
    return SystemSettings.model_validate_json(path.read_bytes())


def require_space(root: Path, size: int) -> None:
    if disk_usage(root).free < size + (system_settings(root).reserve_gb << 30):
        raise PublicProblem(
            "Insufficient space. Free storage or adjust the disk reserve and retry."
        )


@contextmanager
def reserve_video_space(root: Path, size: int) -> Iterator[None]:
    """Serialize original staging from the free-space check until the final write is flushed."""
    with media.staging_directory(root) as folder:
        lock = folder / "video-staging.lock"
        try:
            info = lock.lstat()
        except FileNotFoundError:
            info = None
        if info and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise PublicProblem("Check the video staging lock. It must be a separate regular file.")
        try:
            with FileLock(lock, timeout=90, preserve_lock_file=True):
                require_space(root, size)
                yield
        except Timeout as exc:
            raise PublicProblem("Another video is still copying. Wait for it and retry.") from exc


class EditorOutput(PublicProblem):
    """A renamed export or a previous return is never new training footage."""


@contextmanager
def source_transaction(root: Path, checksum: str, digest: str) -> Iterator[sqlite3.Connection]:
    """Keep newly recovered output identities even if admission of this input rolls back."""
    with database(root) as db:
        with db:
            index_pending_previews(db, root)
        db.execute("BEGIN IMMEDIATE")
        check_source(root, db, checksum, digest)
        yield db


def check_source(root: Path, db: sqlite3.Connection, checksum: str, digest: str) -> None:
    # Read-only preflights run before decoding or downloading, outside source_transaction.
    if not db.in_transaction:
        with db:
            index_pending_previews(db, root)
    returned = db.execute(
        """SELECT 1 FROM excluded_assets WHERE checksum=? UNION ALL
           SELECT 1 FROM video_outputs WHERE digest=? UNION ALL
           SELECT 1 FROM clips WHERE json_extract(report,'$.analysis.preview_sha256')=? UNION ALL
           SELECT 1 FROM edits WHERE json_extract(record,'$.sha256')=?
           OR json_extract(record,'$.original_sha256')=? LIMIT 1""",
        (checksum, digest, digest, digest, digest),
    ).fetchone()
    if returned:
        raise EditorOutput("An editor output cannot be imported as training footage.")
    # The standalone renderer publishes receipts without opening the studio database.
    for pattern in ("gym-worker/*/receipt.json", "exports/Gym/*/*/verified.json"):
        for receipt in root.glob(pattern):
            with media.checked_media(receipt) as source:
                try:
                    outputs = GymReceipt.model_validate_json(source.read())
                except ValidationError as exc:
                    raise PublicProblem(
                        "Invalid gym preview receipt. Check the gym exports."
                    ) from exc
            if digest in outputs.digests:
                raise EditorOutput("A gym preview cannot be imported as training footage.")


def preferences(root: Path) -> Preferences:
    with database(root) as db:
        raw = db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
    return Preferences.model_validate_json(raw["value"])


def save_preferences(root: Path, value: Preferences) -> Preferences:
    # Older clients omit these fields. An explicit empty list still clears the selection.
    omitted = {"favorites", "languages"} - value.model_fields_set
    with database(root) as db:
        if omitted:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM preferences WHERE id=1").fetchone()
            previous = Preferences.model_validate_json(row["value"])
            value = value.model_copy(update=previous.model_dump(include=omitted))
        db.execute("UPDATE preferences SET value=? WHERE id=1", (value.model_dump_json(),))
    return value


@lru_cache(maxsize=512)
def recording_digest(path: Path, revision: tuple[int, int, int, int, int]) -> str:
    """Hash once per file revision so catalog searches don't reread all the recordings."""
    with media.checked_media(path) as stream:
        digest = media.checked_digest(path, stream)
        if media.file_revision(stream) != revision:
            raise PublicProblem("The recording changed while checking it. Rescan the library.")
        return digest


def audio_digest(path: Path) -> str:
    with media.checked_media(path) as stream:
        return recording_digest(path, media.file_revision(stream))


def verified_music_file(path: Path, digest: str) -> bool:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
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


def original_recording(root: Path, song_id: str) -> sqlite3.Row:
    """Read the original's location, display name and trusted digest in one snapshot."""
    with database(root) as db:
        row: sqlite3.Row | None = db.execute(
            "SELECT path,analysis,digest,name FROM local_music WHERE song_id=?",
            (song_id,),
        ).fetchone()
    if row and (root / row["path"]).parent != root / "audio":
        raise PublicProblem("Unexpected recording location. Check the library.")
    if not row or not (root / row["path"]).is_file():
        raise Missing("No local audio. Import a permitted copy or use social export.")
    return row


def original_audio(root: Path, song_id: str) -> tuple[Path, AudioAnalysis]:
    row = original_recording(root, song_id)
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
        write_clip(db, root, clip, path)


def write_clip(db: sqlite3.Connection, root: Path, clip: Clip, path: Path) -> None:
    """Keep prior proxy identities excluded when refreshing the camera analysis."""
    # An inferred UTC day stays provisional until verified camera time or a manual choice arrives.
    report = clip.model_dump_json(
        exclude=set() if "session" in clip.model_fields_set else {"session"}
    )
    db.execute(
        """INSERT INTO clips VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET
           path=excluded.path, report=json_set(CASE WHEN json_type(clips.report,'$.session') IS NULL
           THEN excluded.report ELSE json_set(excluded.report,'$.session',
           json_extract(clips.report,'$.session')) END,
           '$.captured_at',COALESCE(json_extract(clips.report,'$.captured_at'),
           json_extract(excluded.report,'$.captured_at')))""",
        (clip.id, str(path.relative_to(root)), report),
    )
    if clip.analysis.preview_sha256:
        db.execute("INSERT OR IGNORE INTO video_outputs VALUES(?)", (clip.analysis.preview_sha256,))


def assign_session(root: Path, clip_id: str, session: str | None) -> Clip:
    with database(root) as db:
        row = db.execute(
            "UPDATE clips SET report=json_set(report,'$.session',?) WHERE id=? RETURNING report",
            (session, clip_id),
        ).fetchone()
        if row is None:
            raise Missing("Clip not found.")
        return Clip.model_validate_json(row["report"])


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
        rows = db.execute(
            """SELECT report FROM clips ORDER BY julianday(COALESCE(
               json_extract(report,'$.captured_at'),json_extract(report,'$.created'))) DESC,
               rowid DESC"""
        ).fetchall()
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


def list_jobs(root: Path) -> list[Job]:
    with database(root) as db:
        rows = db.execute("SELECT record FROM jobs ORDER BY rowid DESC").fetchall()
    return [Job.model_validate_json(row["record"]) for row in rows]


def save_job(root: Path, job: Job) -> Job:
    with database(root) as db:
        db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
        db.execute("UPDATE immich_transfers SET updated=? WHERE job_id=?", (now(), job.id))
    return job


class Cancelled(Problem):
    """A cooperative checkpoint observed a cancelled or superseded attempt."""


def checkpoint(root: Path, job: Job, amount: float, message: str) -> None:
    """The stop decision and progress write are linearized against retry and cancel."""
    with database(root) as db:
        changed = db.execute(
            """UPDATE jobs SET record=json_set(record,'$.status','running',
               '$.progress',?,'$.message',?,'$.cancelable',json(?)) WHERE id=?
               AND COALESCE(json_extract(record,'$.attempt'),1)=?
               AND json_extract(record,'$.status') IN ('queued','running')""",
            (
                amount,
                message,
                "true" if job.cancelable and job.kind != "return" and amount < 1 else "false",
                job.id,
                job.attempt,
            ),
        )
        if not changed.rowcount:
            raise Cancelled("This job was cancelled.")
        db.execute("UPDATE immich_transfers SET updated=? WHERE job_id=?", (now(), job.id))


def update_progress(root: Path, job_id: str, amount: float, message: str) -> None:
    checkpoint(root, get_job(root, job_id), amount, message)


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
