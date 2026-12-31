"""Stream downsampled frames through the local MediaPipe pose model without uploading a clip."""

import hashlib
import subprocess
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol
from uuid import uuid4

import mediapipe as mp
import numpy as np
import numpy.typing as npt

from .media import FFMPEG, LOCAL, Curve
from .models import PublicProblem
from .network import fetch

FPS = 8
SIZE = 384
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task"
MODEL_HASH = "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a"
type Frame = npt.NDArray[np.uint8]
type Progress = Callable[[float, str], None]


class Point(Protocol):
    x: float
    y: float
    visibility: float


class Joints(NamedTuple):
    vertical: float
    knee: float
    hip: float
    elbow: float
    wrist: float
    hip_y: float
    wrist_y: float
    size: float
    visibility: float


class Sample(NamedTuple):
    joints: Joints | None
    light: float
    contrast: float
    motion: float


def pose_model(root: Path) -> bytes:
    cached = root / "models" / "pose_landmarker_lite.task"
    content = cached.read_bytes() if cached.exists() else fetch(MODEL_URL)
    if hashlib.sha256(content).hexdigest() != MODEL_HASH:
        raise PublicProblem(
            "Pose model checksum mismatch. Verify the cached model before retrying."
        )
    if not cached.exists():
        partial = cached.with_suffix(f".{uuid4().hex}.tmp")
        partial.write_bytes(content)
        partial.replace(cached)
    return content


def frames(path: Path, video_index: int) -> Iterator[Frame]:
    """Sample from the first displayed frame, excluding any leading audio from the pose clock."""
    frame_size = SIZE * SIZE * 3
    filters = (
        f"setpts=PTS-STARTPTS,fps={FPS},scale={SIZE}:{SIZE}:force_original_aspect_ratio=decrease,"
        f"pad={SIZE}:{SIZE}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )
    command = [
        *FFMPEG,
        *LOCAL,
        "-i",
        str(path),
        "-map",
        f"0:{video_index}",
        "-an",
        "-vf",
        filters,
        "-c:v",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        if process.stdout is None:
            raise PublicProblem("Cannot read the FFmpeg frame stream.")
        try:
            while chunk := process.stdout.read(frame_size):
                if len(chunk) != frame_size:
                    raise PublicProblem(
                        "Incomplete video frame. Check the recording and reimport it."
                    )
                yield np.frombuffer(chunk, np.uint8).reshape(SIZE, SIZE, 3)
            if process.wait(timeout=30):
                raise PublicProblem(
                    f"Video decoding failed (FFmpeg exit {process.returncode}). Check that the recording is complete."
                )
        finally:
            if process.poll() is None:
                process.kill()


def angle(a: Curve, b: Curve, c: Curve) -> float:
    first, last = a - b, c - b
    scale = max(1e-6, float(np.linalg.norm(first) * np.linalg.norm(last)))
    return float(np.degrees(np.arccos(np.clip(np.dot(first, last) / scale, -1, 1))))


def joints(points: Sequence[Point]) -> Joints | None:
    indices = (11, 13, 15, 23, 25, 27)
    side = max((0, 1), key=lambda shift: sum(points[n + shift].visibility for n in indices))
    selected = [points[n + side] for n in indices]
    visibility = float(np.mean([p.visibility for p in selected]))
    shoulder, elbow, wrist, hip, knee, ankle = (np.array([p.x, p.y]) for p in selected)
    size = float(np.linalg.norm(shoulder - hip))
    if visibility < 0.5 or size < 0.038:
        return None
    return Joints(
        abs(float(hip[1] - shoulder[1])) / size,
        angle(hip, knee, ankle),
        angle(shoulder, hip, knee),
        angle(shoulder, elbow, wrist),
        float(wrist[1] - shoulder[1]) / size,
        float(hip[1]),
        float(wrist[1]),
        size,
        visibility,
    )


def sample_clip(
    root: Path,
    path: Path,
    video_index: int,
    duration: float,
    ratio: float,
    progress: Progress,
) -> list[Sample]:
    model = pose_model(root)
    config = mp.tasks.vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_buffer=model),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
    )
    height, width = min(SIZE, round(SIZE / ratio)), min(SIZE, round(SIZE * ratio))
    y, x = (SIZE - height) // 2, (SIZE - width) // 2
    result: list[Sample] = []
    previous: Curve | None = None
    with mp.tasks.vision.PoseLandmarker.create_from_options(config) as detector:
        for i, frame in enumerate(frames(path, video_index)):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame)
            found = detector.detect_for_video(image, round(i * 1000 / FPS)).pose_landmarks
            pixels = frame[y : y + height : 4, x : x + width : 4, :].mean(axis=2) / 255
            motion = float(np.mean(np.abs(pixels - previous))) if previous is not None else 0.0
            result.append(
                Sample(
                    joints(found[0]) if found else None,
                    float(np.mean(pixels)),
                    float(np.std(pixels)),
                    motion,
                )
            )
            previous = pixels
            if i % 16 == 0:
                progress(min(0.78, 0.08 + 0.7 * i / (duration * FPS)), "Tracking the lift")
    if not result:
        raise PublicProblem("No video frames found. Choose a longer recording.")
    return result
