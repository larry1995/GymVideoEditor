"""Local studio boundaries exercised with disposable HTTP servers, media and editor data."""

import hashlib
import logging
import os
import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx2 as httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from starlette.middleware.base import RequestResponseEndpoint

from videoeditor import api, immich, immich_media, network, providers
from videoeditor.api import SERVER_LOOP, Dashboard, Imported, SystemStatus, create_app, launch_code
from videoeditor.editing import picture_path, publish_render, render_batch, staging_file
from videoeditor.footage import describe, plan_cut, preview_path
from videoeditor.jobs import ingest_video
from videoeditor.library import index_audio
from videoeditor.media import FFMPEG, discard_upload, publish_upload, run, stage, stage_audio
from videoeditor.models import Clip, Edit, Entry, Job, PublicProblem, RenderRequest, Rep
from videoeditor.pose import FPS, Sample
from videoeditor.storage import (
    database,
    get_clip,
    get_edit,
    get_job,
    initialize,
    now,
    save_clip,
    save_job,
)

from . import studio_client
from .media_samples import percussion, video
from .test_workflow import completed

if sys.platform == "win32":
    import _winapi


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC", "VIDEOEDITOR_MUSIC_LIBRARY"):
        monkeypatch.setenv(key, "off")
    monkeypatch.delenv("IMMICH_API_KEY", raising=False)
    monkeypatch.delenv("IMMICH_URL", raising=False)


@contextmanager
def serving(app: FastAPI) -> Iterator[str]:
    host = "127.0.0.1"
    with socket.create_server((host, 0)) as listener:
        port = int(listener.getsockname()[1])
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=host,
                port=port,
                loop=SERVER_LOOP,
                access_log=False,
                proxy_headers=False,
                log_level="warning",
            )
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        try:
            deadline = monotonic() + 12
            while not server.started:
                assert thread.is_alive() and monotonic() < deadline
                sleep(0.01)
            yield f"http://{host}:{port}"
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()


def directory_alias(target: Path, link: Path) -> None:
    if sys.platform == "win32":
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_studio_access_settings_and_exclusive_recovery(tmp_path: Path) -> None:
    root = tmp_path / "owner"
    with (
        serving(create_app(root)) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=45) as browser,
    ):
        assert browser.get("/api/health").text == "VideoEditor"
        for path in (
            "/api/studio",
            "/api/system",
            "/api/exports/0/video",
            "/api/clips/0/preview",
            "/api/tracks/0/audio",
            "/api/immich/videos/0/thumbnail",
        ):
            assert browser.get(path).status_code == 401
        assert browser.get("/launch").headers["referrer-policy"] == "same-origin"
        assert browser.post("/api/session", headers={"origin": url}).status_code == 401
        port = httpx.URL(url).port
        assert port is not None
        other = {"X-VideoEditor-Launch": launch_code(root, port + 1), "origin": url}
        assert browser.post("/api/session", headers=other).status_code == 401
        code = {"X-VideoEditor-Launch": launch_code(root, port)}
        for invalid_origin in ({}, {"origin": "null"}, {"origin": f"http://127.0.0.1:{port + 1}"}):
            assert (
                browser.post("/api/session", headers={**code, **invalid_origin}).status_code == 403
            )
        browser.headers["origin"] = url
        accepted = browser.post("/api/session", headers=code)
        assert accepted.status_code == 204
        assert "set-cookie" not in accepted.headers
        token = accepted.headers["X-VideoEditor-Session"]
        assert (
            browser.get("/api/studio", headers={"cookie": f"studio_{port}={token}"}).status_code
            == 401
        )
        browser.headers["X-VideoEditor-Session"] = token
        assert browser.post("/api/session", headers=code).status_code == 401
        del browser.headers["origin"]
        assert browser.post("/api/clips").status_code == 403
        assert browser.post("/api/clips", headers={"origin": "null"}).status_code == 403
        for headers in (
            {"origin": "http://localhost:8731"},
            {"sec-fetch-site": "same-site"},
            {"referer": url + ".invalid/"},
            {"sec-fetch-site": "cross-site"},
        ):
            assert browser.get("/api/studio", headers=headers).status_code == 403
            assert browser.put("/api/system", headers=headers, json={}).status_code == 403
        for host in ("testserver", "example.invalid", "127.0.0.1:1", "127.0.0.1@localhost"):
            assert browser.get("/api/health", headers={"host": host}).status_code == 400
        status = SystemStatus.model_validate(browser.get("/api/system").raise_for_status().json())
        assert 0 < status.free_bytes <= status.total_bytes
        assert "cpu" in status.encoders and not status.immich_online
        value = {
            "concurrency": 2,
            "encoder": "qsv",
            "resolution": "4k",
            "background": False,
            "reserve_gb": 10,
        }
        assert browser.put("/api/system", json=value).raise_for_status().json() == value
        for bad in (
            {"concurrency": True},
            {"concurrency": 5},
            {"encoder": "invalid"},
            {"resolution": "720p"},
            {"reserve_gb": -1},
            {"background": 1},
            {"extra": 1},
        ):
            assert browser.put("/api/system", json={**value, **bad}).status_code == 422
        assert browser.put("/api/system", json={}).status_code == 422
        pending = save_job(
            root, Job(id=uuid4().hex, status="running", message="Working", progress=0.25)
        )
        alias = tmp_path / "alias"
        directory_alias(root, alias)
        with pytest.raises(PublicProblem, match="owns this data"), TestClient(create_app(alias)):
            pytest.fail("Second owner started")
        assert get_job(root, pending.id) == pending
    with studio_client(root) as restarted:
        assert restarted.get("/api/system").json()["settings"] == value
        assert get_job(root, pending.id).status == "error"


def test_offline_probe_does_not_delay_local_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = FastAPI()
    started, release = Event(), Event()

    @service.get("/api/server/ping")
    def stalled() -> dict[str, str]:
        started.set()
        release.wait(4)
        return {"res": "pong"}

    with serving(service) as address, studio_client(tmp_path) as editor:
        assert editor.get("/api/system").raise_for_status().json()["encoders"]
        monkeypatch.setenv("IMMICH_URL", address)
        monkeypatch.setenv("IMMICH_API_KEY", "fixture-key")
        try:
            before = monotonic()
            status = editor.get("/api/system").raise_for_status()
            assert started.is_set() and not status.json()["immich_online"]
            assert monotonic() - before < 2
        finally:
            release.set()


def test_direct_transport_redaction_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    service = FastAPI()
    calls: list[str] = []
    private = "private-fixture-marker"

    @service.api_route("/{operation}", methods=["GET", "POST"])
    def respond(operation: str, request: Request) -> Response:
        calls.append(operation)
        assert request.headers.get("x-api-key") == private
        if operation == "redirect":
            return Response(status_code=307, headers={"location": "/sink"})
        return Response(private, status_code=401 if operation == "denied" else 503)

    headers = {"x-api-key": private}
    with serving(service) as address:
        monkeypatch.setenv("HTTP_PROXY", address + "/sink")
        monkeypatch.setenv("NO_PROXY", "")
        caplog.set_level(logging.INFO, logger="httpx2")
        with pytest.raises(PublicProblem, match="credentials"):
            network.request("GET", address.replace("://", "://user:password@"), headers, None)
        for op, status in (("redirect", 307), ("denied", 401), ("transient", 503)):
            with pytest.raises(PublicProblem, match=f"HTTP {status}") as failure:
                network.request("GET", address + "/" + op + "?q=" + private, headers, None)
            assert private not in str(failure.value) and address not in str(failure.value)
        with pytest.raises(PublicProblem, match="HTTP 503"):
            network.request("POST", address + "/login", headers, private.encode())
        assert calls == ["redirect", "denied", "transient", "transient", "transient", "login"]
        assert private not in caplog.text and address not in caplog.text
    with studio_client(tmp_path) as client:
        unsupported = client.post("/api/clips", files={"file": (private + ".txt", b"invalid")})
        assert unsupported.status_code == 422 and "Unsupported video" in unsupported.text
        assert private not in unsupported.text and ".mov" in unsupported.text
        invalid = client.put(
            "/api/immich", json={"url": "http://user:password@localhost", "key": private}
        )
        assert (
            invalid.status_code == 422
            and "password" not in invalid.text
            and private not in invalid.text
        )
        invalid = client.post("/api/clips", files={"file": (private + ".mov", b"invalid")})
        recorded = completed(client, Job.model_validate(invalid.json()))
        assert recorded.status == "error" and "FFprobe" in recorded.message
        assert private not in recorded.message and str(tmp_path) not in recorded.message
        assert not any(
            record.exc_info for record in caplog.records if record.name == "videoeditor.jobs"
        )


def test_public_fetch_honors_proxy_and_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    service, proxy = FastAPI(), FastAPI()

    @service.get("/feed")
    def feed() -> Response:
        return Response(b"direct")

    @proxy.middleware("http")
    async def route(request: Request, _next: RequestResponseEndpoint) -> Response:
        assert request.scope["raw_path"].startswith(b"http://127.0.0.1:")
        assert "x-api-key" not in request.headers and "authorization" not in request.headers
        return Response(b"proxied")

    with serving(service) as address, serving(proxy) as intermediary:
        monkeypatch.setenv("http_proxy", intermediary)
        monkeypatch.setenv("no_proxy", "")
        assert network.fetch(address + "/feed") == b"proxied"
        assert (
            network.request("GET", address + "/feed", {"x-api-key": "fixture"}, None) == b"direct"
        )
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        assert network.fetch(address + "/feed") == b"direct"


def test_refresh_failures_keep_provider_text_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    service = FastAPI()
    private = "https://private.invalid/feed?key=fixture-secret"

    @service.get("/feed")
    def malformed() -> Response:
        return Response("today\nRank,Artist,Title\n" + private)

    with serving(service) as address, studio_client(tmp_path) as editor:
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        info = next(feed.info for feed in providers.feeds() if feed.info.id == "shazam-viral")

        def read_feed() -> list[Entry]:
            return providers.shazam_entries(network.fetch(address + "/feed"), None)

        def status() -> str | None:
            response = editor.get("/api/studio").raise_for_status()
            assert "fixture-secret" not in response.text
            sources = Dashboard.model_validate(response.json()).sources
            return next(source.error for source in sources if source.id == info.id)

        monkeypatch.setattr(api, "feeds", lambda: [providers.Feed(info, read_feed)])
        with database(tmp_path) as db:
            db.execute("INSERT INTO refreshes VALUES(?,NULL,?,?)", (info.id, now(), private))
        assert status()
        response = editor.post("/api/sources/refresh").raise_for_status()
        (failure,) = response.json()
        with database(tmp_path) as db:
            stored = db.execute(
                "SELECT error FROM refreshes WHERE source=?", (info.id,)
            ).fetchone()[0]
        assert stored and stored == status() and stored in failure
        errors = [record for record in caplog.records if record.msg == "provider_failed"]
        assert len(errors) == 1 and not errors[0].exc_info
        for text in (failure, stored, str(vars(errors[0]))):
            assert "fixture-secret" not in text and "private.invalid" not in text


def rendered(root: Path) -> Edit:
    initialize(root)
    source = video(root / "video" / "fixture.mp4")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    clip = Clip(
        id=digest,
        name="fixture.mp4",
        created=now(),
        analysis=describe(
            [Sample(None, 0.5, 0.1, 0.0)] * (6 * FPS), 6, 320, 240, (), True
        ).model_copy(update={"preview_sha256": digest}),
    )
    save_clip(root, clip, source)
    spec = RenderRequest.model_validate(
        {
            "settings": {},
            "mode": "social",
            "platform": "Instagram Reels",
            "aspect": "source",
            "choices": [{"track_id": None}],
        }
    )
    old_cut = plan_cut(clip.analysis, spec.settings).model_copy(update={"picture_version": 2})
    old_picture = picture_path(root, clip.id, old_cut, spec.aspect)
    old_picture.write_bytes(b"unverified legacy picture")
    (edit_id,) = render_batch(root, clip.id, spec, lambda _value, _message: None)
    assert old_picture.read_bytes() == b"unverified legacy picture"
    return get_edit(root, edit_id)


def test_repetition_guard_reaches_cut_and_render_job(tmp_path: Path) -> None:
    edit = rendered(tmp_path)
    path, clip = get_clip(tmp_path, edit.clip_id)
    rep = Rep(start=1, effort=2, lockout=3, end=4)
    analysis = clip.analysis.model_copy(update={"reps": (rep,)})
    save_clip(tmp_path, clip.model_copy(update={"analysis": analysis}), path)
    base = f"/api/clips/{clip.id}"
    boundaries = {"keep_start": 2, "keep_end": 5}
    with studio_client(tmp_path) as editor:
        cut = editor.post(base + "/cut", json=boundaries)
        assert cut.status_code == 422 and "detected repetition" in cut.text
        queued = editor.post(
            base + "/exports",
            json={
                "settings": boundaries,
                "mode": "social",
                "platform": edit.platform,
                "aspect": edit.aspect,
                "choices": [{"track_id": None}],
            },
        )
        result = completed(editor, Job.model_validate(queued.raise_for_status().json()))
        assert result.status == "error" and result.message == cut.json()["detail"]


def test_export_integrity_ranges_legacy_and_links(tmp_path: Path) -> None:
    edit = rendered(tmp_path)
    path = tmp_path / "exports" / edit.filename
    data = path.read_bytes()
    assert edit.sha256 == edit.original_sha256 == hashlib.sha256(data).hexdigest()
    base = f"/api/exports/{edit.id}"
    with studio_client(tmp_path) as client:
        part = client.get(base + "/video", headers={"range": "bytes=4-31"})
        assert part.status_code == 206 and part.content == data[4:32]
        stamp = path.stat()
        path.write_bytes(bytes(len(data)))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        for action in ("video", "original-sound", "download"):
            assert client.get(base + "/" + action).status_code == 422
        path.write_bytes(data)
        link = tmp_path / "second.mp4"
        link.hardlink_to(path)
        assert client.get(base + "/video").status_code == 422
        link.unlink()
        outside = tmp_path / "external"
        path.parent.rename(outside)
        directory_alias(outside, path.parent)
        assert client.get(base + "/download").status_code == 422
        assert (outside / edit.filename).read_bytes() == data
        legacy = edit.model_dump_json(exclude={"sha256", "original_sha256"})
        with database(tmp_path) as db:
            db.execute("UPDATE edits SET record=? WHERE id=?", (legacy, edit.id))
        assert client.get("/api/studio").status_code == 200
        assert "predates" in client.get(base + "/download").text
        assert "predates" in client.post(base + "/immich").text


def test_session_preview_files_reject_links_and_populated_junctions(tmp_path: Path) -> None:
    root = tmp_path / "editor"
    edit = rendered(root)
    previews = root / "previews"
    clip = preview_path(root, get_clip(root, edit.clip_id)[1])
    clip.write_bytes(get_clip(root, edit.clip_id)[0].read_bytes())
    signal = percussion(tmp_path / "Fixture - Pulse.wav", 120, 20)
    data = signal.read_bytes()
    audio = previews / f"{hashlib.sha256(data).hexdigest()}.mp3"
    with studio_client(root) as editor:
        imported = editor.post("/api/audio", files={"file": (signal.name, data)})
        track = Imported.model_validate(imported.raise_for_status().json())
        routes = {
            f"/api/tracks/{track.id}/audio": audio,
            f"/api/tracks/{track.id}/mp3": audio,
            f"/api/clips/{edit.clip_id}/preview": clip,
        }
        headers = {"Range": "bytes=4-31"}
        for route, path in routes.items():
            response = editor.get(route, headers=headers)
            assert response.status_code == 206 and response.content == path.read_bytes()[4:32]
            if route.endswith("/mp3"):
                disposition = response.headers["Content-Disposition"]
                assert 'filename="VideoEditor.mp3"' in disposition
                assert "Fixture%20-%20Pulse.mp3" in disposition
            alias = tmp_path / "second"
            alias.hardlink_to(path)
            assert editor.get(route, headers=headers).status_code == 422
            alias.unlink()

        outside = tmp_path / "external"
        previews.rename(outside)
        directory_alias(outside, previews)
        for path in (audio, clip):
            (outside / path.name).write_bytes(b"unrelated synthetic media")
        for route in routes:
            denied = editor.get(route)
            assert denied.status_code == 422 and b"unrelated" not in denied.content


def test_queued_media_cannot_replace_an_original_or_publish_changed_bytes(tmp_path: Path) -> None:
    edit = rendered(tmp_path)
    path, clip = get_clip(tmp_path, edit.clip_id)
    original = path.with_name(f"{clip.id}.mp4")
    path.rename(original)
    save_clip(tmp_path, clip, original)
    data = original.read_bytes()
    identity = original.stat()

    def reject_before_analysis(_value: float, _message: str) -> None:
        pytest.fail("The decoder received an unverified upload.")

    changed = stage(tmp_path, "clip.mp4", [data])
    changed.temp.write_bytes(bytes(len(data)))
    os.utime(changed.temp, ns=(identity.st_atime_ns, changed.identity.st_mtime_ns))
    with pytest.raises(PublicProblem, match="Staged upload changed"):
        ingest_video(tmp_path, changed, reject_before_analysis)

    exchanged = stage(tmp_path, "clip.mp4", [data])
    exchanged.temp.rename(tmp_path / "moved")
    exchanged.temp.write_bytes(data)
    with pytest.raises(PublicProblem, match="Staged upload changed"):
        ingest_video(tmp_path, exchanged, reject_before_analysis)
    assert exchanged.temp.read_bytes() == data

    linked = stage(tmp_path, "clip.mp4", [data])
    alias = tmp_path / "linked"
    alias.hardlink_to(linked.temp)
    with pytest.raises(PublicProblem, match="linked"):
        ingest_video(tmp_path, linked, reject_before_analysis)
    assert alias.read_bytes() == data
    assert not list((tmp_path / "previews").iterdir())
    assert get_clip(tmp_path, clip.id) == (original, clip)
    duplicate = stage(tmp_path, "clip.mp4", [data])
    publish_upload(duplicate, original)
    discard_upload(duplicate)
    assert os.path.samestat(identity, original.stat()) and original.read_bytes() == data

    signal = percussion(tmp_path / "Fixture - Pulse.wav", 120, 20)
    audio = stage_audio(tmp_path, signal.name, [signal.read_bytes()])
    audio.temp.write_bytes(b"changed")
    with pytest.raises(PublicProblem, match="Staged upload changed"):
        index_audio(tmp_path, audio, None, None)
    assert not list((tmp_path / "audio").iterdir())
    with database(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM local_music").fetchone()[0] == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows directory share modes")
def test_render_directory_stays_pinned_before_first_open(tmp_path: Path) -> None:
    root = tmp_path / "editor"
    initialize(root)
    folder = root / "incoming"
    outside = tmp_path / "external"
    outside.mkdir()
    with staging_file(root, f"{uuid4().hex}.mp4") as output:
        assert not output.exists()
        try:
            folder.rename(root / "moved")
        except PermissionError as denied:
            assert denied.winerror in (5, 32)
        else:
            directory_alias(outside, folder)
        run([*FFMPEG, "-f", "lavfi", "-i", "color=size=64x64", "-frames:v", "1", str(output)], 15)
        assert not list(outside.iterdir()) and output.stat().st_size > 0
        with pytest.raises(PermissionError):
            folder.rename(root / "moved")
    assert not list(folder.iterdir())
    folder.rename(root / "released")


def test_render_staging_rejects_directory_aliases(tmp_path: Path) -> None:
    outside = tmp_path / "external"
    outside.mkdir()
    clean = tmp_path / "clean"
    clean.mkdir()
    directory_alias(outside, clean / "incoming")
    with pytest.raises(PublicProblem, match="Unsafe render"):
        rendered(clean)
    with studio_client(clean) as editor:
        for route, name in (("clips", "fixture.mp4"), ("audio", "fixture.wav")):
            rejected = editor.post("/api/" + route, files={"file": (name, b"synthetic")})
            assert rejected.status_code == 422 and "staging" in rejected.text
    assert not list(outside.iterdir())

    root = tmp_path / "mix"
    edit = rendered(root)
    with studio_client(root) as editor:
        signal = percussion(root / "Fixture - Pulse.wav", 120, 20)
        response = editor.post("/api/audio", files={"file": (signal.name, signal.read_bytes())})
        track = Imported.model_validate(response.raise_for_status().json())
        (root / "previews").rename(root / "old-previews")
        directory_alias(outside, root / "previews")
        assert editor.get(f"/api/tracks/{track.id}/audio").status_code == 422
        assert not list(outside.iterdir())
    spec = RenderRequest.model_validate(
        {
            "settings": {},
            "mode": "local",
            "platform": edit.platform,
            "aspect": edit.aspect,
            "choices": [{"track_id": track.id}],
            "permission": True,
        }
    )
    (root / "incoming").rename(root / "unused")
    directory_alias(outside, root / "incoming")
    with pytest.raises(PublicProblem, match="Unsafe render"):
        render_batch(root, edit.clip_id, spec, lambda _value, _message: None)
    assert not list(outside.iterdir())
    name = f"{uuid4().hex}.mp4"
    (outside / name).write_bytes(b"outside")
    with pytest.raises(PublicProblem, match="Unsafe render"):
        publish_render(root, root / "incoming" / name, name)
    assert (outside / name).read_bytes() == b"outside" and not (root / "exports" / name).exists()


@pytest.mark.parametrize("sharing", ["shared", "link and member"])
def test_album_changes_during_delivery_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, sharing: str
) -> None:
    edit = rendered(tmp_path)
    path = tmp_path / "exports" / edit.filename
    payload = path.read_bytes()
    checksum = immich_media.fingerprints(path).checksum
    service = FastAPI()
    raw, edited, asset = uuid4(), uuid4(), uuid4()
    member = immich.Member(user=immich.Item(id=uuid4()), role="owner")
    viewer = immich.Member(user=immich.Item(id=uuid4()), role="viewer")
    events: list[str] = []
    uploads: list[bytes] = []
    original = immich.Original(
        id=asset,
        type="VIDEO",
        originalFileName="fixture.mp4",
        fileCreatedAt=edit.created,
        duration=6000,
        isOffline=False,
        isTrashed=False,
        checksum=checksum,
        fileModifiedAt=edit.created,
    )

    @service.get("/api/server/ping")
    def ping() -> dict[str, str]:
        return {"res": "pong"}

    @service.get("/api/albums")
    def albums(request: Request) -> list[immich.Album]:
        assert request.headers["x-api-key"] == "fixture-key"
        events.append("albums")
        before_upload = (
            events[-2:] == ["lookup", "albums"] and not uploads and "restored" not in events
        )
        before_link = events[-2:] == ["inspect", "albums"] and events.count("inspect") == 1
        return [
            immich.Album(
                id=raw,
                albumName=immich.RAW_ALBUM,
                albumUsers=[member],
                hasSharedLink=False,
                shared=sharing == "shared" and before_upload,
                assetCount=0,
            ),
            immich.Album(
                id=edited,
                albumName=immich.EDITED_ALBUM,
                albumUsers=[member, viewer] if sharing != "shared" and before_link else [member],
                hasSharedLink=sharing != "shared" and before_upload,
                shared=(sharing == "shared" and before_link)
                or (events[-2:] == ["link", "albums"] and events.count("link") == 1),
                assetCount=0,
            ),
        ]

    @service.post("/api/assets/bulk-upload-check")
    def lookup() -> JSONResponse:
        events.append("lookup")
        if uploads:
            return JSONResponse(
                {
                    "results": [
                        {
                            "id": "edit",
                            "action": "reject",
                            "assetId": str(asset),
                            "reason": "duplicate",
                        }
                    ]
                }
            )
        return JSONResponse({"results": [{"id": "edit", "action": "accept"}]})

    @service.post("/api/assets")
    def upload(assetData: UploadFile, request: Request) -> dict[str, str]:
        assert request.headers["x-immich-checksum"] == checksum
        assert events[-2:] == ["lookup", "albums"]
        events.append("upload")
        uploads.append(assetData.file.read())
        return {"id": str(asset), "status": "created"}

    @service.get(f"/api/assets/{asset}")
    def inspect() -> immich.Original:
        events.append("inspect")
        return original

    @service.get(f"/api/assets/{asset}/original")
    def stream() -> Response:
        return Response(payload, media_type="video/mp4")

    @service.put(f"/api/albums/{edited}/assets")
    def link() -> JSONResponse:
        assert events[-1] == "albums"
        events.append("link")
        if "outage" in events:
            return JSONResponse({}, status_code=504 if events.count("link") == 6 else 503)
        if events.count("link") < 3:
            return JSONResponse({}, status_code=503)
        return JSONResponse([{"id": str(asset), "success": False, "error": "duplicate"}])

    with serving(service) as address:
        monkeypatch.setenv("IMMICH_URL", address)
        monkeypatch.setenv("IMMICH_API_KEY", "fixture-key")
        monkeypatch.setenv("HTTP_PROXY", address + "/unused-proxy")
        monkeypatch.setenv("NO_PROXY", "")
        bound = immich.Albums(raw=raw, edited=edited, address=address)
        (tmp_path / "immich-albums.json").write_text(bound.model_dump_json(), encoding="utf-8")
        client = immich.connect(tmp_path)
        local = immich_media.download(tmp_path, client, original, lambda _amount, _message: None)
        assert local.path.read_bytes() == payload
        with studio_client(tmp_path) as editor:
            assert editor.get("/api/system").json()["immich_online"] is True
            path.write_bytes(b"exchanged")
            queued = editor.post(f"/api/exports/{edit.id}/immich").raise_for_status()
            job = completed(editor, Job.model_validate(queued.json()))
            assert job.status == "error" and "lookup" not in events
            path.write_bytes(payload)
            retry = f"/api/immich/transfers/{job.id}/retry"
            blocked = completed(editor, Job.model_validate(editor.post(retry).json()))
            assert blocked.status == "error" and not uploads
            assert "shared" in blocked.message and events[-2:] == ["lookup", "albums"]
            events.append("restored")
            blocked = completed(editor, Job.model_validate(editor.post(retry).json()))
            assert blocked.status == "error" and uploads == [payload] and "link" not in events
            assert "shared" in blocked.message and events[-2:] == ["inspect", "albums"]
            events.append("restored")
            blocked = completed(editor, Job.model_validate(editor.post(retry).json()))
            assert blocked.status == "error" and "shared" in blocked.message
            assert events[-3:] == ["albums", "link", "albums"]
            events.append("restored")
            done = completed(editor, Job.model_validate(editor.post(retry).json()))
            assert done.status == "done" and done.results == (str(asset),)
            assert events[-4:] == ["albums", "link", "albums", "link"]
            assert events.count("upload") == 1 and events.count("link") == 3
            warnings = [record for record in caplog.records if record.msg == "retry_http"]
            assert len(warnings) == 2
            for warning in warnings:
                assert vars(warning)["operation"] == "Immich album update"
                assert vars(warning)["status"] == 503 and vars(warning)["attempt"] == 1
            events.append("outage")
            with pytest.raises(network.NetworkProblem, match="HTTP 504"):
                immich_media.add_to_album(tmp_path, client, bound, asset)
            assert events[-7:] == ["outage"] + ["albums", "link"] * 3
