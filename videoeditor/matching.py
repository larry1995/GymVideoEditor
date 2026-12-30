"""Transparent ranking. Missing acoustic measurements earn no invented tempo or energy."""

import math
import re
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
    Preferences,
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
}
LIFT_STYLES: dict[Exercise, tuple[str, ...]] = {
    "Squat": ("Hardstyle", "Rap", "Phonk", "Rock", "EDM"),
    "Bench press": ("Hip-Hop", "Rap", "R&B", "Rock", "Phonk"),
    "Deadlift": ("Phonk", "Hardstyle", "Rock", "Cinematic", "Rap"),
    "Overhead press": ("EDM", "Hardstyle", "Hip-Hop", "Pop", "Rock"),
    "General training": ("Pop", "Hip-Hop", "EDM", "J-Pop", "Chinese Pop", "K-Pop"),
}


def styles(track: Track) -> set[str]:
    labels = normalized(" | ".join(track.genres))
    tags = {name for name, aliases in GENRE_ALIASES.items() if any(k in labels for k in aliases)}
    for name in ("Phonk", "Hardstyle"):
        if re.search(rf"\b{name}\b", track.title, re.I):
            tags.add(name)
    if any(c.source == "gym-workout-phonk" for c in track.sources):
        tags.add("Phonk")
    return tags


def popularity(track: Track) -> float | None:
    """A local ranking signal on a 0-100 scale. Never substitute it for a provider's metric."""
    observed = [c.popularity for c in track.sources if c.popularity is not None]
    relative = [100 / (1 + (c.rank - 1) / 25) for c in track.sources if c.rank is not None]
    scores = observed + relative
    return max(scores) if scores else None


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
    target = round(86 + 36 * footage.speed + 34 * intensity)
    if track.bpm:
        difference = min(abs(target - track.bpm * scale) for scale in (0.5, 1, 2))
        quality = math.exp(-0.5 * (difference / 23) ** 2)
        factors.append(
            factor(f"{track.bpm:g} BPM · target {target}, including half/double time", 16 * quality)
        )
    elif tags & (
        {"Hardstyle", "Phonk", "EDM", "Rock"}
        if footage.speed > 0.53
        else {"Hip-Hop", "R&B", "Cinematic", "Rap"}
    ):
        factors.append(factor("Style suits movement pace · tempo unknown", 6))
    if track.energy is not None:
        factors.append(
            factor(
                f"Energy {track.energy:.0%} vs intensity {intensity:.0%}",
                15 * (1 - abs(track.energy - intensity)),
            )
        )
    elif tags & (
        {"Rock", "EDM", "Rap", "Hardstyle", "Phonk"}
        if intensity > 0.6
        else {"Pop", "Hip-Hop", "R&B"}
    ):
        factors.append(factor("Style suits intensity · energy unknown", 5))
    dark = {"Cinematic", "Phonk", "Rock", "Rap", "Hardstyle"}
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
    rank = popularity(track)
    if rank is not None:
        best = next((c for c in track.sources if c.rank), None)
        label = f"{best.platform} #{best.rank}" if best else "Reported popularity"
        factors.append(factor(label, 25 * prefs.popularity_weight * rank / 100))
    if any(
        c.source in ("shazam-viral", "tiktok-cml", "viral-workout")
        or c.platform in ("Instagram Reels", "TikTok", "YouTube Shorts")
        for c in track.sources
    ):
        factors.append(factor("Social discovery", 20))
    if any("workout" in c.source.casefold() or c.source == "itunes-50" for c in track.sources):
        factors.append(factor("Workout selection", 7))
    if intensity >= 0.65 and tags & {"Hardstyle", "Phonk"}:
        factors.append(factor("High-intensity style heuristic", 8))
    artist = normalized(track.artist or "")
    credits = {artist, *re.split(r", | & | feat\. | x ", artist)}
    if any(normalized(name) in credits for name in prefs.artists):
        factors.append(factor("Favorite artist", 25))
    preferred = [g for g in prefs.genres if g in tags]
    if preferred:
        factors.append(factor(f"Favorite style · {preferred[0]}", 16))
    if track.id in recent_use:
        factors.append(factor("Used in an export in the last 14 days", -52))
    elif track.uses:
        factors.append(factor(f"Used {track.uses} times", -min(18, track.uses * 4)))
    if track.id in recent_shows and track.id not in recent_use:
        factors.append(factor("Suggested for another clip in the last 14 days", -33))
    if not factors:
        factors.append(factor("No measured features or matching preferences yet", 0))
    total = max(0.0, min(100.0, sum(f.points for f in factors)))
    return Match(track=track, score=round(total, 1), factors=tuple(factors))


def recommendations(root: Path, clip: Clip, request: MatchRequest) -> MatchResult:
    cut = plan_cut(clip.analysis, request.settings)
    prefs = preferences(root)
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
    excluded = set(request.exclude)
    results: list[Match] = []
    for track in catalog(root):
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
    ranked = sorted(results, key=lambda match: (-match.score, match.track.id))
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
                candidates.append(
                    Match(
                        track=match.track,
                        score=max(0.0, round(match.score - penalty, 1)),
                        factors=(
                            *match.factors,
                            Factor(reason="Artist or style already in this set", points=-penalty),
                        ),
                    )
                )
            else:
                candidates.append(match)
        best = max(candidates, key=lambda m: m.score)
        selected.append(best)
        artists.add(normalized(best.track.artist or best.track.id))
        styles_used.append(styles(best.track))
        ranked = [m for m in ranked if m.track.id != best.track.id]
    top = tuple(selected)
    with database(root) as db:
        db.executemany(
            "INSERT OR REPLACE INTO suggestions VALUES(?,?,?)",
            [(clip.id, result.track.id, now()) for result in top],
        )
        db.execute("DELETE FROM suggestions WHERE presented<?", (cutoff,))
    return MatchResult(matches=top, cut=cut)
