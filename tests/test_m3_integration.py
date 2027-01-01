"""Independent probes for risks at the M3 analysis and checked-read boundary."""

import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path

import pytest
from fastapi import FastAPI, Response

from videoeditor import downloads, library, media, shared
from videoeditor.catalog import catalog
from videoeditor.editing import freeze_render, prepare
from videoeditor.jobs import diagnostic
from videoeditor.matching import recommendations
from videoeditor.models import (
    AudioAnalysis,
    Choice,
    Entry,
    Listing,
    PublicProblem,
    RenderRequest,
    Song,
)
from videoeditor.releases import Release
from videoeditor.rhythm import ANALYSIS_VERSION, analyze_audio
from videoeditor.storage import database, get_audio, initialize

from . import studio_client
from .m3_vectors import CLIP, REQUEST, Pulses, grid
from .media_samples import percussion
from .test_music import make_earlier, recording
from .test_safety import rendered, serving


@pytest.mark.parametrize("ext", ["mp3", "wav", "flac", "aac", "m4a"])
def test_independent_format_cache(
    tmp_path: Path, ext: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use a fresh database per codec so fingerprint deduplication cannot bypass the decoder."""
    base = percussion(tmp_path / "Fixture - Pulses.wav", 120, 24)
    path = base.with_suffix("." + ext)
    if path != base:
        media.run(["ffmpeg", "-v", "error", "-i", str(base), str(path)], 20)
    original = path.read_bytes()
    with studio_client(tmp_path) as client:
        response = client.post("/api/audio", files={"file": (path.name, original)})
        imported = response.raise_for_status().json()
        assert not imported["duplicate"]
        key = imported["id"]
        endpoint = f"/api/tracks/{key}"
        stored, analysis = get_audio(tmp_path, key)
        assert stored.suffix == path.suffix and stored.read_bytes() == original
        assert analysis.analysis_version == ANALYSIS_VERSION
        assert analysis.bpm == pytest.approx(120, abs=1) and analysis.tempo_confidence
        assert analysis.beats and analysis.energy_curve and analysis.energy > 0
        assert len(analysis.onsets) == len(analysis.onset_strengths) > 0
        assert analysis.loudness_lufs is not None and -70 < analysis.loudness_lufs < 0
        assert analysis.downbeats and analysis.downbeat_confidence
        assert any(abs(t - 12) < 0.2 for t in analysis.drops)
        assert any(abs(t - 12) < 0.5 for t in analysis.transitions)
        assert any(s.length == 15 for s in analysis.segments)

        def unexpected(*args: object) -> None:
            pytest.fail("Reanalyzed an unchanged song or reran vision")

        monkeypatch.setattr(library, "recording_analysis", unexpected)
        monkeypatch.setattr("videoeditor.jobs.analyze_clip", unexpected)
        assert AudioAnalysis.model_validate(client.get(endpoint + "/analysis").json()) == analysis
        assert client.get(endpoint + "/original").content == original
        assert recommendations(tmp_path, CLIP, REQUEST).matches[0].track.local
        duplicate = client.post("/api/audio", files={"file": (path.name, original)})
        assert duplicate.raise_for_status().json()["duplicate"]
        # File size, path, creation time and last-write time alone cannot identify the bytes.
        stamp = stored.stat()
        stored.write_bytes(bytes(len(original)))
        os.utime(stored, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert not catalog(tmp_path)[0].local
        assert client.get(endpoint + "/analysis").status_code == 422
        assert client.get(endpoint + "/original").status_code == 422


def test_v2_retains_checked_tempo_then_refreshes_once(tmp_path: Path) -> None:
    with studio_client(tmp_path) as client:
        key = recording(tmp_path, "Maker - Steady.wav", Pulses("steady", 120, grid(120, 0.5)))
        source, current = get_audio(tmp_path, key)
        prior = current.model_copy(update={"analysis_version": 2}).model_dump_json(
            exclude={"onset_strengths", "loudness_lufs", "transitions"}
        )
        with database(tmp_path) as db:
            db.execute("UPDATE local_music SET analysis=? WHERE song_id=?", (prior, key))
        (match,) = recommendations(tmp_path, CLIP, REQUEST).matches
        assert match.track.analysis_state == "earlier" and match.track.tempo_confidence
        assert "loudness" in (match.track.analysis_summary or "")
        assert all("not checked" not in f.reason for f in match.factors)
        assert get_audio(tmp_path, key)[1].analysis_version == 2
        response = client.get(f"/api/tracks/{key}/analysis").raise_for_status()
        assert AudioAnalysis.model_validate(response.json()) == current
        assert get_audio(tmp_path, key) == (source, current)
        assert library.refresh_analyses(tmp_path, lambda: False) == 0
        assert catalog(tmp_path)[0].analysis_state == "current"


def test_metadata_only_is_listed_and_can_leave_original_sound(tmp_path: Path) -> None:
    with studio_client(tmp_path) as client:
        song = Song(
            title="Test", artist="Maker", genres=("Trap",), release_date="2024-02-01", language="pt"
        )
        for listing in (
            Listing(platform="TikTok CML", url=None, rank=22),
            Listing(platform="Fixture chart", url=None, popularity=93, as_of="2026-12-28"),
        ):
            entry = Entry(song=song, listing=listing)
            (key,) = client.post("/api/metadata", json=entry.model_dump()).raise_for_status().json()
        prefs = client.get("/api/studio").json()["preferences"]
        client.put(
            "/api/preferences", json={**prefs, "favorites": [key], "languages": ["pt"]}
        ).raise_for_status()
        legacy = {k: v for k, v in prefs.items() if k not in ("favorites", "languages")}
        retained = client.put("/api/preferences", json=legacy).raise_for_status().json()
        assert retained["favorites"] == [key] and retained["languages"] == ["pt"]
        (match,) = recommendations(tmp_path, CLIP, REQUEST).matches
        track = match.track
        assert track.release_date == song.release_date and track.genres == ("Trap",)
        assert match.platform == "TikTok" and len(track.sources) == 2 and not track.local
        assert track.analysis_state is None and track.tempo_confidence is track.bpm is None
        assert any(
            "Fixture chart popularity 93/100 · 2026-12-28" in f.reason for f in match.factors
        )
        assert any(f.reason == "Favorite song" for f in match.factors)
        for route in ("analysis", "audio", "original"):
            assert client.get(f"/api/tracks/{key}/{route}").status_code == 404
        request = RenderRequest(
            settings=REQUEST.settings,
            mode="social",
            platform="TikTok",
            aspect="source",
            choices=(Choice(track_id=key), Choice(track_id=None)),
        )
        cut = recommendations(tmp_path, CLIP, REQUEST).cut
        listed, clean = prepare(tmp_path, freeze_render(tmp_path, request), cut)
        assert listed.music is clean.music is None
        assert listed.sync.method == "Unverified timing" and clean.sync.method == "Original sound"


def test_replacing_selected_audio_reuses_the_clip_and_both_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    edit = rendered(tmp_path)
    first, second = (
        recording(tmp_path, f"Maker - {bpm}.wav", Pulses("ticks", bpm, grid(bpm, 0.5)))
        for bpm in (120, 150)
    )
    endpoint = f"/api/clips/{edit.clip_id}"

    def unexpected(*args: object) -> None:
        pytest.fail("Selecting a different song caused a new analysis")

    monkeypatch.setattr("videoeditor.jobs.analyze_clip", unexpected)
    monkeypatch.setattr(library, "recording_analysis", unexpected)
    with studio_client(tmp_path) as client:
        for key in (first, second, first):
            prefs = client.get("/api/studio").json()["preferences"]
            client.put("/api/preferences", json={**prefs, "favorites": [key]}).raise_for_status()
            result = (
                client.post(
                    endpoint + "/matches",
                    json={
                        "settings": {"target": 15, "exercise": "Squat"},
                        "pool": "local",
                        "preset": "log",
                    },
                )
                .raise_for_status()
                .json()
            )
            assert result["matches"][0]["track"]["id"] == key
            assert result["cut"]["duration"] == 6
            client.get(endpoint + "/timing/" + key).raise_for_status()


def test_loudness_uses_native_channels_and_preserves_unknown(tmp_path: Path) -> None:
    mono = percussion(tmp_path / "pulse.wav", 120, 6)
    stereo = tmp_path / "pair.wav"
    quiet = tmp_path / "silent.wav"
    for path, effect in ((stereo, "pan=stereo|c0=c0|c1=c0"), (quiet, "volume=0")):
        media.run(["ffmpeg", "-v", "error", "-i", str(mono), "-af", effect, str(path)], 20)
    single = media.integrated_loudness(mono)
    pair = media.integrated_loudness(stereo)
    assert single is not None and pair is not None and pair - single == pytest.approx(3, abs=0.1)
    assert media.integrated_loudness(quiet) is None


def test_download_errors_keep_private_provider_text_out_of_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    initialize(tmp_path)
    publisher = FastAPI()
    private = "private-fixture-marker"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    caplog.set_level(logging.INFO)

    @publisher.get("/{status}")
    def resource(status: int) -> Response:
        return Response(
            private, status_code=status, media_type="audio/mpeg" if status == 200 else private
        )

    release = Release(song=Song(title=private), source="wired", asset=private, sha256="0" * 64)

    def unlisted(_release: Release) -> str:
        raise ValueError(private)

    monkeypatch.setattr(downloads, "audio_url", unlisted)
    with pytest.raises(PublicProblem, match="release page") as rejected:
        downloads.verified_file(tmp_path, release)
    assert private not in diagnostic(rejected.value)
    with serving(publisher) as url:
        for status, message in ((403, "HTTP 403"), (201, "complete MP3"), (200, "differs")):
            asset = downloads.Asset(f"{url}/{status}?token={private}", "MP3", release.sha256, 100)
            with pytest.raises(PublicProblem) as error:
                downloads.verified_asset(tmp_path, release, asset)
            advice = diagnostic(error.value)
            assert message in advice and "release page" in advice
            assert private not in advice + caplog.text and str(tmp_path) not in advice
        assert not list((tmp_path / "incoming").iterdir())


def legacy(root: Path) -> tuple[str, Path, AudioAnalysis, str]:
    initialize(root)
    key = recording(root, "Maker - Slow.wav", Pulses("slow", 120, grid(120, 0.5)))
    path, fresh = get_audio(root, key)
    return key, path, fresh, make_earlier(root, key)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")
def test_editor_holds_source_while_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, original, _, _ = legacy(tmp_path)
    other = tmp_path / "other"
    other.write_bytes(b"not the original")

    def decode(path: Path, limit: float) -> media.Signal:
        assert path == original
        with pytest.raises(PermissionError):
            other.replace(path)
        with pytest.raises(PermissionError):
            path.parent.rename(tmp_path / "moved")
        with pytest.raises(PermissionError), path.open("r+b"):
            pytest.fail("Writable during analysis")
        return media.decode_audio(path, limit)

    monkeypatch.setattr(library, "decode_audio", decode)
    assert library.refresh_analysis(tmp_path, key)
    assert other.exists()
    other.replace(original)


def test_added_link_before_hash_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, original, _, earlier = legacy(tmp_path)
    alias = tmp_path / "new-alias"

    @contextmanager
    def linked(path: Path) -> Iterator[BufferedReader]:
        with media.checked_media(path) as stream:
            alias.hardlink_to(path)
            yield stream

    monkeypatch.setattr(library, "checked_media", linked)
    with pytest.raises(PublicProblem, match="linked"):
        library.refresh_analysis(tmp_path, key)
    assert alias.samefile(original)
    with database(tmp_path) as db:
        assert db.execute("SELECT analysis FROM local_music").fetchone()[0] == earlier


def test_losing_original_update_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, _, fresh, _ = legacy(tmp_path)

    def save_first(samples: media.Signal) -> AudioAnalysis:
        with database(tmp_path) as db:
            db.execute(
                "UPDATE local_music SET analysis=? WHERE song_id=?", (fresh.model_dump_json(), key)
            )
        return analyze_audio(samples)

    monkeypatch.setattr(library, "analyze_audio", save_first)
    assert library.refresh_analyses(tmp_path, lambda: False) == 0


def test_preferred_source_replaced_during_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, path, fresh, old = legacy(tmp_path)
    replacement = recording(tmp_path, "Maker - Fast.wav", Pulses("fast", 150, grid(150, 0.3)))
    later, later_analysis = get_audio(tmp_path, replacement)
    assert later_analysis.bpm != fresh.bpm
    prior = shared.Publication(
        source=path.stem,
        file="slow.wav",
        sha256=path.stem,
        cover=None,
        title="Slow",
        artist="Maker",
        album=None,
        genres=(),
        release_id=None,
        recording_id=None,
        analysis=AudioAnalysis.model_validate_json(old),
    )
    changed = prior.model_copy(
        update={"file": "new.wav", "source": later.stem, "sha256": later.stem}
    )
    stamp = "2026-01-01T00:00:00+00:00"
    with database(tmp_path) as db:
        db.execute(
            "UPDATE local_music SET updated=?, analysis=? WHERE song_id=?",
            (stamp, fresh.model_dump_json(), key),
        )
        db.execute(
            "INSERT INTO music_publications(digest,preferred,publication,state,updated) VALUES(?,?,?,'ready',?)",
            (path.stem, path.name, prior.model_dump_json(), stamp),
        )

    def change_source(samples: media.Signal) -> AudioAnalysis:
        with database(tmp_path) as db:
            db.execute(
                "UPDATE music_publications SET preferred=?,publication=? WHERE digest=?",
                (later.name, changed.model_dump_json(), path.stem),
            )
        return analyze_audio(samples)

    with monkeypatch.context() as change:
        change.setattr(library, "analyze_audio", change_source)
        result = library.refresh_analysis(tmp_path, key)
    with database(tmp_path) as db:
        saved = db.execute(
            "SELECT publication FROM music_publications WHERE digest=?", (path.stem,)
        ).fetchone()[0]
        modified = db.execute("SELECT updated FROM local_music WHERE song_id=?", (key,)).fetchone()[
            0
        ]
    assert saved == changed.model_dump_json(), (
        "Earlier worker overwrote another preferred recording"
    )
    assert not result and modified == stamp
    assert library.refresh_analysis(tmp_path, key)
    with database(tmp_path) as db:
        saved = db.execute(
            "SELECT publication FROM music_publications WHERE digest=?", (path.stem,)
        ).fetchone()[0]
    new = shared.Publication.model_validate_json(saved)
    assert new.analysis and new.analysis.bpm == later_analysis.bpm
