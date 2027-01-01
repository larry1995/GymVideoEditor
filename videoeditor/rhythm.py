"""Local DSP for timing suggestions. Grid phase, hooks and drops are estimates, not tags."""

import math
from typing import NamedTuple

import numpy as np
from scipy import signal
from scipy.ndimage import gaussian_filter1d, maximum_filter1d, median_filter, uniform_filter1d
from scipy.special import bdtrc

from .media import RATE, Curve, Signal
from .models import AudioAnalysis, PublicProblem, Segment

# Raise this when results change, so saved analyses are refreshed from the original recording.
ANALYSIS_VERSION = 6
HOP = RATE // 100
WINDOW = 1024
INTERVAL = 0.25
# Attacks further than this from a beat do not confirm it. The editor uses the same tolerance.
BEAT_TOLERANCE = 0.075
# Accept a tempo or bar start only if unrelated attacks would look like it in under 2% of cases.
CHANCE = 0.02


class Features(NamedTuple):
    flux: Curve
    bass: Curve
    rms: Curve
    chroma: Curve


def normalize(values: Curve) -> Curve:
    ceiling = float(np.percentile(values, 98))
    return np.clip(values / max(ceiling, 1e-8), 0, 1)


def spectrum(samples: Signal) -> Features:
    """Ten-millisecond spectral flux and bass. Retain pitch classes at one-second resolution."""
    padded = np.pad(samples, (WINDOW // 2, WINDOW // 2))
    frames = np.lib.stride_tricks.sliding_window_view(padded, WINDOW)[::HOP]
    window = np.hanning(WINDOW).astype(np.float32)
    frequencies = np.fft.rfftfreq(WINDOW, 1 / RATE)
    pitch_bins = np.flatnonzero((frequencies >= 80) & (frequencies < 2400))
    notes = np.rint(69 + 12 * np.log2(frequencies[pitch_bins] / 440)).astype(int) % 12
    projection = np.eye(12, dtype=np.float32)[notes]
    chroma = np.zeros((math.ceil(len(frames) / 100), 12), dtype=np.float64)
    bass = np.zeros(len(frames), dtype=np.float64)
    flux = np.zeros_like(bass)
    rms = np.zeros_like(bass)
    previous = np.zeros((1, WINDOW // 2 + 1), dtype=np.float32)
    for offset in range(0, len(frames), 1000):
        part = frames[offset : offset + 1000]
        index = slice(offset, offset + len(part))
        magnitude = np.abs(np.fft.rfft(part * window, axis=1))
        loudness = np.log1p(magnitude * 4)
        diff = np.diff(loudness, axis=0, prepend=previous)
        previous = loudness[-1:]
        flux[index] = np.maximum(diff, 0).mean(axis=1)
        bass[index] = np.linalg.norm(magnitude[:, 2:10], axis=1)
        rms[index] = np.sqrt(np.mean(part * part, axis=1))
        profiles = magnitude[:, pitch_bins] @ projection
        np.add.at(chroma, np.arange(offset, offset + len(part)) // 100, profiles)
    return Features(flux, bass, rms, chroma)


def onset_envelope(flux: Curve) -> Curve:
    novelty = np.maximum(0, flux - median_filter(flux, size=17))
    return normalize(gaussian_filter1d(novelty, sigma=0.9))


def unlikely(hits: int, trials: int, chance: float, choices: int) -> bool:
    """Compare a pattern with unrelated events. Trying several choices makes a lucky hit likelier."""
    return trials > 0 and choices * float(bdtrc(hits - 1, trials, chance)) < CHANCE


def distance(times: Curve, onsets: Curve) -> Curve:
    """Seconds from each time to the nearest attack."""
    after = np.clip(np.searchsorted(onsets, times), 1, len(onsets) - 1)
    return np.minimum(np.abs(times - onsets[after - 1]), np.abs(onsets[after] - times))


def tempo_confidence(onsets: Curve, beats: Curve, beat: float) -> float | None:
    """Require repeated attacks on the same audible grid. Silence cannot add evidence."""
    if len(onsets) < 2 or len(beats) < 2:
        return None
    tolerance = 0.03
    # A subdivision away from the beat cannot succeed, so it is not a trial.
    anchors = onsets[distance(onsets, beats) <= BEAT_TOLERANCE]
    current = anchors[anchors + beat <= onsets[-1] + tolerance]
    repeated = int(
        np.count_nonzero(
            (distance(current + beat, onsets) <= tolerance)
            & (distance(current + beat, beats) <= BEAT_TOLERANCE)
        )
    )
    # A trial looks only one beat ahead, regardless of the gap to the next attack.
    span = float(np.minimum(np.diff(onsets), beat).sum())
    chance = 2 * tolerance * len(onsets) / max(span, tolerance)
    # beat_period chooses the best of 64 lags.
    if chance >= 1 or not unlikely(repeated, len(current), chance, 64):
        return None
    return (repeated / len(current) - chance) / (1 - chance)


def catalog_analysis(saved: AudioAnalysis) -> AudioAnalysis:
    """Recheck the saved evidence before ranking earlier tempos, without decoding audio."""
    if not 2 <= saved.analysis_version < ANALYSIS_VERSION or not saved.bpm:
        return saved
    confidence = tempo_confidence(np.asarray(saved.onsets), np.asarray(saved.beats), 60 / saved.bpm)
    if confidence is not None:
        return saved.model_copy(update={"tempo_confidence": round(confidence, 3)})
    return saved.model_copy(
        update={
            "bpm": None,
            "beats": (),
            "downbeats": (),
            "tempo_confidence": None,
            "downbeat_confidence": None,
        }
    )


def beat_period(env: Curve) -> float | None:
    """Estimate period from autocorrelation peaks, rewarding regularly recurring subdivisions."""
    if len(env) < 300:
        return None
    centered = env - np.mean(env)
    correlation = signal.correlate(centered, centered, mode="full", method="fft")[len(env) - 1 :]
    if correlation[0] < 1e-6:
        return None
    ac = correlation / correlation[0]
    lags = signal.find_peaks(ac[:100], height=0.08)[0]
    valid = lags[(lags >= 31) & (lags <= 94)]
    if not len(valid):
        return None
    tempo_prior = np.exp(-0.22 * np.log2(50 / valid) ** 2)
    aligned = ac[valid] + 0.43 * ac[2 * valid] + 0.2 * ac[3 * valid]
    preferred = int(np.argmax(aligned * tempo_prior))
    best = int(valid[preferred])
    if not np.any(np.abs(2 * valid - best) <= 1):
        return refine_period(ac, best)
    # A period rounded to a 10 ms frame drifts by up to 1.5 frames at the third pulse.
    twice = maximum_filter1d(ac, size=3)[2 * valid]
    thrice = maximum_filter1d(ac, size=5)[3 * valid]
    # A half-frame lag can hide the faster pulse. Estimate each peak between samples.
    left, center, right = ac[valid - 1], ac[valid], ac[valid + 1]
    height = center + (left - right) ** 2 / (8 * np.maximum(2 * center - left - right, 1e-8))
    # A bar accent boosts just one of the three peaks at half tempo. Compare typical support.
    recurrence = np.median(np.stack((height, twice, thrice)), axis=0)
    faster = valid[
        (np.abs(2 * valid - best) <= 1)
        & (height >= 0.95 * height[preferred])
        & (recurrence >= 0.95 * recurrence[preferred])
    ]
    return refine_period(ac, int(faster[0]) if len(faster) else best)


def refine_period(ac: Curve, best: int) -> float:
    # Longer multiples give finer period estimates at tempi such as 128 and 145.
    estimates = [float(best)]
    for multiple in range(2, min(20, (len(ac) - 10) // best)):
        center = multiple * best
        radius = min(10, 1 + multiple // 2)
        peak = center - radius + int(np.argmax(ac[center - radius : center + radius + 1]))
        if ac[peak] > 0.07:
            estimates.append(peak / multiple)
    return float(np.median(estimates))


def beat_grid(env: Curve, bass: Curve, period: float) -> Curve:
    """Select a pulse phase then follow nearby attacks. Count through silence to keep the bar."""
    envelope = env + 0.25 * normalize(bass)
    phase = np.rint(np.arange(len(env)) % period).astype(int) % round(period)
    totals = np.bincount(phase, weights=envelope, minlength=round(period))
    start = int(np.argmax(gaussian_filter1d(totals, 1.5, mode="wrap")))
    cursor = float(start if start < period - 4 else start - period)
    radius = round(period * 0.16)
    indices: list[int] = []
    while cursor < len(env):
        center = round(cursor)
        left = max(0, center - radius)
        right = min(len(env), center + radius + 1)
        offsets = (np.arange(left, right) - cursor) / radius
        strongest = left + int(np.argmax(envelope[left:right] - 0.4 * offsets**2))
        correction = strongest - cursor if envelope[strongest] > 0.25 else 0
        if envelope[strongest] > 0.13 and (not indices or strongest - indices[-1] > period / 2):
            indices.append(strongest)
        elif indices and center < len(env) and center - indices[-1] > period / 2:
            indices.append(center)
        cursor += period + correction * 0.4
    return np.array(indices, dtype=int) / 100.0


def bar_starts(beats: Curve, rms: Curve) -> tuple[Curve, float | None]:
    """Find four-beat bars where single beats stand out by 1 dB from the three on either side."""
    if len(beats) < 4:
        return np.array([], dtype=float), None
    frames = np.rint(beats * 100).astype(int)
    level = np.array([np.max(rms[max(0, frame - 2) : frame + 8]) for frame in frames])
    around = np.array(
        [max(*level[max(0, i - 3) : i], *level[i + 1 : i + 4]) for i in range(len(level))]
    )
    accented = np.flatnonzero(level > 1.12 * around)
    counts = np.bincount(accented % 4, minlength=4)
    phase = int(np.argmax(counts))
    if not unlikely(int(counts[phase]), len(accented), 0.25, 4):
        return np.array([], dtype=float), None
    return beats[phase::4], float(counts[phase] / len(accented))


def energy_curve(rms: Curve) -> Curve:
    """An amplitude envelope relative to this recording's loud sections."""
    blocks = np.add.reduceat(rms**2, np.arange(0, len(rms), 25))
    return np.sqrt(normalize(np.sqrt(blocks / 25.0)))


def transition_times(curve: Curve) -> tuple[float, ...]:
    """Locate sustained rises and falls by comparing two seconds on each side."""
    width = round(2 / INTERVAL)
    if len(curve) < 2 * width + 1:
        return ()
    averages = np.lib.stride_tricks.sliding_window_view(curve, width).mean(axis=1)
    change = np.abs(averages[width:] - averages[:-width])
    peaks = signal.find_peaks(change, height=0.18, distance=width, prominence=0.1)[0]
    return tuple(float((index + width) * INTERVAL) for index in peaks)


def drop_times(curve: Curve, bass: Curve, onsets: Curve) -> tuple[float, ...]:
    """Require a sustained rise in level or bass, anchored to an actual onset."""
    if len(curve) < 24 or len(onsets) < 2:
        return ()
    low = normalize(np.add.reduceat(bass, np.arange(0, len(bass), 25)))
    combined = curve * 0.62 + low * 0.38
    smooth = uniform_filter1d(combined, size=8)
    delta = smooth[8:] - smooth[:-8]
    peaks = signal.find_peaks(delta, distance=20, height=0.18, prominence=0.14)[0] + 4
    found: list[float] = []
    for index in peaks:
        instant = index * INTERVAL
        near = float(onsets[np.argmin(np.abs(onsets - instant))])
        if near >= 2 and abs(near - instant) <= 0.45 and np.mean(curve[index : index + 8]) > 0.65:
            found.append(round(near, 3))
    return tuple(found)


def chorus_times(chroma: Curve, curve: Curve) -> tuple[float, ...]:
    """Repeated eight-second pitch patterns in louder passages are possible hooks."""
    if len(chroma) < 24:
        return ()
    centered = chroma / np.maximum(chroma.sum(axis=1, keepdims=True), 1e-6)
    centered -= np.mean(centered, axis=0)
    blocks = np.lib.stride_tricks.sliding_window_view(centered, (8, 12)).reshape(-1, 96)
    unit = blocks / np.maximum(np.linalg.norm(blocks, axis=1, keepdims=True), 1e-6)
    similarity = unit @ unit.T
    times = np.arange(len(blocks))
    distant = np.abs(times[:, None] - times[None, :]) >= 12
    repeated = np.max(np.where(distant, similarity, 0.0), axis=1)
    levels = np.convolve(curve, np.ones(32) / 32, mode="valid")[::4][: len(blocks)]
    count = min(len(levels), len(repeated))
    score = repeated[:count] * levels[:count]
    selected: list[int] = []
    for idx in np.argsort(-score):
        if score[idx] < 0.43 or len(selected) == 6:
            break
        if levels[idx] >= np.mean(curve) and all(abs(idx - prev) >= 10 for prev in selected):
            selected.append(int(idx))
    return tuple(float(t) for t in sorted(selected))


def best_segments(
    duration: float,
    curve: Curve,
    downbeats: Curve,
    drops: tuple[float, ...],
    choruses: tuple[float, ...],
) -> tuple[Segment, ...]:
    result: list[Segment] = []
    candidates = [0.0, *downbeats] if len(downbeats) else list(np.arange(0, duration, 1.0))
    for length in (15, 20, 30, 45, 60, 75, 90):
        if duration < length:
            continue
        windows: list[Segment] = []
        for start in candidates:
            if start + length > duration:
                continue
            start_frame = round(start / INTERVAL)
            energy = float(np.mean(curve[start_frame : start_frame + length * 4]))
            has_drop = any(start + 1 < x < start + length - 1 for x in drops)
            hook = any(start <= x < start + length - 4 for x in choruses)
            score = 0.65 * energy + 0.2 * has_drop + 0.15 * hook
            windows.append(
                Segment(start=round(float(start), 3), length=length, score=round(score, 3))
            )
        result.append(max(windows, key=lambda s: s.score))
    return tuple(result)


def analyze_audio(samples: Signal) -> AudioAnalysis:
    duration = len(samples) / RATE
    if duration < 1 or float(np.max(np.abs(samples))) < 0.0001:
        raise PublicProblem("Choose a non-silent track at least one second long.")
    features = spectrum(samples)
    envelope = onset_envelope(features.flux)
    peaks = signal.find_peaks(envelope, height=0.2, distance=7, prominence=0.14)[0]
    onsets = peaks / 100.0
    # Retain the contrast between the main pulse and softer subdivisions.
    period = beat_period(envelope * maximum_filter1d(features.rms, size=7))
    grid = (
        beat_grid(envelope, features.bass, period)
        if period and len(onsets) > 1
        else np.array([], dtype=float)
    )
    # The grid counts through silence. Only sounding beats can support the tempo.
    beats = grid[distance(grid, onsets) <= BEAT_TOLERANCE] if len(grid) else grid
    tempo = tempo_confidence(onsets, beats, period / 100) if period else None
    if tempo is None:
        period = None
        grid = beats = np.array([], dtype=float)
    downbeats, bars = bar_starts(grid, features.rms)
    if len(downbeats):
        downbeats = downbeats[distance(downbeats, onsets) <= BEAT_TOLERANCE]
    curve = energy_curve(features.rms)
    drops = drop_times(curve, features.bass, onsets)
    choruses = chorus_times(features.chroma, curve)
    # Blend absolute loudness with attack density and sustained activity.
    loudness = min(1.0, max(0.0, (20 * math.log10(float(np.mean(features.rms))) + 45) / 32))
    energy = 0.45 * loudness + 0.35 * min(1, len(onsets) / (duration * 5)) + 0.2 * np.mean(curve)
    return AudioAnalysis(
        duration=round(duration, 4),
        bpm=round(6000 / period, 1) if period else None,
        energy=round(float(energy), 3),
        curve_interval=INTERVAL,
        energy_curve=tuple(curve.round(3)),
        onsets=tuple(onsets),
        onset_strengths=tuple(envelope[peaks].round(4)),
        transitions=transition_times(curve),
        beats=tuple(beats),
        downbeats=tuple(downbeats),
        drops=drops,
        choruses=choruses,
        segments=best_segments(duration, curve, downbeats, drops, choruses),
        tempo_confidence=round(tempo, 3) if tempo is not None else None,
        downbeat_confidence=round(bars, 3) if bars is not None else None,
        analysis_version=ANALYSIS_VERSION,
    )
