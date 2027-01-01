"""Interrupt real local imports after publication but before registration or cleanup."""

import hashlib
import os
import shutil
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from io import BufferedReader
from multiprocessing import get_context
from pathlib import Path

import pytest

from videoeditor import inbox, jobs, library, media, shared
from videoeditor.api import studio_owner
from videoeditor.models import Choice, CutSettings, Job, PublicProblem, RenderRequest
from videoeditor.storage import database, edits, get_clip, initialize, list_jobs, original_audio

from . import studio_client
from .media_samples import percussion, video
from .test_workflow import completed


def import_file(root: Path, source: Path) -> str:
    payload = source.read_bytes()
    if source.suffix == ".mp4":
        upload = media.stage(root, source.name, [payload])
        return jobs.ingest_video(root, upload, lambda _value, _message: None)[0]
    upload = media.stage_audio(root, source.name, [payload])
    return library.index_audio(root, upload, None, None).id


def publish_and_exit(upload: media.InputFile, destination: Path) -> None:
    media.publish_upload(upload, destination)
    os._exit(73)


def interrupted_import(root: Path, source: Path) -> None:
    with studio_owner(root), pytest.MonkeyPatch.context() as patch:
        patch.setattr(jobs, "publish_upload", publish_and_exit)
        patch.setattr(library, "publish_upload", publish_and_exit)
        import_file(root, source)


def interrupted_browser(root: Path, source: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, studio_client(root) as client:
        patch.setattr(jobs, "publish_upload", publish_and_exit)
        client.post(
            "/api/clips", files={"file": (source.name, source.read_bytes())}
        ).raise_for_status()


def exit_after_edits(root: Path, job: Job, future: Future[list[str]]) -> None:
    """End the actual worker after publication but before its completion callback."""
    assert job.kind == "render" and len(future.result()) == len(edits(root)) == 2
    os._exit(74)


def interrupted_render(root: Path, clip_id: str, music: tuple[str, ...]) -> None:
    request = RenderRequest(
        settings=CutSettings(),
        mode="local",
        platform="TikTok",
        aspect="source",
        permission=True,
        choices=tuple(Choice(track_id=key) for key in music),
    )
    with studio_owner(root), pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(jobs, "finish_job", exit_after_edits)
        jobs.queue_render(root, pool, clip_id, request)


def test_reopen_committed_batch_without_repeating_mixes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("VIDEOEDITOR_MUSIC_LIBRARY", "VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC"):
        monkeypatch.setenv(name, "off")
    root = tmp_path / "editor"
    initialize(root)
    model = Path("data/models/pose_landmarker_lite.task")
    shutil.copyfile(model, root / "models" / model.name)
    clip_id = import_file(root, video(tmp_path / "camera.mp4"))
    music = tuple(
        import_file(root, percussion(tmp_path / f"Training - Track {bpm}.wav", bpm, 20))
        for bpm in (95, 135)
    )
    child = get_context("spawn").Process(target=interrupted_render, args=(root, clip_id, music))
    child.start()
    child.join(120)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("The isolated render never published its two versions.")
    assert child.exitcode == 74
    prior = edits(root)
    assert len(prior) == 2
    saved = {path.name: path.stat().st_mtime_ns for path in (root / "exports").glob("*.mp4")}
    assert len(saved) == 3
    for _ in range(2):
        with studio_client(root) as client:
            (job,) = list_jobs(root)
            done = completed(client, job)
            assert done.status == "done" and done.attempt == 1
            assert set(done.results) == {edit.id for edit in prior} and edits(root) == prior
        assert saved == {p.name: p.stat().st_mtime_ns for p in (root / "exports").glob("*.mp4")}


def test_recover_published_browser_job_with_no_staging_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for setting in ("VIDEOEDITOR_MUSIC_LIBRARY", "VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC"):
        monkeypatch.setenv(setting, "off")
    root = tmp_path / "editor"
    initialize(root)
    assert inbox.video_folder(root, None) == tmp_path / "VideoInbox"
    model = Path("data/models/pose_landmarker_lite.task")
    shutil.copyfile(model, root / "models" / model.name)
    source = video(tmp_path / "browser.mp4")
    payload = source.read_bytes()
    unrelated = root / "incoming" / ("a" * 32 + ".mov")
    unrelated.write_bytes(b"unowned")
    child = get_context("spawn").Process(target=interrupted_browser, args=(root, source))
    child.start()
    child.join(120)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("The queued upload did not reach publication.")
    assert child.exitcode == 73
    (pending,) = list_jobs(root)
    assert pending.status == "running" and pending.kind == "browser"
    assert list((root / "incoming").iterdir()) == [unrelated]
    (path,) = (root / "video").iterdir()
    identity = path.stat()
    assert identity.st_nlink == 1 and path.read_bytes() == payload
    with studio_client(root) as client:
        done = completed(client, pending)
        assert done.status == "done" and done.attempt == 2 and done.id == pending.id, done
        for _ in range(2):
            result = client.post("/api/clips", files={"file": (source.name, payload)})
            assert result.raise_for_status().json()["id"] == done.id
        assert list_jobs(root) == [done]
        assert os.path.samestat(identity, get_clip(root, done.results[0])[0].stat())
        assert path.stat().st_nlink == 1 and unrelated.read_bytes() == b"unowned"


@pytest.mark.parametrize("folder", ["video", "audio"])
def test_interrupted_import_retries_without_a_second_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    root = tmp_path / "editor"
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_LIBRARY", "on")
    initialize(root)
    shared.setup(root)
    if folder == "video":
        model = Path("data/models/pose_landmarker_lite.task")
        shutil.copyfile(model, root / "models" / model.name)
        source = video(tmp_path / "motion.mp4")
    else:
        source = percussion(tmp_path / "Fixture - Pulse.wav", 120, 20)
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    destination = root / folder / (digest + source.suffix)
    child = get_context("spawn").Process(target=interrupted_import, args=(root, source))
    child.start()
    child.join(120)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("The isolated import did not reach publication.")
    assert child.exitcode == 73
    identity = destination.stat()
    assert identity.st_nlink == 1 and destination.read_bytes() == data
    assert not list((root / "incoming").iterdir()) and not list(shared.staging(root).iterdir())
    with studio_owner(root):
        initialize(root)
    with database(root) as db:
        assert db.execute("SELECT COUNT(*) FROM clips").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM local_music").fetchone()[0] == 0
    media.verify_original(destination, digest)
    alias = tmp_path / "unexpected-link"
    alias.hardlink_to(destination)
    with pytest.raises(PublicProblem, match="linked"):
        media.verify_original(destination, digest)
    alias.unlink()
    key = import_file(root, source)
    restored = get_clip(root, key)[0] if folder == "video" else original_audio(root, key)[0]
    assert restored == destination and os.path.samestat(identity, restored.stat())
    assert import_file(root, source) == key
    assert restored.stat().st_nlink == 1 and restored.read_bytes() == source.read_bytes() == data
    with database(root) as db:
        assert db.execute("SELECT COUNT(*) FROM clips").fetchone()[0] == int(folder == "video")
        assert db.execute("SELECT COUNT(*) FROM local_music").fetchone()[0] == int(
            folder == "audio"
        )
    alias.hardlink_to(destination)
    with pytest.raises(PublicProblem, match="linked"):
        import_file(root, source)
    assert alias.samefile(destination) and destination.stat().st_nlink == 2


def test_protected_publication_never_overwrites_an_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initialize(tmp_path)
    move = media._move_original

    def check_directories(source: BufferedReader, destination: Path) -> None:
        if sys.platform == "win32":
            for folder in (Path(str(source.name)).parent, destination.parent):
                with pytest.raises(PermissionError):
                    folder.rename(tmp_path / "swapped")
        move(source, destination)

    monkeypatch.setattr(media, "_move_original", check_directories)
    content = b"synthetic"
    upload = media.stage(tmp_path, "fixture.mov", [content])
    path = tmp_path / "video" / (upload.digest + ".mov")
    path.write_bytes(content)
    media.verify_original(path, upload.digest)
    stamp = path.stat()
    path.write_bytes(b"different")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    before = path.stat()
    with media.processing_upload(upload), pytest.raises(PublicProblem, match="differs"):
        media.publish_upload(upload, path)
    assert path.read_bytes() == b"different" and os.path.samestat(before, path.stat())
    path.write_bytes(content)
    alias = tmp_path / "extra"
    alias.hardlink_to(path)
    retry = media.stage(tmp_path, "fixture.mov", [content])
    with media.processing_upload(retry), pytest.raises(PublicProblem, match="linked"):
        media.publish_upload(retry, path)
    assert alias.samefile(path) and path.stat().st_nlink == 2
