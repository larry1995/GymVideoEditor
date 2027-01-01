"""Bind each native player to one recording, independent of mutable catalog identifiers."""

import hashlib
import os
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from io import BufferedReader
from pathlib import Path
from threading import BoundedSemaphore, Lock, Timer
from time import monotonic
from typing import Annotated, NamedTuple
from uuid import UUID
from weakref import WeakValueDictionary

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import UUID4, StringConstraints
from starlette.types import Receive, Scope, Send

from .editing import export_path, verified_export
from .footage import checked_preview, preview_path
from .media import checked_media, encode_preview, file_revision
from .models import Missing, PublicProblem, Record
from .storage import database, get_audio, get_clip, get_edit, recording_digest

MAX_PLAYERS = 128
MAX_RETIRED = 65_536

type MediaPath = Annotated[
    str,
    StringConstraints(
        pattern=r"^/api/(clips/[a-f0-9]{32,64}/preview|exports/[a-f0-9]{32,64}/video|tracks/[a-f0-9]{32,64}/audio)$"
    ),
]


class Playback(Record):
    source: MediaPath
    view: UUID4


class Recording(NamedTuple):
    path: Path
    identity: str
    digest: str | None


class Grant(NamedTuple):
    host: str
    source: str
    recording: Recording
    file: BufferedReader
    digest: str
    files: ExitStack
    until: float
    expiry: Timer


def recording(root: Path, source: str) -> Recording:
    """Resolve a catalog key to its original recording and the exact rendition to play."""
    _, _, kind, key, _ = source.split("/")
    if kind == "exports":
        edit = get_edit(root, key)
        return Recording(export_path(root, edit.filename), edit.clip_id, edit.sha256)
    if kind == "clips":
        _, clip = get_clip(root, key)
        return Recording(preview_path(root, clip), clip.id, clip.analysis.preview_sha256)
    with database(root) as db:
        row = db.execute(
            """SELECT m.digest, json_extract(p.publication, '$.sha256') AS rendition
               FROM local_music m LEFT JOIN music_publications p ON p.digest=m.digest
               WHERE m.song_id=?""",
            (key,),
        ).fetchone()
    if row is None:
        raise Missing("Select a recording with local audio.")
    digest = row["rendition"] or row["digest"]
    return Recording(root / "previews" / f"{digest}.mp3", row["digest"], None)


@contextmanager
def checked_file(root: Path, path: Path) -> Iterator[BufferedReader]:
    if path.parent not in (root / "previews", root / "exports"):
        raise PublicProblem("Restore the local media folder and reopen the preview.")
    if not path.exists():
        raise Missing("Preview missing. Reimport the recording.")
    with checked_media(path) as source:
        yield source


class CheckedFileResponse(FileResponse):
    """Let Starlette parse ranges, but always stream from the handle already checked."""

    def __init__(self, file: BufferedReader, media_type: str, filename: str | None) -> None:
        self.file = file
        super().__init__(
            Path(str(file.name)),
            media_type=media_type,
            filename=filename,
            stat_result=os.fstat(file.fileno()),
        )

    @asynccontextmanager
    async def _open_file(self) -> AsyncIterator[anyio.AsyncFile[bytes]]:
        yield anyio.wrap_file(self.file)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # ASGI pathsend would reopen a potentially different file by name.
        extensions = dict(scope.get("extensions", {}))
        extensions.pop("http.response.pathsend", None)
        await super().__call__({**scope, "extensions": extensions}, receive, send)


class PlaybackResponse(CheckedFileResponse):
    def __init__(self, file: BufferedReader, filename: str | None) -> None:
        media = "audio/mpeg" if Path(str(file.name)).suffix == ".mp3" else "video/mp4"
        super().__init__(file, media, filename)


class PreviewHandles:
    """Own the read-only files for active players and retire their view IDs on exit."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = Lock()
        self._preparing: WeakValueDictionary[Path, Lock] = WeakValueDictionary()
        self._grants: dict[UUID, Grant] = {}
        self._slots = BoundedSemaphore(MAX_PLAYERS)
        self._retired: set[UUID] | None = set()

    @contextmanager
    def music_preview(self, track_id: str) -> Iterator[BufferedReader]:
        """Share preparation of each rendition, never the player's handle or read offset."""
        path, _ = get_audio(self.root, track_id)
        with checked_media(path) as music:
            digest = recording_digest(path, file_revision(music))
            output = self.root / "previews" / f"{digest}.mp3"
            with self._lock:
                prepare = self._preparing.setdefault(output, Lock())
            with prepare:
                if not output.exists():
                    encode_preview(
                        self.root,
                        output.name,
                        [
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
                        ],
                        180,
                    )
        with checked_file(self.root, output) as source:
            yield source

    def close(self) -> None:
        with self._lock:
            self._retired = None
            for grant in self._grants.values():
                grant.expiry.cancel()
                grant.files.close()
            self._grants.clear()

    def _renewable(self, view: UUID) -> Grant | None:
        """Under the lock, return the current grant or admit a new view."""
        prior = self._grants.get(view)
        if prior:
            if prior.until > monotonic():
                return prior
            self._release(view)
        if self._retired is None:
            raise HTTPException(409, "Restart VideoEditor on this PC to open new previews.")
        if view in self._retired:
            raise HTTPException(409, "Open the requested preview again.")
        return None

    def _release(self, view: UUID) -> None:
        if self._retired is not None:
            self._retired.add(view)
            # Client-generated IDs have no age. Close admission permanently before forgetting any.
            if len(self._retired) >= MAX_RETIRED:
                self._retired = None
        grant = self._grants.pop(view, None)
        if grant:
            grant.expiry.cancel()
            grant.files.close()

    def _expire(self, view: UUID, until: float) -> None:
        with self._lock:
            grant = self._grants.get(view)
            if grant and grant.until == until:
                self._release(view)

    def release(self, item: Playback) -> bool:
        with self._lock:
            self._release(item.view)
        return True

    def _capture(self, item: Playback, media: Recording, files: ExitStack) -> BufferedReader:
        if item.source.startswith("/api/exports/"):
            return files.enter_context(verified_export(self.root, media.path.name, media.digest))
        if item.source.startswith("/api/tracks/"):
            file = files.enter_context(self.music_preview(item.source.split("/")[3]))
            if Path(str(file.name)) != media.path:
                raise HTTPException(409, "Recording changed. Reopen the preview.")
            return file
        _, clip = get_clip(self.root, media.identity)
        if (preview_path(self.root, clip), clip.analysis.preview_sha256) != (
            media.path,
            media.digest,
        ):
            raise HTTPException(409, "Recording changed. Reopen the preview.")
        return files.enter_context(checked_preview(self.root, clip))

    def renew(self, request: Request, item: Playback) -> bool:
        host = request.headers["host"]
        view = item.view
        with self._lock:
            prior = self._renewable(view)
            if prior and (prior.host != host or prior.source != item.source):
                raise HTTPException(409, "Open the requested preview again.")
        try:
            media = recording(self.root, item.source)
        except Missing:
            if prior is None:
                raise
            self.release(item)
            raise HTTPException(409, "Recording changed. Reopen the preview.") from None
        with ExitStack() as files:
            if not prior:
                if not self._slots.acquire(blocking=False):
                    raise HTTPException(429, "Close unused preview tabs and retry in one minute.")
                files.callback(self._slots.release)
                file = self._capture(item, media, files)
                digest = media.digest or hashlib.file_digest(file, "sha256").hexdigest()
            with self._lock:
                if self._renewable(view) is not prior:
                    raise HTTPException(409, "Open the requested preview again.")
                if prior and prior.recording != media:
                    self._release(view)
                    raise HTTPException(409, "Recording changed. Reopen the preview.")
                until = monotonic() + 60
                timer = Timer(60, self._expire, args=(view, until))
                timer.daemon = True
                timer.start()
                if prior:
                    prior.expiry.cancel()
                    grant = prior._replace(until=until, expiry=timer)
                else:
                    grant = Grant(
                        host, item.source, media, file, digest, files.pop_all(), until, timer
                    )
                self._grants[view] = grant
        return True

    def permits(self, request: Request) -> bool:
        if request.method != "GET":
            return False
        token = request.query_params.get("view", "")
        if len(token) != 36 or request.scope["query_string"] != b"view=" + token.encode():
            return False
        try:
            view = UUID(token)
        except ValueError:
            return False
        with self._lock:
            current = self._grants.get(view)
            if current and current.until <= monotonic():
                self._release(view)
                return False
            if (
                not current
                or current.host != request.headers["host"]
                or current.source != request.scope["path"]
            ):
                return False
            request.state.playback_view = view
        return True

    def read(self, request: Request) -> Iterator[BufferedReader | None]:
        view = getattr(request.state, "playback_view", None)
        if not isinstance(view, UUID):
            yield None
            return
        with self._lock:
            grant = self._grants.get(view)
        if not grant:
            raise HTTPException(401, "Reopen the preview.")
        try:
            current = recording(self.root, grant.source)
        except Missing:
            current = None
        if current != grant.recording:
            with self._lock:
                self._release(view)
            raise HTTPException(401, "Recording changed. Reopen the preview.")
        path = grant.recording.path
        with checked_file(self.root, path) as file:
            with self._lock:
                active = self._grants.get(view)
                if not active or active.file is not grant.file or active.until <= monotonic():
                    raise HTTPException(401, "Reopen the preview.")
                if not os.path.samestat(os.fstat(file.fileno()), os.fstat(grant.file.fileno())):
                    raise HTTPException(401, "Recording changed. Reopen the preview.")
            if sys.platform != "win32":
                # Only Windows denies writes through the pinned handle.
                if hashlib.file_digest(file, "sha256").hexdigest() != grant.digest:
                    raise HTTPException(401, "Recording changed. Reopen the preview.")
                file.seek(0)
            yield file


def install_playback(app: FastAPI, previews: PreviewHandles) -> Callable[[Request], bool]:
    app.put("/api/playback")(previews.renew)
    app.delete("/api/playback")(previews.release)
    return previews.permits
