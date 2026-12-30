"""Resolve public MusicBrainz metadata without uploading audio or fingerprints."""

import re
from math import isfinite
from threading import Lock
from time import sleep
from uuid import UUID

import httpx2 as httpx
from pydantic import ConfigDict, Field, ValidationError

from .models import Problem, Record, Song
from .network import retry_read
from .storage import normalized

_USER_AGENT = "VideoEditor/0.1.0 (personal local music tagger)"
_RATE = Lock()
_LIMIT = 4 * 1024 * 1024
_TOLERANCE_MS = 2000


class Match(Record):
    artist: str
    title: str
    album: str | None
    album_artist: str | None
    recording_id: str
    release_id: str | None
    genres: tuple[str, ...]
    date: str | None
    track: int | None


class _Entity(Record):
    # Join phrases carry significant leading and trailing spaces.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=False)


class _Credit(_Entity):
    name: str
    joinphrase: str = ""


class _Track(_Entity):
    position: int


class _Medium(_Entity):
    tracks: tuple[_Track, ...] = ()


class _Release(_Entity):
    id: UUID
    title: str
    status: str | None = None
    date: str | None = None
    credits: tuple[_Credit, ...] = Field(alias="artist-credit", default=())
    media: tuple[_Medium, ...] = ()


class _Genre(_Entity):
    name: str
    count: int


class _Recording(_Entity):
    id: UUID
    title: str
    length: int | None = None
    video: bool | None = None
    credits: tuple[_Credit, ...] = Field(alias="artist-credit")
    releases: tuple[_Release, ...] = ()
    genres: tuple[_Genre, ...] = ()
    first_date: str | None = Field(alias="first-release-date", default=None)


class _Search(_Entity):
    count: int
    recordings: tuple[_Recording, ...]


def _get(url: httpx.URL, mime: str) -> bytes | httpx.URL | None:
    """Pace every request, including a redirected hop or a retried read, across workers."""
    headers = {"User-Agent": _USER_AGENT, "Accept": mime}
    endpoint = url.host

    def send() -> bytes | httpx.URL | None:
        with _RATE:
            sleep(2.05 if endpoint == "musicbrainz.org" else 1.05)
            with httpx.stream(
                "GET", url, headers=headers, timeout=12, follow_redirects=False
            ) as response:
                if response.has_redirect_location:
                    return url.join(response.headers["location"])
                if response.status_code == 404 and url.path != "/ws/2/recording":
                    return None
                if response.status_code in (429, 503):
                    hint = response.headers.get("retry-after", "")
                    sleep(min(int(hint), 60) if hint.isdecimal() else 4)
                response.raise_for_status()
                kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if response.status_code != 200 or kind != mime:
                    raise Problem(
                        f"Expected {mime} from {endpoint}, got HTTP {response.status_code} ({kind})."
                    )
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > _LIMIT:
                        raise Problem(f"{endpoint} response exceeds 4 MiB.")
                    data.extend(chunk)
                return bytes(data)

    try:
        return retry_read(send, endpoint)
    except httpx.HTTPStatusError as exc:
        raise Problem(
            f"{endpoint} returned HTTP {exc.response.status_code}. Retry the lookup later."
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise Problem(f"{endpoint} lookup failed ({type(exc).__name__}). Retry later.") from None


def _lookup[T: _Entity](path: str, params: dict[str, str], schema: type[T]) -> T | None:
    url = httpx.URL(f"https://musicbrainz.org/ws/2/{path}", params={**params, "fmt": "json"})
    data = _get(url, "application/json")
    if data is None:
        return None
    if isinstance(data, httpx.URL):
        raise Problem("Unexpected MusicBrainz redirect.")
    try:
        return schema.model_validate_json(data)
    except ValidationError:
        raise Problem(f"MusicBrainz returned invalid {path} metadata.") from None


def _mbid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise Problem("Invalid MusicBrainz identifier. Check the embedded MBID.") from None


def _label(value: str) -> bool:
    """Reject placeholders, paths, URLs and control characters before sending tags."""
    return (
        0 < len(value) <= 400
        and value.isprintable()
        and any(char.isalnum() for char in value)
        and normalized(value)
        not in {"unknown", "unknown artist", "[unknown]", "n/a", "various artists"}
        and not re.search(r"\\|@|(^|[.:~/])/|/.*[/.]", value)
    )


def _credit(credits: tuple[_Credit, ...]) -> str:
    return "".join(item.name + item.joinphrase for item in credits).strip()


def _editions(
    item: _Recording, release_date: str | None, album: str | None, release: UUID | None
) -> tuple[_Release, ...]:
    """Check local dates only against release dates, never send them in a query."""
    date = release_date or ""
    dated = re.fullmatch(r"\d{4}(?:-\d\d(?:-\d\d)?)?", date)
    return tuple(
        edition
        for edition in item.releases
        if (not album or normalized(edition.title) == normalized(album))
        and (edition.id == release if release else edition.status == "Official")
        and (release or not dated or (edition.date or "").startswith(date))
    )


def _audio(item: _Recording, length: int) -> bool:
    return not item.video and item.length is not None and abs(item.length - length) <= _TOLERANCE_MS


def _same(song: Song, artist: str, title: str) -> bool:
    return normalized(title) == normalized(song.title) and normalized(artist) == normalized(
        song.artist or ""
    )


def _search(song: Song, length: int, album: str | None, release: UUID | None) -> UUID | None:
    def quoted(text: str) -> str:
        return '"' + text.replace('"', '\\"') + '"'

    query = (
        f"recording:{quoted(song.title)} AND artist:{quoted(song.artist or '')}"
        f" AND dur:[{max(0, length - _TOLERANCE_MS)} TO {length + _TOLERANCE_MS}]"
    )
    if album:
        query += f" AND release:{quoted(album)}"
    if release:
        query += f" AND reid:{release}"
    result = _lookup("recording", {"query": query, "limit": "25"}, _Search)
    if not result or result.count != len(result.recordings):
        return None
    ids = {
        item.id
        for item in result.recordings
        if _audio(item, length)
        and _same(song, _credit(item.credits), item.title)
        and _editions(item, song.release_date, album, release)
    }
    return _only(ids)


def _only[T](values: set[T]) -> T | None:
    return next(iter(values)) if len(values) == 1 else None


def resolve(
    song: Song, album: str | None, recording_id: str | None, release_id: str | None
) -> Match | None:
    """Require exact credits and title, a measured length, and one verified recording."""
    if not song.artist or not song.duration or not _label(song.artist) or not _label(song.title):
        return None
    if album is not None and not _label(album):
        return None
    length = round(song.duration * 1000)
    release = _mbid(release_id) if release_id else None
    key = _mbid(recording_id) if recording_id else _search(song, length, album, release)
    if key is None:
        return None
    result = _verified(key, length, song.release_date, album, release)
    return result if result and _same(song, result.artist, result.title) else None


def identify(recording_id: str, duration: float, release_id: str | None) -> Match | None:
    """Look up an embedded recording ID without sending filenames or untrusted text."""
    if duration <= 0 or not isfinite(duration * 1000):
        return None
    release = _mbid(release_id) if release_id else None
    return _verified(_mbid(recording_id), round(duration * 1000), None, None, release)


def _verified(
    key: UUID, length: int, date: str | None, album: str | None, release: UUID | None
) -> Match | None:
    params = {"inc": "artists artist-credits releases media genres"}
    item = _lookup(f"recording/{key}", params, _Recording)
    if not item or item.id != key or not _audio(item, length):
        return None
    artist = _credit(item.credits)
    if not artist or not item.title.strip():
        return None
    editions = _editions(item, date, album, release)
    if not editions and (album or release):
        return None
    # MusicBrainz limits linked entities to 25. A partial list cannot prove a unique edition.
    if len(item.releases) >= 25 and not release:
        editions = ()
    edition = editions[0] if len(editions) == 1 else None
    name = _only({entry.title for entry in editions})
    if not name:
        editions = ()
    genres = sorted(item.genres, key=lambda genre: -genre.count)
    return Match(
        artist=artist,
        title=item.title,
        album=name,
        album_artist=_only({_credit(entry.credits) for entry in editions}) or None,
        recording_id=str(key),
        release_id=str(edition.id) if edition else None,
        genres=tuple(genre.name for genre in genres if genre.count > 0),
        date=(edition.date if edition else None) or item.first_date or None,
        track=_only(
            {
                track.position
                for entry in editions
                for medium in entry.media
                for track in medium.tracks
            }
        ),
    )


def cover(release_id: str) -> bytes | None:
    """Request a 500 px front JPEG for a resolved edition, never a guessed release group."""
    key = _mbid(release_id)
    url = httpx.URL(f"https://coverartarchive.org/release/{key}/front-500")
    for _ in range(5):
        data = _get(url, "image/jpeg")
        if data is None:
            return None
        if isinstance(data, bytes):
            if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
                raise Problem("Cover Art Archive returned an invalid or incomplete JPEG.")
            return data
        if (
            data.scheme != "https"
            or data.port not in (None, 443)
            or data.userinfo
            or not (data.host == "archive.org" or data.host.endswith(".archive.org"))
            or f"/mbid-{key}/" not in data.path
        ):
            raise Problem("Unexpected Cover Art Archive redirect for this edition.")
        url = data
    raise Problem("Too many Cover Art Archive redirects.")
