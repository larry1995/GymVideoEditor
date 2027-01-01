"""Synthetic M3 vectors: exact pulse times, tracks without local audio and one ranked list.

Nothing here is music or a real person. Names are neutral labels and every value is made up.
"""

import hashlib
from typing import NamedTuple

import numpy as np

from videoeditor.media import RATE, Signal
from videoeditor.models import Clip, Credit, CutSettings, Footage, MatchRequest, Preferences, Track


class Pulses(NamedTuple):
    """Attack times are exact by construction. Accents are the only evidence for a bar start."""

    name: str
    bpm: float | None
    times: tuple[float, ...]
    accents: tuple[float, ...] = ()
    duration: float = 8.0


def grid(bpm: float, first: float, duration: float = 8.0) -> tuple[float, ...]:
    count = int((duration - first - 0.05) * bpm / 60) + 1
    return tuple(round(first + number * 60 / bpm, 6) for number in range(count))


PULSES = (
    Pulses("steady", 120, grid(120, 0.5)),
    Pulses("late start", 150, grid(150, 0.3)),
    Pulses("accented", 120, grid(120, 0.5), accents=grid(120, 0.5)[2::4]),
    # A tempo may continue through the gap, but no audible beat exists between 3 and 5 seconds.
    Pulses("gap", 120, tuple(t for t in grid(120, 0.5) if not 3 <= t < 5)),
    Pulses("irregular", None, (0.4, 1.13, 1.52, 2.71, 3.05, 4.44, 5.9, 6.31, 7.6)),
    Pulses("silence", None, ()),
)


def render(pulses: Pulses) -> Signal:
    """Draw one 40 ms decaying 1 kHz tick per attack. Everything else is digital silence."""
    samples = np.zeros(round(pulses.duration * RATE), dtype=np.float32)
    t = np.arange(round(0.04 * RATE)) / RATE
    tick = np.sin(2 * np.pi * 1000 * t) * np.exp(-t / 0.01)
    for time in pulses.times:
        start = round(time * RATE)
        level = 0.9 if time in pulses.accents else 0.45
        samples[start : start + len(tick)] += (level * tick).astype(np.float32)
    return samples


def key(label: str) -> str:
    return hashlib.sha256(f"m3 fixture {label}".encode()).hexdigest()


def track(label: str, **changes: object) -> Track:
    """A listing without audio. It has no tempo or energy, because nobody measured them."""
    values: dict[str, object] = {
        "id": key(label), "title": f"Pulse {label}", "artist": f"Maker {label}", "duration": 60.0,
        "sources": (), "local": False, "local_name": None, "download": None, "origin": None,
        "category": None, "updated": "2026-01-01T00:00:00+00:00", "blocked": False, "uses": 0,
        "analysis_summary": None,
    }  # fmt: skip
    return Track.model_validate({**values, **changes})


MEASURED = {"local": True, "local_name": "pulse.wav", "bpm": 128.0, "energy": 0.7}
PREFERENCES = Preferences(
    artists=("Maker favorite",), genres=("Phonk",), blocked=(), popularity_weight=0.5
)
CLIP = Clip(
    id=key("clip"),
    name="synthetic-set.mov",
    created="2026-01-01T00:00:00+00:00",
    analysis=Footage(
        duration=20,
        width=320,
        height=240,
        has_audio=True,
        exercise="Squat",
        pose_coverage=0,
        reps=(),
        speed=0.5,
        intensity=0.7,
        atmosphere="Dark",
        motion=(),
        impacts=(),
        focus=10,
        focus_kind="Synthetic",
        protected_start=0,
        protected_end=20,
        note="Synthetic",
    ),  # fmt: skip
)
REQUEST = MatchRequest(settings=CutSettings(), pool="all")

NO_AUDIO = track("no audio", genres=("Hardstyle",))
CATALOG = (
    track("plain"),
    track("recent", genres=("Phonk",), uses=1, **MEASURED),
    NO_AUDIO,
    track("often", genres=("Rock",), uses=4, **MEASURED),
    track("measured", genres=("Rock",), **MEASURED),
    track("style", genres=("Phonk",), **MEASURED),
    track("favorite", genres=("Phonk",), **MEASURED),
    track("blocked", artist="Maker favorite", genres=("Phonk",), blocked=True, **MEASURED),
    track("generated", artist="Maker favorite", genres=("Phonk",), ai_music=True, **MEASURED),
)
# Days since each earlier export. Only the first one is inside the 14-day window.
USED_DAYS_AGO = {key("recent"): 2, key("often"): 40}
# Current weights give this order. The pairs below should hold for any sensible weights.
TOP_FIVE = tuple(key(label) for label in ("favorite", "style", "measured", "often", "no audio"))


def chart(rank: int) -> tuple[Credit, ...]:
    return (Credit(platform="Fixture chart", url=None, rank=rank, source="fixture", updated=""),)


# Each pair differs in one property, and the first track must score higher.
PAIRS = {
    "favorite artist": (track("a", artist="Maker favorite"), track("a")),
    "favorite style": (track("b", genres=("Phonk",)), track("b", genres=("Hardstyle",))),
    "closer tempo": (track("c", bpm=128), track("c", bpm=100)),
    "closer energy": (track("d", energy=0.7), track("d", energy=0.1)),
    "never used": (track("e", genres=("Rock",)), track("e", genres=("Rock",), uses=4)),
    "more popular": (track("f", sources=chart(1)), track("f", sources=chart(90))),
    "has local audio": (track("g", local=True, local_name="pulse.wav"), track("g")),
    "long enough": (track("h", genres=("Rock",)), track("h", genres=("Rock",), duration=10)),
}
