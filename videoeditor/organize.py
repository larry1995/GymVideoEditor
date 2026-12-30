"""Enrich exact recordings, keeping the received bytes and the playback copy separate."""

import hashlib
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from . import beetlib, musicbrainz, shared
from .media import decode_audio
from .models import AudioAnalysis, Problem, Record, Song
from .rhythm import analyze_audio
from .storage import database, normalized, now, verified_music_file

logger = logging.getLogger(__name__)


class Recording(Record):
    source: Path
    original: Path
    digest: str
    name: str
    song: Song
    analysis: AudioAnalysis
    revision: str
    previous: shared.Publication | None


class Edition(Record):
    tags: beetlib.Tags
    cover: str | None
    issue: str | None


def cached(root: Path, identity: str) -> tuple[bool, str | None]:
    with database(root) as db:
        row = db.execute(
            "SELECT result, checked FROM music_metadata WHERE identity=?", (identity,)
        ).fetchone()
    if row:
        lifetime = timedelta(days=90 if row["result"] else 7)
        if datetime.now(UTC) - datetime.fromisoformat(row["checked"]) < lifetime:
            return True, row["result"]
    return False, None


def remember(root: Path, identity: str, result: str | None) -> None:
    with database(root) as db:
        db.execute("INSERT OR REPLACE INTO music_metadata VALUES(?,?,?)", (identity, result, now()))


def online_metadata() -> bool:
    return os.getenv("VIDEOEDITOR_MUSICBRAINZ", "on") == "on"


def metadata(root: Path, song: Song, tags: beetlib.Tags) -> musicbrainz.Match | None:
    """Use only textual song fields or an embedded recording ID. Never submit fingerprints."""
    if not online_metadata():
        return None
    fields = (
        song.artist,
        song.title,
        song.duration,
        song.release_date,
        tags.album,
        tags.recording_id,
        tags.release_id,
    )
    key = hashlib.sha256(repr(fields).encode()).hexdigest()
    known, value = cached(root, key)
    if known:
        return musicbrainz.Match.model_validate_json(value) if value else None
    if not song.artist and tags.recording_id and song.duration:
        match = musicbrainz.identify(tags.recording_id, song.duration, tags.release_id)
    else:
        match = musicbrainz.resolve(song, tags.album, tags.recording_id, tags.release_id)
    remember(root, key, match.model_dump_json() if match else None)
    return match


def artwork(root: Path, release_id: str) -> str | None:
    key = "cover:" + release_id
    known, value = cached(root, key)
    if known and (not value or verified_music_file(shared.local_cover(root, value), value)):
        return value
    data = musicbrainz.cover(release_id)
    digest = beetlib.store_cover(root, data) if data else None
    remember(root, key, digest)
    return digest


def genres(names: tuple[str, ...]) -> tuple[str, ...]:
    """Preserve source capitalization and order when the same genre occurs in several tags."""
    unique: dict[str, str] = {}
    for text in names:
        for name in re.split(r"[;|]", text):
            if name.strip():
                unique.setdefault(normalized(name), name.strip())
    return tuple(unique.values())


def year(date: str | None) -> int | None:
    result = re.match(r"^(\d{4})(?:-|$)", date or "")
    return int(result[1]) if result else None


def edition(root: Path, item: Recording, staged: Path, analysis: AudioAnalysis) -> Edition:
    """An unavailable music service is reported independently from local playback readiness."""
    fields = beetlib.read(staged)
    song = item.song.model_copy(update={"duration": analysis.duration})
    issue = None
    found = None
    picture = None
    try:
        found = metadata(root, song, fields)
    except Problem as exc:
        issue = str(exc)
        logger.warning("music_metadata_unavailable", extra={"reason": issue, "digest": item.digest})
    artist = song.artist or fields.artist or (found.artist if found else "")
    title = found.title if found and not song.artist else song.title
    if not artist or not title:
        raise Problem(issue or "Artist missing. Set the artist in Library or use Artist - Title.")
    album = fields.album or (found.album if found else None)
    matched = found.release_id if found else None
    if not album and item.original != item.source and item.original.suffix != ".aac":
        album = beetlib.read(item.original).album
    tags = beetlib.Tags(
        artist=artist,
        title=title,
        album=album,
        album_artist=fields.album_artist or (found.album_artist if found else None) or artist,
        track=fields.track or (found.track if found else None),
        genres=genres(song.genres + fields.genres + (found.genres if found else ())),
        year=fields.year or year(song.release_date) or year(found.date if found else None),
        recording_id=fields.recording_id or (found.recording_id if found else None),
        release_id=fields.release_id or matched,
    )
    try:
        embedded = beetlib.art(staged)
        if embedded:
            picture = beetlib.store_cover(root, embedded)
        elif matched:
            picture = artwork(root, matched)
        elif item.original != item.source and item.original.suffix != ".aac":
            embedded = beetlib.art(item.original)
            if embedded:
                picture = beetlib.store_cover(root, embedded)
    except Problem as exc:
        issue = " ".join(filter(None, (issue, str(exc))))
        logger.warning("music_art_unavailable", extra={"reason": str(exc), "digest": item.digest})
    return Edition(tags=tags, cover=picture, issue=issue)


def install(
    root: Path, stage: Path, result: shared.Publication, old: shared.Publication | None
) -> None:
    destination = shared.below(shared.library(root), result.file)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if verified_music_file(destination, result.sha256):
        return
    if destination.exists() and not (
        old and old.file == result.file and verified_music_file(destination, old.sha256)
    ):
        raise Problem("A different file occupies the organized path. Move it aside and rescan.")
    stage.replace(destination)


def publish(root: Path, item: Recording) -> tuple[shared.Publication, str | None]:
    """Verify a lossless upgrade once, and validate each tag write against the decoded source."""
    if not verified_music_file(item.original, item.digest):
        raise Problem("The original recording is missing or has changed. Restore the original.")
    if not verified_music_file(item.source, item.source.stem):
        raise Problem("The selected music file is missing or modified. Restore the verified copy.")
    suffix = ".m4a" if item.source.suffix == ".aac" else item.source.suffix
    staged = shared.staging(root) / (uuid4().hex + suffix)
    try:
        beetlib.prepare(item.source, staged)
        upgraded = None
        if item.original != item.source:
            if item.previous and item.previous.source == item.source.stem:
                upgraded = item.previous.analysis
            if not upgraded:
                upgraded = analyze_audio(decode_audio(item.source, 1801))
        analysis = upgraded or item.analysis
        details = edition(root, item, staged, analysis)
        tags = details.tags
        cover = shared.local_cover(root, details.cover).read_bytes() if details.cover else None
        beetlib.tag(staged, tags, analysis.bpm, cover)
        if beetlib.decoded_hash(item.source) != beetlib.decoded_hash(staged):
            raise Problem("Decoded audio changed while writing tags. The original is intact.")
        with staged.open("rb") as stream:
            sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        result = shared.Publication(
            source=item.source.stem,
            file=shared.organized_name(
                tags.album_artist or tags.artist,
                tags.album,
                tags.track,
                tags.title,
                item.digest,
                suffix,
            ),
            sha256=sha256,
            cover=details.cover,
            title=tags.title,
            artist=tags.artist,
            album=tags.album,
            genres=tags.genres,
            recording_id=tags.recording_id,
            release_id=tags.release_id,
            analysis=upgraded,
        )
        install(root, staged, result, item.previous)
        return result, details.issue
    finally:
        staged.unlink(missing_ok=True)
