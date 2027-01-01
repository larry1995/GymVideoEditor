"""Protect media when a native browser player fetches a range outside a service worker."""

import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path
from threading import Barrier, Event
from time import monotonic
from uuid import uuid4

import httpx2 as httpx
import pytest

from videoeditor import playback
from videoeditor.api import Imported, create_app, launch_code
from videoeditor.editing import verified_export
from videoeditor.library import retag
from videoeditor.media import encode_preview
from videoeditor.models import AudioAnalysis, Entry, Listing, Song
from videoeditor.storage import get_audio

from . import studio_client
from .media_samples import percussion
from .test_safety import rendered, serving


def test_overlapping_first_players_share_one_preview_after_link_and_relink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(playback, "MAX_PLAYERS", 2)
    encoded: list[str] = []
    ready = Barrier(2, timeout=15)

    def overlap(root: Path, song: str) -> tuple[Path, AudioAnalysis]:
        result = get_audio(root, song)
        ready.wait()
        return result

    def count_encode(root: Path, name: str, arguments: list[str], timeout: float) -> Path:
        encoded.append(name)
        return encode_preview(root, name, arguments, timeout)

    entry = Entry(
        song=Song(artist="Fixture", title="Linked"), listing=Listing(platform="Test", url=None)
    )
    route = "/api/playback"
    with studio_client(tmp_path) as editor, ThreadPoolExecutor(2) as pool:
        (key,) = editor.post("/api/metadata", json=entry.model_dump()).raise_for_status().json()
        source = f"/api/tracks/{key}/audio"
        for number, bpm in enumerate((120, 150), 1):
            signal = percussion(tmp_path / f"{bpm}.wav", bpm, 20)
            linked = editor.post(
                f"/api/audio?link={key}", files={"file": (signal.name, signal.read_bytes())}
            )
            assert linked.raise_for_status().json()["id"] == key
            players = [{"source": source, "view": str(uuid4())} for _ in range(2)]
            with monkeypatch.context() as race:
                race.setattr(playback, "get_audio", overlap)
                race.setattr(playback, "encode_preview", count_encode)
                opened = [pool.submit(editor.put, route, json=item) for item in players]
                assert [reply.result().status_code for reply in opened] == [200, 200]
            assert len(encoded) == len(set(encoded)) == number
            preview = tmp_path / "previews" / encoded[-1]
            data = editor.get(f"/api/tracks/{key}/mp3").raise_for_status().content
            assert data == preview.read_bytes() and len(data) > 1024
            for player in players:
                url = source + "?view=" + player["view"]
                part = editor.get(url, headers={"Range": "bytes=4-1023"})
                assert part.status_code == 206 and part.content == data[4:1024]
                editor.request("DELETE", route, json=player).raise_for_status()
                assert editor.get(url).status_code == 401
            with preview.open("r+b") as released:
                assert released.read(32) == data[:32]
            if number == 1:
                get_audio(tmp_path, key)[0].rename(tmp_path / "unlinked.wav")


def test_playback_does_not_follow_reassigned_track_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for setting in ("VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC", "VIDEOEDITOR_MUSIC_LIBRARY"):
        monkeypatch.setenv(setting, "off")
    with studio_client(tmp_path) as editor:

        def import_pulse(title: str, bpm: int) -> str:
            signal = percussion(tmp_path / f"Fixture - {title}.wav", bpm, 20)
            response = editor.post("/api/audio", files={"file": (signal.name, signal.read_bytes())})
            return Imported.model_validate(response.raise_for_status().json()).id

        first = import_pulse("First", 120)
        second = import_pulse("Second", 150)
        source = f"/api/tracks/{first}/audio"
        original = editor.get(source).raise_for_status().content
        other = editor.get(f"/api/tracks/{second}/audio").raise_for_status().content
        assert original != other
        body = {"source": source, "view": str(uuid4())}
        renewing = {"source": source, "view": str(uuid4())}
        url = source + "?view=" + body["view"]
        editor.put("/api/playback", json=body).raise_for_status()
        editor.put("/api/playback", json=renewing).raise_for_status()
        resolve = playback.recording

        def retag_after_lookup(root: Path, path: str) -> playback.Recording:
            authorized = resolve(root, path)
            retag(root, first, Song(artist="Fixture", title="Moved"))
            assert retag(root, second, Song(artist="Fixture", title="First")) == first
            return authorized

        # Move the real catalog rows between the authorization check and response open.
        with monkeypatch.context() as race:
            race.setattr(playback, "recording", retag_after_lookup)
            assert editor.get(url).raise_for_status().content == original
        assert editor.get(source).raise_for_status().content == other
        # An automatic renewal can be the first request after the reassignment.
        assert editor.put("/api/playback", json=renewing).status_code == 409
        assert editor.get(source + "?view=" + renewing["view"]).status_code == 401
        assert editor.get(url).status_code == 401
        assert editor.put("/api/playback", json=body).status_code == 409
        replacement = {"source": source, "view": str(uuid4())}
        editor.put("/api/playback", json=replacement).raise_for_status()
        assert editor.get(source + "?view=" + replacement["view"]).content == other
        preferences = editor.get("/api/studio").json()["preferences"]
        editor.put("/api/preferences", json={**preferences, "blocked": [first]}).raise_for_status()
        blocked = editor.post(f"/api/tracks/{first}/download")
        assert blocked.status_code == 422 and "Unblock this song" in blocked.text


def test_native_playback_is_read_only_and_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for setting in ("VIDEOEDITOR_REFRESH", "VIDEOEDITOR_IMMICH_SYNC", "VIDEOEDITOR_MUSIC_LIBRARY"):
        monkeypatch.setenv(setting, "off")
    for key in ("IMMICH_API_KEY", "IMMICH_URL"):
        monkeypatch.delenv(key, raising=False)
    edit = rendered(tmp_path)
    exported = tmp_path / "exports" / edit.filename
    data = exported.read_bytes()
    source = f"/api/exports/{edit.id}/video"
    view = str(uuid4())
    body = {"source": source, "view": view}
    path = f"{source}?view={view}"
    with (
        serving(create_app(tmp_path)) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=20) as browser,
    ):
        port = httpx.URL(url).port
        assert port is not None
        assert browser.get(path).status_code == 401
        assert browser.put("/api/playback", json=body).status_code == 401
        result = browser.post(
            "/api/session",
            headers={"Origin": url, "X-VideoEditor-Launch": launch_code(tmp_path, port)},
        ).raise_for_status()
        access = {"X-VideoEditor-Session": result.headers["X-VideoEditor-Session"]}
        for invalid in ("/api/studio", source + "/../download", source + "?raw=1"):
            assert (
                browser.put(
                    "/api/playback", json={"source": invalid, "view": view}, headers=access
                ).status_code
                == 422
            )
        assert browser.put("/api/playback", json=body, headers=access).status_code == 200
        assert browser.get(source).status_code == 401
        part = browser.get(path, headers={"Range": "bytes=4-31"})
        assert part.status_code == 206 and part.content == data[4:32]
        assert "no-store" in part.headers["Cache-Control"]
        if sys.platform == "win32":
            with pytest.raises(PermissionError), exported.open("r+b"):
                pytest.fail("The verified file became writable between range requests")
        assert browser.put("/api/playback", json=body, headers=access).status_code == 200
        seek = browser.get(path, headers={"Range": "bytes=1024-1040"})
        assert seek.status_code == 206 and seek.content == data[1024:1041]
        worker = {"Sec-Fetch-Dest": "empty", "Range": "bytes=4-31"}
        assert browser.get(path, headers=worker).status_code == 401
        forwarded = browser.get(path, headers={**worker, **access})
        assert forwarded.status_code == 206 and forwarded.content == data[4:32]
        assert browser.get(path.replace("/video?", "/download?")).status_code == 401
        assert browser.get(path.replace(edit.id, uuid4().hex)).status_code == 401
        assert browser.get(path + "&other=1").status_code == 401
        assert browser.get(path, headers={"Sec-Fetch-Dest": "document"}).status_code == 401
        assert browser.get(path, headers={"Origin": "null"}).status_code == 403
        assert browser.get(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert browser.get("/api/system?view=" + view).status_code == 401
        assert browser.post(path).status_code == 403
        assert browser.post(path, headers={"Origin": url}).status_code == 401
        assert browser.request("DELETE", "/api/playback", json=body).status_code == 401
        assert (
            browser.request("DELETE", "/api/playback", json=body, headers=access).status_code == 200
        )
        assert browser.get(path).status_code == 401
        assert browser.get(path, headers=access).status_code == 401
        assert browser.get(path, headers={**worker, **access}).status_code == 401
        assert browser.put("/api/playback", json=body, headers=access).status_code == 409
        # A keepalive revocation may arrive before the pending initial PUT.
        pending = {"source": source, "view": str(uuid4())}
        browser.request("DELETE", "/api/playback", json=pending, headers=access).raise_for_status()
        assert browser.put("/api/playback", json=pending, headers=access).status_code == 409
        with exported.open("r+b") as released:
            assert released.read(32) == data[:32]


def test_pending_players_count_toward_limits_and_cannot_outlive_retirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(playback, "MAX_PLAYERS", 2)
    monkeypatch.setattr(playback, "MAX_RETIRED", 2)
    edit = rendered(tmp_path)
    source = f"/api/exports/{edit.id}/video"
    active, pending, other, late = ({"source": source, "view": str(uuid4())} for _ in range(4))
    opened, resume = Event(), Event()

    @contextmanager
    def pause_open(root: Path, filename: str, digest: str | None) -> Iterator[BufferedReader]:
        with verified_export(root, filename, digest) as file:
            if not opened.is_set():
                opened.set()
                assert resume.wait(10)
            yield file

    route = "/api/playback"
    with studio_client(tmp_path) as editor, ThreadPoolExecutor(max_workers=1) as pool:
        editor.put(route, json=active).raise_for_status()
        monkeypatch.setattr(playback, "verified_export", pause_open)
        delayed = pool.submit(editor.put, route, json=pending)
        try:
            assert opened.wait(10)
            assert editor.put(route, json=other).status_code == 429
            # A DELETE can arrive before the matching initial PUT.
            for item in (other, late):
                editor.request("DELETE", route, json=item).raise_for_status()
        finally:
            resume.set()
        assert delayed.result().status_code == 409
        assert editor.put(route, json=other).status_code == 409
        fresh = editor.put(route, json={"source": source, "view": str(uuid4())})
        assert fresh.status_code == 409 and "Restart VideoEditor" in fresh.text
        editor.put(route, json=active).raise_for_status()
        url = source + "?view=" + active["view"]
        assert editor.get(url, headers={"Range": "bytes=0-7"}).status_code == 206
        editor.request("DELETE", route, json=active).raise_for_status()
        assert editor.get(url).status_code == 401
        assert editor.put(route, json=active).status_code == 409
    with (tmp_path / "exports" / edit.filename).open("r+b") as released:
        assert released.read(1)


def test_expired_preview_releases_slot_and_cannot_be_renewed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(playback, "MAX_PLAYERS", 1)
    edit = rendered(tmp_path)
    source = f"/api/exports/{edit.id}/video"
    first, second = ({"source": source, "view": str(uuid4())} for _ in range(2))
    route = "/api/playback"
    with studio_client(tmp_path) as editor:
        editor.put(route, json=first).raise_for_status()
        assert editor.put(route, json=second).status_code == 429
        expired = monotonic() + 61
        monkeypatch.setattr(playback, "monotonic", lambda: expired)
        assert editor.get(source + "?view=" + first["view"]).status_code == 401
        assert editor.put(route, json=first).status_code == 409
        with (tmp_path / "exports" / edit.filename).open("r+b") as released:
            assert released.read(1)
        editor.put(route, json=second).raise_for_status()
    with (tmp_path / "exports" / edit.filename).open("r+b") as released:
        assert released.read(1)
