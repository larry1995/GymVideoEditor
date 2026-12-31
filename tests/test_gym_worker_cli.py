"""Opt-in Windows integration for the standalone training-session worker on synthetic media."""

import hashlib
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from filelock import FileLock
from pydantic import TypeAdapter

from videoeditor import gym_preview, gym_worker
from videoeditor.immich_media import fingerprints
from videoeditor.media import FFMPEG, RATE, decode_audio, run
from videoeditor.models import Record

from .media_samples import video
from .test_camera_clocks import camera


class WorkerResult(Record):
    session: str | None
    worker_running: bool
    processing: bool
    pid: int | None
    state: str
    stage: str
    last_sync: str | None
    pending: int
    completed: int
    previews: int


def invoke(root: Path, *command: str) -> subprocess.CompletedProcess[str]:
    project = Path(__file__).resolve().parents[1]
    return subprocess.run(
        [
            "pwsh.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            "scripts/Invoke-GymWorker.ps1",
            *command,
        ],
        cwd=project,
        env={
            **os.environ,
            "VIDEOEDITOR_DATA": str(root),
            "VIDEOEDITOR_GYM_ENCODER": "libx264",
            "VIDEOEDITOR_MUSIC_LIBRARY": "off",
            "IMMICH_URL": "http://127.0.0.1:1",
            "IMMICH_API_KEY": "offline-fixture",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )


def rotated_hlg(root: Path) -> Path:
    """Exercise the same orientation and signal metadata as a portrait HDR camera."""
    movie = root / "landscape.mov"
    rotated = root / "portrait.mov"
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=480x270:r=30:d=1.2",
            "-vf",
            "format=yuv420p10le",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-x265-params",
            "pools=2:log-level=error:colorprim=9:transfer=18:colormatrix=9",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "arib-std-b67",
            "-colorspace",
            "bt2020nc",
            "-tag:v",
            "hvc1",
            "-an",
            str(movie),
        ],
        60,
    )
    run([*FFMPEG, "-display_rotation:v:0", "-90", "-i", str(movie), "-c", "copy", str(rotated)], 60)
    view = gym_preview.inspect(rotated)
    assert view.rotation == 270 and view.video.color_transfer == "arib-std-b67" and not view.audio
    return rotated


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_GYM_CLI") != "1", reason="Opt-in PowerShell and HDR renderer check"
)
def test_worker_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_GYM_ENCODER", "libx264")
    work = tmp_path / "gym-worker"
    originals = tmp_path / "video"
    originals.mkdir()
    status = invoke(tmp_path, "status")
    assert status.returncode == 0, status.stderr
    assert WorkerResult.model_validate_json(status.stdout).state == "idle"
    with FileLock(work / "poll.lock", timeout=0):
        assert invoke(tmp_path, "start").returncode == 3
    assert invoke(tmp_path, "now").returncode == 1
    assert invoke(tmp_path, "regenerate", "../bad").returncode == 2
    items: list[gym_worker.Input] = []
    for source in (
        rotated_hlg(tmp_path),
        video(tmp_path / "with-impact.mp4"),
        camera(tmp_path, 0.5, 0),
    ):
        hashes = fingerprints(source)
        name = hashes.digest + source.suffix
        source.rename(originals / name)
        items.append(gym_worker.Input(id=uuid4(), checksum=hashes.checksum, name=name))
    key = gym_worker.identifier(tuple(item.checksum for item in items))
    session = work / key
    session.mkdir()
    (session / "inputs.json").write_bytes(TypeAdapter(list[gym_worker.Input]).dump_json(items))
    previous = tmp_path / "exports" / "Gym" / key / "0123456789ab"
    previous.mkdir(parents=True)
    keep = previous / "keep.txt"
    keep.write_text("existing revision", encoding="utf-8")
    render = invoke(tmp_path, "regenerate", key)
    assert render.returncode == 0, render.stderr + render.stdout
    progress = invoke(tmp_path, "progress")
    assert progress.returncode == 0, progress.stderr
    result = WorkerResult.model_validate_json(progress.stdout)
    assert result.state == "done" and result.session == key and result.previews == 3
    assert not result.processing and not result.worker_running and result.pending == 0
    receipt = gym_worker.Receipt.model_validate_json((session / "receipt.json").read_bytes())
    assert receipt.revision != previous.name and keep.read_text() == "existing revision"
    assert len(set(receipt.digests)) == len(gym_preview.PRESETS)
    for preset, expected in zip(gym_preview.PRESETS, receipt.digests, strict=True):
        path = previous.parent / receipt.revision / f"{preset}.mp4"
        assert fingerprints(path).digest == expected
        gym_preview.validate(path, 11.2)
        audio = decode_audio(path, 11.2)
        assert np.max(np.abs(audio[:RATE])) < 0.001
        impact = np.flatnonzero(np.abs(audio) > 0.3)
        assert len(impact) > 0 and abs(impact[0] / RATE - 3.2) < 0.065
        assert abs(impact[impact > 7.2 * RATE][0] / RATE - 8.0) < 0.065
    assert all(fingerprints(originals / i.name).checksum == i.checksum for i in items)
    paths = tuple(originals / item.name for item in items)
    sources = tuple(gym_preview.inspect(path) for path in paths)
    plan = gym_preview.selection(session, paths, sources)
    assert receipt.recipe == hashlib.sha256(plan.model_dump_json().encode()).hexdigest()
    monkeypatch.setenv("VIDEOEDITOR_GYM_ENCODER", "h264_nvenc")
    gym_worker.build(tmp_path, session, gym_worker.read_state(work), "now")
    assert gym_worker.read_state(work).stage == "Verified existing previews"
    assert (
        gym_worker.Receipt.model_validate_json((session / "receipt.json").read_bytes()) == receipt
    )


def test_fractional_shot_clocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rounding each shot up to 30 fps must not push the last impact beyond the export."""
    monkeypatch.setenv("VIDEOEDITOR_GYM_ENCODER", "libx264")
    original = tmp_path / "repetitions.mp4"
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "color=black:s=96x54:r=10:d=0.6",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=180x320:r=60:d=6.6",
            "-f",
            "lavfi",
            "-i",
            r"aevalsrc=if(between(mod(t\,1.1)\,0.95\,0.98)\,0.85*sin(2*PI*900*t)\,0):s=48000:d=6.6",
            "-map",
            "0:v",
            "-map",
            "1:v",
            "-map",
            "2:a",
            "-disposition:v:0",
            "0",
            "-disposition:v:1",
            "default",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(original),
        ],
        60,
    )
    shots = tuple(
        gym_preview.Shot(clip=1, start=i * 1.1, duration=1.017, title="Training", detail="")
        for i in range(6)
    )
    plan = gym_preview.Recipe(
        sources=(original.stem,), day="Training", cuts={p: shots for p in gym_preview.PRESETS}
    )
    selected = gym_preview.inspect(original)
    assert selected.video.index == 1 and selected.video.duration == pytest.approx(6.6)
    path = gym_preview.render(
        tmp_path,
        (original,),
        (selected,),
        plan,
        gym_preview.PRESETS[-1],
        lambda _stage: None,
    )
    total = sum(s.duration for s in shots)
    gym_preview.validate(path, total)
    audio = decode_audio(path, total)
    impulses = np.flatnonzero(np.abs(audio) > 0.3)
    starts = impulses[np.r_[True, np.diff(impulses) > RATE // 2]] / RATE
    np.testing.assert_allclose(starts, 0.95 + np.arange(6) * 1.017, rtol=0, atol=0.002)
