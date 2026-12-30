"""Exercise real file ingestion, Beets tagging, quality selection and restart recovery."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic, sleep, time

import pytest
from fastapi.testclient import TestClient

from videoeditor import beetlib, collection, shared
from videoeditor.api import BrowserTrack, create_app
from videoeditor.media import run
from videoeditor.storage import database, get_audio, original_audio

from .media_samples import percussion


def scan(client: TestClient) -> collection.Status:
    status = collection.Status.model_validate(
        client.post("/api/music/library/scan").raise_for_status().json()
    )
    deadline = monotonic() + 45
    while status.busy:
        assert monotonic() < deadline
        sleep(0.1)
        status = collection.Status.model_validate(
            client.get("/api/music/library").raise_for_status().json()
        )
    assert not status.message, status
    return status


def completed_copy(path: Path, payload: bytes) -> None:
    path.write_bytes(payload)
    age = time() - 30
    os.utime(path, (age, age))


def test_shared_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_REFRESH", "off")
    monkeypatch.setenv("VIDEOEDITOR_IMMICH_SYNC", "off")
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_LIBRARY", "on")
    monkeypatch.setenv("VIDEOEDITOR_MUSIC_AUTOSCAN", "off")
    monkeypatch.setenv("VIDEOEDITOR_MUSICBRAINZ", "off")
    shared.setup(tmp_path)
    inbox = shared.inbox(tmp_path)
    library = shared.library(tmp_path)
    raw = percussion(tmp_path / "Signal - Rep.wav", 164, 42)
    mp3 = tmp_path / "Signal - Rep.mp3"
    run(["ffmpeg", "-v", "error", "-i", str(raw), "-metadata", "album=Sets", str(mp3)], 15)
    (inbox / mp3.name).write_bytes(mp3.read_bytes())
    completed_copy(inbox / "unfinished.flac.part", b"partial")
    unknown = percussion(tmp_path / "unknown.wav", 96, 20)
    completed_copy(inbox / "unlabeled.wav", unknown.read_bytes())
    completed_copy(inbox / "broken.mp3", b"invalid")
    with TestClient(create_app(tmp_path)) as client:
        state = scan(client)
        assert (state.ready, state.errors, state.review) == (1, 1, 1)
        assert {e.name for e in state.issues} == {"broken.mp3", "unlabeled.wav"}
        first = BrowserTrack.model_validate(client.get("/api/tracks").json()[0])
        assert first.album == "Sets" and first.library_format == "MP3"
        before, _ = get_audio(tmp_path, first.id)
        assert before.is_relative_to(library)
        assert beetlib.decoded_hash(before) == beetlib.decoded_hash(mp3)
        completed_copy(inbox / "unlabeled.wav", raw.read_bytes())
        (inbox / "broken.mp3").unlink()
        state = scan(client)
        assert (state.ready, state.duplicates, state.review, state.errors) == (1, 1, 0, 0)
        track = BrowserTrack.model_validate(client.get("/api/tracks?q=Sets").json()[0])
        assert track.id == first.id and track.library_format == "WAV"
        after, analysis = get_audio(tmp_path, track.id)
        assert after.suffix == ".wav" and analysis.beats and not before.exists()
        assert analysis.bpm == pytest.approx(164, abs=1)
        assert beetlib.decoded_hash(after) == beetlib.decoded_hash(raw)
        assert original_audio(tmp_path, track.id)[0].read_bytes() == mp3.read_bytes()
        assert (inbox / "unlabeled.wav").read_bytes() == raw.read_bytes()
        assert (inbox / mp3.name).read_bytes() == mp3.read_bytes()
        after.write_bytes(b"external change")
        conflict = scan(client)
        assert (conflict.ready, conflict.errors) == (0, 1)
        damaged = BrowserTrack.model_validate(client.get("/api/tracks").json()[0])
        assert not damaged.local and damaged.needs_scan
        assert after.read_bytes() == b"external change"
        after.unlink()
        with database(tmp_path) as db:
            db.execute("UPDATE music_publications SET state='processing'")
    with TestClient(create_app(tmp_path)) as client:
        result = scan(client)
        assert result.ready == 1 and not result.issues
        assert len(client.get("/api/tracks").json()) == 1
        with closing(sqlite3.connect(tmp_path / "beets" / "library.db")) as library_db:
            assert library_db.execute("SELECT artist,title,album FROM items").fetchall() == [
                ("Signal", "Rep", "Sets")
            ]
        assert len([p for p in library.rglob("*") if p.is_file()]) == 1
        assert not list(shared.staging(tmp_path).iterdir())
