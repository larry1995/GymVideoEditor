"""Terminate a real two-song render before any edit IDs are visible."""

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import pytest

from videoeditor import editing, jobs, library
from videoeditor.api import studio_owner
from videoeditor.catalog import catalog
from videoeditor.models import Choice, CutSettings, RenderRequest, Song
from videoeditor.storage import database, edits, initialize, list_jobs

from . import studio_client
from .media_samples import percussion, video
from .test_publication import import_file
from .test_workflow import completed


def stop_after_first_mix(root: Path, clip_id: str, music: tuple[str, ...]) -> None:
    publish = editing.publish_render

    def interrupt(folder: Path, temp: Path, filename: str) -> editing.Rendered:
        output = publish(folder, temp, filename)
        if len(output.path.stem) == 32:
            os._exit(75)
        return output

    request = RenderRequest(
        settings=CutSettings(),
        mode="local",
        platform="TikTok",
        aspect="source",
        permission=True,
        choices=(Choice(track_id=music[0]), Choice(track_id=music[1], cue=None)),
    )
    with studio_owner(root), pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(1) as pool:
        patch.setattr(editing, "publish_render", interrupt)
        jobs.queue_render(root, pool, clip_id, request)


def test_resume_uncommitted_mix_without_replacing_any_published_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "VIDEOEDITOR_MUSIC_LIBRARY",
        "VIDEOEDITOR_REFRESH",
        "VIDEOEDITOR_IMMICH_SYNC",
        "VIDEOEDITOR_MUSICBRAINZ",
        "VIDEOEDITOR_MUSIC_AUTOSCAN",
    ):
        monkeypatch.setenv(name, "off")
    for name in ("VIDEOEDITOR_INCOMING", "IMMICH_URL", "IMMICH_API_KEY", "VIDEOEDITOR_DATA"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "editor"
    initialize(root)
    model = Path("data/models/pose_landmarker_lite.task")
    shutil.copyfile(model, root / "models" / model.name)
    clip = import_file(root, video(tmp_path / "camera.mp4"))
    tracks = tuple(
        import_file(root, percussion(tmp_path / f"Training - Track {bpm}.wav", bpm, 20))
        for bpm in (95, 135)
    )
    with database(root) as db:
        db.execute("UPDATE local_music SET tags=json_set(tags, '$.cue', 8.0)")
    child = get_context("spawn").Process(target=stop_after_first_mix, args=(root, clip, tracks))
    child.start()
    child.join(120)
    if child.is_alive():
        child.terminate()
        child.join()
        pytest.fail("The isolated render did not publish its first mix.")
    assert child.exitcode == 75
    (pending,) = list_jobs(root)
    assert pending.status == "running" and not edits(root)
    exports = root / "exports"
    saved = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in exports.glob("*.mp4")}
    assert len(saved) == 2
    credits = {track.id: (track.title, track.artist) for track in catalog(root)}
    for key, (title, artist) in credits.items():
        assert artist and title.swapcase() != title
        tags = Song(title=title.swapcase(), artist=artist.swapcase(), cue=9.0)
        assert library.retag(root, key, tags) == key
    assert all(track.title != credits[track.id][0] for track in catalog(root))
    for _ in range(2):
        with studio_client(root) as client:
            done = completed(client, pending)
            assert done.status == "done" and done.attempt == 2, done
            assert len(done.results) == len(edits(root)) == 2
            assert set(done.results) == {edit.id for edit in edits(root)}
        assert len(list(exports.glob("*.mp4"))) == 3
        for item in edits(root):
            assert item.track_id and item.title and item.artist
            assert (item.title, item.artist) == credits[item.track_id]
            assert f"{item.title} — {item.artist}" in item.sync.instructions
        mixed = {item.track_id: item.sync for item in edits(root)}
        assert mixed[tracks[0]].method == "Supplied song cue"
        assert mixed[tracks[0]].accent == 8.0
        assert mixed[tracks[1]].method != "Supplied song cue"
        for filename, expected in saved.items():
            path = exports / filename
            assert (path.stat().st_mtime_ns, path.read_bytes()) == expected
