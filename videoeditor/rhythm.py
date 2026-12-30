"""Local DSP for timing suggestions. Grid phase, hooks and drops are estimates, not tags."""

import math
from typing import NamedTuple

import numpy as np
from scipy import signal
from scipy.ndimage import gaussian_filter1d, maximum_filter1d, median_filter, uniform_filter1d

from .media import RATE, Curve, Signal
from .models import AudioAnalysis, PublicProblem, Segment

HOP = RATE // 100
WINDOW = 1024
INTERVAL = 0.25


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
    recurrence = ac[valid] + 0.43 * twice + 0.2 * thrice
    # Resolve octave ambiguity from observed attacks, independent of the middle-tempo prior.
    faster = valid[
        (np.abs(2 * valid - best) <= 1)
        & (ac[valid] >= 0.95 * ac[best])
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


def beat_grid(env: Curve, bass: Curve, period: float) -> tuple[Curve, Curve]:
    """Select a pulse phase then follow nearby attacks. Estimate a four-beat bar phase."""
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
    idx = np.array(indices, dtype=int)
    if len(idx) < 4:
        return idx / 100.0, np.array([], dtype=float)
    accents = env[idx] + normalize(bass)[np.minimum(idx + 3, len(bass) - 1)]
    downbeat = int(np.argmax([np.mean(accents[phase_id::4]) for phase_id in range(4)]))
    return idx / 100.0, idx[downbeat::4] / 100.0


def energy_curve(rms: Curve) -> Curve:
    """An amplitude envelope relative to this recording's loud sections."""
    blocks = np.add.reduceat(rms**2, np.arange(0, len(rms), 25))
    return np.sqrt(normalize(np.sqrt(blocks / 25.0)))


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
    onsets = signal.find_peaks(envelope, height=0.2, distance=7, prominence=0.14)[0] / 100.0
    period = beat_period(envelope)
    empty = np.array([], dtype=float)
    beats, downbeats = beat_grid(envelope, features.bass, period) if period else (empty, empty)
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
        beats=tuple(beats),
        downbeats=tuple(downbeats),
        drops=drops,
        choruses=choruses,
        segments=best_segments(duration, curve, downbeats, drops, choruses),
    )
