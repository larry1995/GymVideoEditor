"""Keep CPU-heavy work off HTTP threads. Store job results so a tab can reconnect."""

import hashlib
import logging
import os
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import uuid4

from keyring.errors import KeyringError
from pydantic import ValidationError

from . import footage, media
from .editing import QueuedRender, freeze_render, insert_batch, prepared_batch
from .footage import analyze_clip
from .immich_media import fingerprints
from .media import InputFile, discard_upload, processing_upload, publish_upload, verified_upload
from .models import Clip, Job, Key, Missing, PublicProblem, Record, RenderRequest, Sha256
from .pose import Progress
from .storage import (
    Cancelled,
    check_extension,
    check_source,
    checkpoint,
    database,
    fill_capture,
    find_clip,
    get_clip,
    now,
    require_space,
    save_job,
    source_transaction,
    write_clip,
)

logger = logging.getLogger(__name__)
type Work = Callable[[Progress], list[str]]


def diagnostic(error: BaseException) -> str:
    """Only explicitly public errors may contribute text to job history or API errors."""
    if isinstance(error, PublicProblem):
        return str(error)
    if isinstance(error, KeyringError):
        return "Cannot access the OS credential store. Check your login and reconnect."
    if isinstance(error, Missing):
        return "Required local media is missing. Refresh the library or import the original again."
    if isinstance(error, PermissionError):
        return "Local file access denied. Close other editors and check folder permissions."
    if isinstance(error, TimeoutError):
        return "Operation timed out. Check the service and retry."
    if isinstance(error, ValidationError):
        return "Unexpected data format. Check the service version and saved settings."
    if isinstance(error, (OSError, sqlite3.Error)):
        return "Local storage unavailable. Check free space and file permissions, then retry."
    return "Operation failed. Check the selected media, settings and local services, then retry."


MAX_ATTEMPTS = 6
type Source = Literal["browser", "inbox", "immich"]


class LocalWork(Record):
    """Only the generated staging name and file identity can be reopened on restart."""

    digest: Sha256
    name: str
    staged: Key
    identity: str
    source: Literal["browser", "inbox"]


class RenderWork(Record):
    clip_id: Key
    request: QueuedRender


def identity(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}"


def finish_job(root: Path, job: Job, future: Future[list[str]]) -> None:
    error = future.exception()
    if isinstance(error, Cancelled):
        return
    if error is not None:
        logger.error("job_failed", extra={"reason": type(error).__name__})
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT record FROM jobs WHERE id=?", (job.id,)).fetchone()
        current = Job.model_validate_json(row["record"])
        if current.attempt != job.attempt or current.status in ("cancelled", "done"):
            return
        result = job.model_copy(
            update={
                "status": "error" if error else "done",
                "progress": current.progress if error else 1.0,
                "message": diagnostic(error) if error else "Ready",
                "results": () if error else tuple(future.result()),
                "retryable": bool(error and job.cancelable and job.attempt < MAX_ATTEMPTS),
                "cancelable": False,
            }
        )
        db.execute("UPDATE jobs SET record=? WHERE id=?", (result.model_dump_json(), job.id))
        db.execute(
            "UPDATE immich_transfers SET updated=? WHERE job_id=?",
            (now(), job.id),
        )


def submit_job(root: Path, pool: ThreadPoolExecutor, job: Job, work: Work) -> Job:
    def execute() -> list[str]:
        progress = partial(checkpoint, root, job)
        progress(0, "Starting")
        return work(progress)

    future = pool.submit(execute)
    future.add_done_callback(partial(finish_job, root, job))
    return job


def enqueue(root: Path, pool: ThreadPoolExecutor, work: Work) -> Job:
    job = save_job(
        root, Job(id=uuid4().hex, kind="music", progress=0, status="queued", message="Queued")
    )
    return submit_job(root, pool, job, work)


def cancel(root: Path, job_id: Key) -> Job:
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT record FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise Missing("Job not found.")
        job = Job.model_validate_json(row["record"])
        if not job.cancelable:
            return job
        stopped = job.model_copy(
            update={
                "status": "cancelled",
                "cancelable": False,
                "retryable": job.attempt < MAX_ATTEMPTS,
                "message": "Cancelled",
            }
        )
        db.execute("UPDATE jobs SET record=? WHERE id=?", (stopped.model_dump_json(), job.id))
        return stopped


def pending(job: Job) -> Job:
    if job.attempt >= MAX_ATTEMPTS:
        return job.model_copy(
            update={
                "status": "error",
                "retryable": False,
                "cancelable": False,
                "message": "Retry limit reached. Check the source and import again.",
            }
        )
    return Job(
        id=job.id,
        kind=job.kind,
        status="queued",
        progress=0,
        message="Resuming",
        cancelable=True,
        attempt=job.attempt + 1,
    )


def content_job(db: sqlite3.Connection, checksum: str) -> Job | None:
    row = db.execute(
        "SELECT record FROM video_content JOIN jobs ON jobs.id=job_id WHERE checksum=?",
        (checksum,),
    ).fetchone()
    return Job.model_validate_json(row["record"]) if row else None


def release_exhausted(db: sqlite3.Connection, checksum: str) -> None:
    """Only a fresh submission can replace a spent claim. Preserve the old job history."""
    prior = content_job(db, checksum)
    if not prior or prior.status not in ("error", "cancelled") or prior.attempt < MAX_ATTEMPTS:
        return
    db.execute("DELETE FROM video_content WHERE job_id=?", (prior.id,))


def cached_video(root: Path, digest: str) -> bool:
    cached = find_clip(root, digest)
    if not cached:
        return False
    path, clip = cached
    current = footage.current_analysis(clip)
    if path.parent != root / "video" or clip.id != digest:
        raise PublicProblem("Unexpected original location. Check the library.")
    media.verify_original(path, digest)
    if not current or not footage.preview_path(root, clip).exists():
        return False
    with footage.checked_preview(root, clip):
        return True


def refresh_saved(root: Path, digest: str, progress: Progress) -> list[str]:
    """Refresh only the report and versioned proxy, always from the registered original."""
    with database(root) as db:
        row = db.execute("SELECT checksum FROM video_content WHERE digest=?", (digest,)).fetchone()
        if row:
            check_source(root, db, row["checksum"], digest)
    if cached_video(root, digest):
        return [digest]
    path, clip = get_clip(root, digest)
    require_space(root, path.stat().st_size)
    with media.checked_media(path) as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise PublicProblem("The working copy changed. Restore the verified original first.")
        fresh = analyze_clip(root, path, digest, clip.name, progress)
        progress(1, "Saving updated analysis")
        with database(root) as db:
            db.execute("BEGIN IMMEDIATE")
            if row:
                check_source(root, db, row["checksum"], digest)
            write_clip(db, root, clip.model_copy(update={"analysis": fresh.analysis}), path)
    return [digest]


def ensure_current(root: Path, pool: ThreadPoolExecutor, job: Job) -> Job:
    """One completed content job owns the refresh across browser, watcher and Immich aliases."""
    if job.status != "done" or cached_video(root, job.results[0]):
        return job
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT record FROM jobs WHERE id=?", (job.id,)).fetchone()
        current = Job.model_validate_json(row["record"])
        if current.status != "done" or current.attempt != job.attempt:
            return current
        queued = pending(current)
        db.execute("UPDATE jobs SET record=? WHERE id=?", (queued.model_dump_json(), job.id))
        db.execute(
            "UPDATE immich_transfers SET attempts=?,updated=? WHERE job_id=?",
            (queued.attempt, now(), job.id),
        )
    if queued.status != "queued":
        return queued
    return submit_job(root, pool, queued, partial(refresh_saved, root, job.results[0]))


def describe_source(clip: Clip, path: Path, source: Source, captured: str | None) -> Clip:
    """Use camera time with its recorded offset. A missing date stays unknown."""
    if not captured:
        info = media.probe(path)
        video = media.video_stream(info)
        tags = info.format.tags
        captured = (
            tags.get("com.apple.quicktime.creationdate")
            or tags.get("creation_time")
            or (video.tags.get("creation_time") if video else None)
        )
    stamp = None
    if captured:
        try:
            stamp = datetime.fromisoformat(captured)
        except ValueError:
            logger.warning("invalid_capture_time", extra={"source": source})
    return Clip(
        id=clip.id,
        name=clip.name,
        created=clip.created,
        analysis=clip.analysis,
        captured_at=stamp.isoformat() if stamp else None,
        source=source,
    )


def reuse_original(root: Path, upload: InputFile, checksum: str) -> bool:
    """Restore only the registered original, even when an identical upload has another suffix."""
    cached = find_clip(root, upload.digest)
    if cached is None:
        return False
    path, clip = cached
    if path.exists():
        return True
    footage.checked_version(clip)
    expected = root / "video" / (upload.digest + check_extension(path.name, "video"))
    if clip.id != upload.digest or path != expected:
        raise PublicProblem("Unexpected original location. Check the library.")
    with source_transaction(root, checksum, upload.digest):
        publish_upload(upload, path)
    return True


def original_paths(
    root: Path, db: sqlite3.Connection, digest: str, suffix: str
) -> tuple[Path, Path | None]:
    """Resolve the publication name and any pre-analysis Immich receipt for this claim."""
    local = root / "video" / (digest + suffix)
    rows = db.execute(
        """SELECT DISTINCT o.path, o.digest=v.digest AND o.checksum=v.checksum AS verified
           FROM video_content v JOIN immich_originals o
             ON o.checksum=v.checksum OR o.digest=v.digest
           WHERE v.digest=?""",
        (digest,),
    ).fetchall()
    if not rows:
        return local, None
    if len(rows) != 1 or not rows[0]["verified"]:
        raise PublicProblem("Original receipts disagree. Check the library before retrying.")
    claimed = root / str(rows[0]["path"])
    if claimed != root / "video" / (digest + check_extension(claimed.name, "video")):
        raise PublicProblem("Unexpected original location. Check the library.")
    if media.probe_format(claimed) == media.probe_format(local):
        return claimed, claimed
    return local, claimed


def register_upload(root: Path, upload: InputFile, source: Source, progress: Progress) -> list[str]:
    hashes = fingerprints(upload.temp)
    if hashes.digest != upload.digest:
        raise PublicProblem("The staged video changed. Import the original again.")
    with database(root) as db:
        check_source(root, db, hashes.checksum, upload.digest)
    if reuse_original(root, upload, hashes.checksum):
        return refresh_saved(root, upload.digest, progress)
    require_space(root, upload.identity.st_size)
    item = analyze_clip(root, upload.temp, upload.digest, upload.name, progress)
    item = describe_source(item, upload.temp, source, None)
    require_space(root, 0)
    progress(1, "Saving verified original")
    # A poll can discover a returned checksum while the decoder is running.
    with source_transaction(root, hashes.checksum, upload.digest) as db:
        original, claimed = original_paths(root, db, upload.digest, upload.temp.suffix)
        publication = upload
        if claimed and claimed != original and os.path.lexists(claimed):
            # Keep the verified working file's identity and timestamp when correcting its suffix.
            publication = upload._replace(temp=claimed, identity=claimed.lstat())
        if publication.temp != original:
            publish_upload(publication, original)
        if claimed and claimed != original:
            if os.path.lexists(claimed):
                raise PublicProblem(
                    "Multiple original files found. Check the library before retrying."
                )
            db.execute(
                "UPDATE immich_originals SET path=? WHERE checksum=? AND digest=?",
                (str(original.relative_to(root)), hashes.checksum, upload.digest),
            )
        write_clip(db, root, item, original)
        if claimed:
            fill_capture(db, upload.digest)
    return [item.id]


def ingest_video(root: Path, upload: InputFile, progress: Progress) -> list[str]:
    with processing_upload(upload):
        return register_upload(root, upload, "browser", progress)


def run_local(root: Path, work: LocalWork, progress: Progress) -> list[str]:
    suffix = check_extension(work.name, "video")
    staged = root / "incoming" / (work.staged + suffix)
    path = destination = staged
    if not staged.exists():
        if find_clip(root, work.digest):
            return refresh_saved(root, work.digest, progress)
        # A crash before the receipt transaction committed can leave either publication name.
        with database(root) as db:
            destination, claimed = original_paths(root, db, work.digest, suffix)
        path = claimed if claimed and not os.path.lexists(destination) else destination
    info = path.lstat()
    if identity(info) != work.identity:
        raise PublicProblem("Staged upload changed. Import the original file again.")
    upload = InputFile(work.digest, work.name, path, info)
    if path != destination:
        # An older worker moved this exact upload to a name its decoder cannot reopen.
        publish_upload(upload, destination)
        upload = upload._replace(temp=destination)
    with media.decoding_upload(upload):
        results = register_upload(root, upload, work.source, progress)
    if path == staged:
        discard_upload(upload)
    return results


def run_render(root: Path, job: Job, work: RenderWork, progress: Progress) -> list[str]:
    path, _ = get_clip(root, work.clip_id)
    require_space(root, path.stat().st_size * (1 + len(work.request.choices)))
    with media.checked_media(path) as source:
        if (
            path.parent != root / "video"
            or hashlib.file_digest(source, "sha256").hexdigest() != work.clip_id
        ):
            raise PublicProblem("The original video changed. Restore it before rendering.")
        # Commit the edit IDs and the terminal job together, before any future callback.
        batch = prepared_batch(root, job.id, work.clip_id, work.request, progress)
        with database(root) as db:
            ids = insert_batch(db, batch)
            done = job.model_copy(
                update={
                    "status": "done",
                    "progress": 1.0,
                    "message": "Ready",
                    "results": tuple(ids),
                    "retryable": False,
                    "cancelable": False,
                }
            )
            changed = db.execute(
                """UPDATE jobs SET record=? WHERE id=?
                   AND json_extract(record,'$.status')='running'
                   AND COALESCE(json_extract(record,'$.attempt'),1)=?""",
                (done.model_dump_json(), job.id, job.attempt),
            )
            if not changed.rowcount:
                raise Cancelled("This render was cancelled or superseded.")
            return ids


def queue_render(root: Path, pool: ThreadPoolExecutor, clip_id: Key, request: RenderRequest) -> Job:
    """Persist the full request before dispatch. The worker can be replaced for sequence renders."""
    work = RenderWork(clip_id=clip_id, request=freeze_render(root, request))
    job = Job(
        id=uuid4().hex,
        kind="render",
        progress=0,
        status="queued",
        message="Queued",
        cancelable=True,
    )
    with database(root) as db:
        db.execute("INSERT INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
        db.execute("INSERT INTO media_work VALUES(?,?)", (job.id, work.model_dump_json()))
    return submit_job(root, pool, job, partial(run_render, root, job, work))


def can_resume_locally(job: Job) -> bool:
    """Only a stopped remote attempt can hand its claim back to a stable local source."""
    return (
        job.kind == "import"
        and job.status == "error"
        and job.retryable
        and job.attempt < MAX_ATTEMPTS
    )


def queue_video(
    root: Path, pool: ThreadPoolExecutor, upload: InputFile, source: Literal["browser", "inbox"]
) -> Job:
    """Bind both hashes to one job before the worker can publish or another channel can enqueue."""
    claimed = False
    try:
        with verified_upload(upload):
            hashes = fingerprints(upload.temp)
            if hashes.digest != upload.digest:
                raise PublicProblem("Staged upload changed. Import the original file again.")
            work = LocalWork(
                digest=upload.digest,
                name=upload.name,
                staged=upload.temp.stem,
                identity=identity(upload.identity),
                source=source,
            )
            with source_transaction(root, hashes.checksum, hashes.digest) as db:
                known = db.execute(
                    "SELECT digest FROM video_content WHERE checksum=?", (hashes.checksum,)
                ).fetchone()
                if known and known["digest"] and known["digest"] != hashes.digest:
                    raise PublicProblem("Original checksums disagree. Check the library.")
                release_exhausted(db, hashes.checksum)
                existing = content_job(db, hashes.checksum)
                start = existing is None or can_resume_locally(existing)
                if not existing:
                    job = Job(
                        id=uuid4().hex,
                        kind=source,
                        progress=0,
                        status="queued",
                        message="Queued",
                        cancelable=True,
                    )
                    db.execute("INSERT INTO jobs VALUES(?,?)", (job.id, job.model_dump_json()))
                    db.execute("INSERT INTO video_content VALUES(?,?,?)", (*hashes, job.id))
                elif start:
                    # Switch the stopped attempt to the verified local bytes in one transaction.
                    job = pending(existing.model_copy(update={"kind": source}))
                    db.execute("DELETE FROM immich_transfers WHERE job_id=?", (job.id,))
                    db.execute(
                        "UPDATE jobs SET record=? WHERE id=?", (job.model_dump_json(), job.id)
                    )
                    db.execute(
                        "UPDATE video_content SET digest=? WHERE job_id=?", (hashes.digest, job.id)
                    )
                else:
                    if existing.status == "done" and existing.results != (hashes.digest,):
                        raise PublicProblem("Original checksums disagree. Check the library.")
                    job = existing
                if start:
                    db.execute(
                        "INSERT INTO media_work VALUES(?,?)", (job.id, work.model_dump_json())
                    )
            claimed = start
        if not claimed:
            if job.status == "done" and not reuse_original(root, upload, hashes.checksum):
                raise Missing("The clip record is missing. Check the library before restoring it.")
            return ensure_current(root, pool, job)
        return submit_job(root, pool, job, partial(run_local, root, work))
    finally:
        if not claimed:
            discard_upload(upload)


def resume(root: Path, pool: ThreadPoolExecutor, job_id: Key, expected: tuple[str, ...]) -> Job:
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT record,payload FROM jobs JOIN media_work ON jobs.id=job_id WHERE id=?",
            (job_id,),
        ).fetchone()
        if not row:
            raise Missing("No saved work for this job.")
        previous = Job.model_validate_json(row["record"])
        if previous.status not in expected:
            return previous
        job = pending(previous)
        db.execute("UPDATE jobs SET record=? WHERE id=?", (job.model_dump_json(), job.id))
    if job.status != "queued":
        return job
    if job.kind == "render":
        render = RenderWork.model_validate_json(row["payload"])
        return submit_job(root, pool, job, partial(run_render, root, job, render))
    work = LocalWork.model_validate_json(row["payload"])
    return submit_job(root, pool, job, partial(run_local, root, work))


def recover(root: Path, pool: ThreadPoolExecutor) -> None:
    with database(root) as db:
        rows = db.execute(
            """SELECT job_id FROM media_work JOIN jobs ON jobs.id=job_id
               WHERE json_extract(record,'$.status') IN ('queued','running') ORDER BY jobs.rowid"""
        ).fetchall()
    for row in rows:
        resume(root, pool, row["job_id"], ("queued", "running"))
