"""Keep CPU-heavy work off HTTP threads. Store job results so a tab can reconnect."""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from .footage import analyze_clip
from .media import InputFile
from .models import Job
from .pose import Progress
from .storage import find_clip, save_clip, save_job, update_progress

logger = logging.getLogger(__name__)
type Work = Callable[[Progress], list[str]]


def finish_job(root: Path, key: str, future: Future[list[str]]) -> None:
    error = future.exception()
    if error is not None:
        logger.error("job_failed", extra={"job_id": key}, exc_info=error)
        message = (
            str(error.errors(include_input=False, include_url=False)[:2])
            if isinstance(error, ValidationError)
            else str(error)
        )
        save_job(
            root,
            Job(id=key, progress=0, status="error", message=f"{type(error).__name__}: {message}"),
        )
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
    try:
        if cached and cached[0].is_file() and preview.is_file():
            return [upload.digest]
        item = analyze_clip(root, upload.temp, upload.digest, upload.name, progress)
        upload.temp.replace(original)
        save_clip(root, item, original)
        return [item.id]
    finally:
        upload.temp.unlink(missing_ok=True)
