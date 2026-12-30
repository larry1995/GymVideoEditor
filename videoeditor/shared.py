"""Locations and identities shared by the editor and the read-only music server."""

import os
import re
from pathlib import Path
from typing import Annotated

from pydantic import StringConstraints, ValidationError

from .models import AudioAnalysis, Name, Problem, Record

PROJECT = Path(__file__).resolve().parents[1]
type Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Publication(Record):
    """One playable copy. The original, receipt and catalog identity remain independent."""

    source: Digest
    file: str
    sha256: Digest
    cover: Digest | None
    title: Name
    artist: Name
    album: str | None
    genres: tuple[Name, ...]
    release_id: str | None
    recording_id: str | None
    analysis: AudioAnalysis | None


def invalid_tags(exc: ValidationError) -> str:
    """Describe the invalid field without echoing private tag contents into logs or the UI."""
    error = exc.errors(include_input=False, include_url=False)[0]
    field = ".".join(map(str, error["loc"]))
    return f"Invalid music metadata ({field}). {error['msg']}. Check the file tags and rescan."


def enabled(root: Path) -> bool:
    """An isolated data directory never touches the real library."""
    default = "on" if root.resolve() == PROJECT / "data" else "off"
    return os.getenv("VIDEOEDITOR_MUSIC_LIBRARY", default) == "on"


def music_root(root: Path) -> Path:
    base = PROJECT if root.resolve() == PROJECT / "data" else root.resolve()
    return below(base, "Music")


def below(parent: Path, name: str) -> Path:
    """Keep incoming paths, user tags, and managed files inside the selected directory."""
    relative = Path(name)
    if not relative.parts or relative.anchor or ".." in relative.parts or ":" in name:
        raise Problem("Expected a relative file within the music folder.")
    target = parent
    for part in relative.parts:
        target = target / part
        if target.is_symlink() or target.is_junction():
            raise Problem("Music folders cannot use symbolic links or junctions.")
    return target


def inbox(root: Path) -> Path:
    return below(music_root(root), "Inbox")


def library(root: Path) -> Path:
    return below(music_root(root), "Library")


def staging(root: Path) -> Path:
    return below(inbox(root), ".incoming")


def setup(root: Path) -> None:
    for folder in (staging(root), library(root), root / "beets", root / "covers"):
        folder.mkdir(parents=True, exist_ok=True)


def component(value: str, length: int) -> str:
    """Sanitize a single Windows path component, including reserved device names."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip()[:length].strip(". ")
    if not value or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?", value):
        return "_" + value
    return value


def organized_name(
    artist: str, album: str | None, track: int | None, title: str, digest: str, suffix: str
) -> str:
    position = f"{track:02d} " if track else ""
    filename = f"{position}{component(title, 55)} [{digest[:12]}]{suffix}"
    return (Path(component(artist, 42)) / component(album or "_Singles", 46) / filename).as_posix()


def local_cover(root: Path, digest: str) -> Path:
    return below(root, f"covers/{digest}.jpg")
