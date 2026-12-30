"""Opt in with VIDEOEDITOR_TEST_ASSET_ID for one expendable clip on the local server.

This live test sends one original-sound render to Gym_Edited. It never removes server assets.
"""

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from videoeditor import immich, immich_media, transfers
from videoeditor.api import create_app
from videoeditor.models import Job
from videoeditor.storage import (
    database,
    editor_root,
    get_clip,
    get_edit,
    initialize,
    update_progress,
)

from .test_workflow import completed


@pytest.mark.skipif(
    not os.getenv("VIDEOEDITOR_TEST_ASSET_ID"), reason="Needs an explicit Immich test clip"
)
def test_live_immich_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = editor_root()
    client = immich.connect(root)
    assert client.base == immich.MANAGED_ADDRESS + "/api"
    albums = immich.checked_albums(root, client)
    media_id = UUID(os.environ["VIDEOEDITOR_TEST_ASSET_ID"])
    asset = immich.inspect_original(client, media_id)
    assert any(
        item.id == media_id
        for item in immich.search(client, asset.originalFileName, None, albums.raw).items
    )
    assert isinstance(asset.duration, int) and 500 <= asset.duration <= 30000
    monkeypatch.setenv("IMMICH_URL", albums.address)
    monkeypatch.setenv("IMMICH_API_KEY", client.headers["x-api-key"])
    monkeypatch.setenv("VIDEOEDITOR_REFRESH", "off")
    monkeypatch.setenv("VIDEOEDITOR_IMMICH_SYNC", "off")
    initialize(tmp_path)
    cached = root / "models/pose_landmarker_lite.task"
    if cached.is_file():
        shutil.copyfile(cached, tmp_path / "models" / cached.name)
    immich.bind_albums(tmp_path)
    source = transfers.Target(
        server=client.base,
        album_id=str(albums.raw),
        direction="import",
        resource=str(asset.id),
        name=asset.originalFileName,
    )
    queued = transfers.reserve(tmp_path, source)
    assert queued.created

    def interrupt(value: float, message: str) -> None:
        update_progress(tmp_path, queued.job.id, value, message)
        raise InterruptedError("Stop the real stream after one chunk")

    with pytest.raises(InterruptedError):
        immich_media.download(tmp_path, client, asset, interrupt)
    partial = immich_media.partial_path(tmp_path, client, asset)
    assert partial.stat().st_size > 0
    with TestClient(create_app(tmp_path)) as editor:
        recovered = completed(editor, queued.job)
        assert recovered.status == "done", recovered.message
        assert not partial.exists()
        info = editor.get("/api/immich/transfers").raise_for_status().json()
        assert info["items"][0]["attempts"] == 2
        repeat = editor.post(f"/api/immich/videos/{media_id}").raise_for_status().json()
        assert repeat["id"] == recovered.id
        assert repeat["status"] == "done"
        path, clip = get_clip(tmp_path, recovered.results[0])
        assert immich_media.fingerprints(path).checksum == asset.checksum
        assert clip.name == asset.originalFileName
        verified = editor.post(f"/api/immich/videos/{media_id}/verify").raise_for_status().json()
        assert verified["sha256"] == clip.id
        assert verified["size_bytes"] == path.stat().st_size
        assert verified["created"] == asset.fileCreatedAt
        with database(tmp_path) as db:
            entry = db.execute(
                "SELECT metadata FROM immich_originals WHERE asset_id=?", (str(asset.id),)
            ).fetchone()
        metadata = immich.Original.model_validate_json(entry[0])
        assert (metadata.fileCreatedAt, metadata.fileModifiedAt) == (
            asset.fileCreatedAt,
            asset.fileModifiedAt,
        )
        render = {
            "settings": {"target": 15},
            "mode": "social",
            "platform": "Instagram Reels",
            "aspect": "source",
            "choices": [{"track_id": None}],
        }
        job = editor.post(f"/api/clips/{clip.id}/exports", json=render).raise_for_status()
        done = completed(editor, Job.model_validate(job.json()))
        assert done.status == "done", done.message
        edit = get_edit(tmp_path, done.results[0])
        output = tmp_path / "exports" / edit.filename
        target = transfers.Target(
            server=client.base,
            album_id=str(albums.edited),
            direction="return",
            resource=edit.id,
            name=f"VideoEditor-{edit.id[:12]}.mp4",
        )
        pending = transfers.reserve(tmp_path, target)
        update_progress(tmp_path, pending.job.id, 0.15, "Uploading video")
        modified = datetime.fromtimestamp(output.stat().st_mtime, UTC).isoformat()
        accepted = immich_media.upload_file(client, output, target.name, edit.created, modified)
        # Simulate process exit after Immich accepted the bytes but before assigning the album.
    with TestClient(create_app(tmp_path)) as editor:
        delivered = completed(editor, pending.job)
        assert delivered.status == "done", delivered.message
        assert delivered.results == (str(accepted),)
        duplicate = editor.post(f"/api/exports/{edit.id}/immich").raise_for_status().json()
        assert duplicate["id"] == pending.job.id
        returned = immich.inspect_original(client, accepted)
        listed = immich.search(client, returned.originalFileName, None, albums.edited).items
        assert sum(item.id == accepted for item in listed) == 1
        assert returned.checksum == immich_media.fingerprints(output).checksum
        print(f"Verified Gym_Edited asset {accepted} for {edit.id}")
