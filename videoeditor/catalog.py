"""Replace each verified feed atomically. Keep manual imports and local files independent."""

import csv
import io
import logging
import re
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import HttpUrl

from . import shared
from .models import (
    AudioAnalysis,
    Credit,
    Entry,
    Listing,
    LosslessOption,
    Missing,
    MusicSource,
    Problem,
    PublicProblem,
    Record,
    Sha256,
    Song,
    SourceStatus,
    Track,
)
from .network import NetworkProblem
from .providers import Feed, feeds, shazam_entries
from .releases import BY_ID, offer
from .rhythm import ANALYSIS_VERSION, catalog_analysis
from .storage import (
    database,
    normalized,
    now,
    preferences,
    song_key,
    verified_copy,
    verified_music_file,
)

logger = logging.getLogger(__name__)
FEED_UNAVAILABLE = "Check the provider connection and permissions, then refresh again."
FEED_INVALID = "The provider sent no usable entries. The previous snapshot has been kept."


def refresh_error(error: str | None) -> str | None:
    """Old refresh failures may contain request URLs, credentials or provider response text."""
    if error is None or error in (FEED_UNAVAILABLE, FEED_INVALID):
        return error
    return "Refresh failed. Retry the source for a current diagnostic."


def source_status(root: Path) -> list[SourceStatus]:
    with database(root) as db:
        statuses = {r["source"]: r for r in db.execute("SELECT * FROM refreshes")}
        counts = {
            r[0]: r[1] for r in db.execute("SELECT source,count(*) FROM listings GROUP BY source")
        }
    return [
        SourceStatus(
            **feed.info.model_dump(),
            count=counts.get(feed.info.id, 0),
            refreshed=statuses[feed.info.id]["refreshed"] if feed.info.id in statuses else None,
            error=refresh_error(statuses[feed.info.id]["error"])
            if feed.info.id in statuses
            else None,
        )
        for feed in feeds()
    ]


def due_feeds(root: Path) -> list[Feed]:
    with database(root) as db:
        history = {r["source"]: r for r in db.execute("SELECT * FROM refreshes")}
    due: list[Feed] = []
    for feed in feeds():
        if not feed.info.enabled or not feed.info.interval_hours:
            continue
        last = history.get(feed.info.id)
        if last is None or datetime.now(UTC) - datetime.fromisoformat(
            last["attempted"]
        ) >= timedelta(hours=1 if last["error"] else feed.info.interval_hours):
            due.append(feed)
    return due


def refresh_one(root: Path, feed: Feed) -> str | None:
    source = feed.info.id
    if not feed.read or not feed.info.enabled:
        raise Problem(f"Source not configured: {feed.info.label}")
    try:
        entries = feed.read()
        if not entries:
            raise Problem(FEED_INVALID)
    except (ValueError, KeyError, csv.Error) as exc:
        error = FEED_UNAVAILABLE if isinstance(exc, NetworkProblem) else FEED_INVALID
        logger.error("provider_failed", extra={"reason": type(exc).__name__})
        with database(root) as db:
            db.execute(
                """INSERT INTO refreshes(source,attempted,error) VALUES(?,?,?)
                ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted,error=excluded.error""",
                (source, now(), error),
            )
        return f"{feed.info.label}: {error}"
    timestamp = now()
    with database(root) as db:
        db.execute("DELETE FROM listings WHERE source=?", (source,))
        db.executemany(
            "INSERT OR IGNORE INTO listings VALUES(?,?,?,?)",
            [
                (source, song_key(entry.song), entry.model_dump_json(), timestamp)
                for entry in entries
            ],
        )
        db.execute(
            "INSERT OR REPLACE INTO refreshes VALUES(?,?,?,NULL)", (source, timestamp, timestamp)
        )
    return None


def refresh(root: Path, selected: list[Feed]) -> list[str]:
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="charts") as workers:
        calls = [workers.submit(refresh_one, root, feed) for feed in selected]
        return [failure for call in calls if (failure := call.result()) is not None]


def import_entries(root: Path, entries: list[Entry]) -> list[str]:
    if not entries:
        raise PublicProblem("No songs found. Include a header followed by a title and artist.")
    timestamp = now()
    with database(root) as db:
        db.executemany(
            "INSERT OR REPLACE INTO listings VALUES(?,?,?,?)",
            [
                (
                    "manual:" + entry.listing.platform,
                    song_key(entry.song),
                    entry.model_dump_json(),
                    timestamp,
                )
                for entry in entries
            ],
        )
    return list(dict.fromkeys(song_key(entry.song) for entry in entries))


def parse_csv(payload: bytes, source: str) -> list[Entry]:
    """Accept a simple sheet, Spotify Charts exports, or Shazam's dated CSV."""
    rows = csv.reader(io.StringIO(payload.decode("utf-8-sig").strip()), strict=True)
    first = next(rows, [])
    if len(first) == 1 and "performance over" in first[0]:
        return shazam_entries(payload, None)
    columns = [normalized(x).replace(" ", "_") for x in first]
    result: list[Entry] = []
    for line, row in enumerate(rows, 2):
        if not row:
            continue
        if len(row) != len(columns):
            raise PublicProblem(f"CSV row {line} has {len(row)} cells, expected {len(columns)}.")
        fields = dict(zip(columns, (v.strip() for v in row), strict=True))
        title = fields.get("title") or fields.get("track_name") or fields.get("track")
        artist = fields.get("artist") or fields.get("artist_names") or fields.get("artist_name")
        if not title or not artist:
            raise PublicProblem(
                f"CSV row {line} needs title and artist. Spotify track_name and artist_names also work."
            )
        url = fields.get("url") or fields.get("source_url")
        uri = fields.get("uri", "")
        if not url and re.fullmatch("spotify:track:[A-Za-z0-9]{22}", uri):
            url = "https://open.spotify.com/track/" + uri.split(":")[-1]
        try:
            song = Song(
                title=title,
                artist=artist,
                genres=tuple(filter(None, fields.get("genre", "").split("|"))),
                bpm=float(fields["bpm"]) if fields.get("bpm") else None,
                energy=float(fields["energy"]) if fields.get("energy") else None,
                cue=float(fields["cue"]) if fields.get("cue") else None,
                duration=float(fields["duration"]) if fields.get("duration") else None,
                release_date=fields.get("release_date")
                or fields.get("release_date_of_track")
                or None,
                language=fields.get("language") or None,
            )
            rank = fields.get("rank") or fields.get("position")
            listing = Listing(
                platform=fields.get("platform") or source,
                rank=int(rank) if rank else None,
                url=HttpUrl(url) if url else None,
                popularity=float(fields["popularity"]) if fields.get("popularity") else None,
                as_of=fields.get("date") or None,
            )
            result.append(Entry(song=song, listing=listing))
        except ValueError as exc:
            raise PublicProblem(
                f"Check the numbers, links and song fields in CSV row {line}."
            ) from exc
    return result


class Evidence(NamedTuple):
    song: Song
    credit: Credit


class AudioIdentity(Record):
    original: Sha256
    rendition: Sha256


class LocalAudio(NamedTuple):
    path: Path
    identity: AudioIdentity
    analysis: AudioAnalysis


class FileInfo(NamedTuple):
    name: str
    song: Song
    updated: str
    audio: LocalAudio | None
    needs_scan: bool
    origin: MusicSource | None
    copy: shared.Publication | None
    encoding: str | None


def file_info(root: Path, row: sqlite3.Row) -> FileInfo:
    copy = (
        shared.Publication.model_validate_json(row["publication"]) if row["publication"] else None
    )
    song = Song.model_validate_json(row["tags"])
    if copy and not song.artist:
        song = song.model_copy(update={"artist": copy.artist, "title": copy.title})
    path = root / row["path"]
    if path.parent != root / "audio":
        raise PublicProblem("Unexpected recording location. Check the library.")
    original = verified_music_file(path, row["digest"])
    playable = verified_copy(root, copy.file, copy.sha256) if original and copy else path
    audio = None
    if original and playable:
        audio = LocalAudio(
            playable,
            AudioIdentity(original=row["digest"], rendition=copy.sha256 if copy else row["digest"]),
            copy.analysis
            if copy and copy.analysis
            else AudioAnalysis.model_validate_json(row["analysis"]),
        )
    encoding = row["digest"] if original else None
    if row["preferred"] and original:
        preferred = shared.below(root / "audio", row["preferred"])
        if verified_music_file(preferred, preferred.stem):
            encoding = preferred.stem
    return FileInfo(
        row["name"],
        song,
        max(row["updated"], row["organized"] or ""),
        audio,
        original and playable is None,
        MusicSource.model_validate_json(row["origin"]) if row["origin"] else None,
        copy,
        encoding,
    )


def lossless_option(key: str, file: FileInfo | None) -> LosslessOption | None:
    """A different user-selected lossless encoding takes precedence over a published edition."""
    release = BY_ID.get(key)
    if not release or not release.lossless:
        return None
    edition = release.lossless
    if file:
        if not file.origin or (file.encoding is None and Path(file.name).suffix.lower() == ".mp3"):
            return None
        if file.encoding and file.encoding not in (release.sha256, edition.sha256):
            return None
    return LosslessOption(
        format=edition.format,
        size_bytes=edition.size_bytes,
        local=file is not None and file.encoding == edition.sha256,
    )


def category(analysis: AudioAnalysis) -> str:
    pace = (
        "Unmetered"
        if not analysis.bpm
        else ("Fast" if analysis.bpm >= 135 else "Midtempo" if analysis.bpm >= 95 else "Slow")
    )
    energy = "High" if analysis.energy >= 0.68 else "Moderate" if analysis.energy >= 0.4 else "Low"
    return f"{pace} · {energy} energy"


def summarize(analysis: AudioAnalysis) -> str:
    if analysis.analysis_version == 1:
        return "Tempo and bars not checked · earlier analysis"
    beats = f"{len(analysis.beats)} beats" if analysis.beats else "No steady beat found"
    summary = f"{beats} · {len(analysis.drops)} drops · {len(analysis.choruses)} hook candidates"
    if analysis.analysis_version == 2:
        return summary + " · earlier analysis, loudness and transitions pending"
    if analysis.analysis_version < ANALYSIS_VERSION:
        return summary + " · earlier analysis, timing refresh pending"
    return summary


def combine(
    key: str,
    evidence: list[Evidence],
    file: FileInfo | None,
    blocked: set[str],
    uses: int,
) -> Track:
    tags = ([file.song] if file else []) + [item.song for item in evidence]
    sources = tuple(sorted((item.credit for item in evidence), key=lambda c: c.rank or 100000))
    audio = catalog_analysis(file.audio.analysis) if file and file.audio else None
    copy = file.copy if file and file.audio else None
    authorized = offer(key, sources)
    lossless = lossless_option(key, file) if authorized or (file and file.origin) else None
    restore_lossless = file and file.origin and Path(file.name).suffix.lower() != ".mp3"
    genres = tuple(g for song in tags for g in song.genres) + (copy.genres if copy else ())
    state: Literal["current", "earlier"] | None = None
    if audio:
        state = "current" if audio.analysis_version >= ANALYSIS_VERSION else "earlier"
    return Track(
        id=key,
        title=tags[0].title,
        artist=tags[0].artist,
        genres=tuple(dict.fromkeys(genres)),
        album=copy.album if copy else None,
        library_format=Path(copy.file).suffix[1:].upper() if copy else None,
        local_cover=f"/api/tracks/{key}/cover" if copy and copy.cover else None,
        release_date=next((s.release_date for s in tags if s.release_date), None),
        language=next((s.language for s in tags if s.language), None),
        bpm=audio.bpm if audio else next((s.bpm for s in tags if s.bpm), None),
        energy=audio.energy
        if audio
        else next((s.energy for s in tags if s.energy is not None), None),
        duration=audio.duration if audio else next((s.duration for s in tags if s.duration), None),
        cue=next((s.cue for s in tags if s.cue is not None), None),
        artwork=next((s.artwork for s in tags if s.artwork), None),
        sources=sources,
        local=audio is not None,
        ai_music=file is not None
        and (file.song.artist == "ACE-Step" or "AI Music" in file.song.genres),
        local_name=file.name if file else None,
        needs_scan=file.needs_scan if file else False,
        lossless=lossless,
        download=authorized
        if audio is None and not (file and file.needs_scan) and not restore_lossless
        else None,
        origin=file.origin if file else None,
        category=category(audio) if audio else None,
        blocked=key in blocked,
        uses=uses,
        updated=max([c.updated for c in sources] + ([file.updated] if file else [])),
        analysis_summary=summarize(audio) if audio else None,
        analysis_state=state,
        tempo_confidence=audio.tempo_confidence if audio else None,
        downbeat_confidence=audio.downbeat_confidence if audio else None,
    )


def catalog_snapshot(root: Path) -> tuple[list[Track], dict[str, LocalAudio]]:
    """Keep private recording identities and the public credits from the same catalog rows."""
    blocked = set(preferences(root).blocked)
    with database(root) as db:
        metadata = db.execute("SELECT * FROM listings ORDER BY updated DESC").fetchall()
        local = db.execute(
            """SELECT m.*, r.origin, p.publication, p.preferred, p.updated AS organized FROM local_music m
               LEFT JOIN music_receipts r ON r.digest=m.digest
               LEFT JOIN music_publications p ON p.digest=m.digest ORDER BY m.updated DESC"""
        ).fetchall()
        usage = dict(db.execute("SELECT song_id,count(*) FROM edits GROUP BY song_id").fetchall())
    grouped: dict[str, list[Evidence]] = defaultdict(list)
    for row in metadata:
        entry = Entry.model_validate_json(row["entry"])
        credit = Credit(**entry.listing.model_dump(), source=row["source"], updated=row["updated"])
        grouped[row["song_id"]].append(Evidence(entry.song, credit))
    files = {row["song_id"]: file_info(root, row) for row in local}
    tracks = [
        combine(key, grouped[key], files.get(key), blocked, usage.get(key, 0))
        for key in dict.fromkeys([*files, *grouped])
    ]
    return tracks, {key: file.audio for key, file in files.items() if file.audio}


def catalog(root: Path) -> list[Track]:
    return catalog_snapshot(root)[0]


def track_by_id(tracks: list[Track], key: str) -> Track:
    track = next((t for t in tracks if t.id == key), None)
    if track is None:
        raise Missing("Song is no longer in the catalog. Refresh the list and choose another.")
    return track
