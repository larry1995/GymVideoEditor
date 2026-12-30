"""Loopback HTTP interface for the local studio. No video, audio or credentials leave via discovery."""

import asyncio
import csv
import logging
import os
import sys
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from threading import Event, Lock
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from keyring.errors import KeyringError
from pydantic import ValidationError
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import ace, collection, immich, phone, shared, transfers
from .catalog import (
    catalog,
    due_feeds,
    import_entries,
    parse_csv,
    refresh,
    source_status,
    track_by_id,
)
from .downloads import (
    MIME,
    checked_lossless,
    checked_release,
    download_lossless,
    download_track,
    lossless_path,
    release_name,
)
from .editing import picture_path, render_batch, synchronize
from .footage import plan_cut
from .jobs import Work, enqueue, ingest_video
from .library import index_audio, retag
from .matching import popularity, recommendations, styles
from .media import FFMPEG, LOCAL, InputFile, check_tools, run, stage, stage_audio
from .models import (
    AudioAnalysis,
    Choice,
    Clip,
    Cut,
    CutSettings,
    Edit,
    Entry,
    Job,
    Key,
    MatchRequest,
    MatchResult,
    Missing,
    Preferences,
    Problem,
    Record,
    RenderRequest,
    Song,
    SourceStatus,
    Sync,
    Track,
)
from .pose import Progress
from .providers import Feed, feeds
from .storage import (
    Media,
    audio_digest,
    check_extension,
    clips,
    edits,
    get_audio,
    get_clip,
    get_edit,
    get_job,
    initialize,
    normalized,
    original_audio,
    preferences,
    published,
    save_preferences,
    verified_music_file,
)

logger = logging.getLogger(__name__)
DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
# A browser can close a media range mid-stream. Windows Proactor shutdown then raises 10054.
SERVER_LOOP = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"


class Dashboard(Record):
    clips: list[Clip]
    edits: list[Edit]
    sources: list[SourceStatus]
    preferences: Preferences
    immich: immich.Status
    transfers: transfers.Overview
    ace: bool
    refreshing: bool
    daily: bool


class Imported(Record):
    id: Key
    duplicate: bool


class BrowserTrack(Track):
    styles: tuple[str, ...]
    popularity_score: float | None


def upload_source(root: Path, file: UploadFile, media: Media) -> InputFile:
    name = Path(file.filename or "").name
    check_extension(name, media)
    receive = stage_audio if media == "audio" else stage
    return receive(root, name, iter(partial(file.file.read, 1024 * 1024), b""))


def music_preview(root: Path, path: Path) -> Path:
    output = root / "previews" / f"{audio_digest(path)}.mp3"
    if not output.exists():
        temp = root / "incoming" / f"{uuid4().hex}.mp3"
        try:
            run(
                [
                    *FFMPEG,
                    *LOCAL,
                    "-i",
                    str(path),
                    "-map",
                    "0:a:0",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "160k",
                    "-map_metadata",
                    "-1",
                    str(temp),
                ],
                180,
            )
            temp.replace(output)
        finally:
            temp.unlink(missing_ok=True)
    return output


def create_app(root: Path) -> FastAPI:
    media_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="media")
    refresh_lock = Lock()
    scan_lock = Lock()
    import_lock = Lock()
    automatic = os.getenv("VIDEOEDITOR_REFRESH", "on") != "off"
    stop = Event()
    music_wake = Event()
    music_busy = Event()
    music_retry = Event()
    player = Event()

    def request_organization() -> None:
        if collection.automatic(root):
            music_wake.set()

    def library_status() -> collection.Status:
        return collection.status(
            root,
            music_busy.is_set() or music_wake.is_set(),
            collection.NAVIDROME if player.is_set() else None,
        )

    def scheduled_music() -> None:
        request_organization()
        while not stop.is_set():
            music_wake.wait(30 if collection.automatic(root) else None)
            if stop.is_set():
                return
            music_busy.set()
            music_wake.clear()
            retry_before = datetime.now(UTC)
            if not music_retry.is_set():
                retry_before -= timedelta(hours=1)
            music_retry.clear()
            try:
                if collection.refresh(root, import_lock, retry_before, stop.is_set):
                    player.set()
                else:
                    player.clear()
            except collection.AlreadyScanning:
                logger.info("music_scan_already_running")
            finally:
                music_busy.clear()

    def update(selected: list[Feed]) -> list[str]:
        if not refresh_lock.acquire(blocking=False):
            raise Problem("A chart refresh is already running.")
        try:
            return refresh(root, selected)
        finally:
            refresh_lock.release()

    def scheduled_refresh() -> None:
        while not stop.is_set():
            ready = due_feeds(root)
            if ready and refresh_lock.acquire(blocking=False):
                try:
                    refresh(root, ready)
                finally:
                    refresh_lock.release()
            stop.wait(900)

    def scheduled_ingest() -> None:
        while not stop.is_set():
            if immich.status(root).albums and scan_lock.acquire(blocking=False):
                try:
                    transfers.scan(root, media_pool)
                except (Problem, KeyringError, ValidationError) as exc:
                    logger.warning("immich_scan_failed", extra={"reason": type(exc).__name__})
                finally:
                    scan_lock.release()
            stop.wait(transfers.SCAN_SECONDS)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        check_tools()
        initialize(root)
        transfers.recover(root, media_pool)
        workers = []
        if shared.enabled(root):
            workers.append(asyncio.create_task(asyncio.to_thread(scheduled_music)))
        if automatic:
            workers.append(asyncio.create_task(asyncio.to_thread(scheduled_refresh)))
        if transfers.enabled():
            workers.append(asyncio.create_task(asyncio.to_thread(scheduled_ingest)))
        try:
            yield
        finally:
            stop.set()
            music_wake.set()
            await asyncio.gather(*workers)
            media_pool.shutdown(wait=True)

    app = FastAPI(title="VideoEditor", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
    )
    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=4)

    @app.middleware("http")
    async def local_requests(request: Request, call_next: RequestResponseEndpoint) -> Response:
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD")
            and origin
            and origin != str(request.base_url).rstrip("/")
        ):
            return JSONResponse({"detail": "Use the local VideoEditor dashboard."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.exception_handler(Missing)
    async def missing(_: Request, exc: Missing) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Problem)
    @app.exception_handler(KeyringError)
    async def invalid(_: Request, exc: Problem | KeyringError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def invalid_input(
        _: Request, exc: ValidationError | RequestValidationError
    ) -> JSONResponse:
        issues = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        return JSONResponse({"detail": " · ".join(issues[:3])}, status_code=422)

    @app.get("/api/health")
    def health() -> PlainTextResponse:
        return PlainTextResponse("VideoEditor")

    @app.get("/api/studio")
    def studio() -> Dashboard:
        return Dashboard(
            clips=clips(root),
            edits=edits(root),
            sources=source_status(root),
            preferences=preferences(root),
            immich=immich.status(root),
            transfers=transfers.summary(root),
            ace=bool(os.getenv("ACE_STEP_URL")),
            refreshing=refresh_lock.locked(),
            daily=automatic,
        )

    @app.put("/api/preferences")
    def put_preferences(value: Preferences) -> Preferences:
        return save_preferences(root, value)

    @app.get("/api/music/library")
    def music_status() -> collection.Status:
        return library_status()

    @app.post("/api/music/library/scan")
    def scan_music() -> collection.Status:
        if not shared.enabled(root):
            raise Problem("Enable VIDEOEDITOR_MUSIC_LIBRARY and restart the editor to scan.")
        music_retry.set()
        music_wake.set()
        return library_status()

    @app.get("/api/tracks")
    def tracks(params: Request) -> list[BrowserTrack]:
        source = params.query_params.get("source")
        term = normalized(params.query_params.get("q", ""))
        entries = catalog(root)
        return [
            BrowserTrack(
                **song.model_dump(),
                styles=tuple(sorted(styles(song))),
                popularity_score=popularity(song),
            )
            for song in entries
            if (not source or any(c.source == source for c in song.sources))
            and (
                not term
                or term
                in normalized(
                    " ".join(
                        [
                            song.title,
                            song.artist or "",
                            song.local_name or "",
                            song.album or "",
                            song.library_format or "",
                            "lossless " + song.lossless.format if song.lossless else "",
                            *song.genres,
                            *styles(song),
                            song.language or "",
                            song.category or "",
                            *[c.platform for c in song.sources],
                        ]
                    )
                )
            )
        ]

    @app.post("/api/sources/refresh")
    def refresh_now() -> list[str]:
        return update([feed for feed in feeds() if feed.info.enabled])

    @app.post("/api/metadata")
    def add_listing(entry: Entry) -> list[str]:
        return import_entries(root, [entry])

    @app.post("/api/metadata/csv")
    def add_csv(
        file: UploadFile, source: Annotated[str, Query(min_length=1, max_length=80)]
    ) -> list[str]:
        raw = file.file.read(4_000_001)
        if len(raw) > 4_000_000:
            raise Problem("Select a CSV smaller than 4 MB.")
        try:
            return import_entries(root, parse_csv(raw, source))
        except (UnicodeDecodeError, csv.Error) as exc:
            raise Problem(f"Use valid UTF-8 CSV: {exc}") from exc

    @app.post("/api/audio")
    def import_audio(file: UploadFile, params: Request) -> Imported:
        link = params.query_params.get("link")
        identity: Song | None = None
        if link:
            item = track_by_id(catalog(root), link)
            if item.local:
                raise Problem("This song already has local audio.")
            identity = item
        upload = upload_source(root, file, "audio")
        with import_lock:
            result = index_audio(root, upload, identity, None)
        request_organization()
        return Imported(id=result.id, duplicate=result.duplicate)

    @app.put("/api/tracks/{track_id}")
    def edit_tags(track_id: Key, song: Song) -> str:
        with import_lock:
            key = retag(root, track_id, song)
        request_organization()
        return key

    def queue_music(task: Work) -> Job:
        def import_release(progress: Progress) -> list[str]:
            with import_lock:
                result = task(progress)
            request_organization()
            return result

        return enqueue(root, media_pool, import_release)

    @app.post("/api/tracks/{track_id}/download")
    def download_music(track_id: Key) -> Job:
        checked_release(track_by_id(catalog(root), track_id))
        return queue_music(partial(download_track, root, track_id))

    @app.post("/api/tracks/{track_id}/lossless")
    def fetch_lossless(track_id: Key) -> Job:
        checked_lossless(root, track_by_id(catalog(root), track_id))
        return queue_music(partial(download_lossless, root, track_id))

    @app.get("/api/tracks/{track_id}/lossless")
    def save_lossless(track_id: Key) -> FileResponse:
        track = track_by_id(catalog(root), track_id)
        release, edition = checked_lossless(root, track)
        if not track.lossless or not track.lossless.local or not track.origin:
            raise Missing("Download the lossless recording into Library first.")
        return FileResponse(
            lossless_path(root, edition),
            media_type=MIME[edition.format][0],
            filename=release_name(release, edition.format),
        )

    @app.get("/api/tracks/{track_id}/audio")
    def playable(track_id: Key) -> FileResponse:
        path, _ = get_audio(root, track_id)
        return FileResponse(music_preview(root, path), media_type="audio/mpeg")

    @app.get("/api/tracks/{track_id}/cover")
    def album_cover(track_id: Key) -> FileResponse:
        recording = published(root, track_id)
        if not recording or not recording.cover:
            raise Missing("This recording has no verified album cover.")
        path = shared.local_cover(root, recording.cover)
        if not verified_music_file(path, recording.cover):
            raise Missing("Cover changed or missing. Rescan the music library.")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/tracks/{track_id}/original")
    def downloaded_recording(track_id: Key) -> FileResponse:
        track = track_by_id(catalog(root), track_id)
        if not track.local_name:
            raise Missing("Link or download the full recording into Library first.")
        path, _ = original_audio(root, track_id)
        return FileResponse(
            path, media_type=MIME[path.suffix[1:].upper()][0], filename=track.local_name
        )

    @app.get("/api/tracks/{track_id}/mp3")
    def save_mp3(track_id: Key) -> FileResponse:
        track = track_by_id(catalog(root), track_id)
        path, _ = get_audio(root, track_id)
        name = shared.component(" - ".join(filter(None, (track.artist, track.title))), 125)
        return FileResponse(
            music_preview(root, path), media_type="audio/mpeg", filename=name + ".mp3"
        )

    @app.get("/api/tracks/{track_id}/analysis")
    def audio_analysis(track_id: Key) -> AudioAnalysis:
        return get_audio(root, track_id)[1]

    @app.post("/api/clips")
    def add_clip(file: UploadFile) -> Job:
        upload = upload_source(root, file, "video")
        return enqueue(root, media_pool, partial(ingest_video, root, upload))

    @app.get("/api/clips/{clip_id}/preview")
    def preview(clip_id: Key) -> FileResponse:
        _, clip = get_clip(root, clip_id)
        path = root / "previews" / f"{clip.id}.mp4"
        if not path.exists():
            raise Missing("Preview missing. Reimport the video to restore it.")
        return FileResponse(path, media_type="video/mp4")

    @app.post("/api/clips/{clip_id}/cut")
    def cut(clip_id: Key, settings: CutSettings) -> Cut:
        return plan_cut(get_clip(root, clip_id)[1].analysis, settings)

    @app.post("/api/clips/{clip_id}/matches")
    def matches(clip_id: Key, options: MatchRequest) -> MatchResult:
        return recommendations(root, get_clip(root, clip_id)[1], options)

    @app.get("/api/clips/{clip_id}/timing/{track_id}")
    def full_clip_timing(clip_id: Key, track_id: Key) -> Sync:
        """Audition a local track using the same full-length automatic cue as the export."""
        cut = plan_cut(get_clip(root, clip_id)[1].analysis, CutSettings())
        track = track_by_id(catalog(root), track_id)
        _, analysis = get_audio(root, track_id)
        choice = Choice(track_id=track_id, cue=None)
        return synchronize(cut, track, analysis, choice, "local", "Instagram Reels")

    @app.post("/api/clips/{clip_id}/exports")
    def build(clip_id: Key, options: RenderRequest) -> Job:
        get_clip(root, clip_id)
        return enqueue(root, media_pool, partial(render_batch, root, clip_id, options))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: Key) -> Job:
        return get_job(root, job_id)

    def render_file(edit_id: str) -> Path:
        path = root / "exports" / get_edit(root, edit_id).filename
        if not path.is_file():
            raise Missing("Export file is missing. Render this cut again.")
        return path

    @app.get("/api/exports/{edit_id}/video")
    def play_edit(edit_id: Key) -> FileResponse:
        return FileResponse(render_file(edit_id), media_type="video/mp4")

    @app.get("/api/exports/{edit_id}/download")
    def download_video(edit_id: Key) -> FileResponse:
        return FileResponse(
            render_file(edit_id), media_type="video/mp4", filename=f"VideoEditor-{edit_id[:8]}.mp4"
        )

    @app.get("/api/exports/{edit_id}/original-sound")
    def download_original_sound(edit_id: Key) -> FileResponse:
        edit = get_edit(root, edit_id)
        path = picture_path(root, edit.clip_id, edit.cut, edit.aspect)
        if not path.is_file():
            raise Missing("Original-sound edit is missing. Render this cut again.")
        return FileResponse(
            path, media_type="video/mp4", filename=f"VideoEditor-{edit_id[:8]}-OriginalSound.mp4"
        )

    @app.get("/api/exports/{edit_id}/sync")
    def sync_sheet(edit_id: Key) -> PlainTextResponse:
        edit = get_edit(root, edit_id)
        text = "\n".join(
            [
                f"VideoEditor • {edit.platform}",
                f"File  VideoEditor-{edit.id[:8]}.mp4",
                f"Song  {edit.title or 'Original sound'}",
                f"Artist  {edit.artist or 'Unspecified'}",
                f"Video accent  {edit.cut.focus:.3f} s",
                f"Suggested song start  {edit.sync.start:.3f} s",
                f"Timing  {edit.sync.method}",
                edit.sync.instructions,
                str(edit.source_url or ""),
            ]
        )
        return PlainTextResponse(
            text,
            headers={
                "Content-Disposition": f'attachment; filename="VideoEditor-{edit.id[:8]}-sync.txt"'
            },
        )

    @app.put("/api/immich")
    def connect_immich(config: immich.Connection) -> immich.Status:
        return immich.configure(root, config)

    @app.delete("/api/immich")
    def forget_immich() -> immich.Status:
        return immich.disconnect(root)

    @app.put("/api/immich/albums")
    def link_albums() -> immich.Albums:
        return immich.bind_albums(root)

    @app.get("/api/immich/phone")
    def phone_address() -> str:
        address = immich.phone_address(root)
        phone.verify_binding(address)
        return address

    @app.get("/api/immich/phone/status")
    def phone_status() -> phone.PhoneCheck:
        return phone.check(root)

    @app.get("/api/immich/transfers")
    def list_transfers() -> transfers.Overview:
        return transfers.summary(root)

    @app.post("/api/immich/sync")
    def sync_immich() -> transfers.Overview:
        with scan_lock:
            transfers.scan(root, media_pool)
        return transfers.summary(root)

    @app.post("/api/immich/transfers/{job_id}/retry")
    def retry_transfer(job_id: Key) -> Job:
        return transfers.resubmit(root, media_pool, job_id, "error")

    @app.post("/api/exports/{edit_id}/immich")
    def return_to_immich(edit_id: Key) -> Job:
        return transfers.queue_return(root, media_pool, edit_id)

    @app.get("/api/immich/videos")
    def immich_videos(params: Request) -> immich.Videos:
        albums = immich.status(root).albums
        return immich.search(
            immich.connect(root),
            params.query_params.get("q", ""),
            params.query_params.get("cursor"),
            albums.raw if albums and params.query_params.get("scope") != "all" else None,
        )

    @app.get("/api/immich/videos/{asset_id}/thumbnail")
    def thumbnail(asset_id: UUID) -> Response:
        raw = immich.thumbnail(root, asset_id)
        return Response(raw, media_type="image/webp" if raw.startswith(b"RIFF") else "image/jpeg")

    @app.post("/api/immich/videos/{asset_id}/verify")
    def verify_asset(asset_id: UUID) -> transfers.Verification:
        return transfers.verify_original(root, asset_id)

    @app.post("/api/immich/videos/{asset_id}")
    def use_asset(asset_id: UUID) -> Job:
        return transfers.queue_import(root, media_pool, asset_id)

    @app.post("/api/ace")
    def generate(options: ace.Generate) -> Job:
        def import_generated(progress: Progress) -> list[str]:
            with import_lock:
                return [ace.generate(root, options, progress)]

        return enqueue(root, media_pool, import_generated)

    if DIST.is_dir():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="dashboard")
    return app
