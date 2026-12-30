"""Live download smoke test with a temporary library and no personal media."""

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from videoeditor.api import create_app
from videoeditor.catalog import catalog, refresh
from videoeditor.models import Job
from videoeditor.providers import feeds
from videoeditor.releases import BY_ID
from videoeditor.storage import get_audio

from .test_shared_music import scan
from .test_workflow import completed


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_DOWNLOADS") != "1", reason="Requires public music downloads"
)
def test_music_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_REFRESH", "off")
    monkeypatch.setenv("VIDEOEDITOR_IMMICH_SYNC", "off")
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_LIBRARY", "on")
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_AUTOSCAN", "off")
    monkeypatch.setenv("VIDEOEDITOR_MUSICBRAINZ", "off")
    with TestClient(create_app(tmp_path)) as client:
        entry = {
            "song": {"artist": "Nine Inch Nails", "title": "Discipline"},
            "listing": {"platform": "the-slip", "url": "https://www.nin.com/music/the-slip/"},
        }
        key = client.post("/api/metadata", json=entry).raise_for_status().json()[0]
        action = f"/api/tracks/{key}/download"
        assert client.post(action).status_code == 422
        assert client.post(f"/api/tracks/{key}/lossless").status_code == 422
        assert not catalog(tmp_path)[0].download
        sources = {r.source for r in BY_ID.values()}
        assert not refresh(tmp_path, [feed for feed in feeds() if feed.info.id in sources])
        tracks = catalog(tmp_path)
        assert len(tracks) == len(BY_ID)
        assert all(track.download and not track.local for track in tracks)
        for source in sorted(sources):
            track = next(t for t in tracks if BY_ID[t.id].source == source)
            endpoint = f"/api/tracks/{track.id}/download"
            for attempt in range(2):
                response = client.post(endpoint).raise_for_status()
                job = completed(client, Job.model_validate(response.json()))
                assert job.status == "done" and job.results == (track.id,), job.message
                if attempt == 0:
                    tags = {"title": f"{track.title} (training)", "artist": track.artist}
                    renamed = client.put(f"/api/tracks/{track.id}", json=tags).raise_for_status()
                    assert renamed.json() == track.id
                    saved = next(t for t in catalog(tmp_path) if t.id == track.id)
                    assert saved.title == tags["title"] and saved.origin == track.download
            path, audio = get_audio(tmp_path, track.id)
            assert hashlib.sha256(path.read_bytes()).hexdigest() == BY_ID[track.id].sha256
            original = client.get(f"/api/tracks/{track.id}/original").raise_for_status()
            assert original.content == path.read_bytes()
            assert original.headers["content-disposition"].startswith("attachment")
            assert audio.beats and audio.segments and audio.energy_curve
        assert not list((tmp_path / "incoming").iterdir())
        assert len(list((tmp_path / "audio").iterdir())) == len(sources)
        assert len(catalog(tmp_path)) == len(tracks)
        local = catalog(tmp_path)
        upgrade = next(t for t in local if t.local and t.lossless and t.lossless.format == "WAV")
        direct = next(
            t for t in local if not t.local and t.lossless and t.lossless.format == "FLAC"
        )
        for chosen in (upgrade, direct):
            edition = BY_ID[chosen.id].lossless
            assert edition
            endpoint = f"/api/tracks/{chosen.id}/lossless"
            assert client.get(endpoint).status_code == 404
            for _ in range(2):
                result = completed(
                    client, Job.model_validate(client.post(endpoint).raise_for_status().json())
                )
                assert result.status == "done" and result.results == (chosen.id,), result.message
            saved_file = client.get(endpoint).raise_for_status()
            assert len(saved_file.content) == edition.size_bytes
            assert hashlib.sha256(saved_file.content).hexdigest() == edition.sha256
        assert scan(client).ready == len(sources) + 1
        assert get_audio(tmp_path, upgrade.id)[0].suffix == ".wav"
        assert get_audio(tmp_path, direct.id)[0].suffix == ".flac"
        mp3 = client.get(f"/api/tracks/{upgrade.id}/original").raise_for_status()
        assert hashlib.sha256(mp3.content).hexdigest() == BY_ID[upgrade.id].sha256
        flac = client.get(f"/api/tracks/{direct.id}/original").raise_for_status()
        assert flac.headers["content-type"] == "audio/flac"
        assert len(list((tmp_path / "audio").iterdir())) == len(sources) + 2
    with TestClient(create_app(tmp_path)):
        downloaded = [track for track in catalog(tmp_path) if track.local]
        assert len(downloaded) == len(sources) + 1
        assert sum(1 for t in downloaded if t.lossless and t.lossless.local) == 2
        assert all(t.origin and t.origin.credit and not t.download for t in downloaded)
