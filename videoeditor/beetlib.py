"""Beets owns the generated tag index. Only private working copies receive tag writes."""

import hashlib
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from uuid import uuid4

from beets.library import FileOperationError, Item, Library
from mediafile import MediaFile
from mediafile.exceptions import MediaFileError
from PIL import Image

from . import shared
from .media import FFMPEG, LOCAL, run
from .models import Problem, Record
from .storage import normalized, verified_music_file


class Tags(Record):
    title: str
    artist: str
    album: str | None
    album_artist: str | None
    track: int | None
    genres: tuple[str, ...]
    year: int | None
    recording_id: str | None
    release_id: str | None


def read(path: Path) -> Tags:
    """Read embedded fields with Beets. Raw ADTS has no supported tag container."""
    try:
        item = Item.from_path(path.resolve())
    except FileOperationError as exc:
        raise Problem(
            f"Beets could not read the {path.suffix} tags ({type(exc.reason).__name__}). "
            "Check that the file is complete and its format is correct."
        ) from exc
    return Tags(
        title=item.title or "",
        artist=item.artist or "",
        album=item.album or None,
        album_artist=item.albumartist or None,
        track=item.track or None,
        genres=tuple(item.genres),
        year=item.year or None,
        recording_id=item.mb_trackid or None,
        release_id=item.mb_albumid or None,
    )


def art(path: Path) -> bytes | None:
    try:
        data: bytes | None = MediaFile(path).art
        return data
    except MediaFileError as exc:
        raise Problem(f"Cannot read the embedded cover in the {path.suffix} recording.") from exc


def store_cover(root: Path, payload: bytes) -> str:
    """Validate the front artwork and remove location/EXIF data from the displayed copy."""
    if len(payload) > 16 * 1024 * 1024:
        raise Problem("Cover art exceeds 16 MiB. Check the recording's embedded picture.")
    thumbnail = BytesIO()
    try:
        with Image.open(BytesIO(payload), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 25_000_000:
                raise Problem("Cover image exceeds 25 megapixels.")
            image.thumbnail((800, 800))
            image.convert("RGB").save(thumbnail, "JPEG", quality=91)
    except (Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise Problem(f"Cover image cannot be decoded ({type(exc).__name__}).") from exc
    data = thumbnail.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    target = shared.local_cover(root, digest)
    if not verified_music_file(target, digest):
        partial = target.with_name(uuid4().hex + ".part")
        try:
            partial.write_bytes(data)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    return digest


def decoded_hash(path: Path) -> bytes:
    """Compare the entire decoded stream, including stereo separation and encoder delay."""
    return run(
        [
            *FFMPEG,
            *LOCAL,
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-c:a",
            "pcm_s32le",
            "-f",
            "hash",
            "-hash",
            "sha256",
            "-",
        ],
        180,
    )


def prepare(source: Path, destination: Path) -> None:
    """Put raw AAC into M4A for tagging and iOS playback, without re-encoding it."""
    if source.suffix.lower() == ".aac":
        run(
            [
                *FFMPEG,
                *LOCAL,
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-c:a",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                str(destination),
            ],
            180,
        )
    else:
        copyfile(source, destination)


def tag(path: Path, tags: Tags, bpm: float | None, cover: bytes | None) -> None:
    """Apply reviewed fields to the staged copy and verify its readable identity."""
    values: dict[str, str | int | bytes | list[str] | None] = {
        "artist": tags.artist,
        "title": tags.title,
        "album": tags.album,
        "albumartist": tags.album_artist,
        "track": tags.track,
        "genres": list(tags.genres),
        "year": tags.year,
        "mb_trackid": tags.recording_id,
        "mb_albumid": tags.release_id,
        "bpm": round(bpm) if bpm else None,
        "art": cover,
    }
    try:
        item = Item.from_path(path)
        item.write(tags={k: v for k, v in values.items() if v is not None})
    except FileOperationError as exc:
        raise Problem(
            f"Beets could not tag the {path.suffix} library copy ({type(exc.reason).__name__})."
        ) from exc
    saved = read(path)
    if (saved.artist, saved.title, saved.album) != (tags.artist, tags.title, tags.album):
        raise Problem("Beets did not retain the expected artist, track and album. Check the tags.")


def build_index(root: Path, recordings: tuple[shared.Publication, ...]) -> None:
    """Build into a private SQLite file and swap only after Beets confirms the whole collection."""
    folder = shared.library(root)
    target = root / "beets" / "library.db"
    with TemporaryDirectory(dir=target.parent) as temporary:
        stage = Path(temporary) / "library.db"
        lib = Library(path=stage, directory=folder, set_music_dir=False)
        groups: dict[tuple[str, str, str], list[Item]] = defaultdict(list)
        try:
            with lib.music_dir_context():
                for recording in recordings:
                    item = Item.from_path(shared.below(folder, recording.file))
                    item["videoeditor_digest"] = recording.source
                    if item.album:
                        identity = (
                            normalized(item.albumartist or item.artist),
                            normalized(item.album),
                            item.mb_albumid or "",
                        )
                        groups[identity].append(item)
                    else:
                        lib.add(item)
                for group in groups.values():
                    lib.add_album(group)
                if len(lib.items()) != len(recordings):
                    raise Problem("Beets did not index every published recording.")
        except FileOperationError as exc:
            raise Problem(
                "Beets could not read an organized track. Verify its tags and rescan."
            ) from exc
        finally:
            # Beets 2.15 exposes only _close for releasing SQLite file handles on Windows.
            lib._close()
        stage.replace(target)
