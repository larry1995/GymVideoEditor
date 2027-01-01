"""Loopback HTTP interface for the local studio. No video, audio or credentials leave via discovery."""

import asyncio
import csv
import hashlib
import logging
import os
import secrets
import sqlite3
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from io import BufferedReader
from pathlib import Path
from shutil import disk_usage
from threading import Event, Lock
from time import time
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from filelock import FileLock, Timeout
from keyring.errors import KeyringError
from pydantic import ValidationError
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import ace, collection, gym_reconcile, immich, inbox, jobs, media, phone, shared, transfers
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
from .editing import picture_path, synchronize, verified_export
from .footage import checked_preview, current_analysis, plan_cut, preview_path
from .jobs import Work, diagnostic, enqueue
from .library import index_audio, refresh_analysis, retag
from .matching import popularity, recommendations, styles
from .media import FFMPEG, InputFile, check_tools, run, stage, stage_audio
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
    PublicProblem,
    Record,
    RenderRequest,
    SessionAssignment,
    Song,
    SourceStatus,
    Sync,
    SystemSettings,
    Track,
    VideoInbox,
)
from .playback import (
    CheckedFileResponse,
    PlaybackResponse,
    PreviewHandles,
    install_playback,
)
from .pose import Progress
from .providers import Feed, feeds
from .rhythm import ANALYSIS_VERSION as AUDIO_VERSION
from .storage import (
    Media,
    assign_session,
    check_extension,
    clips,
    database,
    edits,
    get_audio,
    get_clip,
    get_edit,
    get_job,
    initialize,
    list_jobs,
    normalized,
    original_recording,
    preferences,
    published,
    require_space,
    reserve_video_space,
    save_preferences,
    system_settings,
    verified_music_file,
)

logger = logging.getLogger(__name__)
DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
# A browser can close a media range mid-stream. Windows Proactor shutdown then raises 10054.
SERVER_LOOP = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


class SystemStatus(Record):
    """Disk bytes, working H.264 encoders, configured server ping and FFmpeg subtitle support."""

    free_bytes: int
    total_bytes: int
    encoders: tuple[str, ...]
    immich_online: bool
    subtitles: bool
    settings: SystemSettings


def available_encoders() -> tuple[str, ...]:
    """A codec listed by FFmpeg may still lack a matching device or driver."""
    encoders: list[str] = []
    for key, codec in (
        ("cpu", "libx264"),
        ("nvenc", "h264_nvenc"),
        ("qsv", "h264_qsv"),
        ("amf", "h264_amf"),
    ):
        try:
            run(
                [
                    *FFMPEG,
                    "-f",
                    "lavfi",
                    "-i",
                    "color=size=320x240",
                    "-frames:v",
                    "1",
                    "-c:v",
                    codec,
                    "-f",
                    "null",
                    "-",
                ],
                8,
            )
        except Problem:
            logger.info("encoder_probe_failed", extra={"encoder": key})
        else:
            encoders.append(key)
    return tuple(encoders)


def replace_record(path: Path, content: bytes) -> None:
    temp = path.with_name(f"{uuid4().hex}.tmp")
    try:
        temp.write_bytes(content)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def launch_code(root: Path, port: int) -> str:
    """Grant one browser launch via a short-lived proof writable only by the local operator."""
    root.mkdir(parents=True, exist_ok=True)
    code = secrets.token_urlsafe(32)
    replace_record(root / ".studio-launch", hashlib.sha256(f"{port}/{code}".encode()).digest())
    return code


def consume_launch(root: Path, port: int, code: str) -> bool:
    if len(code) != 43:
        return False
    marker = root / ".studio-launch"
    try:
        if not 0 <= time() - marker.stat().st_mtime <= 90:
            return False
        if not secrets.compare_digest(
            marker.read_bytes(), hashlib.sha256(f"{port}/{code}".encode()).digest()
        ):
            return False
        marker.unlink()
        return True
    except FileNotFoundError:
        return False


@contextmanager
def studio_owner(root: Path) -> Iterator[None]:
    """Hold a kernel lock from before initialization through the final worker shutdown."""
    owner = FileLock(root / "studio.lock", timeout=0)
    try:
        owner.acquire()
    except Timeout:
        raise PublicProblem(
            "Another VideoEditor owns this data folder. Open the running studio."
        ) from None
    try:
        yield
    finally:
        owner.release()


def local_requests(app: ASGIApp, session_key: str, playable: Callable[[Request], bool]) -> ASGIApp:
    """Check credentials before routing. Stream ranges and browser disconnects directly."""

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        request = Request(scope)
        headers = request.headers
        port = scope["server"][1]
        host = headers.get("host", "").lower()
        origin = f"http://{host}"
        path = scope["path"]
        api = path.startswith("/api/")
        credential = headers.get("x-videoeditor-session", "")

        def authorized() -> bool:
            signed_in = secrets.compare_digest(credential.encode(), session_key.encode())
            if "view" not in request.query_params:
                return signed_in
            # Chrome's worker forwards ranges as a fetch with destination "empty".
            # It must present both the tab credential and the original active grant.
            destination = headers.get("sec-fetch-dest", "")
            return (
                destination in ("", "audio", "video") or (destination == "empty" and signed_in)
            ) and playable(request)

        async def protected_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                output = MutableHeaders(scope=message)
                disposition = output.get("content-disposition", "")
                if disposition.startswith("attachment; filename*="):
                    suffix = Path(disposition).suffix.lower()
                    if suffix in {".m4a", ".aac", ".mp3", ".flac", ".wav", ".mp4"}:
                        output["content-disposition"] = disposition.replace(
                            "attachment;", f'attachment; filename="VideoEditor{suffix}";', 1
                        )
                output["X-Content-Type-Options"] = "nosniff"
                # WebKit sends Origin: null on same-origin POSTs under no-referrer.
                output["Referrer-Policy"] = "same-origin"
                output["X-Frame-Options"] = "DENY"
                output["Cross-Origin-Resource-Policy"] = "same-origin"
                if api or path == "/launch":
                    output["Cache-Control"] = "private, no-store"
            await send(message)

        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            error = JSONResponse({"detail": "Local access only."}, status_code=403)
        elif len(headers.getlist("host")) != 1 or not any(
            host == f"{name}:{port}" or (port == 80 and host == name) for name in LOCAL_HOSTS
        ):
            error = JSONResponse({"detail": "Invalid local host."}, status_code=400)
        elif (
            (
                (request.method == "POST" or "origin" in headers)
                and headers.getlist("origin") != [origin]
            )
            or any(not value.startswith(origin + "/") for value in headers.getlist("referer"))
            or (
                api
                and path != "/api/health"
                and any(site != "same-origin" for site in headers.getlist("sec-fetch-site"))
            )
        ):
            error = JSONResponse(
                {"detail": "Use the local VideoEditor dashboard."}, status_code=403
            )
        elif api and path not in ("/api/health", "/api/session") and not authorized():
            error = JSONResponse(
                {"detail": "Open VideoEditor.cmd on this PC to sign in."}, status_code=401
            )
        else:
            await app(scope, receive, protected_send)
            return
        await error(scope, receive, protected_send)

    return serve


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


class BrowserVideos(immich.Videos):
    imported: tuple[UUID, ...]


class BrowserSync(transfers.Overview):
    completed: frozenset[str]


class BrowserTrack(Track):
    styles: tuple[str, ...]
    popularity_score: float | None


def video_chunks(root: Path, file: UploadFile) -> Iterator[bytes]:
    while chunk := file.file.read(1024 * 1024):
        require_space(root, len(chunk))
        yield chunk


def upload_source(root: Path, file: UploadFile, media: Media) -> InputFile:
    name = Path(file.filename or "").name
    check_extension(name, media)
    if media == "video":
        with reserve_video_space(root, file.size or 0):
            return stage(root, name, video_chunks(root, file))
    return stage_audio(root, name, iter(partial(file.file.read, 1024 * 1024), b""))


def create_app(root: Path) -> FastAPI:
    root = root.resolve()
    session_key = secrets.token_urlsafe(32)
    previews = PreviewHandles(root)
    Preview = Annotated[BufferedReader | None, Depends(previews.read)]
    login_lock = Lock()
    encoders = cache(available_encoders)
    health_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="health")
    health_lock = Lock()
    pending: tuple[str, Future[tuple[phone.PingStatus, str]]] | None = None
    media_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="media")
    refresh_lock = Lock()
    scan_lock = Lock()
    inbox_lock = Lock()
    import_lock = Lock()
    automatic = os.getenv("VIDEOEDITOR_REFRESH", "on") != "off"
    stop = Event()
    music_wake = Event()
    music_busy = Event()
    music_retry = Event()
    player = Event()

    def immich_online(address: str | None) -> bool:
        """Share a single in-flight probe. An offline server must not stall local settings."""
        nonlocal pending
        if not address:
            return False
        with health_lock:
            if pending is None or pending[1].done():
                pending = (address, health_pool.submit(phone.ping, address))
            target, result = pending
        if target != address:
            return False
        ready, _ = wait((result,), timeout=0.75)
        return bool(ready) and result.result()[0] == "pong"

    @cache
    def subtitles_available() -> bool:
        return b" subtitles " in run([*FFMPEG, "-filters"], 10)

    def request_organization() -> None:
        if collection.automatic(root):
            music_wake.set()

    def library_status() -> collection.Status:
        result = collection.status(
            root,
            music_busy.is_set() or music_wake.is_set(),
            collection.NAVIDROME if player.is_set() else None,
        )
        # Scan history can include FFmpeg stderr and local paths from earlier versions.
        issues = tuple(
            collection.Issue(
                name=Path(issue.name).name,
                state=issue.state,
                message="Check the artist and title, then rescan."
                if issue.state == "review"
                else "Check the recording and library permissions, then rescan.",
            )
            for issue in result.issues
        )
        message = "Check the music library and rescan." if result.message else None
        return result.model_copy(update={"issues": issues, "message": message})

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
            raise PublicProblem("A chart refresh is already running.")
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
            if (
                transfers.enabled()
                and immich.status(root).albums
                and scan_lock.acquire(blocking=False)
            ):
                try:
                    transfers.scan(root, media_pool)
                    if (root / "gym-worker" / "reconcile.sqlite3").is_file():
                        gym_reconcile.tick(root)
                except (OSError, sqlite3.Error, Problem, KeyringError, ValidationError) as exc:
                    logger.warning("immich_scan_failed", extra={"reason": type(exc).__name__})
                finally:
                    scan_lock.release()
            stop.wait(transfers.SCAN_SECONDS)

    def scheduled_inbox() -> None:
        while not stop.wait(inbox.SETTLE_SECONDS):
            try:
                with inbox_lock:
                    if inbox.video_settings(root).automatic:
                        inbox.scan_video(root, media_pool)
            except (OSError, sqlite3.Error, Problem, ValidationError) as exc:
                logger.warning("video_inbox_failed", extra={"reason": type(exc).__name__})

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        check_tools()
        with studio_owner(root), media_pool, health_pool, closing(previews):
            initialize(root)
            transfers.recover(root, media_pool)
            jobs.recover(root, media_pool)
            workers = [asyncio.create_task(asyncio.to_thread(scheduled_inbox))]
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

    app = FastAPI(
        title="VideoEditor",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)
    app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=4)
    app.add_middleware(
        local_requests, session_key=session_key, playable=install_playback(app, previews)
    )

    app.include_router(gym_reconcile.router(root))

    @app.exception_handler(Missing)
    async def missing(_: Request, exc: Missing) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Problem)
    @app.exception_handler(KeyringError)
    async def invalid(_: Request, exc: Problem | KeyringError) -> JSONResponse:
        return JSONResponse({"detail": diagnostic(exc)}, status_code=422)

    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.Error)
    async def storage_error(_: Request, exc: OSError | sqlite3.Error) -> JSONResponse:
        return JSONResponse({"detail": diagnostic(exc)}, status_code=503)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def invalid_input(
        _: Request, exc: ValidationError | RequestValidationError
    ) -> JSONResponse:
        message = (
            diagnostic(exc)
            if isinstance(exc, ValidationError)
            else "Invalid request. Check the required fields and values."
        )
        return JSONResponse({"detail": message}, status_code=422)

    @app.get("/launch", include_in_schema=False)
    def launch() -> HTMLResponse:
        """The fragment never reaches HTTP logs or a Referer. Remove it before loading the app."""
        return HTMLResponse("""<!doctype html><meta charset="utf-8"><title>VideoEditor</title>
<p>Opening VideoEditor…</p><script>
const [code, page] = location.hash.slice(1).split("/");
history.replaceState(null, "", "/launch");
fetch("/api/session", {method:"POST", headers:{"X-VideoEditor-Launch":code},
                       credentials:"omit", mode:"same-origin", redirect:"error"})
  .then(async response => {
    const key = response.headers.get("X-VideoEditor-Session");
    if (!response.ok || !key) throw new Error();
    sessionStorage.setItem("studio", key);
    await navigator.serviceWorker.register("/studio-worker.js");
    await navigator.serviceWorker.ready;
    location.replace(page === "music" ? "/#music" : "/");
  }).catch(() => document.querySelector("p").textContent = "Run VideoEditor.cmd again to sign in.");
</script>""")

    @app.post("/api/session")
    def login(request: Request) -> Response:
        """Exchange a one-use launcher code for an origin- and tab-local header credential."""
        port = request.scope["server"][1]
        with login_lock:
            if not consume_launch(root, port, request.headers.get("x-videoeditor-launch", "")):
                return JSONResponse(
                    {"detail": "Launch expired. Reopen VideoEditor.cmd."}, status_code=401
                )
        return Response(status_code=204, headers={"X-VideoEditor-Session": session_key})

    @app.get("/api/health")
    def health() -> PlainTextResponse:
        return PlainTextResponse("VideoEditor")

    @app.get("/api/system")
    def system() -> SystemStatus:
        disk = disk_usage(root)
        address = immich.connection_status(root).address
        return SystemStatus(
            free_bytes=disk.free,
            total_bytes=disk.total,
            encoders=encoders(),
            immich_online=immich_online(address),
            subtitles=subtitles_available(),
            settings=system_settings(root),
        )

    @app.put("/api/system")
    def put_system(value: SystemSettings) -> SystemSettings:
        """Atomically replace the full settings record and return the saved preferences."""
        replace_record(root / "system-settings.json", value.model_dump_json().encode())
        return value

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
            raise PublicProblem("Enable VIDEOEDITOR_MUSIC_LIBRARY and restart the editor to scan.")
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
            raise PublicProblem("Select a CSV smaller than 4 MB.")
        try:
            return import_entries(root, parse_csv(raw, source))
        except (UnicodeDecodeError, csv.Error) as exc:
            raise PublicProblem("Use a valid UTF-8 CSV with correctly quoted fields.") from exc

    @app.post("/api/audio")
    def import_audio(file: UploadFile, params: Request) -> Imported:
        link = params.query_params.get("link")
        identity: Song | None = None
        if link:
            item = track_by_id(catalog(root), link)
            if item.local:
                raise PublicProblem("This song already has local audio.")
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

    def response_files() -> Iterator[ExitStack]:
        with ExitStack() as files:
            yield files

    ResponseFiles = Annotated[ExitStack, Depends(response_files)]

    def checked_music(files: ExitStack, path: Path, digest: str) -> BufferedReader:
        """Catalog hashes can be cached. Recheck the open file and keep it through delivery."""
        source = files.enter_context(media.checked_media(path))
        if media.checked_digest(path, source) != digest:
            raise PublicProblem("Music file changed. Restore it and rescan the library.")
        return source

    @app.get("/api/tracks/{track_id}/lossless")
    def save_lossless(track_id: Key, files: ResponseFiles) -> FileResponse:
        track = track_by_id(catalog(root), track_id)
        release, edition = checked_lossless(root, track)
        if not track.lossless or not track.lossless.local or not track.origin:
            raise Missing("Download the lossless recording into Library first.")
        return CheckedFileResponse(
            checked_music(files, lossless_path(root, edition), edition.sha256),
            media_type=MIME[edition.format][0],
            filename=release_name(release, edition.format),
        )

    def audio_file(track_id: Key, grant: Preview) -> Iterator[BufferedReader]:
        if grant is not None:
            yield grant
            return
        with previews.music_preview(track_id) as audio:
            yield audio

    @app.get("/api/tracks/{track_id}/audio")
    def playable(audio: Annotated[BufferedReader, Depends(audio_file)]) -> FileResponse:
        return PlaybackResponse(audio, None)

    @app.get("/api/tracks/{track_id}/cover")
    def album_cover(track_id: Key, files: ResponseFiles) -> FileResponse:
        recording = published(root, track_id)
        if not recording or not recording.cover:
            raise Missing("This recording has no verified album cover.")
        path = shared.local_cover(root, recording.cover)
        if not verified_music_file(path, recording.cover):
            raise Missing("Cover changed or missing. Rescan the music library.")
        return CheckedFileResponse(checked_music(files, path, recording.cover), "image/jpeg", None)

    @app.get("/api/tracks/{track_id}/original")
    def downloaded_recording(track_id: Key, files: ResponseFiles) -> FileResponse:
        recording = original_recording(root, track_id)
        if not recording["name"]:
            raise Missing("Link or download the full recording into Library first.")
        path = root / recording["path"]
        suffix = check_extension(path.name, "audio")
        return CheckedFileResponse(
            checked_music(files, path, recording["digest"]),
            media_type=MIME[suffix[1:].upper()][0],
            filename=recording["name"],
        )

    @app.get("/api/tracks/{track_id}/mp3")
    def save_mp3(
        track_id: Key, audio: Annotated[BufferedReader, Depends(audio_file)]
    ) -> FileResponse:
        track = track_by_id(catalog(root), track_id)
        name = shared.component(" - ".join(filter(None, (track.artist, track.title))), 125)
        return PlaybackResponse(audio, name + ".mp3")

    @app.get("/api/tracks/{track_id}/analysis")
    def audio_analysis(track_id: Key) -> AudioAnalysis:
        """An explicit analysis request also upgrades a selected song when scans are disabled."""
        _, analysis = get_audio(root, track_id)
        if analysis.analysis_version < AUDIO_VERSION:
            with import_lock:
                refresh_analysis(root, track_id)
                _, analysis = get_audio(root, track_id)
            if analysis.analysis_version < AUDIO_VERSION:
                raise PublicProblem("The recording changed during analysis. Rescan the library.")
        return analysis

    @app.get("/api/video/inbox")
    def video_inbox() -> VideoInbox:
        return inbox.video_settings(root)

    @app.put("/api/video/inbox")
    def set_video_inbox(value: VideoInbox) -> VideoInbox:
        with inbox_lock:
            return inbox.configure_video(root, value)

    @app.post("/api/video/inbox/scan")
    def scan_video_inbox() -> list[Job]:
        with inbox_lock:
            return inbox.scan_video(root, media_pool)

    @app.post("/api/clips")
    def add_clip(file: UploadFile) -> Job:
        # Check free space and finish staging before the next local copy can spend it.
        with inbox_lock:
            upload = upload_source(root, file, "video")
        return jobs.queue_video(root, media_pool, upload, "browser")

    @app.put("/api/clips/{clip_id}/session")
    def move_clip(clip_id: Key, value: SessionAssignment) -> Clip:
        return assign_session(root, clip_id, value.session)

    @app.get("/api/clips/{clip_id}/thumbnail")
    def clip_thumbnail(clip_id: Key) -> Response:
        _, clip = get_clip(root, clip_id)
        path = preview_path(root, clip)
        with checked_preview(root, clip):
            image = run(
                [
                    *FFMPEG,
                    *media.LOCAL,
                    "-format_whitelist",
                    "mov",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=320:320:force_original_aspect_ratio=decrease",
                    "-c:v",
                    "mjpeg",
                    "-f",
                    "image2pipe",
                    "pipe:1",
                ],
                30,
            )
        if not image:
            raise PublicProblem("No thumbnail frame. Reimport this video.")
        return Response(image, media_type="image/jpeg")

    def original_clip(clip_id: Key) -> Iterator[BufferedReader]:
        path, clip = get_clip(root, clip_id)
        if path.parent != root / "video":
            raise PublicProblem("Unexpected original location. Check the library.")
        with media.checked_media(path) as source:
            if media.checked_digest(path, source) != clip.id:
                raise PublicProblem("The original video changed. Restore it before downloading.")
            yield source

    @app.get("/api/clips/{clip_id}/original")
    def download_clip(
        clip_id: Key, video: Annotated[BufferedReader, Depends(original_clip)]
    ) -> FileResponse:
        _, clip = get_clip(root, clip_id)
        return PlaybackResponse(video, clip.name)

    def clip_file(clip_id: Key, grant: Preview) -> Iterator[BufferedReader]:
        if grant is not None:
            yield grant
            return
        _, clip = get_clip(root, clip_id)
        with checked_preview(root, clip) as video:
            yield video

    @app.get("/api/clips/{clip_id}/preview")
    def preview(video: Annotated[BufferedReader, Depends(clip_file)]) -> FileResponse:
        return PlaybackResponse(video, None)

    def editing_clip(clip_id: Key) -> Clip:
        """Serialize a legacy clock upgrade with imports and renders before computing any cut."""
        _, clip = get_clip(root, clip_id)
        if current_analysis(clip):
            return clip
        media_pool.submit(jobs.refresh_saved, root, clip_id, lambda _value, _msg: None).result()
        return get_clip(root, clip_id)[1]

    @app.post("/api/clips/{clip_id}/cut")
    def cut(clip_id: Key, settings: CutSettings) -> Cut:
        return plan_cut(editing_clip(clip_id).analysis, settings)

    @app.post("/api/clips/{clip_id}/matches")
    def matches(clip_id: Key, options: MatchRequest) -> MatchResult:
        return recommendations(root, editing_clip(clip_id), options)

    @app.get("/api/clips/{clip_id}/timing/{track_id}")
    def full_clip_timing(clip_id: Key, track_id: Key) -> Sync:
        """Audition a local track using the same full-length automatic cue as the export."""
        cut = plan_cut(editing_clip(clip_id).analysis, CutSettings())
        track = track_by_id(catalog(root), track_id)
        analysis = audio_analysis(track_id)
        choice = Choice(track_id=track_id, cue=None)
        return synchronize(cut, track, analysis, choice, "local", "Instagram Reels")

    @app.post("/api/clips/{clip_id}/exports")
    def build(clip_id: Key, options: RenderRequest) -> Job:
        get_clip(root, clip_id)
        return jobs.queue_render(root, media_pool, clip_id, options)

    @app.get("/api/jobs")
    def history() -> list[Job]:
        return list_jobs(root)

    @app.post("/api/jobs/{job_id}/cancel")
    def stop_job(job_id: Key) -> Job:
        return jobs.cancel(root, job_id)

    @app.post("/api/jobs/{job_id}/retry")
    def retry_job(job_id: Key) -> Job:
        previous = get_job(root, job_id)
        if not previous.retryable:
            return previous
        if previous.kind in ("import", "return"):
            return transfers.resubmit(root, media_pool, job_id, previous.status)
        return jobs.resume(root, media_pool, job_id, ("error", "cancelled"))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: Key) -> Job:
        return get_job(root, job_id)

    def render_file(edit_id: Key, grant: Preview) -> Iterator[BufferedReader]:
        if grant is not None:
            yield grant
            return
        edit = get_edit(root, edit_id)
        with verified_export(root, edit.filename, edit.sha256) as video:
            yield video

    def original_file(edit_id: Key) -> Iterator[BufferedReader]:
        edit = get_edit(root, edit_id)
        path = picture_path(root, edit.clip_id, edit.cut, edit.aspect)
        with verified_export(root, path.name, edit.original_sha256) as video:
            yield video

    @app.get("/api/exports/{edit_id}/video")
    def play_edit(video: Annotated[BufferedReader, Depends(render_file)]) -> FileResponse:
        return PlaybackResponse(video, None)

    @app.get("/api/exports/{edit_id}/download")
    def download_video(
        edit_id: Key, video: Annotated[BufferedReader, Depends(render_file)]
    ) -> FileResponse:
        return PlaybackResponse(video, f"VideoEditor-{edit_id[:8]}.mp4")

    @app.get("/api/exports/{edit_id}/original-sound")
    def download_original_sound(
        edit_id: Key, video: Annotated[BufferedReader, Depends(original_file)]
    ) -> FileResponse:
        return PlaybackResponse(video, f"VideoEditor-{edit_id[:8]}-OriginalSound.mp4")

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
    def sync_immich() -> BrowserSync:
        with scan_lock:
            scan = transfers.scan_raw(root, media_pool)
            return BrowserSync(**transfers.summary(root).model_dump(), completed=scan.completed)

    @app.post("/api/immich/transfers/{job_id}/retry")
    def retry_transfer(job_id: Key) -> Job:
        return transfers.resubmit(root, media_pool, job_id, "error")

    @app.post("/api/exports/{edit_id}/immich")
    def return_to_immich(edit_id: Key) -> Job:
        return transfers.queue_return(root, media_pool, edit_id)

    @app.get("/api/immich/videos")
    def immich_videos(params: Request) -> BrowserVideos:
        client = immich.connect(root)
        scope = params.query_params.get("scope", "raw")
        if scope not in ("raw", "all"):
            raise PublicProblem("Choose Gym_Raw or All videos.")
        page = immich.search(
            client,
            params.query_params.get("q", ""),
            params.query_params.get("cursor"),
            None if scope == "all" else immich.checked_albums(root, client).raw,
        )
        # Labels are hints only. Opening an alias still validates the selected album and bytes.
        with database(root) as db:
            imported = tuple(
                item.id
                for item in page.items
                if (job := jobs.content_job(db, item.checksum)) and job.status == "done"
            )
        return BrowserVideos(items=page.items, next=page.next, imported=imported)

    @app.get("/api/immich/videos/{asset_id}/thumbnail")
    def thumbnail(asset_id: UUID) -> Response:
        raw = immich.thumbnail(root, asset_id)
        return Response(raw, media_type="image/webp" if raw.startswith(b"RIFF") else "image/jpeg")

    @app.post("/api/immich/videos/{asset_id}/verify")
    def verify_asset(asset_id: UUID) -> transfers.Verification:
        return transfers.verify_original(root, asset_id)

    @app.post("/api/immich/videos/{asset_id}")
    def use_asset(asset_id: UUID, params: Request) -> Job:
        scope = params.query_params.get("scope", "raw")
        selected = params.query_params.get("album_id")
        if scope == "raw":
            albums = immich.status(root).albums
            if not albums or (selected is not None and selected != str(albums.raw)):
                raise PublicProblem("The selected Gym_Raw album changed. Refresh and select again.")
            return transfers.queue_import(root, media_pool, asset_id, str(albums.raw))
        if scope != "all" or selected is not None:
            raise PublicProblem("Choose Gym_Raw or All videos.")
        return transfers.queue_import(root, media_pool, asset_id, "")

    @app.post("/api/ace")
    def generate(options: ace.Generate) -> Job:
        def import_generated(progress: Progress) -> list[str]:
            with import_lock:
                return [ace.generate(root, options, progress)]

        return enqueue(root, media_pool, import_generated)

    if DIST.is_dir():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="dashboard")
    return app
