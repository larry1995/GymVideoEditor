"""End-to-end camera format checks using generated pictures, original timing and no remote media."""

import hashlib
import os
import shutil
from fractions import Fraction
from pathlib import Path

import pytest
from pydantic import BaseModel

from videoeditor import editing, footage, gym_preview
from videoeditor.api import Dashboard
from videoeditor.media import FFMPEG, LOCAL, run
from videoeditor.models import CutSettings, Job
from videoeditor.storage import find_clip

from . import studio_client
from .test_gym_worker_cli import rotated_hlg
from .test_workflow import completed


class Frame(BaseModel):
    best_effort_timestamp_time: float


class VideoFacts(BaseModel):
    avg_frame_rate: str
    pix_fmt: str


class Timing(BaseModel):
    frames: tuple[Frame, ...]
    streams: tuple[VideoFacts, ...]


def timing(path: Path) -> Timing:
    return Timing.model_validate_json(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                *LOCAL,
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=avg_frame_rate,pix_fmt:frame=best_effort_timestamp_time",
                "-of",
                "json",
                str(path),
            ],
            120,
        )
    )


def camera_samples(folder: Path) -> tuple[Path, ...]:
    """Ensure that the encoded streams really carry the properties exercised by the tests."""
    folder.mkdir()
    hlg = rotated_hlg(folder)
    uhd = folder / "uhd.mp4"
    vfr = folder / "variable.mp4"
    fast = folder / "high-rate.m4v"
    slow = folder / "slow.mov"
    pq = folder / "portrait-pq.mov"
    source = (*FFMPEG, "-f", "lavfi", "-i")
    avc = ("-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-pix_fmt", "yuv420p")
    run([*source, "testsrc2=s=3840x2160:r=30:d=1.1", *avc, "-an", str(uhd)], 120)
    run(
        [
            *source,
            "testsrc2=s=320x180:r=60:d=3",
            "-f",
            "lavfi",
            "-i",
            r"aevalsrc=if(between(t\,1.8\,1.83)\,0.8*sin(2*PI*850*t)\,0):s=48000:d=3",
            "-vf",
            r"select=if(lt(t\,1.5)\,1\,not(mod(n\,2)))",
            "-fps_mode",
            "vfr",
            *avc,
            "-bf",
            "3",
            "-b_strategy",
            "0",
            "-c:a",
            "aac",
            str(vfr),
        ],
        60,
    )
    run([*source, "testsrc2=s=180x320:r=120:d=1.2", *avc, "-an", "-f", "mp4", str(fast)], 60)
    run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(fast),
            "-vf",
            "setpts=4*PTS",
            "-r",
            "30",
            *avc,
            "-an",
            str(slow),
        ],
        60,
    )
    run(
        [
            *source,
            "testsrc2=s=270x480:r=60:d=1.2",
            "-vf",
            "zscale=primariesin=709:transferin=709:matrixin=709:p=bt2020:t=smpte2084:m=bt2020nc:npl=100,format=yuv420p10le",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-x265-params",
            "pools=2:frame-threads=2:log-level=error:colorprim=9:transfer=16:colormatrix=9",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            "-tag:v",
            "hvc1",
            "-an",
            str(pq),
        ],
        90,
    )
    assert gym_preview.inspect(uhd).video.width == 3840
    assert gym_preview.inspect(pq).video.color_transfer == "smpte2084"
    assert Fraction(timing(fast).streams[0].avg_frame_rate) == 120
    assert len(timing(fast).frames) == len(timing(slow).frames) == 144
    assert gym_preview.inspect(slow).video.duration == pytest.approx(4.8, abs=0.04)
    pts = [frame.best_effort_timestamp_time for frame in timing(vfr).frames]
    assert {round((b - a) * 60) for a, b in zip(pts, pts[1:], strict=False)} == {1, 2}
    for camera in (pq, hlg):
        assert timing(camera).streams[0].pix_fmt == "yuv420p10le"
    return uhd, vfr, fast, slow, pq, hlg


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_FORMATS") != "1", reason="Opt-in real camera codec matrix"
)
def test_camera_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "VIDEOEDITOR_REFRESH",
        "VIDEOEDITOR_IMMICH_SYNC",
        "VIDEOEDITOR_MUSIC_LIBRARY",
        "VIDEOEDITOR_MUSICBRAINZ",
    ):
        monkeypatch.setenv(name, "off")
    for name in ("IMMICH_URL", "IMMICH_API_KEY", "VIDEOEDITOR_INCOMING"):
        monkeypatch.delenv(name, raising=False)
    model = Path("data/models/pose_landmarker_lite.task")
    (tmp_path / "models").mkdir()
    shutil.copyfile(model, tmp_path / "models" / model.name)
    inputs = camera_samples(tmp_path / "camera")
    with studio_client(tmp_path) as client:
        for asset in inputs:
            original = asset.read_bytes()
            expected = hashlib.sha256(original).hexdigest()
            info = gym_preview.inspect(asset)
            response = client.post(
                "/api/clips", files={"file": (asset.name, original)}
            ).raise_for_status()
            done = completed(client, Job.model_validate(response.json()))
            assert done.status == "done", done.message
            clip_id = done.results[0]
            existing = find_clip(tmp_path, expected)
            assert existing and existing[0].read_bytes() == asset.read_bytes() == original
            dashboard = Dashboard.model_validate(
                client.get("/api/studio").raise_for_status().json()
            )
            clip = next(c for c in dashboard.clips if c.id == clip_id)
            w, h = info.video.width, info.video.height
            assert (clip.analysis.width, clip.analysis.height) == (
                (h, w) if info.rotation % 180 else (w, h)
            )
            assert clip.analysis.duration == pytest.approx(info.video.duration, abs=0.05)
            assert clip.analysis.has_audio == bool(info.audio)
            preview = client.get(f"/api/clips/{clip_id}/preview").raise_for_status()
            proxy = tmp_path / (asset.stem + "-view.mp4")
            proxy.write_bytes(preview.content)
            rendered = gym_preview.inspect(proxy)
            assert rendered.video.codec_name == "h264" and rendered.rotation == 0
            source_clock = [f.best_effort_timestamp_time for f in timing(asset).frames]
            assert clip.analysis.duration > source_clock[-1]
            view_clock = [f.best_effort_timestamp_time for f in timing(proxy).frames]
            assert view_clock == pytest.approx(source_clock, abs=0.001)
            if info.video.color_transfer in ("arib-std-b67", "smpte2084"):
                assert rendered.video.color_transfer == "bt709"
                cut = footage.plan_cut(clip.analysis, CutSettings())
                movie = editing.picture(tmp_path, existing[0], clip, cut, "source")
                final = gym_preview.inspect(movie)
                assert final.video.color_transfer == "bt709"
                assert final.rotation == 0
                assert (final.video.width, final.video.height) == (
                    clip.analysis.width,
                    clip.analysis.height,
                )
                assert [
                    f.best_effort_timestamp_time for f in timing(movie).frames
                ] == pytest.approx(source_clock, abs=0.001)
            assert rendered.video.duration == pytest.approx(clip.analysis.duration, abs=0.08)
            assert (rendered.video.width / rendered.video.height) == pytest.approx(
                clip.analysis.width / clip.analysis.height, abs=0.01
            )
            assert bool(rendered.audio) == bool(info.audio)
            run([*FFMPEG, *LOCAL, "-i", str(proxy), "-f", "null", "-"], 90)
    with studio_client(tmp_path) as client:
        restored = Dashboard.model_validate(client.get("/api/studio").raise_for_status().json())
        assert len(restored.clips) == len(inputs)
