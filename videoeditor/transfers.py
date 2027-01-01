"""SQLite-backed Immich imports and explicit deliveries. One work ID survives retries and restarts."""

import hashlib
import logging
import os
import re
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Literal, NamedTuple
from uuid import UUID, uuid4

from keyring.errors import KeyringError
from pydantic import StrictBool, TypeAdapter, ValidationError

from . import gym_guard, gym_worker, immich, jobs
from .editing import verified_export
from .footage import analyze_clip, checked_version
from .immich_media import (
    Fingerprints,
    LocalCopy,
    add_to_album,
    download_checked,
    exclude,
    export_checksum,
    fingerprints,
    require_destination,
    upload_file,
)
from .jobs import diagnostic, submit_job
from .media import checked_media
from .models import Job, Key, Missing, Problem, PublicProblem, Record
from .network import request
from .pose import Progress
from .storage import (
    Cancelled,
    check_source,
    database,
    fill_capture,
    find_clip,
    get_edit,
    now,
    require_space,
    source_transaction,
    write_clip,
)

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
    checksum: str | None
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


class Scan(NamedTuple):
    found: int
    completed: frozenset[str]


def enabled() -> bool:
    return os.getenv("VIDEOEDITOR_IMMICH_SYNC", "on") != "off"


class SourceAsset(immich.Original):
    ownerId: UUID
    visibility: str
    libraryId: UUID | None
    isEdited: StrictBool


def excluded(root: Path, server: str, asset: immich.AlbumItem) -> bool:
    if asset.originalFileName.casefold().startswith(gym_guard.EXPORT_PREFIX):
        return True
    with database(root) as db:
        return (
            db.execute(
                """SELECT 1 FROM excluded_assets WHERE (server=? AND asset_id=?) OR checksum=?
               LIMIT 1""",
                (server, str(asset.id), asset.checksum),
            ).fetchone()
            is not None
        )


def asset_albums(client: immich.Session, asset_id: UUID) -> list[immich.Album]:
    return TypeAdapter(list[immich.Album]).validate_json(
        request("GET", f"{client.base}/albums?assetId={asset_id}", client.headers, None)
    )


def check_scope(root: Path, client: immich.Session, target: Target, asset: immich.Original) -> None:
    """A manual library choice waives raw membership only. It cannot admit another owner's file."""
    current = immich.status(root)
    if current.error or current.address != client.base.removesuffix("/api"):
        raise PublicProblem("Immich changed. Reconnect the original server before importing.")
    if current.albums:
        owner = immich.album_owner(immich.list_albums(client), current.albums)
    else:
        owner = immich.Item.model_validate_json(
            request("GET", client.base + "/users/me", client.headers, None)
        ).id
    holders = asset_albums(client, asset.id)
    if any(
        a.albumName == immich.EDITED_ALBUM or (current.albums and a.id == current.albums.edited)
        for a in holders
    ):
        exclude(root, client.base, str(asset.id), asset.checksum)
        raise PublicProblem("Videos from Gym_Edited cannot be imported as training footage.")
    if target.album_id and (
        not current.albums
        or target.album_id != str(current.albums.raw)
        or not any(str(a.id) == target.album_id for a in holders)
    ):
        raise PublicProblem("Video left the selected Gym_Raw album. Refresh and retry.")
    source = SourceAsset.model_validate(asset.model_dump())
    if (
        source.ownerId != owner
        or source.visibility != "timeline"
        or source.libraryId is not None
        or source.isEdited
        or not re.fullmatch(r"[A-Za-z0-9+/]{27}=", source.checksum)
        or excluded(root, client.base, source)
        or immich.status(root) != current
    ):
        raise PublicProblem("Choose an available, personal, unedited Immich original.")


def recheck(root: Path, client: immich.Session, target: Target, asset: immich.Original) -> None:
    fresh = immich.inspect_original(client, asset.id)
    if fresh.checksum != asset.checksum:
        raise PublicProblem("The original changed during download. Refresh the album.")
    check_scope(root, client, target, fresh)


def original_copy(
    root: Path,
    client: immich.Session,
    asset: immich.Original,
    progress: Progress,
    revalidate: Callable[[], None],
) -> LocalCopy:
    """Bind each verified asset, including aliases, to the same immutable local content."""

    def accept(hashes: Fingerprints) -> None:
        if row and hashes.digest != row["digest"]:
            raise PublicProblem("The recovered video does not match the saved original.")
        with database(root) as db:
            check_source(root, db, hashes.checksum, hashes.digest)

    with database(root) as db:
        row = db.execute(
            """SELECT digest,path FROM immich_originals WHERE server=? AND checksum=?
               UNION ALL SELECT c.id,c.path FROM video_content v JOIN clips c ON c.id=v.digest
               WHERE v.checksum=? LIMIT 1""",
            (client.base, asset.checksum, asset.checksum),
        ).fetchone()
    previous = root / row["path"] if row else None
    if previous and previous.is_file():
        if previous.parent != root / "video" or previous.stem != row["digest"]:
            raise PublicProblem("Check the local original location.")
        hashes = fingerprints(previous)
        if hashes.checksum != asset.checksum or hashes.digest != row["digest"]:
            raise PublicProblem("A local original changed. Check the editor library.")
        local = LocalCopy(previous, hashes.digest)
    else:
        local = download_checked(root, client, asset, progress, revalidate, accept)
    revalidate()
    with source_transaction(root, asset.checksum, local.digest) as db:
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
        db.execute(
            "UPDATE video_content SET digest=? WHERE checksum=?", (local.digest, asset.checksum)
        )
        fill_capture(db, local.digest)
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
    if path.parent != root / "video" or path.stem != row["digest"]:
        raise PublicProblem("Check the original location before verifying this video.")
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
    root: Path, client: immich.Session, target: Target, progress: Progress
) -> list[str]:
    asset_id = UUID(target.resource)
    asset = immich.inspect_original(client, asset_id)
    with database(root) as db:
        expected = db.execute(
            """SELECT v.checksum FROM immich_transfers t JOIN video_content v USING(job_id)
               WHERE t.server=? AND t.album_id=? AND t.direction='import' AND t.resource=?
               UNION ALL SELECT checksum FROM immich_originals WHERE server=? AND asset_id=?""",
            (target.server, target.album_id, target.resource, target.server, target.resource),
        ).fetchall()
    if any(row["checksum"] != asset.checksum for row in expected):
        raise PublicProblem("The Immich original changed since selection. Check the album.")

    revalidate = partial(recheck, root, client, target, asset)
    check_scope(root, client, target, asset)
    if not owns_import(root, target, asset.checksum):
        raise Cancelled("Another import owns this recording.")
    local = original_copy(root, client, asset, progress, revalidate)

    def report(value: float, label: str) -> None:
        progress(0.4 + 0.6 * value, label)

    if find_clip(root, local.digest):
        return jobs.refresh_saved(root, local.digest, report)

    with checked_media(local.path) as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != local.digest:
            raise PublicProblem("The retained original changed. Check the library.")
        require_space(root, local.path.stat().st_size)
        analysis = analyze_clip(
            root, local.path, local.digest, Path(asset.originalFileName).name, report
        )
        clip = jobs.describe_source(analysis, local.path, "immich", asset.fileCreatedAt)
        local_time = asset.localDateTime
        if local_time:
            clip = clip.model_copy(update={"session": local_time.date().isoformat()})
        revalidate()
        progress(1, "Registering verified original")
        with source_transaction(root, asset.checksum, local.digest) as db:
            write_clip(db, root, clip, local.path)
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
    if target.direction == "import":
        return import_video(root, client, target, progress)
    bound = immich.checked_albums(root, client)
    if target.album_id != str(bound.edited):
        raise PublicProblem("Training albums changed. Recheck the connection.")
    return deliver_video(root, client, target, bound, progress)


def reserve(root: Path, target: Target) -> Reservation:
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        return claim(db, target, None)


def owns_import(root: Path, target: Target, checksum: str) -> bool:
    """Retire an interrupted legacy transfer when another job already owns the bytes."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        owner = claim(db, target, checksum).job
        row = db.execute(
            """SELECT job_id FROM immich_transfers
               WHERE server=? AND album_id=? AND direction='import' AND resource=?""",
            (target.server, target.album_id, target.resource),
        ).fetchone()
        if not row:
            raise Missing("Import transfer missing. Select the source again.")
        if row["job_id"] == owner.id:
            return True
        db.execute(
            """UPDATE jobs SET record=json_set(record,'$.status','cancelled',
               '$.message','Another import owns this recording.',
               '$.retryable',json('false'),'$.cancelable',json('false'))
               WHERE id=? AND json_extract(record,'$.status') IN ('queued','running')""",
            (row["job_id"],),
        )
        return False


def previous_transfer(db: sqlite3.Connection, target: Target) -> tuple[Job, str | None] | None:
    row = db.execute(
        """SELECT j.record,v.checksum FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
           LEFT JOIN video_content v ON v.job_id=t.job_id
           WHERE server=? AND album_id=? AND direction=? AND resource=?""",
        (target.server, target.album_id, target.direction, target.resource),
    ).fetchone()
    return (Job.model_validate_json(row["record"]), row["checksum"]) if row else None


def spent(job: Job) -> bool:
    return job.status in ("error", "cancelled") and not job.retryable


def claim(db: sqlite3.Connection, target: Target, checksum: str | None) -> Reservation:
    """Claim a transfer and create its visible job together. A repeat request is idempotent."""
    if checksum and (prior := jobs.content_job(db, checksum)):
        return Reservation(prior, False)
    previous = previous_transfer(db, target)
    if previous:
        old, claimed = previous
        if checksum and claimed and claimed != checksum:
            raise PublicProblem("The Immich original changed since selection. Check the album.")
        if not checksum or not spent(old):
            if checksum:
                db.execute(
                    "INSERT OR IGNORE INTO video_content VALUES(?,?,?)",
                    (checksum, old.results[0] if old.results else None, old.id),
                )
            return Reservation(old, False)
        # A spent or superseded job remains in history. Rebind only this exact transfer.
        db.execute("DELETE FROM immich_transfers WHERE job_id=?", (old.id,))
    job = Job(
        id=uuid4().hex,
        kind=target.direction,
        cancelable=True,
        status="queued",
        progress=0,
        message="Queued for Immich",
    )
    if checksum:
        db.execute("INSERT INTO video_content VALUES(?,NULL,?)", (checksum, job.id))
    db.execute("INSERT INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
    save_transfer(db, job, target)
    return Reservation(job, True)


def save_transfer(db: sqlite3.Connection, job: Job, target: Target) -> None:
    stamp = now()
    db.execute(
        """INSERT INTO immich_transfers
        (job_id,server,album_id,direction,resource,name,attempts,created,updated)
        VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET
        server=excluded.server, album_id=excluded.album_id, resource=excluded.resource,
        name=excluded.name, attempts=excluded.attempts, updated=excluded.updated""",
        (
            job.id,
            target.server,
            target.album_id,
            target.direction,
            target.resource,
            target.name,
            job.attempt,
            stamp,
            stamp,
        ),
    )


def queue(root: Path, pool: ThreadPoolExecutor, target: Target) -> Job:
    job, created = reserve(root, target)
    if not created:
        return job
    return submit_job(root, pool, job, partial(run_transfer, root, target))


def resubmit(root: Path, pool: ThreadPoolExecutor, job_id: Key, expected: str) -> Job:
    """Claim only the requested state. Stale workers cannot finish a newer attempt."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT t.*,j.record FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
                 WHERE t.job_id=?""",
            (job_id,),
        ).fetchone()
        if not row:
            raise Missing("Immich transfer not found.")
        job = Job.model_validate_json(row["record"])
        if job.status != expected or (expected in ("error", "cancelled") and not job.retryable):
            return job
        target = Target(**{k: row[k] for k in Target.model_fields})
        pending = jobs.pending(
            job.model_copy(update={"kind": target.direction, "attempt": row["attempts"]})
        )
        db.execute("UPDATE jobs SET record=? WHERE id=?", (pending.model_dump_json(), job.id))
        db.execute(
            "UPDATE immich_transfers SET attempts=?,updated=? WHERE job_id=?",
            (pending.attempt, now(), job.id),
        )
    if pending.status != "queued":
        return pending
    return submit_job(root, pool, pending, partial(run_transfer, root, target))


def recover(root: Path, pool: ThreadPoolExecutor) -> None:
    """The exclusive studio owner can reclaim interrupted work once on startup."""
    with database(root) as db:
        rows = db.execute("""SELECT t.*,json_extract(record,'$.status') AS status, v.checksum
             FROM immich_transfers t JOIN jobs ON jobs.id=t.job_id
             LEFT JOIN video_content v ON v.job_id=t.job_id
             WHERE status IN ('running','queued') ORDER BY t.created""").fetchall()
    for row in rows:
        if row["direction"] == "import" and not row["checksum"]:
            # Old queued transfers had only an asset ID. Reserve their checksum before HTTP opens.
            try:
                client = immich.connect(root)
                if client.base != row["server"]:
                    raise PublicProblem("Reconnect the original Immich server.")
                asset = immich.inspect_original(client, UUID(row["resource"]))
                target = Target(**{k: row[k] for k in Target.model_fields})
                check_scope(root, client, target, asset)
                if not owns_import(root, target, asset.checksum):
                    continue
            except (Problem, KeyringError, ValidationError, OSError) as exc:
                logger.warning("legacy_import_lookup_failed", extra={"reason": type(exc).__name__})
        resubmit(root, pool, row["job_id"], row["status"])


def ensure_import(
    root: Path,
    pool: ThreadPoolExecutor,
    client: immich.Session,
    album_id: str,
    asset: immich.AlbumItem,
) -> Job:
    target = Target(
        server=client.base,
        album_id=album_id,
        direction="import",
        resource=str(asset.id),
        name=asset.originalFileName,
    )
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        reservation = claim(db, target, asset.checksum)
    return dispatch_import(root, pool, client, target, asset, reservation)


def restore_from_alias(
    root: Path, pool: ThreadPoolExecutor, target: Target, job: Job, checksum: str
) -> Job:
    """Reuse the content job, replacing a spent local staging receipt with a resumable transfer."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        current = jobs.content_job(db, checksum)
        if not current:
            raise Missing("The original import is missing. Refresh the library.")
        if current != job:
            return current
        previous = previous_transfer(db, target)
        if previous:
            old, claimed = previous
            if old.id != job.id:
                if claimed or not spent(old):
                    raise PublicProblem(
                        "Another transfer owns this video. Check the import history."
                    )
                db.execute("DELETE FROM immich_transfers WHERE job_id=?", (old.id,))
        queued = jobs.pending(job.model_copy(update={"kind": "import"}))
        db.execute("DELETE FROM media_work WHERE job_id=?", (job.id,))
        save_transfer(db, queued, target)
        db.execute("UPDATE jobs SET record=? WHERE id=?", (queued.model_dump_json(), job.id))
    if queued.status != "queued":
        return queued
    return submit_job(root, pool, queued, partial(run_transfer, root, target))


def dispatch_import(
    root: Path,
    pool: ThreadPoolExecutor,
    client: immich.Session,
    target: Target,
    asset: immich.AlbumItem,
    reservation: Reservation,
) -> Job:
    job, created = reservation
    if created:
        return submit_job(root, pool, job, partial(run_transfer, root, target))
    if job.status != "done":
        return job
    with database(root) as db:
        record = db.execute(
            "SELECT checksum,path,digest FROM immich_originals WHERE server=? AND asset_id=?",
            (client.base, str(asset.id)),
        ).fetchone()
    if record:
        if record["checksum"] != asset.checksum or job.results != (record["digest"],):
            raise PublicProblem(
                "Immich video changed. Check the verified original before importing."
            )
        if (root / record["path"]).is_file():
            return jobs.ensure_current(root, pool, job)
    # A browser, inbox or another Immich ID already won the content claim.
    selected = immich.inspect_original(client, asset.id)
    if selected.checksum != asset.checksum:
        raise PublicProblem("The original changed during selection. Refresh the album.")
    check_scope(root, client, target, selected)
    saved = find_clip(root, job.results[0])
    if saved and not saved[0].exists():
        path, clip = saved
        checked_version(clip)
        if path.parent != root / "video" or path.stem != clip.id or clip.id != job.results[0]:
            raise PublicProblem("Unexpected original location. Check the library.")
        return restore_from_alias(root, pool, target, job, selected.checksum)
    original_copy(
        root,
        client,
        selected,
        lambda _amount, _label: None,
        partial(recheck, root, client, target, selected),
    )
    return jobs.ensure_current(root, pool, job)


def queue_import(root: Path, pool: ThreadPoolExecutor, asset_id: UUID, album_id: str) -> Job:
    client = immich.connect(root)
    if immich.status(root).albums:
        pinned = immich.checked_albums(root, client)
        remember_outputs(root, client, pinned.edited)
    asset = immich.inspect_original(client, asset_id)
    target = Target(
        server=client.base,
        album_id=album_id,
        direction="import",
        resource=str(asset_id),
        name=asset.originalFileName,
    )
    check_scope(root, client, target, asset)
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        jobs.release_exhausted(db, asset.checksum)
        # Only an explicit selection in another validated scope supersedes a stopped transfer.
        superseded = db.execute(
            """UPDATE jobs SET record=json_set(record,'$.retryable',json('false'))
               WHERE id IN (SELECT t.job_id FROM immich_transfers t JOIN video_content v USING(job_id)
                   WHERE v.checksum=? AND t.direction='import' AND t.server=? AND t.album_id<>?)
               AND json_extract(record,'$.status') IN ('error','cancelled') RETURNING id""",
            (asset.checksum, target.server, target.album_id),
        ).fetchone()
        if superseded:
            db.execute("DELETE FROM video_content WHERE job_id=?", (superseded["id"],))
        reservation = claim(db, target, asset.checksum)
    return dispatch_import(root, pool, client, target, asset, reservation)


def queue_return(root: Path, pool: ThreadPoolExecutor, edit_id: Key) -> Job:
    edit = get_edit(root, edit_id)
    if not edit.sha256:
        raise PublicProblem("This export predates verification. Render this cut again.")
    client = immich.connect(root)
    bound = immich.checked_albums(root, client)
    job = queue(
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
    if job.status == "done":
        # A previous delivery is history, not proof the remote copy is still present.
        (asset_id,) = TypeAdapter(tuple[UUID]).validate_python(job.results)
        asset = immich.inspect_original(client, asset_id)
        with verified_export(root, edit.filename, edit.sha256) as source:
            if export_checksum(source) != asset.checksum:
                raise PublicProblem("The returned video changed in Immich. Verify the export.")
        holder = immich.personal_album(asset_albums(client, asset_id), immich.EDITED_ALBUM)
        if not holder or holder.id != bound.edited:
            raise PublicProblem("Restore the returned video to the private Gym_Edited album.")
        require_destination(root, client, bound)
    return job


def remember_outputs(root: Path, client: immich.Session, album_id: UUID) -> None:
    outputs = gym_worker.album(client, album_id)
    with database(root) as db:
        db.executemany(
            "INSERT OR IGNORE INTO excluded_assets VALUES(?,?,?)",
            [(client.base, str(item.id), item.checksum) for item in outputs],
        )


def scan(root: Path, pool: ThreadPoolExecutor) -> int:
    return scan_raw(root, pool).found


def scan_raw(root: Path, pool: ThreadPoolExecutor) -> Scan:
    """Read only the selected personal input album and record the result of each scan."""
    linked = immich.status(root).albums
    if not linked:
        raise PublicProblem("Connect your Gym_Raw and Gym_Edited albums before syncing.")
    album_id = str(linked.raw)
    try:
        client = immich.connect(root)
        bound = immich.checked_albums(root, client)
        if linked != bound:
            raise PublicProblem("Training albums changed. Refresh and retry.")
        remember_outputs(root, client, bound.edited)
        count = 0
        completed: set[str] = set()
        partial_scan = False
        for item in gym_worker.album(client, bound.raw):
            if excluded(root, client.base, item):
                continue
            try:
                job = ensure_import(root, pool, client, album_id, item)
            except (Problem, Missing, OSError, ValidationError) as exc:
                partial_scan = True
                logger.warning("immich_item_unavailable", extra={"reason": type(exc).__name__})
            else:
                count += 1
                if job.status == "done":
                    completed.add(item.checksum)
    except (Problem, KeyringError, ValidationError) as exc:
        reason = diagnostic(exc)
        with database(root) as db:
            db.execute(
                "INSERT OR REPLACE INTO immich_scans VALUES(?,?,?,NULL)", (album_id, now(), reason)
            )
        raise
    with database(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO immich_scans VALUES(?,?,?,?)",
            (album_id, now(), "partial" if partial_scan else None, count),
        )
    return Scan(count, frozenset(completed))


def summary(root: Path) -> Overview:
    current = immich.status(root)
    bound = current.albums
    raw = str(bound.raw) if bound else ""
    edited = str(bound.edited) if bound else ""
    with database(root) as db:
        latest = db.execute("SELECT * FROM immich_scans WHERE album_id=?", (raw,)).fetchone()
        records = db.execute(
            """SELECT t.*,j.record,v.checksum FROM immich_transfers t JOIN jobs j ON j.id=t.job_id
            LEFT JOIN video_content v ON v.job_id=t.job_id
            WHERE server=? AND album_id IN (?,?,'')
            ORDER BY json_extract(j.record,'$.status')='done', updated DESC LIMIT 100""",
            ((current.address or "") + "/api", raw, edited),
        ).fetchall()
    return Overview(
        automatic=bool(bound and enabled()),
        scanned=latest["checked"] if latest else None,
        found=latest["found"] if latest else None,
        # Older databases can hold raw provider exceptions in the last scan record.
        error="Some videos could not be imported. Check the originals and previews, then sync again."
        if latest and latest["error"] == "partial"
        else "Scan failed. Check the API key and private albums, then retry."
        if latest and latest["error"]
        else None,
        items=[
            Transfer(
                **{k: r[k] for k in Target.model_fields},
                job=Job.model_validate_json(r["record"]),
                checksum=r["checksum"],
                attempts=r["attempts"],
                updated=r["updated"],
            )
            for r in records
        ],
    )
