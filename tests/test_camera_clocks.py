"""Measure audio and picture positions through the actual analysis, proxy, cut and mix."""

import os
import shutil
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from videoeditor import editing, footage, media, storage
from videoeditor.media import FFMPEG, LOCAL, RATE, decode_audio, run
from videoeditor.models import Choice, CutSettings, PublicProblem, RenderRequest

from .test_workflow import frame_hashes, level


def camera(root: Path, video_delay: float, sound_delay: float) -> Path:
    path = root / "source.mov"
    flash = 1.3 + sound_delay - video_delay
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-itsoffset",
            str(video_delay),
            "-i",
            f"testsrc2=s=320x180:r=30:d=4,drawbox=color=white:t=fill:enable='between(t,{flash:.3f},{flash + 0.1:.3f})'",
            "-f",
            "lavfi",
            "-itsoffset",
            str(sound_delay),
            "-i",
            r"aevalsrc=if(between(t\,1.3\,1.35)\,0.85*sin(2*PI*900*t)\,0):s=48000:d=4",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-fps_mode:v",
            "passthrough",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(path),
        ],
        60,
    )
    return path


def check_alignment(path: Path, length: float, expected: float) -> None:
    raw = run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-vf",
            "scale=2:2:flags=area,format=gray",
            "-fps_mode:v",
            "passthrough",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        60,
    )
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 4)
    flash = np.flatnonzero(frames.mean(axis=1) > 225)
    assert len(flash) >= 2
    assert len(frames) == pytest.approx(length * 30, abs=1)
    signal = decode_audio(path, length)
    assert len(signal) == pytest.approx(length * RATE, abs=32)
    impact = np.flatnonzero(abs(signal) > 0.35)
    assert len(impact)
    assert impact[0] / RATE == pytest.approx(expected, abs=0.028)
    assert flash[0] / 30 == pytest.approx(impact[0] / RATE, abs=0.04)


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_FORMATS") != "1", reason="Opt-in offset camera clocks"
)
@pytest.mark.parametrize(("video_delay", "audio_delay", "trim"), [(0.0, 0.4, 0.0), (0.5, 0.0, 0.4)])
def test_camera_clocks(tmp_path: Path, video_delay: float, audio_delay: float, trim: float) -> None:
    storage.prepare_storage(tmp_path)
    pose = Path("data/models/pose_landmarker_lite.task")
    (tmp_path / "models").mkdir(exist_ok=True)
    shutil.copyfile(pose, tmp_path / "models" / pose.name)
    source = camera(tmp_path, video_delay, audio_delay)
    expected = 1.3 + audio_delay - video_delay
    key = uuid4().hex
    clip = footage.analyze_clip(tmp_path, source, key, source.name, lambda _p, _m: None)
    assert any(abs(t - expected) < 0.03 for t in clip.analysis.impacts)
    check_alignment(tmp_path / "previews" / (key + ".mp4"), 4, expected)
    settings = CutSettings()
    cut = footage.plan_cut(clip.analysis, settings).model_copy(
        update={"start": trim, "duration": 4 - trim}
    )
    clean = editing.picture(tmp_path, source, clip, cut, "source")
    check_alignment(clean, cut.duration, expected - trim)
    tone = tmp_path / "marker.wav"
    run([*FFMPEG, "-f", "lavfi", "-i", "sine=f=440:d=6", str(tone)], 30)
    request = RenderRequest(
        mode="local",
        settings=settings,
        aspect="source",
        platform="TikTok",
        permission=True,
        choices=(Choice(track_id=uuid4().hex),),
    )
    mixed = tmp_path / "mixed.mp4"
    editing.mix(clean, tone, mixed, cut, 0.145, clip, request)
    check_alignment(mixed, cut.duration, expected - trim)
    assert frame_hashes(clean) == frame_hashes(mixed)
    assert level(decode_audio(mixed, cut.duration), 0.1, 0.2, 440) > 0.004


def reordered_camera(tmp_path: Path) -> Path:
    path = tmp_path / "camera.mov"
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=192x108:r=60:d=6",
            "-vf",
            "drawbox=color=red:t=fill:enable='eq(n,359)',select='lt(t,5)+eq(n,359)'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-bf",
            "3",
            "-g",
            "20",
            "-sc_threshold",
            "0",
            str(path),
        ],
        30,
    )
    return path


def test_missing_packets_cannot_shorten_a_reordered_camera(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale stream selection is an actual ffprobe success with zero packets."""
    path = reordered_camera(tmp_path)
    info = media.probe(path)
    video = media.video_stream(info)
    assert video and video.has_b_frames and media.seconds(info, video) < 5.1
    missing = video.model_copy(update={"index": video.index + 1})
    with pytest.raises(PublicProblem, match="video timestamps"):
        media.camera_seconds(path, info, missing)
    assert [event.message for event in caplog.records].count("camera_tail_retry") == 2
    caplog.clear()
    read = media.packet_end

    def empty_seek(source: Path, index: int, offset: float) -> float | None:
        # Reproduce an empty seek and let the retry read the actual terminal frame.
        return read(source, index + 1 if offset > 0 else index, offset)

    monkeypatch.setattr(media, "packet_end", empty_seek)
    assert media.camera_seconds(path, info, video) == pytest.approx(6.0, abs=0.001)
    assert [event.message for event in caplog.records].count("camera_tail_retry") == 1


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_FORMATS") != "1", reason="Opt-in camera proxy and export"
)
def test_last_vfr_frame_is_inside_the_browser_seek_range(tmp_path: Path) -> None:
    """Players rely on the advertised track duration before they have seen the final packet."""
    storage.prepare_storage(tmp_path)
    pose = Path("data/models/pose_landmarker_lite.task")
    shutil.copyfile(pose, tmp_path / "models" / pose.name)
    source = reordered_camera(tmp_path)
    clip = footage.analyze_clip(tmp_path, source, uuid4().hex, source.name, lambda _p, _m: None)
    previous = clip.analysis.model_copy(update={"analysis_version": 3})
    assert not footage.current_analysis(clip.model_copy(update={"analysis": previous}))
    assert footage.current_analysis(clip)
    (proxy,) = (tmp_path / "previews").glob("*.mp4")
    cut = footage.plan_cut(clip.analysis, CutSettings())
    exported = editing.picture(tmp_path, source, clip, cut, "source")
    for output in (proxy, exported):
        info = media.probe(output)
        video = media.video_stream(info)
        assert video and video.nb_frames == 301
        assert media.seconds(info, video) == pytest.approx(6.0, abs=0.001)
        assert info.format.duration == pytest.approx(6.0, abs=0.001)
        assert len(frame_hashes(output)) == 301
        assert media.packet_end(output, video.index, 0.0) == pytest.approx(6.0, abs=0.00001)
        marker = run(
            [
                *FFMPEG,
                *LOCAL,
                "-ss",
                "5.98330",
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-vf",
                "scale=1:1:flags=area,format=rgb24",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            30,
        )
        assert len(marker) == 3 and marker[0] > 180 and max(marker[1:]) < 65
