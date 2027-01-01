"""Exercise real file sharing between HTTP response headers and the final bytes."""

import errno
import hashlib
import os
import sys
import wave
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import HttpUrl
from starlette.types import Message, Receive, Scope, Send

from videoeditor import library, media, releases, shared
from videoeditor.api import create_app, launch_code
from videoeditor.editing import picture_path
from videoeditor.models import MusicSource, Song
from videoeditor.storage import database, get_clip, initialize, now

from .test_safety import rendered


def recordings(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, tuple[str, Path, str, str]]:
    initialize(root)
    shared.setup(root)
    signal = BytesIO()
    with wave.open(signal, "wb") as output:
        output.setparams((1, 2, 22050, 0, "NONE", "uncompressed"))
        output.writeframes((b"\x00\x40" * 100 + bytes(21850)) * 40)
    song = Song(title="Pulse", artist="Fixture", duration=20)
    url = HttpUrl("https://fixture.invalid/pulse")
    receipt = MusicSource(url=url, terms=url, notice="Fixture", credit="Fixture")
    upload = media.stage_audio(root, "Source.wav", [signal.getvalue()])
    key = library.index_audio(root, upload, song, receipt).id
    audio = root / "audio" / f"{upload.digest}.wav"
    flac = media.run(["ffmpeg", "-v", "error", "-i", str(audio), "-f", "flac", "pipe:1"], 20)
    edition = releases.LosslessEdition(
        format="FLAC", size_bytes=len(flac), sha256=hashlib.sha256(flac).hexdigest()
    )
    lossless = root / "audio" / f"{edition.sha256}.flac"
    lossless.write_bytes(flac)
    release = releases.Release(
        song=song, source="wired", asset="fixture", sha256=upload.digest, lossless=edition
    )
    monkeypatch.setitem(releases.BY_ID, key, release)
    jpeg = BytesIO()
    Image.new("RGB", (16, 16)).save(jpeg, "JPEG")
    digest = hashlib.sha256(jpeg.getvalue()).hexdigest()
    cover = shared.local_cover(root, digest)
    cover.write_bytes(jpeg.getvalue())
    publication = shared.Publication(
        source=upload.digest,
        file="Pulse.wav",
        sha256=upload.digest,
        cover=digest,
        title="Pulse",
        artist="Fixture",
        album=None,
        genres=(),
        release_id=None,
        recording_id=None,
        analysis=None,
    )
    (shared.library(root) / publication.file).write_bytes(signal.getvalue())
    with database(root) as db:
        db.execute(
            """INSERT INTO music_publications(digest,preferred,publication,state,updated)
               VALUES(?,?,?,'ready',?)""",
            (upload.digest, lossless.name, publication.model_dump_json(), now()),
        )
    prefix = f"/api/tracks/{key}"
    return {
        "original": (f"{prefix}/original", audio, "audio/wav", "Source.wav"),
        "lossless": (f"{prefix}/lossless", lossless, "audio/flac", "Fixture - Pulse.flac"),
        "cover": (f"{prefix}/cover", cover, "image/jpeg", ""),
    }


@pytest.mark.parametrize("kind", ["clip", "original-sound", "original", "lossless", "cover"])
def test_checked_response(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    for setting in ("VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC", "VIDEOEDITOR_MUSIC_LIBRARY"):
        monkeypatch.setenv(setting, "off")
    if kind in ("clip", "original-sound"):
        edit = rendered(tmp_path)
        mime = "video/mp4"
        if kind == "clip":
            path, clip = get_clip(tmp_path, edit.clip_id)
            endpoint, name = f"/api/clips/{clip.id}/original", clip.name
        else:
            path = picture_path(tmp_path, edit.clip_id, edit.cut, edit.aspect)
            endpoint = f"/api/exports/{edit.id}/original-sound"
            name = f"VideoEditor-{edit.id[:8]}-OriginalSound.mp4"
    else:
        endpoint, path, mime, name = recordings(tmp_path, monkeypatch)[kind]

    expected = path.read_bytes()
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"!" * len(expected))
    app = create_app(tmp_path)
    advertise_pathsend = False

    async def watched(scope: Scope, receive: Receive, send: Send) -> None:
        delivering = False

        async def observe(message: Message) -> None:
            nonlocal delivering
            assert message["type"] != "http.response.pathsend"
            await send(message)
            if scope.get("path") != endpoint or sys.platform != "win32":
                return
            if message["type"] == "http.response.start" and message["status"] in (200, 206):
                delivering = True
                try:
                    replacement.replace(path)
                except PermissionError as exc:
                    assert exc.winerror in (5, 32)
            if delivering and message["type"] == "http.response.body" and replacement.exists():
                try:
                    with path.open("r+b"):
                        raise AssertionError("Writable during delivery")
                except PermissionError as exc:
                    assert exc.errno == errno.EACCES

        if advertise_pathsend and scope.get("path") == endpoint:
            extensions = {**scope.get("extensions", {}), "http.response.pathsend": {}}
            scope = {**scope, "extensions": extensions}
        await app(scope, receive, observe)

    host = "http://127.0.0.1"
    with TestClient(watched, base_url=host, client=("127.0.0.1", 50000)) as client:
        client.headers.update({"Origin": host, "Accept-Encoding": "identity"})
        assert client.get(endpoint).status_code == 401
        session = client.post(
            "/api/session", headers={"X-VideoEditor-Launch": launch_code(tmp_path, 80)}
        )
        client.headers["X-VideoEditor-Session"] = session.raise_for_status().headers[
            "X-VideoEditor-Session"
        ]
        assert client.get(endpoint, headers={"Origin": "http://127.0.0.1:81"}).status_code == 403
        full = client.get(endpoint)
        assert full.content != b"!" * len(expected), "Returned the late replacement"
        assert full.status_code == 200 and full.content == expected
        assert full.headers["content-type"] == mime
        if name:
            assert name in unquote(full.headers["content-disposition"])
        else:
            assert "content-disposition" not in full.headers
        advertise_pathsend = True
        assert client.get(endpoint).raise_for_status().content == expected
        part = client.get(endpoint, headers={"Range": "bytes=4-31"})
        assert part.status_code == 206 and part.content == expected[4:32]
        assert part.headers["content-range"] == f"bytes 4-31/{len(expected)}"
        multi = client.get(endpoint, headers={"Range": "bytes=0-15,-16"})
        assert multi.status_code == 206
        assert multi.headers["content-type"].startswith("multipart/byteranges")
        assert expected[:16] in multi.content and expected[-16:] in multi.content
        assert replacement.exists() and path.read_bytes() == expected
        alias = tmp_path / "extra-link"
        alias.hardlink_to(path)
        assert client.get(endpoint).status_code in (404, 422)
        alias.unlink()
        before = path.stat()
        path.write_bytes(replacement.read_bytes())
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert client.get(endpoint, headers={"Range": "bytes=4-31"}).status_code in (404, 422)
        replacement.write_bytes(expected)
        replacement.replace(path)
        assert path.read_bytes() == expected
