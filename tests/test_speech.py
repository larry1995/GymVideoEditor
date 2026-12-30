"""Exercise the installed Windows speech synthesizer and offline multilingual inference."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from videoeditor.media import FFMPEG, run
from videoeditor.models import Problem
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
    with pytest.raises(Problem, match="Install-VideoEditorSpeechModel"):
        transcribe(tmp_path, tone, "en")


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_SPEECH") != "1",
    reason="Opt-in installed local model and Windows English and Chinese voices",
)
def test_windows_transcription(tmp_path: Path) -> None:
    project = Path(__file__).resolve().parents[1]
    assets = project / "data/models/faster-whisper-small"
    assert installed(project / "data")
    model = tmp_path / "models/faster-whisper-small"
    model.mkdir(parents=True)
    for name in model_files().files:
        shutil.copyfile(assets / name, model / name)
    for code, language, phrase, check in (
        ("409", "en", "Today we will practice the squat. Keep the camera steady.", "squat"),
        ("804", "zh", "今天我们进行深蹲训练。请保持相机稳定，记录完整的训练过程。", "训练"),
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
        first = transcribe(tmp_path, wave, "auto")
        assert first.language == language
        assert check in " ".join(c.text for c in first.captions).lower()
        assert all(
            a.end <= b.start for a, b in zip(first.captions, first.captions[1:], strict=False)
        )
        files = tuple((tmp_path / "captions").glob("*.json"))
        before = {p: p.stat().st_mtime_ns for p in files}
        assert transcribe(tmp_path, wave, "auto") == first
        assert files and before == {p: p.stat().st_mtime_ns for p in files}
