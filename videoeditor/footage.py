"""Estimate repetitions from pose cycles. Keep uncertain footage intact until reviewed."""

import hashlib
import math
from collections.abc import Iterator
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path

import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter

from . import color
from .library import gym_impacts
from .media import (
    CAMERA_AVC,
    Curve,
    audio_stream,
    camera_input,
    camera_seconds,
    checked_media,
    decode_room,
    probe,
    room_filter,
    staged_preview,
    video_stream,
)
from .models import Clip, Cut, CutSettings, Exercise, Footage, Missing, PublicProblem, Rep
from .pose import FPS, Progress, Sample, sample_clip
from .storage import database, now, remember_legacy_preview, remember_preview

MIN_CYCLE_SAMPLES = 4
MOTION_FLOOR = 0.004
ANALYSIS_VERSION = 4


def checked_version(clip: Clip) -> int:
    version = clip.analysis.analysis_version
    if version > ANALYSIS_VERSION:
        raise PublicProblem("Update VideoEditor before processing this newer analysis.")
    return version


def current_analysis(clip: Clip) -> bool:
    return checked_version(clip) == ANALYSIS_VERSION and clip.analysis.preview_sha256 is not None


def preview_name(key: str, version: int) -> str:
    """Never replace an earlier player's open Windows file when upgrading analysis."""
    return f"{key}.v{version}.mp4"


def preview_path(root: Path, clip: Clip) -> Path:
    version = checked_version(clip)
    if clip.analysis.preview_sha256 is None:
        if version == ANALYSIS_VERSION:
            raise PublicProblem("Preview integrity is missing. Reimport the verified original.")
        return root / "previews" / f"{clip.id}.mp4"
    return root / "previews" / preview_name(clip.id, version)


@contextmanager
def checked_preview(root: Path, clip: Clip) -> Iterator[BufferedReader]:
    path = preview_path(root, clip)
    if not path.exists():
        raise Missing("Preview missing. Reimport the recording.")
    with checked_media(path) as source:
        if clip.analysis.preview_sha256:
            if hashlib.file_digest(source, "sha256").hexdigest() != clip.analysis.preview_sha256:
                raise PublicProblem("Preview changed. Rebuild it from the verified original.")
            source.seek(0)
        yield source


def tracking_gap(samples: list[Sample]) -> bool:
    """A gap long enough to hide a repetition cannot be filled by pose interpolation."""
    missing = 0
    for sample in samples:
        missing = missing + 1 if sample.joints is None else 0
        if missing >= MIN_CYCLE_SAMPLES:
            return True
    return False


def quiet_margin(samples: list[Sample]) -> bool:
    """Check a proposed trim independently of the dominant exercise in the clip."""
    poses = [s.joints for s in samples if s.joints is not None]
    if not poses or tracking_gap(samples):
        return False
    motion = median_filter([s.motion for s in samples], size=3)
    if np.max(motion) > MOTION_FLOOR:
        return False
    # Slow changes in position can be invisible in frame-to-frame pixel differences.
    travel = np.ptp(median_filter(np.asarray(poses), size=(3, 1)), axis=0)
    vertical, knee, hip, elbow, wrist, hip_y, wrist_y = travel[:7]
    # Heel raises can translate the whole body without changing the tracked joint angles.
    torso = float(np.median([pose.size for pose in poses]))
    return bool(
        max(knee, hip, elbow) < 25
        and max(vertical, wrist) < 0.2
        and max(hip_y, wrist_y) < 0.08 * torso
    )


def classify(vertical: Curve, knee: Curve, hip: Curve, elbow: Curve, wrist: Curve) -> Exercise:
    torso = float(np.median(vertical))
    arms = float(np.median(wrist))
    elbow_change = float(np.ptp(np.percentile(elbow, [5, 95])))
    hip_change = float(np.ptp(np.percentile(hip, [5, 95])))
    knee_change = float(np.ptp(np.percentile(knee, [5, 95])))
    if arms < -0.3 and elbow_change > 35:
        return "Bench press" if torso < 0.68 else "Overhead press"
    if arms > 0.5 and hip_change > 35 and np.median(elbow) > 120:
        return "Deadlift"
    if knee_change > 36 and hip_change > 25 and torso > 0.55:
        return "Squat"
    return "General training"


def cycles(extension: Curve, exercise: Exercise, duration: float) -> tuple[Rep, ...]:
    """Trace flexion-to-extension cycles. A deadlift starts at the bottom, a squat at the top."""
    low, high = np.percentile(extension, [5, 95])
    if high - low < 30:
        return ()
    strength = np.clip((extension - low) / (high - low), 0, 1)
    from_floor = exercise in ("Deadlift", "Overhead press")
    displacement = strength if from_floor else 1 - strength
    active = median_filter((displacement > 0.13).astype(int), size=3)
    changes = np.diff(np.pad(active, (1, 1)))
    starts, ends = np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
    repetitions: list[Rep] = []
    for start, end in zip(starts, ends, strict=True):
        portion = displacement[start:end]
        if start == 0 or (end == len(displacement) and not from_floor):
            continue
        if len(portion) < MIN_CYCLE_SAMPLES or np.max(portion) < 0.65:
            continue
        if from_floor:
            effort = int(start)
            above = np.flatnonzero(portion > 0.88)
            if not len(above):
                continue
            lockout = int(start + above[0])
        else:
            effort = int(start + np.argmax(portion))
            lockout = int(end)
        if lockout <= effort:
            continue
        repetitions.append(
            Rep(
                start=max(0, (start - 1) / FPS),
                effort=effort / FPS,
                lockout=min(duration, lockout / FPS),
                end=min(duration, (end + 1) / FPS),
            )
        )
    return tuple(repetitions)


def bench_cycles(elbow: Curve, wrist: Curve, duration: float) -> tuple[Rep, ...]:
    """A full press starts and ends with raised hands. Sitting up also straightens the elbows."""
    low, high = np.percentile(elbow, [5, 95])
    # Wrist height is relative to the shoulder, in torso lengths. Discount low setup positions.
    bottom, top = np.percentile(-wrist, [15, 95])
    if high - low < 30 or top - bottom < 0.2:
        return ()
    height = np.clip((-wrist - bottom) / (top - bottom), 0, 1)
    angle = np.clip((elbow - low) / (high - low), 0, 1)
    # Wrist travel remains visible when the near dumbbell obscures the elbow at the top.
    extension = (2 * height + angle) / 3
    candidates = cycles(100 * extension, "Bench press", duration)

    def raised(t: float) -> bool:
        index = min(round(t * FPS), len(height) - 1)
        return bool(height[index] >= 0.7 and angle[index] >= 0.5)

    return tuple(rep for rep in candidates if raised(rep.start) and raised(rep.lockout))


def movement(
    samples: list[Sample], duration: float
) -> tuple[Exercise, tuple[Rep, ...], float, float]:
    valid = [i for i, sample in enumerate(samples) if sample.joints is not None]
    coverage = len(valid) / len(samples)
    pixel_speed = min(1.0, float(np.percentile([s.motion for s in samples], 85)) * 16)
    if coverage < 0.55 or len(valid) < 8:
        return "General training", (), coverage, pixel_speed
    values = np.array([s.joints for s in samples if s.joints is not None])
    curves = [
        gaussian_filter1d(np.interp(np.arange(len(samples)), valid, column), 1)
        for column in values.T[:5]
    ]
    vertical, knee, hip, elbow, wrist = curves
    exercise = classify(vertical, knee, hip, elbow, wrist)
    if exercise == "General training":
        return exercise, (), coverage, pixel_speed
    extension = (
        (knee + hip) / 2 if exercise == "Squat" else hip if exercise == "Deadlift" else elbow
    )
    reps = (
        bench_cycles(elbow, wrist, duration)
        if exercise == "Bench press"
        else cycles(extension, exercise, duration)
    )
    reps = tuple(
        rep
        for rep in reps
        if not tracking_gap(samples[round(rep.start * FPS) : math.ceil(rep.end * FPS)])
    )
    velocity = np.abs(np.diff(extension)) * FPS
    speed = min(1.0, float(np.percentile(velocity, 90)) / 180)
    return exercise, reps, coverage, speed


def describe(
    samples: list[Sample],
    duration: float,
    width: int,
    height: int,
    impacts: tuple[float, ...],
    has_audio: bool,
) -> Footage:
    exercise, reps, coverage, speed = movement(samples, duration)
    light = float(np.mean([sample.light for sample in samples]))
    contrast = float(np.mean([sample.contrast for sample in samples]))
    atmosphere = "Dark" if light < 0.31 else "Bright" if light > 0.6 else "Neutral"
    if contrast > 0.24:
        atmosphere += " · high contrast"
    raw = gaussian_filter1d(np.array([sample.motion for sample in samples]), 1)
    motion = raw / max(float(np.max(raw)), 1e-6)
    if reps:
        focus, kind = reps[-1].lockout, "Last detected lockout"
    elif impacts:
        focus, kind = impacts[0], "Gym audio peak"
    elif np.max(raw) > MOTION_FLOOR:
        focus, kind = float(np.argmax(motion) / FPS), "Motion peak"
    else:
        focus, kind = duration / 2, "Clip midpoint"
    # These are visual and acoustic intensity proxies, not RPE or a load measurement.
    rep_density = min(1.0, 4 * len(reps) / duration)
    intensity = min(
        1.0,
        speed * 0.48
        + rep_density * 0.27
        + min(len(impacts), 2) * 0.07
        + min(0.25, float(np.percentile(raw, 90)) * 5),
    )
    reliable = bool(reps) and coverage >= 0.85
    if reliable:
        first = max(0, reps[0].start - 1)
        last = min(duration, reps[-1].end + 1)
        # Keep nearby unrack/rerack impacts with the set.
        nearby = [x for x in impacts if first - 2 <= x <= last + 2]
        keep_start = max(0, min([first, *nearby]) - 0.3)
        keep_end = min(duration, max([last, *nearby]) + 0.4)
        # Look just inside each boundary too, so the cut cannot split a slow attempt.
        lead = math.ceil(keep_start * FPS) + MIN_CYCLE_SAMPLES
        tail = max(0, math.floor(keep_end * FPS) - MIN_CYCLE_SAMPLES)
        active_lead = keep_start > 0 and not quiet_margin(samples[:lead])
        active_tail = keep_end < duration and not quiet_margin(samples[tail:])
        if active_lead:
            keep_start = 0.0
        if active_tail:
            keep_end = duration
        if tracking_gap(samples):
            note = "Kept unclear footage. Tracking was interrupted and the rep count may be low."
        elif active_lead or active_tail:
            note = "Kept possible movement outside the detected set. Check the rep markers."
        else:
            note = "Detected set protected. Check the rep markers before exporting."
    else:
        keep_start, keep_end = 0.0, duration
        note = "Uncertain set boundaries. Keeping the full clip unless you mark a range."
    return Footage(
        duration=duration,
        width=width,
        height=height,
        has_audio=has_audio,
        exercise=exercise,
        reps=reps,
        pose_coverage=round(coverage, 3),
        speed=round(speed, 3),
        intensity=round(intensity, 3),
        motion=tuple(motion.round(3)),
        impacts=impacts,
        focus=min(duration - 0.05, max(0.0, focus)),
        focus_kind=kind,
        atmosphere=atmosphere,
        protected_start=keep_start,
        protected_end=keep_end,
        note=note,
        trim_basis="pose_and_motion",
        analysis_version=ANALYSIS_VERSION,
    )


def analyze_clip(root: Path, path: Path, key: str, name: str, progress: Progress) -> Clip:
    info = probe(path)
    video = video_stream(info)
    if not video:
        raise PublicProblem("No video stream in this file.")
    duration = camera_seconds(path, info, video)
    if not 0.5 <= duration <= 1800:
        raise PublicProblem("Select training footage from 0.5 seconds to 30 minutes long.")
    rotation = next((int(str(d["rotation"])) for d in video.side_data_list if "rotation" in d), 0)
    width, height = (video.height, video.width) if rotation % 180 else (video.width, video.height)
    progress(0.05, "Loading local pose model")
    samples = sample_clip(root, path, video.index, duration, width / height, progress)
    progress(0.79, "Locating original audio peaks")
    has_audio = audio_stream(info) is not None
    impacts = gym_impacts(decode_room(path, info, duration)) if has_audio else ()
    report = describe(samples, duration, width, height, impacts, has_audio)
    progress(0.86, "Preparing a browser preview")
    staged = staged_preview(
        root,
        preview_name(key, ANALYSIS_VERSION),
        [
            *camera_input(path, info, 0),
            "-map",
            f"0:{video.index}",
            "-map",
            "0:a:0?",
            "-vf",
            "scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "setsar=1," + color.camera_filter(video, "cpu"),
            *(["-af", room_filter(duration, 48000)] if has_audio else []),
            *CAMERA_AVC,
            "-preset",
            "veryfast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            "-map_metadata",
            "-1",
        ],
        max(120, duration * 3),
    )
    with staged as proxy, database(root) as db:
        remember_legacy_preview(db, root, key)
        digest = remember_preview(db, proxy)
    return Clip(
        id=key,
        name=name,
        analysis=report.model_copy(update={"preview_sha256": digest}),
        created=now(),
    )


def plan_cut(video: Footage, settings: CutSettings) -> Cut:
    """Trim only lead-in and tail. Never shorten or speed up a rep to meet a target."""
    manual = settings.keep_start is not None or settings.keep_end is not None
    if manual:
        if settings.keep_start is None or settings.keep_end is None:
            raise PublicProblem("Supply both boundaries of the complete set.")
        first, last = settings.keep_start, settings.keep_end
        if not 0 <= first < last <= video.duration + 0.001 or last - first < 0.5:
            raise PublicProblem(
                "Set boundaries must be inside the video and at least half a second apart."
            )
        for rep in video.reps:
            if first > rep.start + 0.001 or last < rep.end - 0.001:
                raise PublicProblem(
                    "The selected range would remove part of a detected repetition."
                )
        note = "Your marked range is protected."
    elif video.trim_basis == "pose":
        first, last = 0.0, video.duration
        note = "Earlier analysis did not check the margins. Keeping the full clip unless marked."
    else:
        first, last = video.protected_start, video.protected_end
        note = video.note
    focus = settings.focus if settings.focus is not None else video.focus
    if focus >= video.duration:
        raise PublicProblem("Place the accent before the end of the clip.")
    if manual and not first <= focus <= last:
        raise PublicProblem("Move the accent inside the protected set.")
    first, last = min(first, focus), max(last, focus)
    target = settings.target or video.duration
    length = min(video.duration, max(target, last - first))
    earliest = max(0.0, last - length)
    latest = min(video.duration - length, first)
    start = max(earliest, min(latest, focus - 0.65 * length))
    accents = sorted({t for r in video.reps for t in (r.effort, r.lockout)} | set(video.impacts))
    if length > target + 0.01:
        note += " Extended beyond target to keep the full set."
    return Cut(
        start=round(start, 4),
        duration=math.floor(length * 10000) / 10000,
        focus=round(focus - start, 4),
        focus_kind="Your accent" if settings.focus is not None else video.focus_kind,
        accents=tuple(round(t - start, 3) for t in accents if start <= t <= start + length),
        note=note,
        # Keep unverifiable legacy pictures intact when a user renders the same cut again.
        picture_version=6,
    )
