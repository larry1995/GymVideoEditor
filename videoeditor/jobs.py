"""Keep CPU-heavy work off HTTP threads. Store job results so a tab can reconnect."""

import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from uuid import uuid4

from keyring.errors import KeyringError
from pydantic import ValidationError

from .footage import analyze_clip
from .media import InputFile, processing_upload, publish_upload
from .models import Job, Missing, PublicProblem
from .pose import Progress
from .storage import find_clip, save_clip, save_job, update_progress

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


def finish_job(root: Path, key: str, future: Future[list[str]]) -> None:
    error = future.exception()
    if error is not None:
        logger.error("job_failed", extra={"reason": type(error).__name__})
        save_job(root, Job(id=key, progress=0, status="error", message=diagnostic(error)))
        return
    save_job(
        root,
        Job(id=key, status="done", progress=1, message="Ready", results=tuple(future.result())),
    )


def submit_job(root: Path, pool: ThreadPoolExecutor, job: Job, work: Work) -> Job:
    future = pool.submit(work, partial(update_progress, root, job.id))
    future.add_done_callback(partial(finish_job, root, job.id))
    return job


def enqueue(root: Path, pool: ThreadPoolExecutor, work: Work) -> Job:
    job = save_job(root, Job(id=uuid4().hex, progress=0, status="queued", message="Queued"))
    return submit_job(root, pool, job, work)


def ingest_video(root: Path, upload: InputFile, progress: Progress) -> list[str]:
    original = root / "video" / (upload.digest + upload.temp.suffix)
    cached = find_clip(root, upload.digest)
    preview = root / "previews" / f"{upload.digest}.mp4"
    with processing_upload(upload):
        if cached and cached[0].is_file() and preview.is_file():
            return [upload.digest]
        item = analyze_clip(root, upload.temp, upload.digest, upload.name, progress)
        publish_upload(upload, original)
        save_clip(root, item, original)
        return [item.id]
