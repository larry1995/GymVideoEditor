"""End-to-end checks against isolated catalogs and real media encoders."""

import math
import shutil
from pathlib import Path
from time import monotonic, sleep

import numpy as np
import pytest
from fastapi.testclient import TestClient

from videoeditor.api import BrowserTrack, Dashboard, Imported, create_app
from videoeditor.editing import choose_accent, mix, picture, picture_path
from videoeditor.footage import describe, plan_cut
from videoeditor.media import RATE, Signal, decode_audio, probe, run, video_stream
from videoeditor.models import (
    AudioAnalysis,
    Choice,
    Clip,
    Cut,
    CutSettings,
    Footage,
    Job,
    MatchResult,
    RenderRequest,
)
from videoeditor.pose import FPS, Joints, Sample
from videoeditor.rhythm import analyze_audio
from videoeditor.storage import edits

from .media_samples import percussion, video


def completed(client: TestClient, job: Job) -> Job:
    deadline = monotonic() + 100
    while job.status in ("running", "queued"):
        assert monotonic() < deadline, job
        sleep(0.1)
        job = Job.model_validate(client.get(f"/api/jobs/{job.id}").json())
    return job


def level(audio: Signal, start: float, end: float, frequency: int) -> float:
    fragment = audio[round(start * RATE) : round(end * RATE)]
    bins = np.fft.rfftfreq(len(fragment), 1 / RATE)
    spectrum = np.abs(np.fft.rfft(fragment * np.hanning(len(fragment)))) / len(fragment)
    return float(np.max(spectrum[np.abs(bins - frequency) < 12]))


def frame_hashes(path: Path) -> list[bytes]:
    raw = run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-copyts",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-fps_mode",
            "passthrough",
            "-enc_time_base:v",
            "filter",
            "-f",
            "framehash",
            "-",
        ],
        30,
    )
    return [line for line in raw.splitlines() if not line.startswith(b"#")]


def test_protected_cut_and_silent_tail(tmp_path: Path) -> None:
    """A timing target may discard stillness, never a second movement or missing poses."""

    def squat(t: float) -> Sample:
        distance = min(abs(t - center) for center in (10.1, 13.1, 16.1))
        depth = (1 + math.cos(math.pi * min(1, distance / 1.1))) / 2
        pose = Joints(0.85, 173 - 90 * depth, 170 - 65 * depth, 164, 0.2, 0.65, 0.45, 0.26, 0.98)
        return Sample(pose, 0.4, 0.22, 0.02 * depth)

    samples = [squat(frame / FPS) for frame in range(30 * FPS)]
    settings = CutSettings(target=15)
    clean = describe(samples, 30, 192, 108, (), False)
    cut = plan_cut(clean, settings)
    assert len(clean.reps) == 3 and cut.duration == 15
    assert 0 < cut.start < clean.reps[0].start < clean.reps[-1].end < cut.start + 15 < 30
    legacy = Footage.model_validate(clean.model_dump(exclude={"trim_basis"}))
    assert plan_cut(legacy, settings).duration == clean.duration
    marked = CutSettings(target=15, keep_start=8, keep_end=19)
    assert plan_cut(legacy, marked).duration == 15
    unfinished = describe(samples[: 16 * FPS], 16, 192, 108, (), False)
    assert len(unfinished.reps) == 2 and unfinished.protected_end == 16
    raised = Sample(Joints(0.85, 173, 170, 79, -1.2, 0.65, 0.22, 0.26, 0.98), 0.4, 0.22, 0.001)
    heel_raise = Sample(Joints(0.85, 173, 170, 164, 0.2, 0.62, 0.42, 0.26, 0.98), 0.4, 0.22, 0.001)
    hidden = Sample(None, 0.4, 0.22, 0)
    for extra in (raised, heel_raise, hidden):
        later = samples[: 24 * FPS] + [extra] * (3 * FPS) + samples[27 * FPS :]
        longer = plan_cut(describe(later, 30, 192, 108, (), False), settings)
        assert longer.start + longer.duration == pytest.approx(30)
    gap = samples[: 13 * FPS] + [hidden] * FPS + samples[14 * FPS :]
    uncertain = describe(gap, 30, 192, 108, (), False)
    assert len(uncertain.reps) == 2
    assert uncertain.protected_start < 13 < 14 < uncertain.protected_end

    # At a half-frame offset the encoder must keep all 450 selected video frames.
    source = tmp_path / "source.mov"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=192x108:r=30:d=30",
            "-c:v",
            "libx264",
            str(source),
        ],
        30,
    )
    (tmp_path / "incoming").mkdir()
    (tmp_path / "exports").mkdir()
    clip = Clip(id="a" * 32, name=source.name, created="2026-12-14", analysis=clean)
    original = picture(tmp_path, source, clip, cut, "source")
    old_cut = Cut.model_validate(cut.model_dump(exclude={"picture_version"}))
    assert picture_path(tmp_path, clip.id, old_cut, "source") != original
    frames = frame_hashes(original)
    assert len(frames) == 450

    music = percussion(tmp_path / "pulse.wav", 120, 24)
    render = RenderRequest(
        mode="local",
        platform="Instagram Reels",
        settings=settings,
        aspect="source",
        permission=True,
        choices=(Choice(track_id="b" * 32),),
    )
    mixed = tmp_path / "mixed.mp4"
    mix(original, music, mixed, cut, 2.675, clip, render)
    assert frame_hashes(mixed) == frames

    pulse = decode_audio(music, 24)
    song = analyze_audio(np.pad(pulse, (0, 8 * RATE)))
    late_cut = plan_cut(clean, CutSettings(focus=26))
    assert choose_accent(song, late_cut)[1] == "No reliable accent"


def test_audio_formats_and_timing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_REFRESH", "off")
    with TestClient(create_app(tmp_path)) as client:
        base = percussion(tmp_path / "Test signal - Pulse.wav", 120, 96)
        seen: set[str] = set()
        for extension in ("wav", "flac", "m4a", "mp3", "aac"):
            path = base.with_suffix("." + extension)
            if path != base:
                run(["ffmpeg", "-v", "error", "-i", str(base), str(path)], 20)
            result = client.post("/api/audio", files={"file": (path.name, path.read_bytes())})
            imported = Imported.model_validate(result.raise_for_status().json())
            assert imported.duplicate == bool(seen)
            seen.add(imported.id)
        assert len(seen) == 1
        song_id = seen.pop()
        analysis = AudioAnalysis.model_validate(
            client.get(f"/api/tracks/{song_id}/analysis").json()
        )
        assert analysis.bpm == pytest.approx(120, abs=1)
        assert analysis.onsets and analysis.beats and analysis.downbeats and analysis.choruses
        assert min(abs(t - 12) for t in analysis.drops) < 0.05
        assert {part.length for part in analysis.segments} >= {15, 30, 60, 90}
        assert all(part.start + part.length <= analysis.duration for part in analysis.segments)
        preview = client.get(f"/api/tracks/{song_id}/audio", headers={"range": "bytes=0-199"})
        assert preview.status_code == 206 and len(preview.content) == 200
        invalid = client.post("/api/audio", files={"file": ("unreadable.mp3", b"not audio")})
        assert invalid.status_code == 422
        listing = {
            "song": {"title": "Linked timing test", "artist": "Test artist"},
            "listing": {"platform": "Test", "url": None},
        }
        reference = client.post("/api/metadata", json=listing).raise_for_status().json()[0]
        other = percussion(tmp_path / "file.wav", 150, 30)
        tagged = tmp_path / "file.flac"
        run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(other),
                "-metadata",
                "genre=Hardstyle",
                "-metadata",
                "language=zho",
                str(tagged),
            ],
            20,
        )
        linked = client.post(
            "/api/audio?link=" + reference, files={"file": (tagged.name, tagged.read_bytes())}
        )
        assert linked.raise_for_status().json()["id"] == reference
        track = BrowserTrack.model_validate(client.get("/api/tracks?q=Linked").json()[0])
        assert track.local and track.artist == "Test artist" and track.sources
        assert "Hardstyle" in track.genres and track.language == "zho"
        assert not list((tmp_path / "incoming").iterdir())


def test_match_mix_and_clean_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_REFRESH", "off")
    local_model = Path("data/models/pose_landmarker_lite.task")
    if local_model.is_file():
        (tmp_path / "models").mkdir()
        shutil.copyfile(local_model, tmp_path / "models" / local_model.name)
    with TestClient(create_app(tmp_path)) as client:
        media = video(tmp_path / "motion.mp4")
        upload = {"file": (media.name, media.read_bytes())}
        pending = Job.model_validate(
            client.post("/api/clips", files=upload).raise_for_status().json()
        )
        done = completed(client, pending)
        assert done.status == "done", done.message
        clip_id = done.results[0]
        path = f"/api/clips/{clip_id}"
        dashboard = Dashboard.model_validate(client.get("/api/studio").json())
        clip = dashboard.clips[0]
        assert clip.analysis.impacts and clip.analysis.duration == pytest.approx(6)
        assert clip.analysis.impacts[0] == pytest.approx(2, abs=0.02)
        by_id = Job.model_validate(client.post("/api/clips", files=upload).json())
        assert completed(client, by_id).results == (clip_id,)
        assert Dashboard.model_validate(client.get("/api/studio").json()).clips == [clip]
        listing = "title,artist,rank,genre\n" + "".join(
            f"Timing fixture {i},Test artist {i},{i},Phonk\n" for i in range(1, 9)
        )
        ids: list[str] = client.post(
            "/api/metadata/csv?source=Test", files={"file": ("test.csv", listing.encode())}
        ).json()
        assert len(ids) == 8
        match_config = {"settings": {"target": 15}, "pool": "trending"}
        picks = MatchResult.model_validate(client.post(path + "/matches", json=match_config).json())
        assert len(picks.matches) == 5 and all(
            m.factors and not m.track.local for m in picks.matches
        )
        assert picks.cut.duration == pytest.approx(6)
        top = picks.matches[0].track
        assert client.get(f"/api/tracks/{top.id}/audio").status_code == 404
        social = {
            "settings": {"target": 15},
            "mode": "social",
            "platform": "TikTok",
            "aspect": "portrait",
            "choices": [{"track_id": top.id}, {"track_id": ids[1], "cue": 20}],
        }
        export = Job.model_validate(client.post(path + "/exports", json=social).json())
        batch = completed(client, export)
        assert batch.status == "done", batch.message
        clean, marked = batch.results
        assert "unverified" in client.get(f"/api/exports/{clean}/sync").text.lower()
        guide = client.get(f"/api/exports/{marked}/sync").text
        assert "TikTok" in guide and f"{20 - picks.cut.focus:.3f}" in guide
        assert len({edit.filename for edit in edits(tmp_path)}) == 1
        original = tmp_path / "clean.mp4"
        original.write_bytes(client.get(f"/api/exports/{clean}/download").content)
        stream = video_stream(probe(original))
        assert stream and (stream.width, stream.height) == (1080, 1920)
        room = decode_audio(original, 6)
        assert level(room, 2, 2.12, 900) > 0.18
        assert level(room, 3.5, 4.0, 220) < 0.001
        prefs = {
            "artists": ["Test artist 7"],
            "genres": ["Phonk"],
            "blocked": [top.id],
            "popularity_weight": 0.7,
        }
        client.put("/api/preferences", json=prefs).raise_for_status()
        revised = MatchResult.model_validate(
            client.post(path + "/matches", json=match_config).json()
        )
        assert top.id not in {m.track.id for m in revised.matches}
        assert revised.matches[0].track.artist == "Test artist 7"
        audio_ids: list[str] = []
        for bpm in (120, 150):
            song = percussion(tmp_path / f"Test signal - {bpm}.wav", bpm, 40)
            added = client.post("/api/audio", files={"file": (song.name, song.read_bytes())})
            audio_ids.append(Imported.model_validate(added.json()).id)
        tracks = [
            BrowserTrack.model_validate(t) for t in client.get("/api/tracks?q=Test+signal").json()
        ]
        assert len(tracks) == 2 and all(t.local for t in tracks)
        local = {
            **social,
            "mode": "local",
            "aspect": "source",
            "choices": [{"track_id": key} for key in audio_ids],
        }
        denied = completed(
            client, Job.model_validate(client.post(path + "/exports", json=local).json())
        )
        assert denied.status == "error" and "permission" in denied.message
        render = client.post(path + "/exports", json={**local, "permission": True})
        mixed = completed(client, Job.model_validate(render.json()))
        assert mixed.status == "done" and len(mixed.results) == 2
        versions = edits(tmp_path)[:2]
        assert all(e.sync.method == "Estimated drop" and e.duck for e in versions)
        assert all(abs(e.sync.start + e.cut.focus - 12) < 0.05 for e in versions)
        mixed_audio = decode_audio(tmp_path / "exports" / versions[0].filename, 6)
        assert level(mixed_audio, 2, 2.12, 900) > 0.18
        assert level(mixed_audio, 3.5, 4, 330) > 0.003
        companion = tmp_path / "original-sound.mp4"
        response = client.get(f"/api/exports/{versions[0].id}/original-sound")
        companion.write_bytes(response.raise_for_status().content)
        assert frame_hashes(companion) == frame_hashes(tmp_path / "exports" / versions[0].filename)
        room_only = decode_audio(companion, 6)
        assert level(room_only, 2, 2.12, 900) > 0.18
        assert level(room_only, 3.5, 4, 330) < 0.001
        # An MP3 cue between packets must not truncate the last gym sound during ducking.
        mp3 = tmp_path / "off-grid.mp3"
        run(["ffmpeg", "-v", "error", "-i", str(song), "-ar", "48000", "-ac", "2", str(mp3)], 20)
        output = tmp_path / "off-grid.mp4"
        request = RenderRequest.model_validate({**local, "permission": True})
        mix(companion, mp3, output, versions[0].cut, 31.02, clip, request)
        assert len(decode_audio(output, 6)) == len(room_only)
        plain = {
            **local,
            "choices": [{"track_id": versions[0].track_id}],
            "permission": True,
            "duck": False,
        }
        uncompressed = completed(
            client, Job.model_validate(client.post(path + "/exports", json=plain).json())
        )
        assert uncompressed.status == "done", uncompressed.message
        plain_audio = decode_audio(tmp_path / "exports" / edits(tmp_path)[0].filename, 6)
        # During the transient the gym tone stays audible while the song's chord dips.
        assert level(plain_audio, 2.04, 2.12, 330) > 0.01
        assert level(mixed_audio, 2.04, 2.12, 330) < 0.6 * level(plain_audio, 2.04, 2.12, 330)
        assert level(mixed_audio, 2.04, 2.12, 900) >= 0.9 * level(plain_audio, 2.04, 2.12, 900)
        with_music = client.post(
            path + "/exports", json={**local, "choices": [{"track_id": ids[3]}], "permission": True}
        )
        unavailable = completed(client, Job.model_validate(with_music.json()))
        assert unavailable.status == "error" and "local" in unavailable.message
