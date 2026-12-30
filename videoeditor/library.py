"""Index local audio once. Content identity, chart identity and display tags stay separate."""

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import numpy as np

from . import shared
from .media import (
    RATE,
    InputFile,
    Signal,
    audio_stream,
    decode_audio,
    discard_upload,
    fingerprint,
    probe,
    processing_upload,
    publish_upload,
    video_stream,
)
from .models import AudioAnalysis, Missing, MusicSource, PublicProblem, Song, Track
from .rhythm import analyze_audio
from .storage import check_extension, database, now, song_key, verified_music_file


class ImportResult(NamedTuple):
    id: str
    duplicate: bool


def tags_from(name: str, tags: dict[str, str]) -> Song:
    fields = {key.lower(): value.strip() for key, value in tags.items() if value.strip()}
    stem = Path(name).stem
    match = re.fullmatch(r"(.+?)\s+[-–—]\s+(.+)", stem)
    title = fields.get("title") or (match.group(2) if match else stem)
    artist = (
        fields.get("artist") or fields.get("album_artist") or (match.group(1) if match else None)
    )
    genres = tuple(filter(None, re.split(r"[;|]", fields.get("genre", ""))))
    language = fields.get("language")
    return Song(
        title=title,
        artist=artist,
        genres=genres,
        release_date=fields.get("date"),
        language=None if language in ("und", "zxx") else language,
    )


def same_recording(left: bytes, right: bytes) -> bool:
    """Compare aligned Chromaprint frames, tolerating codec delay but preserving other mixes."""
    a = np.frombuffer(left, dtype="<u4")
    b = np.frombuffer(right, dtype="<u4")
    if min(len(a), len(b)) < 24 or abs(len(a) - len(b)) > 5:
        return False
    if len(np.unique(a)) < 8 or len(np.unique(b)) < 8:
        return False
    for shift in range(-3, 4):
        p, q = a[max(0, shift) :], b[max(0, -shift) :]
        length = min(len(p), len(q))
        distance = float(np.mean(np.bitwise_count(p[:length] ^ q[:length]))) / 32
        if distance < 0.08:
            return True
    return False


def existing(root: Path, digest: str, signature: bytes) -> str | None:
    with database(root) as db:
        rows = db.execute(
            """SELECT song_id,path,digest,fingerprint FROM local_music
               WHERE digest=? OR abs(length(fingerprint) - ?) <= 20""",
            (digest, len(signature)),
        ).fetchall()
    for row in rows:
        path = root / row["path"]
        if row["digest"] == digest:
            if verified_music_file(path, digest):
                return str(row["song_id"])
        elif path.is_file() and same_recording(row["fingerprint"], signature):
            return str(row["song_id"])
    return None


def lossless(codec: str | None) -> bool:
    return codec in ("flac", "alac") or bool(codec and codec.startswith("pcm_"))


def retain_lossless(root: Path, key: str, upload: InputFile) -> None:
    """Keep a better encoding of the same fingerprint without replacing source or edit history."""
    with database(root) as db:
        row = db.execute(
            """SELECT m.digest,m.path,p.preferred FROM local_music m
               LEFT JOIN music_publications p ON m.digest=p.digest WHERE m.song_id=?""",
            (key,),
        ).fetchone()
        if not row:
            raise PublicProblem("The existing recording changed. Import the lossless file again.")
        if row["preferred"]:
            preferred = shared.below(root / "audio", row["preferred"])
            if verified_music_file(preferred, preferred.stem):
                return
        primary = root / row["path"]
        stream = audio_stream(probe(primary))
        if not stream or lossless(stream.codec_name):
            return
        if not verified_music_file(primary, row["digest"]):
            raise PublicProblem("Restore the original track before adding another encoding.")
        path = root / "audio" / (upload.digest + check_extension(upload.name, "audio"))
        if path.exists() and not verified_music_file(path, upload.digest):
            raise PublicProblem(
                "The stored lossless copy has been modified. Check the audio folder."
            )
        if not path.exists():
            publish_upload(upload, path)
        db.execute(
            """INSERT INTO music_publications(digest,preferred,state,updated)
               VALUES(?,?,'pending',?) ON CONFLICT(digest) DO UPDATE SET
               preferred=excluded.preferred,state='pending',updated=excluded.updated""",
            (row["digest"], path.name, now()),
        )


def index_audio(
    root: Path, upload: InputFile, identity: Song | None, origin: MusicSource | None
) -> ImportResult:
    """A selected Track links a local file. A Song supplies recording metadata only."""
    if isinstance(identity, Track) and identity.origin:
        discard_upload(upload)
        raise PublicProblem(
            "Restore the publisher's original download. Import other versions separately."
        )
    return index_recording(root, upload, lambda _: (identity, origin))


def index_recording(
    root: Path,
    upload: InputFile,
    identify: Callable[[InputFile], tuple[Song | None, MusicSource | None]],
) -> ImportResult:
    """Match known audio locally before asking for labels on an unfamiliar recording."""
    with processing_upload(upload):
        suffix = check_extension(upload.name, "audio")
        duplicate = existing(root, upload.digest, b"")
        if duplicate:
            return ImportResult(duplicate, True)
        info = probe(upload.temp)
        audio = audio_stream(info)
        if not audio or video_stream(info):
            raise PublicProblem("Choose a recording with audio and no video.")
        samples = decode_audio(upload.temp, 1801)
        if len(samples) > RATE * 1800:
            raise PublicProblem("Import a single song up to 30 minutes long.")
        signature = fingerprint(upload.temp)
        duplicate = existing(root, upload.digest, signature)
        if duplicate:
            if shared.enabled(root) and lossless(audio.codec_name):
                retain_lossless(root, duplicate, upload)
            return ImportResult(duplicate, True)
        identity, origin = identify(upload)
        link = identity if isinstance(identity, Track) else None
        if origin:
            if not identity or link or not identity.duration:
                raise PublicProblem("A publisher download needs a reviewed recording and duration.")
            if abs(len(samples) / RATE - identity.duration) > 2:
                raise PublicProblem(
                    "The decoded duration does not match the reviewed release. Check the source."
                )
            tags = identity
        else:
            tags = tags_from(upload.name, {**audio.tags, **info.format.tags})
            if identity:
                tags = tags.model_copy(
                    update={"title": identity.title, "artist": identity.artist or tags.artist}
                )
        key = link.id if link else song_key(tags) if tags.artist else upload.digest
        analysis = analyze_audio(samples)
        return store_audio(root, upload, key, suffix, signature, tags, analysis, origin, link)


def recording_by_id(db: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    recording: sqlite3.Row | None = db.execute(
        """SELECT m.digest,m.path,m.tags,r.digest AS receipt FROM local_music m
           LEFT JOIN music_receipts r ON r.digest=m.digest WHERE m.song_id=?""",
        (key,),
    ).fetchone()
    return recording


def store_audio(
    root: Path,
    upload: InputFile,
    key: str,
    suffix: str,
    signature: bytes,
    tags: Song,
    analysis: AudioAnalysis,
    origin: MusicSource | None,
    link: Track | None,
) -> ImportResult:
    path = root / "audio" / (upload.digest + suffix)
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        collision = recording_by_id(db, key)
        if link and collision:
            if collision["receipt"] or (root / collision["path"]).exists():
                raise PublicProblem(
                    "This recording changed during import. Refresh the library and retry."
                )
            tags = Song.model_validate_json(collision["tags"])
        elif collision and collision["digest"] != upload.digest:
            if origin:
                raise PublicProblem(
                    "A different recording already uses this entry. Check its file tags."
                )
            key = upload.digest
        exact = db.execute(
            "SELECT song_id,name,tags FROM local_music WHERE digest=?", (upload.digest,)
        ).fetchone()
        name = upload.name
        if exact:
            if (link or origin) and exact["song_id"] != key:
                raise PublicProblem(
                    "This file belongs to another library entry. Check its file tags."
                )
            key = exact["song_id"]
            tags = Song.model_validate_json(exact["tags"])
            name = exact["name"]
        publish_upload(upload, path)
        db.execute(
            """INSERT OR REPLACE INTO local_music
               (song_id,digest,name,path,fingerprint,tags,analysis,updated) VALUES(?,?,?,?,?,?,?,?)""",
            (
                key,
                upload.digest,
                name,
                str(path.relative_to(root)),
                signature,
                tags.model_dump_json(),
                analysis.model_dump_json(),
                now(),
            ),
        )
        if origin:
            db.execute(
                "INSERT OR IGNORE INTO music_receipts VALUES(?,?,?)",
                (upload.digest, origin.model_dump_json(), now()),
            )
    return ImportResult(key, False)


def retag(root: Path, key: str, tags: Song) -> str:
    """Keep publisher identities stable. Only personal imports can move to a chart identity."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = recording_by_id(db, key)
        if row is None:
            raise Missing("Select a track with local audio to edit its identity.")
        tag_key = song_key(tags) if tags.artist else str(row["digest"])
        if tag_key != key and any(
            tag_key == item["song_id"]
            or tag_key == song_key(Song.model_validate_json(item["tags"]))
            for item in db.execute("SELECT song_id,tags FROM local_music WHERE song_id<>?", (key,))
        ):
            raise PublicProblem(
                "Another local recording already uses that artist and title. Add a version name."
            )
        if (
            row["receipt"]
            and tag_key != key
            and db.execute("SELECT 1 FROM listings WHERE song_id=?", (tag_key,)).fetchone()
        ):
            raise PublicProblem(
                "That name matches a different catalog recording. Add a version name."
            )
        new_key = key if row["receipt"] else tag_key
        db.execute(
            "UPDATE local_music SET song_id=?, tags=?, updated=? WHERE song_id=?",
            (new_key, tags.model_dump_json(), now(), key),
        )
        if new_key != key:
            db.execute("UPDATE edits SET song_id=? WHERE song_id=?", (new_key, key))
            db.execute(
                "UPDATE OR REPLACE suggestions SET song_id=? WHERE song_id=?", (new_key, key)
            )
            db.execute(
                "UPDATE preferences SET value=replace(value,?,?)", (f'"{key}"', f'"{new_key}"')
            )
    return new_key


def gym_impacts(samples: Signal) -> tuple[float, ...]:
    """Transient candidates. A microphone alone cannot establish what made each sound."""
    frames = len(samples) // (RATE // 100)
    if frames < 10:
        return ()
    peaks = np.max(np.abs(samples[: frames * (RATE // 100)].reshape(frames, -1)), axis=1)
    baseline = np.convolve(peaks, np.ones(41) / 41, mode="same")[:frames]
    novelty = np.maximum(0, peaks - baseline)
    chosen: list[int] = []
    threshold = max(0.04, float(np.percentile(novelty, 97)), float(np.max(novelty)) * 0.48)
    for index in np.argsort(-novelty):
        if novelty[index] < threshold or len(chosen) >= 24:
            break
        # A clipped impact can peak on its trailing edge. Anchor the accent at its attack.
        onset = int(index)
        floor = max(0, onset - 15)
        edge = max(0.03, float(peaks[onset]) * 0.4)
        while onset > floor and peaks[onset - 1] >= edge:
            onset -= 1
        if all(abs(onset - other) > 45 for other in chosen):
            chosen.append(onset)
    return tuple(i / 100 for i in chosen)
