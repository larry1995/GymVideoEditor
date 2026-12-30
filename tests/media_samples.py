"""Create controlled test signals for real FFmpeg and DSP integration checks."""

import wave
from pathlib import Path

import numpy as np

from videoeditor.media import RATE, run


def percussion(path: Path, bpm: int, duration: int) -> Path:
    """Tonal bass pulses, a quiet breakdown and a new section starting at 12 seconds."""
    t = np.arange(duration * RATE) / RATE
    beat = 60 / bpm
    position = t % beat
    pulse = np.sin(2 * np.pi * 64 * position) * np.exp(-position * 18)
    accent = np.where(t % (4 * beat) < beat, 1, 0.55)
    chords = np.array([220, 262, 330, 392])[np.floor(t / 2).astype(int) % 4]
    sound = 0.63 * accent * pulse + 0.1 * np.sin(2 * np.pi * chords * t)
    section = np.where((t >= 8) & (t < 12), 0.03, 1.0)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes((sound * section * 32000).astype("<i2").tobytes())
    return path


def video(path: Path) -> Path:
    run(
        [
            "ffmpeg",
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=24:duration=6",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=if(between(t\\,2\\,2.12)\\,0.85*sin(2*PI*900*t)\\,0.02*sin(2*PI*900*t)):s=48000:d=6",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        30,
    )
    return path
