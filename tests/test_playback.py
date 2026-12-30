"""Protect media when a native browser player fetches a range outside a service worker."""

import sys
from pathlib import Path
from uuid import uuid4

import httpx2 as httpx
import pytest

from videoeditor import playback
from videoeditor.api import Imported, create_app, launch_code
from videoeditor.library import retag
from videoeditor.models import Song

from . import studio_client
from .media_samples import percussion
from .test_safety import rendered, serving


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
