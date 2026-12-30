"""Exercise the installed Windows speech synthesizer and offline multilingual inference."""

import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from videoeditor import jobs, storage
from videoeditor.media import FFMPEG, LOCAL, RATE, decode_audio, run
from videoeditor.models import PublicProblem
from videoeditor.pose import Progress
from videoeditor.speech import installed, model_files, transcribe


def test_no_speech_or_model(tmp_path: Path) -> None:
    silent = tmp_path / "silent.mp4"
    run(
        [*FFMPEG, "-f", "lavfi", "-i", "color=blue:s=96x128:d=1", "-an", str(silent)],
        30,
    )
    assert transcribe(tmp_path, silent, "auto").captions == ()
    tone = tmp_path / "tone.wav"
    run([*FFMPEG, "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(tone)], 30)
    assert not installed(tmp_path)
    with pytest.raises(PublicProblem, match="Install-VideoEditorSpeechModel"):
        transcribe(tmp_path, tone, "en")


def audible_bounds(wave: Path) -> tuple[float, float]:
    """Measure the actual voice in 10 ms windows, excluding the synthesizer's silence."""
    signal = decode_audio(wave, 12)
    size = RATE // 100
    frames = signal[: len(signal) // size * size].reshape(-1, size)
    power = np.mean(frames**2, axis=1)
    active = np.flatnonzero(power > power.max() * 0.035**2)
    return float(active[0]) / 100, float(active[-1] + 1) / 100


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_SPEECH") != "1",
    reason="Opt-in installed local model and Windows English and Chinese voices",
)
def test_windows_transcription(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    project = Path(__file__).resolve().parents[1]
    assets = project / "data/models/faster-whisper-small"
    assert installed(project / "data")
    model = tmp_path / "models/faster-whisper-small"
    model.mkdir(parents=True)
    for name in model_files().files:
        shutil.copyfile(assets / name, model / name)
    room = tmp_path / "room.wav"
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=d=14:r=48000:color=pink:amplitude=0.05:seed=9",
            "-f",
            "lavfi",
            "-i",
            r"aevalsrc=if(between(t\,0.6\,0.65)+between(t\,10.4\,10.45)\,0.75*sin(2*PI*1600*t)\,0):s=48000:d=14",
            "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=first:normalize=0",
            str(room),
        ],
        30,
    )
    assert transcribe(tmp_path, room, "auto").captions == ()
    (room_cache,) = (tmp_path / "captions").glob("*.json")
    for code, language, phrase, check, last in (
        (
            "409",
            "en",
            "Today we will practice the squat. Keep the camera steady.",
            "squat",
            "steady",
        ),
        ("804", "zh", "今天我们进行深蹲训练。请保持相机稳定，记录完整的训练过程。", "训练", "过程"),
    ):
        wave = tmp_path / f"{language}.wav"
        subprocess.run(
            [
                "pwsh.exe",
                "-NonInteractive",
                "-NoProfile",
                "-Command",
                """
                $ErrorActionPreference='Stop'
                $v=New-Object -ComObject SAPI.SpVoice
                $file=New-Object -ComObject SAPI.SpFileStream
                $v.Voice=@($v.GetVoices() | Where-Object {$_.GetAttribute('Language') -eq $env:VOICE})[0]
                $file.Open($env:WAVE,3,$false)
                try {$v.AudioOutputStream=$file; [void]$v.Speak($env:PHRASE)} finally {$file.Close()}
                """,
            ],
            env={**os.environ, "WAVE": str(wave), "VOICE": code, "PHRASE": phrase},
            capture_output=True,
            timeout=40,
            check=True,
        )
        onset, end = audible_bounds(wave)
        mixed = tmp_path / f"{language}.m4a"
        run(
            [
                *FFMPEG,
                *LOCAL,
                "-i",
                str(room),
                *LOCAL,
                "-i",
                str(wave),
                "-filter_complex",
                "[1:a]adelay=2250:all=1[voice];[0:a][voice]amix=inputs=2:duration=first:normalize=0",
                "-c:a",
                "aac",
                str(mixed),
            ],
            30,
        )
        first = transcribe(tmp_path, mixed, "auto")
        assert first.language == language
        text = "".join(c.text for c in first.captions).lower()
        assert check in text and last in text
        assert abs(first.captions[0].start - (2.25 + onset)) < 0.25
        assert abs(first.captions[-1].end - (2.25 + end)) < 0.4
        assert all(
            a.end <= b.start for a, b in zip(first.captions, first.captions[1:], strict=False)
        )
        files = tuple((tmp_path / "captions").glob("*.json"))
        before = {p: p.stat().st_mtime_ns for p in files}
        assert transcribe(tmp_path, mixed, "auto") == first
        assert files and before == {p: p.stat().st_mtime_ns for p in files}

    def read_cached_cues(progress: Progress) -> list[str]:
        progress(0.1, "Reading caption timing")
        return [cue.text for cue in transcribe(tmp_path, room, "auto").captions]

    storage.prepare_storage(tmp_path)
    room_cache.write_text("private-caption-fixture", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=1) as pool:
        queued = jobs.enqueue(tmp_path, pool, read_cached_cues)
    stopped = storage.get_job(tmp_path, queued.id)
    assert stopped.status == "error" and "caption cache is damaged" in stopped.message
    for private in ("private-caption-fixture", str(tmp_path), room_cache.name):
        assert private not in stopped.model_dump_json() and private not in caplog.text
