"""Exercise the authenticated host, actual FFmpeg decodes and disposable loopback Immich APIs."""

import hashlib
import os
import shutil
import struct
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from multiprocessing import get_context
from pathlib import Path
from threading import Barrier, Event
from time import sleep
from typing import NamedTuple
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request, Response

from videoeditor import (
    footage,
    gym_reconcile,
    gym_worker,
    immich,
    immich_media,
    inbox,
    jobs,
    media,
    storage,
    transfers,
)
from videoeditor.models import Job, PublicProblem, VideoInbox
from videoeditor.storage import (
    database,
    get_clip,
    get_job,
    initialize,
    list_jobs,
    save_clip,
    update_progress,
)

from . import studio_client
from . import test_gym_guard as guard
from .media_samples import video
from .test_publication import interrupted_browser
from .test_safety import directory_alias, rendered, serving
from .test_workflow import completed


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for setting in ("VIDEOEDITOR_REFRESH", "VIDEOEDITOR_MUSIC_LIBRARY", "VIDEOEDITOR_IMMICH_SYNC"):
        monkeypatch.setenv(setting, "off")
    for key in (
        "IMMICH_URL",
        "IMMICH_API_KEY",
        "VIDEOEDITOR_INCOMING",
        "VIDEOEDITOR_GYM_RECONCILE",
    ):
        monkeypatch.delenv(key, raising=False)
    editor = tmp_path / "editor"
    initialize(editor)
    model = Path("data/models/pose_landmarker_lite.task")
    shutil.copyfile(model, editor / "models" / model.name)
    return editor


def camera(path: Path) -> Path:
    media.run(
        [
            *media.FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=96x160:r=120:d=1",
            "-vf",
            r"select=lt(n\,50)+not(mod(n\,3)),format=yuv420p10le",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx265",
            "-threads",
            "1",
            "-x265-params",
            "pools=none:frame-threads=1:log-level=error",
            "-tag:v",
            "hvc1",
            "-color_trc",
            "arib-std-b67",
            "-color_primaries",
            "bt2020",
            "-colorspace",
            "bt2020nc",
            "-metadata",
            "creation_time=2026-05-02T03:04:05Z",
            str(path),
        ],
        30,
    )
    return path


def test_watched_video_and_browser_share_verified_content(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "LocalSend"
    monkeypatch.setenv("VIDEOEDITOR_INCOMING", str(folder))
    with studio_client(root) as client:
        route = "/api/video/inbox"
        options = {"folder": None, "automatic": False}
        assert client.put(route, json=options).raise_for_status().json() == options
        assert client.get(route).json() == options and folder.is_dir()
        alias = tmp_path / "directory-alias"
        directory_alias(root / "exports", alias)
        for unsafe in (root, root / "exports", root / "incoming", tmp_path, alias):
            assert (
                client.put(route, json={"folder": str(unsafe), "automatic": True}).status_code
                == 422
            )
        source = folder / "clip.MOV"
        payload = camera(tmp_path / "fixture.mov").read_bytes()
        source.write_bytes(payload[:100])
        (folder / "ignored.part.mov").write_bytes(payload)
        (folder / "linked.mov").hardlink_to(tmp_path / "fixture.mov")
        scan = route + "/scan"
        assert client.post(scan).raise_for_status().json() == []
        source.write_bytes(payload)
        assert client.post(scan).json() == []
        assert client.post(scan).json() == []
        sleep(inbox.SETTLE_SECONDS + 0.1)
        (queued,) = client.post(scan).raise_for_status().json()
        done = completed(client, Job.model_validate(queued))
        assert done.status == "done" and done.kind == "inbox", done
        digest = hashlib.sha256(payload).hexdigest()
        assert done.results == (digest,) and source.read_bytes() == payload
        original, clip = get_clip(root, digest)
        assert original.read_bytes() == payload and original.stat().st_nlink == 1
        assert clip.analysis.height > clip.analysis.width and clip.source == "inbox"
        assert clip.captured_at and clip.session == "2026-05-02"
        base = f"/api/clips/{digest}"
        assert client.get(base + "/thumbnail").raise_for_status().content.startswith(b"\xff\xd8")
        assert client.get(base + "/original").raise_for_status().content == payload
        ranged = client.get(base + "/original", headers={"Range": "bytes=0-63"})
        assert ranged.status_code == 206 and ranged.content == payload[:64]
        assert (
            client.put(base + "/session", json={"session": "Evening A"}).json()["session"]
            == "Evening A"
        )
        assert client.put(base + "/session", json={"session": None}).json()["session"] is None
        duplicate = client.post("/api/clips", files={"file": ("copy.mp4", payload)})
        assert duplicate.raise_for_status().json()["id"] == done.id
        assert len(client.get("/api/jobs").json()) == 1 and client.post(scan).json() == []
        assert get_clip(root, digest)[1].session is None
        alias_file = tmp_path / "alias"
        alias_file.hardlink_to(original)
        assert client.get(base + "/original").status_code == 422
        assert client.post("/api/clips", files={"file": ("copy.mp4", payload)}).status_code == 422
        assert alias_file.read_bytes() == payload
        alias_file.unlink()
        original.rename(tmp_path / "removed.mov")
        # An unavailable old working copy must not block later files or admit renamed outputs.
        shutil.copyfile(footage.preview_path(root, clip), folder / "proxy-copy.mp4")
        gym = root / "exports" / "Gym" / "session" / "0123456789ab"
        gym.mkdir(parents=True)
        output = video(gym / "training.mp4")
        receipt = gym_worker.Receipt(
            revision=gym.name, digests=(immich_media.fingerprints(output).digest,), recipe="fixture"
        )
        gym_worker.save(gym / "verified.json", receipt.model_dump_json())
        shutil.copyfile(output, folder / "renamed.mp4")
        later = video(folder / "second.mov")
        assert client.post(scan).raise_for_status().json() == []
        sleep(inbox.SETTLE_SECONDS + 0.1)
        (fresh,) = client.post(scan).raise_for_status().json()
        new_clip = completed(client, Job.model_validate(fresh))
        assert new_clip.results == (immich_media.fingerprints(later).digest,)
        assert len(list_jobs(root)) == 2 and client.post(scan).json() == []
        with database(root) as db:
            assert db.execute("SELECT SUM(excluded) FROM video_inputs").fetchone()[0] == 2
        recovered = client.post("/api/clips", files={"file": ("copy.mp4", payload)})
        assert recovered.raise_for_status().json()["id"] == done.id
        assert original.read_bytes() == payload and original.stat().st_nlink == 1
        assert get_clip(root, digest)[1].session is None and get_job(root, done.id) == done
        assert not list((root / "incoming").iterdir())


def test_inbox_detects_changed_copy_and_rejects_outputs(
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "usb.m4v"
    source.write_bytes(b"partial")
    stage = media.stage
    blocked: list[bool] = []

    def changing(directory: Path, name: str, chunks: Iterable[bytes]) -> media.InputFile:
        result = stage(directory, name, chunks)
        try:
            source.write_bytes(b"changed")
        except PermissionError:
            blocked.append(True)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(media, "stage", changing)
        if os.name == "nt":
            upload = inbox.copy_video(root, source, inbox.revision(source))
            assert blocked and source.read_bytes() == b"partial"
            media.discard_upload(upload)
        else:
            with pytest.raises(PublicProblem, match="changed"):
                inbox.copy_video(root, source, inbox.revision(source))
    old = inbox.revision(source)
    source.write_bytes(b"different transfer")
    with pytest.raises(PublicProblem, match="changed"):
        inbox.copy_video(root, source, old)
    assert not list((root / "incoming").iterdir())
    hashes = immich_media.fingerprints(source)
    immich_media.exclude(root, "fixture", "returned", hashes.checksum)
    with studio_client(root) as client:
        upload_data = {"file": ("renamed.m4v", source.read_bytes())}
        assert client.post("/api/clips", files=upload_data).status_code == 422
        assert not list_jobs(root)
        settings = {
            "concurrency": 1,
            "reserve_gb": 1024,
            "resolution": "1080p",
            "encoder": "cpu",
            "background": True,
        }
        client.put("/api/system", json=settings).raise_for_status()
        short = client.post("/api/clips", files={"file": ("low.mov", b"insufficient")})
        assert short.status_code == 422 and "space" in short.text
        assert not list((root / "incoming").iterdir())


def test_cancel_retry_restart_and_media_errors(root: Path, tmp_path: Path) -> None:
    src = tmp_path / "4k.m4v"
    media.run(
        [
            *media.FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "color=s=3840x2160:r=3:d=1",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-preset",
            "ultrafast",
            str(src),
        ],
        30,
    )
    payload = src.read_bytes()
    with studio_client(root) as client:
        # Occupy the only worker so cancellation always precedes decoding.
        gate = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(gate.wait, 12)
            try:
                staged = media.stage(root, src.name, [payload])
                job = jobs.queue_video(root, pool, staged, "browser")
                assert job.cancelable
                path = f"/api/jobs/{job.id}"
                stopped = client.post(path + "/cancel").raise_for_status().json()
                assert stopped["status"] == "cancelled" and stopped["retryable"]
            finally:
                gate.set()
        assert get_job(root, job.id).status == "cancelled"
        assert not list((root / "video").iterdir())
        retried = Job.model_validate(client.post(path + "/retry").raise_for_status().json())
        done = completed(client, retried)
        assert done.status == "done" and done.attempt == 2 and done.id == job.id, done
        original, clip = get_clip(root, done.results[0])
        assert original.read_bytes() == payload and clip.analysis.width == 3840
        manifest = tmp_path / "list.mov"
        manifest.write_text("ffconcat version 1.0\nfile 4k.m4v\n", encoding="ascii")
        with pytest.raises(PublicProblem, match="FFprobe"):
            media.probe(manifest)
        malformed = client.post("/api/clips", files={"file": ("invalid.mov", b"not footage")})
        failed = completed(client, Job.model_validate(malformed.raise_for_status().json()))
        assert failed.status == "error" and failed.retryable and "FFprobe" in failed.message
        for _ in range(jobs.MAX_ATTEMPTS - 1):
            failed = completed(
                client, Job.model_validate(client.post(f"/api/jobs/{failed.id}/retry").json())
            )
        assert (
            failed.status == "error"
            and not failed.retryable
            and failed.attempt == jobs.MAX_ATTEMPTS
        )
        assert len(list((root / "video").iterdir())) == 1
    with studio_client(root) as client:
        assert Job.model_validate(client.get(path).json()) == done
        assert get_job(root, failed.id) == failed


def asset(path: Path, asset_id: str) -> guard.Json:
    return {
        "id": asset_id,
        "ownerId": guard.OWNER,
        "originalFileName": path.name,
        "type": "VIDEO",
        "checksum": immich_media.fingerprints(path).checksum,
        "visibility": "timeline",
        "libraryId": None,
        "stack": None,
        "duration": 6000,
        "isEdited": False,
        "isTrashed": False,
        "isOffline": False,
        "fileCreatedAt": "2026-05-05T06:30:00Z",
        "fileModifiedAt": "2026-05-05T06:31:00Z",
        "localDateTime": "2026-05-04T23:30:00",
        "exifInfo": {"model": "Synthetic", "fileSizeInByte": path.stat().st_size},
    }


def connect(
    root: Path, address: str, server: guard.Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMICH_URL", address)
    monkeypatch.setenv("IMMICH_API_KEY", guard.KEY)
    guard.pin(guard.Lab(root, server, address), guard.RAW, guard.EDITED)


@pytest.mark.parametrize("prior", [None, "matching", "conflict"])
def test_gym_worker_publishes_one_verified_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prior: str | None
) -> None:
    root = tmp_path / "editor"
    initialize(root)
    source = camera(tmp_path / "session.mov")
    payload = source.read_bytes()
    target = root / "video" / (hashlib.sha256(payload).hexdigest() + ".mov")
    if prior:
        target.write_bytes(payload if prior == "matching" else b"keep this original")
    before = target.stat() if prior else None
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    service = guard.immich_api(server)
    downloads: list[UUID] = []

    @service.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response(payload, media_type="video/quicktime")

    with serving(service) as address:
        connect(root, address, server, monkeypatch)
        api = immich.connect(root)
        bound = immich.checked_albums(root, api)
        work = gym_worker.directory(root, "gym-worker")
        items = gym_worker.latest(api, bound, work)
        (item,) = items
        folder = gym_worker.directory(work, gym_worker.identifier((item.checksum,)))
        gym_worker.retrieve(root, folder, api, bound, items)
        (entry,) = gym_worker.sources(root, folder)
        saved = gym_worker.original_path(root, entry)
        assert saved.read_bytes() == payload and saved.stat().st_nlink == 1
        assert not list((work / "spool" / "video").iterdir())
        if before:
            assert os.path.samestat(before, target.stat())
        if prior == "conflict":
            assert target.read_bytes() == b"keep this original" and entry.recovery
        else:
            assert saved == target and not entry.recovery
        gym_worker.register(root, folder, api, bound, items)
        assert gym_worker.studio_copy(root, api, item) == (None if entry.recovery else entry)
        gym_worker.retrieve(root, folder, api, bound, items)
        assert gym_worker.sources(root, folder) == (entry,) and downloads == [item.id]


def test_interrupted_immich_range_duplicate_channels_and_authenticated_phone(
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = video(tmp_path / "camera.mp4")
    # A valid padding box ensures there is a second chunk to request on restart.
    with source.open("ab") as output:
        output.write(
            struct.pack(">I4s", immich_media.CHUNK + 8, b"free") + bytes(immich_media.CHUNK)
        )
    payload = source.read_bytes()
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    api = guard.immich_api(server)
    ranges: list[str] = []

    @api.get("/api/assets/{asset_id}/original")
    def read_original(asset_id: UUID, request: Request) -> Response:
        assert request.headers["x-api-key"] == guard.KEY and str(asset_id) == guard.FIRST
        ranges.append(request.headers.get("range", ""))
        if ranges[-1]:
            start = immich_media.CHUNK
            assert ranges[-1] == f"bytes={start}-"
            return Response(
                payload[start:],
                status_code=206,
                headers={"Content-Range": f"bytes {start}-{len(payload) - 1}/{len(payload)}"},
            )
        return Response(payload)

    with serving(api) as address:
        connect(root, address, server, monkeypatch)
        client = immich.connect(root)
        item = immich.inspect_original(client, UUID(guard.FIRST))
        target = transfers.Target(
            server=client.base,
            album_id=guard.RAW,
            direction="import",
            resource=guard.FIRST,
            name=source.name,
        )
        queued = transfers.reserve(root, target).job
        # A crash before the ownership row commits leaves an unclaimed name.
        orphan = immich_media.partial_path(root, client, item)
        orphan.write_bytes(b"unclaimed")
        initial = orphan.stat()

        def interrupt(amount: float, message: str) -> None:
            update_progress(root, queued.id, amount, message)
            raise InterruptedError("simulated interruption")

        with pytest.raises(InterruptedError):
            immich_media.download(root, client, item, interrupt)
        part = immich_media.partial_path(root, client, item)
        assert (
            0 < get_job(root, queued.id).progress < 1 and part.stat().st_size == immich_media.CHUNK
        )
        with studio_client(root) as editor:
            with database(root) as db:
                assert (
                    db.execute(
                        "SELECT job_id FROM video_content WHERE checksum=?", (item.checksum,)
                    ).fetchone()[0]
                    == queued.id
                )
            assert (
                editor.post("/api/clips", files={"file": ("early.mov", payload)}).json()["id"]
                == queued.id
            )
            done = completed(editor, queued)
            assert done.status == "done" and done.attempt == 2 and done.kind == "import", done
            assert not part.exists() and len(ranges) == 2
            assert part != orphan and orphan.read_bytes() == b"unclaimed"
            assert os.path.samestat(initial, orphan.stat())
            original, clip = get_clip(root, done.results[0])
            assert clip.source == "immich" and clip.session == "2026-05-04"
            assert original.read_bytes() == payload and original.stat().st_nlink == 1
            base = f"/api/immich/videos/{guard.FIRST}"
            assert editor.post(base + "/verify").raise_for_status().json()["camera"] == "Synthetic"
            assert editor.post(base).raise_for_status().json()["id"] == done.id
            assert (
                editor.post("/api/clips", files={"file": ("alias.mov", payload)}).json()["id"]
                == done.id
            )
            phone = "/api/gym/reconciliation"
            assert (
                editor.get(phone, headers={"X-VideoEditor-Session": "invalid"}).status_code == 401
            )
            assert editor.post(phone + "/snapshot", content=b"{}").status_code == 415
            assert (
                editor.post(
                    phone + "/snapshot", headers={"Origin": "https://example.invalid"}, json={}
                ).status_code
                == 403
            )
            snapshot = {
                "album": "Gym_Raw",
                "captured_at": datetime.now(UTC).isoformat(),
                "complete": True,
                "full_access": True,
                "count": 1,
                "sha256": [clip.id],
            }
            view = editor.post(phone + "/snapshot", json=snapshot).raise_for_status().json()
            assert view["mode"] == "dry-run" and view["items"][0]["can_confirm"]
            key = view["items"][0]["key"]
            assert guard.FIRST not in str(view) and clip.id not in str(view)
            explicit = {"confirmed": True}
            confirmed = (
                editor.post(f"{phone}/{key}/confirm", json=explicit).raise_for_status().json()
            )
            assert confirmed["items"][0]["state"] == "present"
            gym_reconcile.tick(root)
            assert editor.get(phone).json()["snapshots"] == 1
            assert editor.post(f"{phone}/{key}/trash", json=explicit).status_code == 422
            assert not server.deletes
            server.assets[guard.SECOND] = asset(source, guard.SECOND)
            server.held[guard.RAW].append(guard.SECOND)
            for _ in range(2):
                editor.post("/api/immich/sync").raise_for_status()
            assert len(list_jobs(root)) == 1 and len(ranges) == 2
            with database(root) as db:
                assert db.execute("SELECT COUNT(*) FROM immich_originals").fetchone()[0] == 2
            server.held[guard.EDITED].append(guard.SECOND)
            assert editor.post("/api/immich/sync").json()["found"] == 0
            server.held[guard.EDITED].clear()
            assert editor.post("/api/immich/sync").json()["found"] == 0
            assert editor.post(base).status_code == 422
            assert editor.get(phone).json()["items"] == []
            assert len(list_jobs(root)) == 1


def test_completed_legacy_jobs_refresh_once_with_an_active_preview(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "VideoInbox"
    folder.mkdir()
    source = video(folder / "training.mp4")
    payload = source.read_bytes()
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    with serving(guard.immich_api(server)) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        client.put(
            "/api/video/inbox", json={"folder": str(folder), "automatic": False}
        ).raise_for_status()
        scan = "/api/video/inbox/scan"
        assert client.post(scan).json() == []
        data = {"file": (source.name, payload)}
        result = client.post("/api/clips", files=data).raise_for_status()
        done = completed(client, Job.model_validate(result.json()))
        (digest,) = done.results
        base = f"/api/clips/{digest}"
        client.put(base + "/session", json={"session": "Manual group"}).raise_for_status()
        path, initial = get_clip(root, digest)
        inode = path.stat()
        proxy = footage.preview_path(root, initial)
        legacy = root / "previews" / (digest + ".mp4")
        # Older encoders produced different bytes under the original, unversioned name.
        legacy.write_bytes(proxy.read_bytes() + struct.pack(">I4s", 8, b"free"))
        v2 = root / "previews" / footage.preview_name(digest, 2)
        shutil.copyfile(proxy, v2)
        v3 = root / "previews" / footage.preview_name(digest, 3)
        shutil.copyfile(proxy, v3)
        previous_v3 = v3.stat()
        old = legacy.read_bytes()
        prior_edit = root / "exports" / "legacy.mp4"
        prior_edit.write_bytes(b"older cut")
        sleep(inbox.SETTLE_SECONDS + 0.1)
        (observed,) = client.post(scan).raise_for_status().json()
        assert observed["id"] == done.id
        versions: tuple[tuple[str, int | None, str | None], ...] = (
            ("browser", None, None),
            ("inbox", 2, initial.analysis.preview_sha256),
            ("alias", 3, initial.analysis.preview_sha256),
            ("cut", 2, None),
            ("browser", 3, None),
        )
        for channel, version, preview_digest in versions:
            with database(root) as db:
                db.execute(
                    """UPDATE clips SET report=json_remove(
                    json_set(report,'$.analysis.duration',1.5),
                    '$.analysis.analysis_version','$.analysis.preview_sha256') WHERE id=?""",
                    (digest,),
                )
                if version:
                    db.execute(
                        """UPDATE clips SET report=json_set(report,
                        '$.analysis.analysis_version',?) WHERE id=?""",
                        (version, digest),
                    )
                if preview_digest:
                    db.execute(
                        "UPDATE clips SET report=json_set(report,'$.analysis.preview_sha256',?) WHERE id=?",
                        (preview_digest, digest),
                    )
            lease = {"source": base + "/preview", "view": str(uuid4())}
            client.put("/api/playback", json=lease).raise_for_status()
            previous = proxy.stat()
            if channel == "browser":
                client.post("/api/clips", files=data).raise_for_status()
            elif channel == "inbox":
                client.post(scan).raise_for_status()
            elif channel == "alias":
                client.post("/api/immich/sync").raise_for_status()
                initial = initial.model_copy(update={"captured_at": "2026-05-05T06:30:00Z"})
            else:
                cut = client.post(base + "/cut", json={}).raise_for_status().json()
                assert cut["duration"] == pytest.approx(6)
            current = completed(client, get_job(root, done.id))
            if channel == "cut":
                assert current == done
            else:
                assert current.status == "done" and current.attempt == done.attempt + 1, current
            done = current
            original, updated = get_clip(root, digest)
            assert os.path.samestat(original.stat(), inode) and original.read_bytes() == payload
            assert updated.model_copy(update={"analysis": initial.analysis}) == initial
            assert updated.analysis.duration == pytest.approx(6) and footage.current_analysis(
                updated
            )
            assert footage.preview_path(root, updated) == proxy and not os.path.samestat(
                proxy.stat(), previous
            )
            assert legacy.read_bytes() == old and prior_edit.read_bytes() == b"older cut"
            assert updated.analysis.analysis_version == footage.ANALYSIS_VERSION
            assert v2.read_bytes() == v3.read_bytes() != old
            assert os.path.samestat(previous_v3, v3.stat())
            assert (
                client.post("/api/clips", files={"file": ("renamed.mp4", old)}).status_code == 422
            )
            assert client.get(base + "/thumbnail").status_code == 200
            client.request("DELETE", "/api/playback", json=lease).raise_for_status()
            verified = proxy.stat()
            assert (
                client.post("/api/clips", files=data).raise_for_status().json()["status"] == "done"
            )
            assert client.post(scan).json() == []
            assert os.path.samestat(verified, proxy.stat()) and list_jobs(root) == [done]
        with database(root) as db:
            db.execute("UPDATE clips SET report=json_remove(report,'$.analysis.preview_sha256')")
        legacy.write_bytes(b"unrelated video")
        assert client.get(base + "/preview").status_code == 422
        assert client.get(base + "/thumbnail").status_code == 422
        grant = {"source": base + "/preview", "view": str(uuid4())}
        assert client.put("/api/playback", json=grant).status_code == 422
        assert not jobs.cached_video(root, digest)
        assert client.post(base + "/cut", json={}).raise_for_status().json()[
            "duration"
        ] == pytest.approx(6)
        assert jobs.cached_video(root, digest)
        assert client.get(base + "/preview").content == proxy.read_bytes() != legacy.read_bytes()
        with database(root) as db:
            db.execute("UPDATE clips SET report=json_set(report,'$.analysis.analysis_version',99)")
        assert client.post("/api/clips", files=data).status_code == 422
        assert client.post(base + "/cut", json={}).status_code == 422
        assert (
            client.post(base + "/matches", json={"settings": {}, "pool": "all"}).status_code == 422
        )
        assert client.get(base + "/timing/" + digest).status_code == 422
        assert list_jobs(root) == [done]
        with database(root) as db:
            db.execute(
                "UPDATE clips SET report=json_set(report,'$.analysis.analysis_version',?)",
                (footage.ANALYSIS_VERSION,),
            )
        proxy.write_bytes(b"changed proxy")
        assert client.get(base + "/thumbnail").status_code == 422
        assert client.post("/api/clips", files=data).status_code == 422


@pytest.mark.parametrize("channel", ["browser", "inbox"])
@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("suffix", [".mov", ".mkv"])
def test_local_retry_before_first_immich_analysis(
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    missing: bool,
    suffix: str,
) -> None:
    folder = tmp_path / "watch"
    monkeypatch.setenv("VIDEOEDITOR_INCOMING", str(folder))
    # Only the explicit scans may claim this file, including across app restarts.
    inbox.configure_video(root, VideoInbox(folder=None, automatic=False))
    source = video(folder / "local.mp4")
    payload = source.read_bytes()
    checksum, digest = immich_media.fingerprints(source)
    received = root / "video" / (digest + suffix)
    original = received if suffix == ".mov" else received.with_suffix(source.suffix)
    server = guard.Server()
    server.assets[guard.FIRST] = {
        **asset(source, guard.FIRST),
        "originalFileName": "alias" + suffix,
    }
    server.held[guard.RAW].append(guard.FIRST)
    app = guard.immich_api(server)
    downloads: list[UUID] = []

    @app.get("/api/assets/{asset_id}/original")
    def download(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response(payload)

    class Capacity(NamedTuple):
        free: int

    def space(directory: Path) -> Capacity:
        # Enough to finish the download, then no reserve for analysis.
        reserve = storage.system_settings(directory).reserve_gb << 30
        return Capacity(reserve + (0 if received.exists() else len(payload)))

    def check_original(job: Job, expected: Path) -> None:
        assert list_jobs(root) == [job]
        assert list((root / "video").iterdir()) == [expected]
        assert expected.stat().st_nlink == 1 and expected.read_bytes() == payload
        with database(root) as db:
            (claim,) = db.execute("SELECT checksum,digest,job_id FROM video_content").fetchall()
            assert tuple(claim) == (checksum, digest, job.id)

    pick = f"/api/immich/videos/{guard.FIRST}"
    sync = "/api/immich/sync"
    with serving(app) as address:
        connect(root, address, server, monkeypatch)
        with studio_client(root) as client, monkeypatch.context() as low:
            low.setattr(storage, "disk_usage", space)
            first = client.post(pick + "?scope=raw").raise_for_status()
            failed = completed(client, Job.model_validate(first.json()))
            assert failed.retryable and "space" in failed.message and not storage.clips(root)
            with database(root) as db:
                (receipt,) = db.execute("SELECT * FROM immich_originals").fetchall()
            assert receipt["path"] == str(received.relative_to(root))
            check_original(failed, received)
            saved = received.stat()

        if missing:
            received.rename(tmp_path / ("held" + suffix))
        if missing and channel == "browser":
            # Crash after publication, when the .mp4 staging name is already gone.
            child = get_context("spawn").Process(target=interrupted_browser, args=(root, source))
            child.start()
            child.join(120)
            if child.is_alive():
                child.terminate()
                child.join()
                pytest.fail("Local replacement did not reach publication.")
            assert child.exitcode == 73 and not storage.clips(root)
            assert original.read_bytes() == payload

        with studio_client(root) as client:
            if channel == "inbox":
                scan = "/api/video/inbox/scan"
                assert not client.post(scan).raise_for_status().json()
                sleep(inbox.SETTLE_SECONDS + 0.1)
                (queued,) = client.post(scan).raise_for_status().json()
                assert queued["id"] == failed.id
            elif not missing:
                reply = client.post("/api/clips", files={"file": (source.name, payload)})
                assert reply.raise_for_status().json()["id"] == failed.id
            done = completed(client, get_job(root, failed.id))
            assert done.status == "done" and done.kind == channel and done.results == (digest,)
            path, clip = get_clip(root, digest)
            assert media.video_stream(media.probe(path))
            assert path == original
            assert clip.captured_at == "2026-05-05T06:30:00Z" and clip.session == "2026-05-04"
            check_original(done, path)
            if not missing:
                assert (
                    os.path.samestat(saved, path.stat())
                    and saved.st_mtime_ns == path.stat().st_mtime_ns
                )
            with database(root) as db:
                (updated,) = db.execute("SELECT * FROM immich_originals").fetchall()
                assert dict(updated) == {**receipt, "path": str(path.relative_to(root))}
            assert client.post(sync).raise_for_status().json()["completed"] == [checksum]
            assert downloads == [UUID(guard.FIRST)] and list_jobs(root) == [done]

        with studio_client(root) as client:
            assert get_clip(root, digest) == (path, clip)
            path.rename(tmp_path / "removed.mov")
            restored = client.post(pick + "?scope=raw").raise_for_status()
            final = completed(client, Job.model_validate(restored.json()))
            assert final.status == "done" and final.id == done.id and final.results == done.results
            assert client.post(pick + "/verify").raise_for_status().json()["sha256"] == digest
            assert client.post(sync).raise_for_status().json()["completed"] == [checksum]
            assert downloads == [UUID(guard.FIRST)] * 2 and source.read_bytes() == payload
            assert get_clip(root, digest) == (path, clip)
            check_original(final, path)
            base = f"/api/clips/{digest}"
            assert client.get(base + "/preview").raise_for_status().content
            request = {
                "settings": {},
                "mode": "social",
                "platform": "Instagram Reels",
                "aspect": "source",
                "choices": [{"track_id": None}],
            }
            render = client.post(base + "/exports", json=request).raise_for_status()
            result = completed(client, Job.model_validate(render.json()))
            assert result.status == "done", result
            assert client.get(f"/api/exports/{result.results[0]}/video").raise_for_status().content


@pytest.mark.parametrize("conflict", ["receipt", "file"])
def test_local_takeover_rejects_ambiguous_originals(
    root: Path, tmp_path: Path, conflict: str
) -> None:
    source = video(tmp_path / "local.mp4")
    checksum, digest = immich_media.fingerprints(source)
    claimed = root / "video" / (digest + ".mkv")
    target = claimed.with_suffix(".mp4")
    shutil.copyfile(source, claimed)
    paths = [claimed, target] if conflict == "receipt" else [claimed]
    with database(root) as db:
        for path in paths:
            db.execute(
                "INSERT INTO immich_originals VALUES(?,?,?,?,?,?,?)",
                (
                    "fixture",
                    uuid4().hex,
                    checksum,
                    digest,
                    str(path.relative_to(root)),
                    "{}",
                    storage.now(),
                ),
            )
    if conflict == "file":
        shutil.copyfile(source, target)
    before = {path: path.stat() for path in (root / "video").iterdir()}
    with studio_client(root) as client:
        reply = client.post("/api/clips", files={"file": (source.name, source.read_bytes())})
        failed = completed(client, Job.model_validate(reply.raise_for_status().json()))
        assert failed.status == "error" and "Check the library" in failed.message
        assert not storage.clips(root) and set((root / "video").iterdir()) == before.keys()
        for path, info in before.items():
            assert os.path.samestat(info, path.stat()) and path.read_bytes() == source.read_bytes()


@pytest.mark.parametrize(
    ("channel", "recovery"),
    [("browser", "sync"), ("inbox", "retry"), ("browser", "local"), ("inbox", "local")],
)
def test_verified_alias_restores_the_missing_local_original(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str, recovery: str
) -> None:
    folder = tmp_path / "incoming-camera"
    folder.mkdir()
    source = video(folder / "local.mp4")
    payload = source.read_bytes()
    monkeypatch.setenv("VIDEOEDITOR_INCOMING", str(folder))
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.assets[guard.FIRST]["originalFileName"] = "alias.mov"
    server.held[guard.RAW].append(guard.FIRST)
    app = guard.immich_api(server)
    downloads: list[UUID] = []

    @app.get("/api/assets/{asset_id}/original")
    def download(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        if recovery != "sync":
            server.held[guard.RAW].clear()
        return Response(payload)

    scan = "/api/video/inbox/scan"
    sync = "/api/immich/sync"
    pick = f"/api/immich/videos/{guard.FIRST}"
    with serving(app) as address:
        with studio_client(root) as client:
            connect(root, address, server, monkeypatch)
            client.put(
                "/api/video/inbox", json={"folder": None, "automatic": False}
            ).raise_for_status()
            if channel == "browser":
                reply = client.post("/api/clips", files={"file": (source.name, payload)})
                queued = reply.raise_for_status().json()
            else:
                assert not client.post(scan).raise_for_status().json()
                sleep(inbox.SETTLE_SECONDS + 0.1)
                (queued,) = client.post(scan).raise_for_status().json()
            done = completed(client, Job.model_validate(queued))
            assert done.status == "done" and done.kind == channel
            aliases = client.post(sync).raise_for_status().json()
            assert aliases["found"] == 1 and aliases["completed"] == [
                server.assets[guard.FIRST]["checksum"]
            ]
            assert not aliases["items"]
            client.put(
                f"/api/clips/{done.results[0]}/session", json={"session": "Evening"}
            ).raise_for_status()
            path, clip = get_clip(root, done.results[0])
            preview = footage.preview_path(root, clip)
            modified = preview.stat().st_mtime_ns
            assert not downloads
            path.unlink()
        with studio_client(root) as client:
            server.held[guard.RAW].clear()
            assert client.post(pick + "?scope=raw").status_code == 422
            assert not downloads and not path.exists()
            server.held[guard.RAW].append(guard.FIRST)
            if channel == "browser":
                assert client.post(sync).raise_for_status().json()["found"] == 1
                resumed = get_job(root, done.id)
            else:
                resumed = Job.model_validate(
                    client.post(pick + "?scope=raw").raise_for_status().json()
                )
            recovered = completed(client, resumed)
        with studio_client(root) as client:
            if recovery != "sync":
                assert recovered.status == "error" and recovered.retryable and not path.exists()
            if recovery == "local":
                assert not server.held[guard.RAW]
                if channel == "browser":
                    response = client.post("/api/clips", files={"file": ("copy.mov", payload)})
                    replacement = response.raise_for_status().json()
                else:
                    (replacement,) = client.post(scan).raise_for_status().json()
                recovered = completed(client, Job.model_validate(replacement))
                assert recovered.status == "done" and recovered.kind == channel
                assert not server.held[guard.RAW] and downloads == [UUID(guard.FIRST)]
                assert (
                    client.get(f"/api/clips/{clip.id}/original").raise_for_status().content
                    == payload
                )
                server.held[guard.RAW].append(guard.FIRST)
            elif recovery == "retry":
                server.held[guard.RAW].append(guard.FIRST)
                retry = client.post(f"/api/jobs/{done.id}/retry").raise_for_status()
                recovered = completed(client, Job.model_validate(retry.json()))
        with studio_client(root) as client:
            assert recovered.id == done.id and recovered.status == "done", recovered
            assert recovered.results == done.results and list_jobs(root) == [recovered]
            if channel == "inbox":
                assert client.post(scan).raise_for_status().json() == []
            with database(root) as db:
                claims = db.execute("SELECT job_id,digest FROM video_content").fetchall()
                assert [tuple(row) for row in claims] == [(done.id, clip.id)]
            assert get_clip(root, clip.id) == (path, clip)
            assert preview.stat().st_mtime_ns == modified
            assert path.stat().st_nlink == 1 and path.read_bytes() == source.read_bytes() == payload
            assert client.post(pick + "/verify").raise_for_status().json()["sha256"] == clip.id
            assert client.post(sync).raise_for_status().json()["found"] == 1
            if recovery != "local":
                (transfer,) = client.get("/api/immich/transfers").raise_for_status().json()["items"]
                assert transfer["checksum"] == server.assets[guard.FIRST]["checksum"]
            assert downloads == [UUID(guard.FIRST)] and list_jobs(root) == [recovered]


def test_unsafe_legacy_preview_is_isolated_at_startup(root: Path, tmp_path: Path) -> None:
    source = video(tmp_path / "original.mp4")
    with studio_client(root) as client:
        result = client.post("/api/clips", files={"file": (source.name, source.read_bytes())})
        job = completed(client, Job.model_validate(result.raise_for_status().json()))
    (key,) = job.results
    path, clip = get_clip(root, key)
    old = root / "previews" / (key + ".mp4")
    old.hardlink_to(footage.preview_path(root, clip))
    with database(root) as db:
        db.execute(
            """UPDATE clips SET report=json_set(json_remove(report,'$.analysis.preview_sha256'),
               '$.analysis.analysis_version',1)"""
        )
        db.execute("DELETE FROM video_outputs")
    with studio_client(root) as client:
        assert client.get("/api/studio").raise_for_status().json()["clips"][0]["id"] == key
        assert client.get(f"/api/clips/{key}/preview").status_code == 422
        assert old.stat().st_nlink == 2 and source.read_bytes() == path.read_bytes()
        with database(root) as db:
            assert not db.execute("SELECT * FROM video_outputs").fetchall()
        later = camera(tmp_path / "later.mov")
        reply = client.post("/api/clips", files={"file": (later.name, later.read_bytes())})
        other = completed(client, Job.model_validate(reply.raise_for_status().json()))
        assert other.status == "done"
        _, distinct = get_clip(root, other.results[0])
        assert len(client.get("/api/studio").json()["clips"]) == 2
        old.unlink()
        shutil.copyfile(footage.preview_path(root, clip), old)
        renamed = client.post("/api/clips", files={"file": ("renamed.mov", old.read_bytes())})
        assert renamed.status_code == 422 and "editor output" in renamed.text
        assert len(list_jobs(root)) == 2 and old.stat().st_nlink == 1
        assert source.read_bytes() == path.read_bytes()
    with database(root) as db:
        outputs = {row[0] for row in db.execute("SELECT digest FROM video_outputs")}
        assert outputs == {clip.analysis.preview_sha256, distinct.analysis.preview_sha256}
        assert not db.execute("SELECT 1 FROM pending_previews").fetchone()


@pytest.mark.parametrize(
    "session,dated",
    [
        ("automatic", False),
        ("Evening", False),
        (None, False),
        ("automatic", True),
        ("2026-05-05", True),
        (None, True),
    ],
)
def test_late_camera_time_on_local_content_keeps_the_selected_session(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session: str | None, dated: bool
) -> None:
    source = video(tmp_path / "local.mp4")
    if dated:
        output = tmp_path / "camera.mp4"
        media.run(
            [
                *media.FFMPEG,
                "-i",
                str(source),
                "-c",
                "copy",
                "-metadata",
                "creation_time=2026-05-05T06:30:00Z",
                str(output),
            ],
            30,
        )
        source = output
    server = guard.Server()
    for asset_id in (guard.FIRST, guard.SECOND):
        server.assets[asset_id] = asset(source, asset_id)
        server.held[guard.RAW].append(asset_id)
    with serving(guard.immich_api(server)) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        response = client.post("/api/clips", files={"file": (source.name, source.read_bytes())})
        done = completed(client, Job.model_validate(response.raise_for_status().json()))
        path, before = get_clip(root, done.results[0])
        if dated:
            assert before.captured_at == "2026-05-05T06:30:00+00:00"
            assert before.session == "2026-05-05"
        else:
            assert before.captured_at is None and before.session is None
        if session != "automatic":
            client.put(
                f"/api/clips/{before.id}/session", json={"session": session}
            ).raise_for_status()
        client.post("/api/immich/sync").raise_for_status()
        expected = before.model_copy(
            update={
                "captured_at": before.captured_at or "2026-05-05T06:30:00Z",
                "session": "2026-05-04" if session == "automatic" else session,
            }
        )
        assert get_clip(root, before.id) == (path, expected)
        for cursor, selected in (("", guard.FIRST), ("&cursor=1", guard.SECOND)):
            page = client.get("/api/immich/videos?scope=raw" + cursor).raise_for_status().json()
            assert page["items"][0]["localDateTime"] == "2026-05-04T23:30:00"
            assert page["imported"] == [selected]
        pick = f"/api/immich/videos/{guard.SECOND}"
        server.held[guard.RAW].remove(guard.SECOND)
        assert client.post(pick + "?scope=raw").status_code == 422
        assert client.post(pick + "?scope=all").raise_for_status().json()["id"] == done.id
    initialize(root)
    assert get_clip(root, before.id) == (path, expected) and list_jobs(root) == [done]


def test_legacy_immich_capture_backfill_keeps_explicit_assignments(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = video(tmp_path / "late.mp4")
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    with serving(guard.immich_api(server)) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        result = client.post("/api/clips", files={"file": (source.name, source.read_bytes())})
        job = completed(client, Job.model_validate(result.raise_for_status().json()))
        client.post("/api/immich/sync").raise_for_status()
    path, clip = get_clip(root, job.results[0])
    for session in ("missing", "Evening", None):
        old = clip.model_dump_json(exclude={"source", "captured_at", "session"})
        with database(root) as db:
            db.execute("UPDATE clips SET report=?", (old,))
            if session != "missing":
                db.execute("UPDATE clips SET report=json_set(report,'$.session',?)", (session,))
        initialize(root)
        original, refreshed = get_clip(root, clip.id)
        assert (
            original == path and refreshed.created == clip.created and refreshed.source == "immich"
        )
        assert refreshed.captured_at == "2026-05-05T06:30:00Z"
        assert refreshed.session == ("2026-05-04" if session == "missing" else session)
        save_clip(root, refreshed.model_copy(update={"session": "automatic"}), path)
        assert get_clip(root, clip.id)[1] == refreshed
    with database(root) as db:
        db.execute("UPDATE clips SET report=?", (old,))
    save_clip(root, clip.model_copy(update={"session": "2026-05-04"}), path)
    assert get_clip(root, clip.id)[1].session == "2026-05-04"


def test_scope_is_checked_again_after_queue_and_on_retry(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = video(tmp_path / "scope.mp4")
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    api = guard.immich_api(server)
    downloads: list[str] = []

    @api.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(str(asset_id))
        return Response(source.read_bytes())

    with serving(api) as address:
        connect(root, address, server, monkeypatch)
        with studio_client(root) as client:
            monkeypatch.setenv("IMMICH_API_KEY", "invalid-fixture")
            denied = client.post("/api/immich/sync")
            assert (
                denied.status_code == 422
                and "401" in denied.text
                and "invalid-fixture" not in denied.text
            )
            monkeypatch.setenv("IMMICH_API_KEY", guard.KEY)
            gate = Event()
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(gate.wait, 20)
                try:
                    assert transfers.scan(root, pool) == 1
                    assert transfers.scan(root, pool) == 1
                    (queued,) = list_jobs(root)
                    duplicate = client.post(
                        "/api/clips", files={"file": (source.name, source.read_bytes())}
                    )
                    assert Job.model_validate(duplicate.raise_for_status().json()) == queued
                    assert list_jobs(root) == [queued] and not list((root / "incoming").iterdir())
                    server.held[guard.RAW].clear()
                finally:
                    gate.set()
            failed = get_job(root, queued.id)
            assert failed.status == "error" and "Gym_Raw" in failed.message and not downloads
            server.held[guard.RAW].append(guard.FIRST)
            retry = f"/api/jobs/{queued.id}/retry"
            server.albums[1]["shared"] = True
            again = completed(client, Job.model_validate(client.post(retry).json()))
            assert again.status == "error" and not downloads
            server.albums[1]["shared"] = False
            server.assets[guard.FIRST]["ownerId"] = guard.STRANGER
            assert (
                completed(client, Job.model_validate(client.post(retry).json())).status == "error"
            )
            server.assets[guard.FIRST]["ownerId"] = guard.OWNER
            checksum = server.assets[guard.FIRST]["checksum"]
            server.assets[guard.FIRST]["checksum"] = "A" * 27 + "="
            assert (
                completed(client, Job.model_validate(client.post(retry).json())).status == "error"
            )
            assert not downloads
            server.assets[guard.FIRST]["checksum"] = checksum
            done = completed(client, Job.model_validate(client.post(retry).json()))
            assert done.status == "done" and downloads == [guard.FIRST], done
            server.assets[guard.SECOND] = asset(source, guard.SECOND)
            pick = f"/api/immich/videos/{guard.SECOND}"
            assert client.post(pick).status_code == 422
            assert client.post(pick + "?scope=raw").status_code == 422
            assert client.post(pick + "?scope=raw&album_id=" + guard.OTHER).status_code == 422
            manual = client.post(pick + "?scope=all").raise_for_status()
            assert manual.json()["id"] == queued.id and len(list_jobs(root)) == 1
            with database(root) as db:
                assert db.execute("SELECT COUNT(*) FROM immich_originals").fetchone()[0] == 2


def test_concurrent_browser_uploads_respect_the_reserve(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Make both requests fit individually while leaving room for just one staged copy.
    class Capacity(NamedTuple):
        free: int

    reserve = storage.system_settings(root).reserve_gb << 30
    size = 128 * 1024
    both = Barrier(2)

    def available(directory: Path) -> Capacity:
        used = sum(path.stat().st_size for path in (directory / "incoming").iterdir())
        sleep(0.1)
        return Capacity(reserve + size - used)

    monkeypatch.setattr(storage, "disk_usage", available)
    with studio_client(root) as client, ThreadPoolExecutor(max_workers=2) as uploads:

        def upload(value: bytes) -> int:
            both.wait(10)
            response = client.post("/api/clips", files={"file": ("capture.mov", value * size)})
            if response.status_code == 422:
                assert "space" in response.text
            return response.status_code

        assert sorted(uploads.map(upload, (b"a", b"b"))) == [200, 422]
        assert sum(path.stat().st_size for path in (root / "incoming").iterdir()) <= size
        assert len(list_jobs(root)) == 1


def test_queued_video_rechecks_late_output_on_recovery(root: Path, tmp_path: Path) -> None:
    source = camera(tmp_path / "capture.mov")
    hashes = immich_media.fingerprints(source)
    gate = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(gate.wait, 15)
        try:
            upload = media.stage(root, source.name, [source.read_bytes()])
            queued = jobs.queue_video(root, pool, upload, "inbox")
            immich_media.exclude(root, "fixture", "returned", hashes.checksum)
        finally:
            gate.set()
    failed = get_job(root, queued.id)
    assert failed.status == "error" and "output" in failed.message
    storage.save_job(root, queued)
    with studio_client(root) as client:
        failed = completed(client, queued)
        assert failed.status == "error" and failed.attempt == 2
        retry = client.post(f"/api/jobs/{queued.id}/retry").raise_for_status()
        assert completed(client, Job.model_validate(retry.json())).status == "error"
        assert not storage.clips(root) and not list((root / "video").iterdir())
        assert not list((root / "previews").iterdir())


def test_legacy_import_reserves_identical_bytes_once(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = camera(tmp_path / "camera.mov")
    server = guard.Server()
    for key in (guard.FIRST, guard.SECOND):
        server.assets[key] = asset(source, key)
        server.held[guard.RAW].append(key)
    api = guard.immich_api(server)
    downloads: list[UUID] = []

    @api.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response(source.read_bytes())

    with serving(api) as address:
        connect(root, address, server, monkeypatch)
        for key in (guard.FIRST, guard.SECOND):
            target = transfers.Target(
                server=address + "/api",
                album_id=guard.RAW,
                direction="import",
                resource=key,
                name=source.name,
            )
            job = transfers.reserve(root, target).job
            update_progress(root, job.id, 0.02, "Interrupted")
        with studio_client(root) as client:
            results = [completed(client, job) for job in list_jobs(root)]
            assert sorted(job.status for job in results) == ["cancelled", "done"]
            assert all(not job.retryable for job in results)
            with database(root) as db:
                assert db.execute("SELECT COUNT(*) FROM immich_originals").fetchone()[0] == 1
                assert db.execute("SELECT COUNT(*) FROM video_content").fetchone()[0] == 1
            client.post("/api/immich/sync").raise_for_status()
            assert len(downloads) == len(storage.clips(root)) == 1


@pytest.mark.parametrize("fresh", ["browser", "inbox", "library", "same"])
def test_explicit_reimport_replaces_exhausted_claim(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh: str
) -> None:
    source = camera(tmp_path / "camera.mov")
    server = guard.Server()
    for key in (guard.FIRST, guard.SECOND):
        server.assets[key] = asset(source, key)
    server.held[guard.RAW].append(guard.FIRST)
    api = guard.immich_api(server)
    downloads: list[UUID] = []

    @api.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response(source.read_bytes())

    folder = tmp_path / "received"
    folder.mkdir()
    monkeypatch.setenv("VIDEOEDITOR_INCOMING", str(folder))
    with serving(api) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        gate = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(gate.wait, 15)
            try:
                queued = transfers.queue_import(root, pool, UUID(guard.FIRST), guard.RAW)
                server.held[guard.RAW].clear()
            finally:
                gate.set()
        expired = get_job(root, queued.id)
        assert expired.status == "error" and "Gym_Raw" in expired.message
        for _ in range(jobs.MAX_ATTEMPTS - 1):
            retried = client.post(f"/api/jobs/{queued.id}/retry").raise_for_status()
            expired = completed(client, Job.model_validate(retried.json()))
        assert expired.status == "error" and not expired.retryable and not downloads
        server.held[guard.RAW].append(guard.FIRST)
        client.post("/api/immich/sync").raise_for_status()
        assert list_jobs(root) == [expired] and not downloads
        if fresh == "inbox":
            client.put(
                "/api/video/inbox", json={"folder": None, "automatic": False}
            ).raise_for_status()
            shutil.copyfile(source, folder / "incoming.mov")
            scan = "/api/video/inbox/scan"
            assert not client.post(scan).raise_for_status().json()
            sleep(inbox.SETTLE_SECONDS + 0.1)
            (submitted,) = client.post(scan).raise_for_status().json()
        else:
            if fresh == "browser":
                response = client.post(
                    "/api/clips", files={"file": (source.name, source.read_bytes())}
                )
            elif fresh == "same":
                response = client.post(
                    f"/api/immich/videos/{guard.FIRST}?scope=raw&album_id={guard.RAW}"
                )
            else:
                response = client.post(f"/api/immich/videos/{guard.SECOND}?scope=all")
            submitted = response.raise_for_status().json()
        done = completed(client, Job.model_validate(submitted))
        assert done.status == "done" and done.id != expired.id and done.attempt == 1
        assert get_job(root, expired.id) == expired
        selected = guard.FIRST if fresh == "same" else guard.SECOND
        local = fresh in ("browser", "inbox")
        assert downloads == ([] if local else [UUID(selected)])
        if fresh != "same":
            assert any(t.job == expired for t in transfers.summary(root).items)
        storage.initialize(root)
        client.post("/api/immich/sync").raise_for_status()
        assert len(list_jobs(root)) == 2 and len(storage.clips(root)) == 1
        if local:
            path, clip = get_clip(root, done.results[0])
            path.unlink()
            if fresh == "browser":
                result = client.post("/api/immich/sync").raise_for_status().json()
                assert result["found"] == 1 and result["error"] is None
            else:
                pick = client.post(
                    f"/api/immich/videos/{guard.FIRST}?scope=raw&album_id={guard.RAW}"
                )
                assert pick.raise_for_status().json()["id"] == done.id
            restored = completed(client, get_job(root, done.id))
            assert restored.status == "done" and restored.results == done.results
            assert list_jobs(root) == [restored, expired] and downloads == [UUID(guard.FIRST)]
            assert get_clip(root, clip.id) == (path, clip)
            assert path.read_bytes() == source.read_bytes() and path.stat().st_nlink == 1


def test_explicit_all_videos_selection_after_raw_membership_failure(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = camera(tmp_path / "camera.mov")
    server = guard.Server()
    server.assets[guard.FIRST] = asset(source, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    api = guard.immich_api(server)
    downloads: list[UUID] = []

    @api.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response(source.read_bytes())

    with serving(api) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        gate = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(gate.wait, 15)
            try:
                queued = transfers.queue_import(root, pool, UUID(guard.FIRST), guard.RAW)
                server.held[guard.RAW].clear()
            finally:
                gate.set()
        failed = get_job(root, queued.id)
        assert failed.status == "error" and failed.retryable and "Gym_Raw" in failed.message
        route = f"/api/immich/videos/{guard.FIRST}"
        assert client.post(route + "?scope=raw").status_code == 422
        server.assets[guard.FIRST]["ownerId"] = guard.STRANGER
        assert client.post(route + "?scope=all").status_code == 422
        assert get_job(root, queued.id) == failed and not downloads
        server.assets[guard.FIRST]["ownerId"] = guard.OWNER
        selected = client.post(route + "?scope=all").raise_for_status()
        done = completed(client, Job.model_validate(selected.json()))
        assert done.status == "done" and downloads == [UUID(guard.FIRST)]
        assert not get_job(root, failed.id).retryable
        retry = client.post(f"/api/immich/transfers/{failed.id}/retry").raise_for_status()
        assert retry.json()["status"] == "error"
        assert any(t.job == done and not t.album_id for t in transfers.summary(root).items)
        assert client.post(route + "?scope=all").json()["id"] == done.id
        assert len(storage.clips(root)) == 1 and len(downloads) == 1


def test_damaged_proxy_does_not_block_the_next_album_item(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = camera(tmp_path / "first.mov")
    later = video(tmp_path / "second.mp4")
    server = guard.Server()
    server.assets[guard.FIRST] = asset(first, guard.FIRST)
    server.held[guard.RAW].append(guard.FIRST)
    api = guard.immich_api(server)
    downloads: list[UUID] = []

    @api.get("/api/assets/{asset_id}/original")
    def original(asset_id: UUID) -> Response:
        downloads.append(asset_id)
        return Response((first if str(asset_id) == guard.FIRST else later).read_bytes())

    with serving(api) as address, studio_client(root) as client:
        connect(root, address, server, monkeypatch)
        route = "/api/immich/sync"
        client.post(route).raise_for_status()
        (job,) = list_jobs(root)
        done = completed(client, job)
        proxy = footage.preview_path(root, get_clip(root, done.results[0])[1])
        saved = proxy.read_bytes()
        proxy.write_bytes(b"damaged")
        server.assets[guard.SECOND] = asset(later, guard.SECOND)
        server.held[guard.RAW].append(guard.SECOND)
        for _ in range(2):
            summary = client.post(route).raise_for_status().json()
            assert summary["found"] == 1 and summary["error"]
            assert guard.FIRST not in summary["error"] and first.name not in summary["error"]
            (new,) = [item for item in list_jobs(root) if item.id != done.id]
            assert completed(client, new).results == (immich_media.fingerprints(later).digest,)
        assert proxy.read_bytes() == b"damaged" and get_job(root, done.id) == done
        proxy.write_bytes(saved)
        assert client.post(route).raise_for_status().json()["error"] is None
        assert downloads == [UUID(guard.FIRST), UUID(guard.SECOND)]


def test_cancelled_preview_is_excluded_before_clip_registration(root: Path, tmp_path: Path) -> None:
    source = camera(tmp_path / "recording.mov")
    upload = media.stage(root, source.name, [source.read_bytes()])

    def cancel_after_encode(amount: float, message: str) -> None:
        if amount == 1:
            raise storage.Cancelled(message)

    with pytest.raises(storage.Cancelled):
        jobs.ingest_video(root, upload, cancel_after_encode)
    assert not storage.clips(root)
    (proxy,) = (root / "previews").glob("*.mp4")
    with database(root) as db, pytest.raises(storage.EditorOutput):
        storage.check_source(root, db, *immich_media.fingerprints(proxy))
    with studio_client(root) as client:
        result = client.post("/api/clips", files={"file": ("renamed.mov", proxy.read_bytes())})
        assert result.status_code == 422 and not list_jobs(root)


def test_library_search_requires_explicit_scope(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = guard.Server()
    api = FastAPI()
    searches: list[guard.Json] = []

    @api.get("/api/server/version")
    def version() -> guard.Json:
        return {"major": 3, "minor": 4, "patch": 2}

    @api.get("/api/albums")
    def albums() -> list[guard.Json]:
        return server.albums

    @api.post("/api/search/metadata")
    def search(body: dict[str, guard.Json | int]) -> guard.Json:
        filters = body["filter"]
        assert isinstance(filters, dict)
        searches.append(filters)
        return {"assets": {"items": []}}

    with serving(api) as address:
        connect(root, address, server, monkeypatch)
        with studio_client(root) as client:
            url = "/api/immich/videos"
            client.get(url).raise_for_status()
            assert searches[0]["albumIds"] == {"any": [guard.RAW]}
            server.albums[1]["shared"] = True
            assert client.get(url + "?scope=raw").status_code == 422
            marker = root / "immich-albums.json"
            marker.write_bytes(b"incomplete")
            assert client.get(url).status_code == 422
            marker.unlink()
            assert client.get(url + "?scope=raw").status_code == 422
            assert client.get(url + "?scope=unknown").status_code == 422
            assert len(searches) == 1
            client.get(url + "?scope=all").raise_for_status()
            assert len(searches) == 2 and "albumIds" not in searches[1]


def test_repeat_delivery_verifies_the_returned_copy(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit = rendered(root)
    server = guard.Server()
    item = asset(root / "exports" / edit.filename, guard.FIRST)
    server.assets[guard.FIRST] = item
    api = guard.immich_api(server)

    @api.post("/api/assets/bulk-upload-check")
    def lookup() -> guard.Json:
        return {
            "results": [
                {"id": "edit", "action": "reject", "assetId": guard.FIRST, "reason": "duplicate"}
            ]
        }

    @api.put(f"/api/albums/{guard.EDITED}/assets")
    def link() -> list[guard.Json]:
        server.held[guard.EDITED].append(guard.FIRST)
        return [{"id": guard.FIRST, "success": True}]

    with serving(api) as address:
        connect(root, address, server, monkeypatch)
        with studio_client(root) as client:
            url = f"/api/exports/{edit.id}/immich"
            done = completed(client, Job.model_validate(client.post(url).raise_for_status().json()))
            assert done.status == "done", done
            assert client.post(url).raise_for_status().json()["id"] == done.id
            assert server.held[guard.EDITED] == [guard.FIRST]
            # Sharing after the first check is invisible to the filtered asset listing.
            holders = transfers.asset_albums

            def share(client: immich.Session, asset_id: UUID) -> list[immich.Album]:
                server.albums[1]["hasSharedLink"] = True
                return holders(client, asset_id)

            with monkeypatch.context() as changed:
                changed.setattr(transfers, "asset_albums", share)
                assert client.post(url).status_code == 422 and server.albums[1]["hasSharedLink"]
            server.albums[1]["hasSharedLink"] = False
            item["isTrashed"] = True
            assert client.post(url).status_code == 422
            item["isTrashed"] = False
            checksum = item["checksum"]
            item["checksum"] = "B" * 27 + "="
            assert client.post(url).status_code == 422
            item["checksum"] = checksum
            server.held[guard.EDITED].clear()
            assert client.post(url).status_code == 422
            assert not server.held[guard.EDITED] and list_jobs(root) == [done]
