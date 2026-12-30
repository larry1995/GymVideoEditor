"""SQLite-backed Immich imports and explicit deliveries. One work ID survives retries and restarts."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple
from uuid import UUID, uuid4

from keyring.errors import KeyringError
from pydantic import ValidationError

from . import immich
from .footage import analyze_clip
from .immich_media import LocalCopy, add_to_album, download, fingerprints, upload_file
from .jobs import diagnostic, submit_job
from .models import Job, Key, Missing, Problem, PublicProblem, Record
from .pose import Progress
from .storage import database, find_clip, get_edit, now, save_clip

logger = logging.getLogger(__name__)
type Direction = Literal["import", "return"]
SCAN_SECONDS = 60


class Target(Record):
    server: str
    album_id: str
    direction: Direction
    resource: str
    name: str


class Transfer(Target):
    job: Job
    attempts: int
    updated: str


class Overview(Record):
    automatic: bool
    scanned: str | None
    found: int | None
    error: str | None
    items: list[Transfer]


class Verification(Record):
    filename: str
    size_bytes: int
    created: str
    camera: str | None
    sha256: str


class Reservation(NamedTuple):
    job: Job
    created: bool


class ImportState(NamedTuple):
    job: Job
    checksum: str | None
    path: str | None
    clip_id: str | None


def enabled() -> bool:
    return os.getenv("VIDEOEDITOR_IMMICH_SYNC", "on") != "off"


def original_copy(
    root: Path, client: immich.Session, asset: immich.Original, progress: Progress
) -> LocalCopy:
    """Retain the original and its API metadata even if downstream analysis fails."""
    with database(root) as db:
        row = db.execute(
            "SELECT digest,path FROM immich_originals WHERE server=? AND checksum=? LIMIT 1",
            (client.base, asset.checksum),
        ).fetchone()
    previous = root / row["path"] if row else None
    if previous and previous.is_file():
        hashes = fingerprints(previous)
        if hashes.checksum != asset.checksum or hashes.digest != row["digest"]:
            raise PublicProblem("A local original changed. Check the editor library.")
        local = LocalCopy(previous, hashes.digest)
    else:
        local = download(root, client, asset, progress)
    with database(root) as db:
        db.execute(
            """INSERT OR REPLACE INTO immich_originals
            (server,asset_id,checksum,digest,path,metadata,updated) VALUES(?,?,?,?,?,?,?)""",
            (
                client.base,
                str(asset.id),
                asset.checksum,
                local.digest,
                str(local.path.relative_to(root)),
                asset.model_dump_json(exclude_unset=True),
                now(),
            ),
        )
    return local


def verify_original(root: Path, asset_id: UUID) -> Verification:
    """Rehash the retained bytes and compare both the live Immich and saved editor identities."""
    client = immich.connect(root)
    with database(root) as db:
        row = db.execute(
            """SELECT path,checksum,digest FROM immich_originals
               WHERE server=? AND asset_id=?""",
            (client.base, str(asset_id)),
        ).fetchone()
    if not row:
        raise Missing("Import this video before checking its original.")
    path = root / row["path"]
    if not path.is_file():
        raise Missing("The editor copy is missing. Sync Gym_Raw or import the video again.")
    asset = immich.inspect_original(client, asset_id)
    if asset.checksum != row["checksum"]:
        raise PublicProblem("The Immich original changed. Sync or import the video again.")
    hashes = fingerprints(path)
    if hashes.checksum != asset.checksum or hashes.digest != row["digest"]:
        raise PublicProblem("Local media failed verification. Keep the Immich original.")
    exif = asset.exifInfo
    return Verification(
        filename=asset.originalFileName,
        size_bytes=path.stat().st_size,
        created=asset.fileCreatedAt,
        camera=(exif.model or exif.make) if exif else None,
        sha256=hashes.digest,
    )


def import_video(
    root: Path, client: immich.Session, asset_id: UUID, progress: Progress
) -> list[str]:
    asset = immich.inspect_original(client, asset_id)
    local = original_copy(root, client, asset, progress)
    clip = find_clip(root, local.digest)
    preview = root / "previews" / f"{local.digest}.mp4"
    if clip and clip[0].is_file() and preview.is_file():
        return [local.digest]

    def report(value: float, label: str) -> None:
        progress(0.4 + 0.59 * value, label)

    analysis = analyze_clip(root, local.path, local.digest, asset.originalFileName, report)
    save_clip(root, analysis, local.path)
    return [local.digest]


def deliver_video(
    root: Path, client: immich.Session, target: Target, bound: immich.Albums, progress: Progress
) -> list[str]:
    edit = get_edit(root, target.resource)
    progress(0.15, "Checking the finished video in Immich")
    asset_id = upload_file(root, client, bound, edit)
    progress(0.9, "Adding verified video to Gym_Edited")
    add_to_album(root, client, bound, asset_id)
    return [str(asset_id)]


def run_transfer(root: Path, target: Target, progress: Progress) -> list[str]:
    progress(0.01, "Verifying Immich connection")
    client = immich.connect(root)
    if client.base != target.server:
        raise PublicProblem(
            "The connected Immich server has changed. Reconnect the original server."
        )
    if target.direction == "import" and not target.album_id:
        return import_video(root, client, UUID(target.resource), progress)
    bound = immich.checked_albums(root, client)
    expected = bound.raw if target.direction == "import" else bound.edited
    if target.album_id != str(expected):
        raise PublicProblem(
            "Training albums changed since this transfer was queued. Recheck the connection."
        )
    if target.direction == "import":
        return import_video(root, client, UUID(target.resource), progress)
    return deliver_video(root, client, target, bound, progress)


def reserve(root: Path, target: Target) -> Reservation:
    """Claim a transfer and create its visible job together. A repeat request is idempotent."""
    stamp = now()
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            """SELECT j.record FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
               WHERE server=? AND album_id=? AND direction=? AND resource=?""",
            (target.server, target.album_id, target.direction, target.resource),
        ).fetchone()
        if previous:
            return Reservation(Job.model_validate_json(previous["record"]), False)
        job = Job(id=uuid4().hex, status="queued", progress=0, message="Queued for Immich")
        db.execute("INSERT INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
        db.execute(
            """INSERT INTO immich_transfers
            (job_id,server,album_id,direction,resource,name,attempts,created,updated)
            VALUES(?,?,?,?,?,?,1,?,?)""",
            (
                job.id,
                target.server,
                target.album_id,
                target.direction,
                target.resource,
                target.name,
                stamp,
                stamp,
            ),
        )
    return Reservation(job, True)


def queue(root: Path, pool: ThreadPoolExecutor, target: Target) -> Job:
    job, created = reserve(root, target)
    if not created:
        return job
    return submit_job(root, pool, job, partial(run_transfer, root, target))


def resubmit(
    root: Path, pool: ThreadPoolExecutor, job_id: Key, expected: Literal["error", "done"]
) -> Job:
    """Check the previous state inside the same transaction that reclaims a job."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT t.server,t.album_id,t.direction,t.resource,t.name,j.record
                 FROM immich_transfers t JOIN jobs j ON j.id=t.job_id WHERE t.job_id=?""",
            (job_id,),
        ).fetchone()
        if not row:
            raise Missing("Immich transfer not found.")
        job = Job.model_validate_json(row["record"])
        if job.status != expected:
            return job
        target = Target(**{k: row[k] for k in Target.model_fields})
        pending = Job(id=job.id, status="queued", progress=0, message="Resuming Immich transfer")
        db.execute("UPDATE jobs SET record=? WHERE id=?", (pending.model_dump_json(), job.id))
        db.execute(
            "UPDATE immich_transfers SET attempts=attempts+1,updated=? WHERE job_id=?",
            (now(), job.id),
        )
    return submit_job(root, pool, pending, partial(run_transfer, root, target))


def recover(root: Path, pool: ThreadPoolExecutor) -> None:
    """Requeue interrupted work once during service startup before accepting new requests."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        interrupted = db.execute("""SELECT t.*,j.record FROM immich_transfers t
             JOIN jobs j ON j.id=t.job_id WHERE json_extract(j.record,'$.status')
             IN ('running','queued') ORDER BY t.created""").fetchall()
        db.executemany(
            "UPDATE immich_transfers SET attempts=attempts+1,updated=? WHERE job_id=?",
            [(now(), row["job_id"]) for row in interrupted],
        )
    for row in interrupted:
        target = Target(**{k: row[k] for k in Target.model_fields})
        job = Job.model_validate_json(row["record"])
        submit_job(root, pool, job, partial(run_transfer, root, target))


def import_history(root: Path, server: str, album_id: str) -> dict[str, ImportState]:
    """Read one snapshot per scan. Existing imports need no per-asset write transaction."""
    with database(root) as db:
        rows = db.execute(
            """SELECT t.resource, j.record, o.checksum, o.path, c.id AS clip_id
               FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
               LEFT JOIN immich_originals o ON o.server=t.server AND o.asset_id=t.resource
               LEFT JOIN clips c ON c.id=o.digest AND c.path=o.path
               WHERE t.server=? AND t.album_id=? AND t.direction='import'""",
            (server, album_id),
        ).fetchall()
    return {
        row["resource"]: ImportState(
            Job.model_validate_json(row["record"]), row["checksum"], row["path"], row["clip_id"]
        )
        for row in rows
    }


def ensure_import(
    root: Path,
    pool: ThreadPoolExecutor,
    server: str,
    album_id: str,
    asset: immich.AlbumItem,
    history: dict[str, ImportState],
) -> Job:
    previous = history.get(str(asset.id))
    if previous:
        if previous.job.status != "done":
            return previous.job
        if (
            previous.checksum == asset.checksum
            and previous.path
            and previous.clip_id
            and (root / previous.path).is_file()
            and (root / "previews" / f"{previous.clip_id}.mp4").is_file()
        ):
            return previous.job
        return resubmit(root, pool, previous.job.id, "done")
    return queue(
        root,
        pool,
        Target(
            server=server,
            album_id=album_id,
            direction="import",
            resource=str(asset.id),
            name=asset.originalFileName,
        ),
    )


def queue_import(root: Path, pool: ThreadPoolExecutor, asset_id: UUID) -> Job:
    client = immich.connect(root)
    asset = immich.inspect_original(client, asset_id)
    bound = immich.status(root).albums
    album_id = str(bound.raw) if bound else ""
    history = import_history(root, client.base, album_id)
    return ensure_import(root, pool, client.base, album_id, asset, history)


def queue_return(root: Path, pool: ThreadPoolExecutor, edit_id: Key) -> Job:
    edit = get_edit(root, edit_id)
    if not edit.sha256:
        raise PublicProblem("This export predates verification. Render this cut again.")
    client = immich.connect(root)
    bound = immich.checked_albums(root, client)
    return queue(
        root,
        pool,
        Target(
            server=client.base,
            album_id=str(bound.edited),
            direction="return",
            resource=edit.id,
            name=f"VideoEditor-{edit.id[:12]}.mp4",
        ),
    )


def scan(root: Path, pool: ThreadPoolExecutor) -> int:
    """Read only the selected personal input album and record the result of each scan."""
    linked = immich.status(root).albums
    if not linked:
        raise PublicProblem("Connect your Gym_Raw and Gym_Edited albums before syncing.")
    album_id = str(linked.raw)
    try:
        client = immich.connect(root)
        bound = immich.checked_albums(root, client)
        history = import_history(root, client.base, album_id)
        seen: set[str | None] = set()
        cursor: str | None = None
        count = 0
        while True:
            if cursor in seen:
                raise PublicProblem(f"Immich repeated a page while scanning {immich.RAW_ALBUM}.")
            seen.add(cursor)
            page = immich.search(client, "", cursor, bound.raw)
            for item in page.items:
                ensure_import(root, pool, client.base, album_id, item, history)
                count += 1
            if not page.next:
                break
            cursor = page.next
    except (Problem, KeyringError, ValidationError) as exc:
        reason = diagnostic(exc)
        with database(root) as db:
            db.execute(
                "INSERT OR REPLACE INTO immich_scans VALUES(?,?,?,NULL)", (album_id, now(), reason)
            )
        raise
    with database(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO immich_scans VALUES(?,?,NULL,?)", (album_id, now(), count)
        )
    return count


def summary(root: Path) -> Overview:
    current = immich.status(root)
    bound = current.albums
    raw = str(bound.raw) if bound else ""
    edited = str(bound.edited) if bound else ""
    with database(root) as db:
        latest = db.execute("SELECT * FROM immich_scans WHERE album_id=?", (raw,)).fetchone()
        records = db.execute(
            """SELECT t.*,j.record FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
            WHERE server=? AND album_id IN (?,?)
            ORDER BY json_extract(j.record,'$.status')='done', updated DESC LIMIT 100""",
            ((current.address or "") + "/api", raw, edited),
        ).fetchall()
    return Overview(
        automatic=bool(bound and enabled()),
        scanned=latest["checked"] if latest else None,
        found=latest["found"] if latest else None,
        # Older databases can hold raw provider exceptions in the last scan record.
        error="Scan failed. Check the API key and private albums, then retry."
        if latest and latest["error"]
        else None,
        items=[
            Transfer(
                **{k: r[k] for k in Target.model_fields},
                job=Job.model_validate_json(r["record"]),
                attempts=r["attempts"],
                updated=r["updated"],
            )
            for r in records
        ],
    )
