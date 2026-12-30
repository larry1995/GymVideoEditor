"""Use FFmpeg for local, unencrypted files only. All decoder arguments are explicit."""

import hashlib
import math
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, Field

from . import shared
from .models import Problem

type Signal = npt.NDArray[np.float32]
type Curve = npt.NDArray[np.float64]
FFMPEG = ("ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror")
LOCAL = ("-protocol_whitelist", "file,pipe")
RATE = 16000


class Stream(BaseModel):
    codec_type: str
    codec_name: str | None = None
    width: int = 0
    height: int = 0
    tags: dict[str, str] = Field(default_factory=dict)
    disposition: dict[str, int] = Field(default_factory=dict)
    side_data_list: list[dict[str, object]] = Field(default_factory=list)
    duration: float | None = None


class Container(BaseModel):
    duration: float | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class Probe(BaseModel):
    streams: list[Stream]
    format: Container


class InputFile(NamedTuple):
    digest: str
    name: str
    temp: Path


def check_tools() -> None:
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            raise Problem(f"Install FFmpeg with {name} on PATH before starting VideoEditor.")
    if b"chromaprint" not in run(["ffmpeg", "-hide_banner", "-muxers"], 20):
        raise Problem("Use an FFmpeg build with the Chromaprint muxer for audio deduplication.")


def run(args: list[str], timeout: float) -> bytes:
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, check=True)
        return result.stdout
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", "replace")[-1200:].strip()
        raise Problem(f"{args[0]} exited {exc.returncode}: {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise Problem(f"{args[0]} exceeded {timeout:g} seconds while processing media.") from exc


def stage(root: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    return stage_at(root / "incoming", name, chunks)


def stage_audio(root: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    """Keep partial web imports and downloads out of the scan and the player."""
    directory = shared.staging(root) if shared.enabled(root) else root / "incoming"
    directory.mkdir(parents=True, exist_ok=True)
    return stage_at(directory, name, chunks)


def stage_at(directory: Path, name: str, chunks: Iterable[bytes]) -> InputFile:
    temp = directory / (uuid4().hex + Path(name).suffix.lower())
    digest = hashlib.sha256()
    complete = False
    try:
        with temp.open("xb") as handle:
            for chunk in chunks:
                handle.write(chunk)
                digest.update(chunk)
            if not handle.tell():
                raise Problem(f"{name} is empty.")
        complete = True
        return InputFile(digest.hexdigest(), Path(name).name, temp)
    finally:
        if not complete:
            temp.unlink(missing_ok=True)


def probe(path: Path) -> Probe:
    raw = run(
        [
            "ffprobe",
            "-v",
            "error",
            *LOCAL,
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        60,
    )
    return Probe.model_validate_json(raw)


def video_stream(info: Probe) -> Stream | None:
    return next(
        (
            s
            for s in info.streams
            if s.codec_type == "video" and not s.disposition.get("attached_pic")
        ),
        None,
    )


def audio_stream(info: Probe) -> Stream | None:
    return next((s for s in info.streams if s.codec_type == "audio"), None)


def seconds(info: Probe, stream: Stream) -> float:
    duration = stream.duration or info.format.duration
    if not duration or not math.isfinite(duration) or duration <= 0:
        raise Problem("Cannot read a finite media duration. Verify that the file is complete.")
    return duration


def decode_audio(path: Path, limit: float) -> Signal:
    pcm = run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-t",
            str(limit),
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "f32le",
            "pipe:1",
        ],
        180,
    )
    samples = np.frombuffer(pcm, dtype="<f4")
    if not len(samples) or not np.isfinite(samples).all():
        raise Problem(f"Invalid audio samples in {path.name}. Select a decodable copy.")
    return samples


def fingerprint(path: Path) -> bytes:
    return run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "11025",
            "-f",
            "chromaprint",
            "-fp_format",
            "raw",
            "pipe:1",
        ],
        180,
    )
