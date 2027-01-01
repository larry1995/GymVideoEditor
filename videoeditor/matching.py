"""Transparent ranking. Missing acoustic measurements earn no invented tempo or energy."""

import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .catalog import catalog
from .footage import plan_cut
from .models import (
    Clip,
    Cut,
    Exercise,
    Factor,
    Match,
    MatchRequest,
    MatchResult,
    Platform,
    Preferences,
    Preset,
    Track,
)
from .storage import database, normalized, now, preferences

GENRE_ALIASES = {
    "Phonk": ("phonk", "фонк"),
    "Hardstyle": ("hardstyle", "hard dance", "rawstyle"),
    "Hip-Hop": ("hip-hop", "hip hop", "hiphop", "힙합", "ヒップホップ", "嘻哈"),
    "Rap": ("rap", "랩", "ラップ", "说唱", "trap"),
    "Pop": ("pop", "팝", "ポップ", "流行"),
    "Rock": ("rock", "metal", "ロック", "록", "摇滚"),
    "EDM": ("edm", "dance", "electro", "house", "trance", "댄스", "ダンス", "舞曲", "일렉트로닉"),
    "Cinematic": ("cinematic", "orchestral", "soundtrack", "film score", "原声"),
    "R&B": ("r&b", "rnb", "soul", "灵魂乐"),
    "Chinese Pop": (
        "chinese pop",
        "mandopop",
        "cantopop",
        "c-pop",
        "华语流行",
        "國語流行",
        "国语流行",
    ),
    "J-Pop": ("j-pop", "jpop", "japanese pop"),
    "K-Pop": ("k-pop", "kpop", "korean pop"),
    "Brazilian Phonk": ("brazilian phonk", "phonk brasileiro"),
    "Trap": ("trap",),
    "Industrial Techno": ("industrial techno",),
}
LIFT_STYLES: dict[Exercise, tuple[str, ...]] = {
    "Squat": ("Hardstyle", "Rap", "Phonk", "Rock", "EDM", "Industrial Techno"),
    "Bench press": ("Hip-Hop", "Rap", "R&B", "Rock", "Phonk"),
    "Deadlift": ("Phonk", "Hardstyle", "Rock", "Cinematic", "Rap", "Industrial Techno"),
    "Overhead press": ("EDM", "Hardstyle", "Hip-Hop", "Pop", "Rock"),
    "General training": ("Pop", "Hip-Hop", "EDM", "J-Pop", "Chinese Pop", "K-Pop"),
}
PRESET_STYLES: dict[Preset, tuple[str, ...]] = {
    "cinematic": ("Cinematic", "Rock"),
    "phonk": ("Brazilian Phonk", "Phonk"),
    "log": ("Hip-Hop", "R&B", "Pop"),
    "documentary": ("Cinematic", "Hip-Hop", "R&B"),
    "social": ("Trap", "EDM", "Pop", "Phonk"),
}
PLATFORMS: tuple[Platform, ...] = ("Instagram Reels", "TikTok", "YouTube Shorts")


def styles(track: Track) -> set[str]:
    labels = normalized(" | ".join(track.genres))
    tags = {name for name, aliases in GENRE_ALIASES.items() if any(k in labels for k in aliases)}
    for name in ("Phonk", "Hardstyle"):
        if re.search(rf"\b{name}\b", track.title, re.I):
            tags.add(name)
    if any(c.source == "gym-workout-phonk" for c in track.sources):
        tags.add("Phonk")
    return tags


def chart_signal(track: Track) -> tuple[float, str] | None:
    """Keep the winning ranking signal paired with its actual source and observation date."""
    signals: list[tuple[float, str]] = []
    for credit in track.sources:
        when = f" · {credit.as_of}" if credit.as_of else ""
        if credit.popularity is not None:
            label = f"{credit.platform} popularity {credit.popularity:g}/100{when}"
            signals.append((credit.popularity, label))
        if credit.rank is not None:
            relative = 100 / (1 + (credit.rank - 1) / 25)
            signals.append((relative, f"{credit.platform} #{credit.rank}{when}"))
    return max(signals) if signals else None


def popularity(track: Track) -> float | None:
    """A local 0-100 ranking signal. Provider values remain separate in the credits."""
    signal = chart_signal(track)
    return signal[0] if signal else None


def listed_platform(track: Track) -> Platform | None:
    """Suggest only a listed short-video platform. A music chart alone proves no availability."""
    names = {p.casefold(): p for p in PLATFORMS}
    names["tiktok cml"] = "TikTok"
    choices = [
        (credit.rank or math.inf, platform)
        for credit in track.sources
        if (platform := names.get(credit.platform.casefold()))
    ]
    return min(choices)[1] if choices else None


def points(match: Match) -> float:
    """The full total. The shown 0-100 score cannot separate several strong or weak songs."""
    return round(sum(f.points for f in match.factors), 1)


def rated(track: Track, factors: tuple[Factor, ...]) -> Match:
    total = sum(f.points for f in factors)
    return Match(
        track=track,
        score=round(max(0.0, min(100.0, total)), 1),
        factors=factors,
        platform=listed_platform(track),
    )


def unknowns(track: Track, prefs: Preferences) -> tuple[str, ...]:
    """Say which facts are missing or unchecked, so a low score is not read as a bad fit."""
    found: list[str] = []
    if not track.local:
        tempo = "listed tempo not checked" if track.bpm else "tempo unknown"
        level = "listed energy not checked" if track.energy is not None else "energy unknown"
        found.append(f"No local recording · {tempo} · {level}")
    elif track.analysis_state == "earlier" and track.bpm and track.tempo_confidence is None:
        found.append("Earlier analysis · tempo and bars not checked yet")
    elif not track.bpm:
        found.append("No steady beat found in the recording")
    if track.duration is None:
        found.append("Length unknown · check that it covers the edit")
    if popularity(track) is None:
        found.append("No chart position or popularity reported")
    if not styles(track):
        found.append("No known style listed")
    if prefs.languages and not track.language:
        found.append("Language not listed")
    return tuple(found)


def score(
    track: Track,
    clip: Clip,
    request: MatchRequest,
    cut: Cut,
    prefs: Preferences,
    recent_use: set[str],
    recent_shows: set[str],
) -> Match:
    footage = clip.analysis
    exercise = request.settings.exercise or footage.exercise
    intensity = request.settings.intensity
    if intensity is None:
        intensity = footage.intensity
    tags = styles(track)
    factors: list[Factor] = []

    def factor(reason: str, value: float) -> Factor:
        return Factor(reason=reason, points=round(value, 1))

    # Editorial style preferences are explicit heuristics. They don't label the song's audio.
    fit = [style for style in LIFT_STYLES[exercise] if style in tags]
    if fit:
        factors.append(factor(f"{exercise} · {fit[0]}", 16))
    suited = [s for s in PRESET_STYLES[request.preset] if s in tags] if request.preset else []
    if suited:
        factors.append(factor(f"Suits the {request.preset} preset · {suited[0]}", 12))
    target = round(86 + 36 * footage.speed + 34 * intensity)
    if track.bpm and (track.analysis_state != "earlier" or track.tempo_confidence is not None):
        difference = min(abs(target - track.bpm * scale) for scale in (0.5, 1, 2))
        quality = math.exp(-0.5 * (difference / 23) ** 2)
        prefix = "" if track.local else "Listed "
        factors.append(
            factor(
                f"{prefix}{track.bpm:g} BPM · target {target}, including half/double time",
                16 * quality,
            )
        )
    elif tags & (
        {"Hardstyle", "Phonk", "EDM", "Rock", "Industrial Techno"}
        if footage.speed > 0.53
        else {"Hip-Hop", "R&B", "Cinematic", "Rap"}
    ):
        factors.append(factor("Style suits movement pace · tempo unknown", 6))
    if track.energy is not None:
        factors.append(
            factor(
                f"{'Energy' if track.local else 'Listed energy'} {track.energy:.0%} vs intensity {intensity:.0%}",
                15 * (1 - abs(track.energy - intensity)),
            )
        )
    elif tags & (
        {"Rock", "EDM", "Rap", "Hardstyle", "Phonk", "Industrial Techno"}
        if intensity > 0.6
        else {"Pop", "Hip-Hop", "R&B"}
    ):
        factors.append(factor("Style suits intensity · energy unknown", 5))
    dark = {"Cinematic", "Phonk", "Rock", "Rap", "Hardstyle", "Industrial Techno"}
    bright = {"EDM", "Pop", "K-Pop", "J-Pop", "Chinese Pop"}
    mood = (
        dark
        if footage.atmosphere.startswith("Dark")
        else (
            bright
            if footage.atmosphere.startswith("Bright")
            else {"Hip-Hop", "R&B", "EDM", "Cinematic"}
        )
    )
    if tags & mood:
        factors.append(factor(f"{footage.atmosphere} footage", 7))
    if track.duration is not None:
        if track.duration >= cut.duration:
            factors.append(factor(f"Fits the {cut.duration:.1f}s edit", 8))
        else:
            factors.append(factor("Shorter than the protected cut", -24))
    if track.local:
        factors.append(factor("Local recording analyzed", 6))
    signal = chart_signal(track)
    if signal:
        strength, label = signal
        factors.append(factor(label, 25 * prefs.popularity_weight * strength / 100))
    if any(
        c.source in ("shazam-viral", "tiktok-cml", "viral-workout") or c.platform in PLATFORMS
        for c in track.sources
    ):
        factors.append(factor("Social discovery", 20))
    if any("workout" in c.source.casefold() or c.source == "itunes-50" for c in track.sources):
        factors.append(factor("Workout selection", 7))
    if intensity >= 0.65 and tags & {"Hardstyle", "Phonk", "Industrial Techno"}:
        factors.append(factor("High-intensity style heuristic", 8))
    artist = normalized(track.artist or "")
    credits = {artist, *re.split(r", | & | feat\. | x ", artist)}
    if any(normalized(name) in credits for name in prefs.artists):
        factors.append(factor("Favorite artist", 25))
    if track.id in prefs.favorites:
        factors.append(factor("Favorite song", 30))
    if track.language and normalized(track.language) in map(normalized, prefs.languages):
        factors.append(factor(f"Preferred language · {track.language}", 10))
    preferred = [g for g in prefs.genres if g in tags]
    if preferred:
        factors.append(factor(f"Favorite style · {preferred[0]}", 16))
    if track.id in recent_use:
        factors.append(factor("Used in an export in the last 14 days", -52))
    elif track.uses:
        factors.append(factor(f"Used {track.uses} times", -min(18, track.uses * 4)))
    if track.id in recent_shows and track.id not in recent_use:
        factors.append(factor("Suggested for another clip in the last 14 days", -33))
    factors.extend(factor(reason, 0) for reason in unknowns(track, prefs))
    if not factors:
        factors.append(factor("No measured features or matching preferences yet", 0))
    return rated(track, tuple(factors))


def rank(
    tracks: Iterable[Track],
    clip: Clip,
    request: MatchRequest,
    cut: Cut,
    prefs: Preferences,
    used: set[str],
    shown: set[str],
) -> tuple[Match, ...]:
    """Pick up to five songs without I/O. Equal totals follow the track ID, so order never drifts."""
    excluded = set(request.exclude)
    results: list[Match] = []
    for track in tracks:
        if track.blocked or track.id in excluded or track.ai_music:
            continue
        if request.pool == "local" and (not track.local or (track.duration or 0) < cut.duration):
            continue
        if request.pool == "downloads" and (
            not track.download or (track.duration or 0) < cut.duration
        ):
            continue
        if request.pool == "trending" and not any(c.rank is not None for c in track.sources):
            continue
        if not track.local and not track.artist:
            continue
        results.append(score(track, clip, request, cut, prefs, used, shown))
    ranked = sorted(results, key=lambda match: (-points(match), match.track.id))
    selected: list[Match] = []
    artists: set[str] = set()
    styles_used: list[set[str]] = []
    # Make each additional recommendation useful while retaining strong preference matches.
    while ranked and len(selected) < 5:
        candidates: list[Match] = []
        for match in ranked:
            artist = normalized(match.track.artist or match.track.id)
            tags = styles(match.track)
            repeated = sum(bool(previous & tags) for previous in styles_used)
            penalty = (22 if artist in artists else 0) + min(16, repeated * 4)
            if penalty:
                repeat = Factor(reason="Artist or style already in this set", points=-penalty)
                candidates.append(rated(match.track, (*match.factors, repeat)))
            else:
                candidates.append(match)
        best = max(candidates, key=points)
        selected.append(best)
        artists.add(normalized(best.track.artist or best.track.id))
        styles_used.append(styles(best.track))
        ranked = [m for m in ranked if m.track.id != best.track.id]
    return tuple(selected)


def recommendations(root: Path, clip: Clip, request: MatchRequest) -> MatchResult:
    cut = plan_cut(clip.analysis, request.settings)
    cutoff = (datetime.now(UTC) - timedelta(days=14)).isoformat()
    with database(root) as db:
        used = {
            row[0] for row in db.execute("SELECT song_id FROM edits WHERE created>?", (cutoff,))
        }
        shown = {
            row[0]
            for row in db.execute(
                "SELECT song_id FROM suggestions WHERE clip_id!=? AND presented>?",
                (clip.id, cutoff),
            )
        }
    top = rank(catalog(root), clip, request, cut, preferences(root), used, shown)
    with database(root) as db:
        db.executemany(
            "INSERT OR REPLACE INTO suggestions VALUES(?,?,?)",
            [(clip.id, result.track.id, now()) for result in top],
        )
        db.execute("DELETE FROM suggestions WHERE presented<?", (cutoff,))
    return MatchResult(matches=top, cut=cut)
