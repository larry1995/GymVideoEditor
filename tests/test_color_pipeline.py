"""Decode signal ramps through the actual FFmpeg pipeline, independent of personal footage."""

import os
import subprocess
from pathlib import Path

import numpy as np
import pytest
from pydantic import BaseModel

from videoeditor.color import Engine, video_filter
from videoeditor.media import FFMPEG, LOCAL, run

WIDTH = 672
HEIGHT = 96


class OutputSignal(BaseModel):
    color_space: str
    color_primaries: str
    color_transfer: str
    color_range: str
    pix_fmt: str


class Output(BaseModel):
    streams: tuple[OutputSignal]


def convert(root: Path, transfer: str, engine: Engine) -> tuple[float, ...]:
    """Encode 21 equal neutral patches varying from limited-range black through peak white."""
    raw = np.full((HEIGHT * 3 // 2, WIDTH), 512, dtype="<u2")
    raw[:HEIGHT] = np.repeat(np.linspace(64, 940, 21).round(), 32)
    movie = root / f"{transfer}-{engine}.mp4"
    hdr = transfer != "bt709"
    subprocess.run(
        [
            *FFMPEG,
            "-f",
            "rawvideo",
            "-pixel_format",
            "yuv420p10le",
            "-video_size",
            f"{WIDTH}x{HEIGHT}",
            "-colorspace",
            "bt2020nc" if hdr else "bt709",
            "-color_primaries",
            "bt2020" if hdr else "bt709",
            "-color_trc",
            transfer,
            "-color_range",
            "tv",
            "-i",
            "pipe:0",
            "-vf",
            video_filter(transfer, engine),
            "-frames:v",
            "1",
            "-c:v",
            "libx264",
            "-qp",
            "0",
            "-pix_fmt",
            "yuv420p",
            str(movie),
        ],
        input=raw.tobytes(),
        timeout=60,
        check=True,
    )
    probe = run(["ffprobe", "-v", "error", *LOCAL, "-show_streams", "-of", "json", str(movie)], 30)
    (output,) = Output.model_validate_json(probe).streams
    assert output.color_primaries == output.color_transfer == output.color_space == "bt709"
    assert output.color_range == "tv" and output.pix_fmt == "yuv420p"
    frame = run([*FFMPEG, *LOCAL, "-i", str(movie), "-f", "rawvideo", "pipe:1"], 30)
    planes = np.frombuffer(frame, dtype=np.uint8).reshape(-1, WIDTH)
    assert abs(planes[HEIGHT:].astype(float) - 128).max() <= 2
    luma = planes[:HEIGHT].reshape(HEIGHT, 21, 32)[:, :, 4:-4]
    means = tuple(float(x) for x in luma.mean(axis=(0, 2)))
    assert means[0] == pytest.approx(16, abs=1)
    assert means[-1] == pytest.approx(235, abs=1)
    assert all(a < b for a, b in zip(means[:-1], means[1:], strict=True))
    return means


def test_camera_color_cpu(tmp_path: Path) -> None:
    assert convert(tmp_path, "bt709", "cpu") == pytest.approx(np.linspace(16, 235, 21), abs=1)
    hlg = convert(tmp_path, "arib-std-b67", "cpu")
    pq = convert(tmp_path, "smpte2084", "cpu")
    assert 95 < hlg[10] < 120
    assert 145 < pq[10] < 175


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_VULKAN") != "1",
    reason="Opt in on a host with FFmpeg libplacebo and a Vulkan device",
)
def test_camera_color_vulkan(tmp_path: Path) -> None:
    hlg = convert(tmp_path, "arib-std-b67", "libplacebo")
    pq = convert(tmp_path, "smpte2084", "libplacebo")
    assert 95 < hlg[10] < 120
    assert 115 < pq[10] < 150
