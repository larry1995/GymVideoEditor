"""Reviewed artist releases. The catalog never supplies a network destination."""

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pydantic import BaseModel, Field, HttpUrl, StringConstraints, TypeAdapter

from .models import Credit, Entry, Listing, MusicSource, Problem, Record, Song
from .network import fetch
from .shared import Digest
from .storage import song_key

FATRAT = "https://www.thefatrat.com/downloads"
ELEKTRONOMIA = "https://elektronomia.com/"
SLIP = "https://archive.org/details/nine_inch_nails_the_slip"
WIRED = "https://creativecommons.org/extras/wired/"
GMX = "https://gmxmusic.com/tracks/"
BY_LICENSE = "https://creativecommons.org/licenses/by/4.0/"
SLIP_LICENSE = "https://creativecommons.org/licenses/by-nc-sa/3.0/us/"
MIRROR = "https://mirrors.creativecommons.org/ccmixter/contrib/Wired/"
ARTIST_PAGE = "https://www.thefatrat.com/release/"
type Collection = Literal["thefatrat", "the-slip", "wired", "gmx-phonk", "elektronomia"]


class LosslessEdition(Record):
    format: Literal["WAV", "FLAC"]
    size_bytes: int = Field(gt=0, le=100 * 1024 * 1024)
    sha256: Digest


class Release(Record):
    song: Song
    source: Collection
    asset: str
    sha256: Digest
    lossless: LosslessEdition | None = None
    video: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{11}$")] | None = None
    license: Literal["nc-sampling+", "sampling+"] | None = None
    credit_title: str | None = None


RELEASES = TypeAdapter(tuple[Release, ...]).validate_json(
    Path(__file__).with_name("releases.json").read_bytes()
)
BY_ID = {song_key(release.song): release for release in RELEASES}


def origin(release: Release) -> MusicSource:
    song = release.song
    credit = f"{song.artist} - {song.title}"
    if release.source == "elektronomia":
        if not release.credit_title or not release.video:
            raise Problem(f"Missing publisher credit for {credit}.")
        page = ELEKTRONOMIA + release.asset
        return MusicSource(
            url=HttpUrl(page),
            terms=HttpUrl(ELEKTRONOMIA + "usage"),
            notice="The artist allows YouTube and livestream use with the complete credit in the description. Check other uses separately.",
            credit=f"Music: {release.credit_title}\nWatch: https://youtu.be/{release.video}\nStream & Download: {page}",
        )
    if release.source == "gmx-phonk":
        page = f"{GMX}{release.asset}.html"
        return MusicSource(
            url=HttpUrl(page),
            terms=HttpUrl(BY_LICENSE),
            notice="CC BY 4.0. Include the artist credit, source, license and any changes in your description.",
            credit=(
                f"Music: {credit}\nhttps://music.apple.com/us/artist/emin-nilsen/1045884538\n"
                "Free to use with credit via GMXMusic: https://www.youtube.com/@gmxmusicofficial\n"
                f"{page}\nExcerpt synchronized to video · CC BY 4.0 · {BY_LICENSE}"
            ),
        )
    if release.source == "thefatrat":
        if not release.video:
            raise Problem(f"Missing artist attribution link for {credit}.")
        return MusicSource(
            url=HttpUrl(ARTIST_PAGE + release.asset),
            terms=HttpUrl("https://www.thefatrat.com/terms-and-conditions"),
            notice="The artist requires credit in the YouTube description. The master terms cover specific YouTube uses. Check composition rights and other platforms separately.",
            credit=f"Music: {credit}\nhttps://www.youtube.com/watch?v={release.video}",
        )
    if release.source == "the-slip":
        return MusicSource(
            url=HttpUrl(SLIP),
            terms=HttpUrl(SLIP_LICENSE),
            notice="CC BY-NC-SA 3.0 US. Noncommercial only. Credit the artist, state changes and share adaptations under the same license.",
            credit=f"{credit} (The Slip) · {SLIP}\nExcerpt synchronized to video · CC BY-NC-SA 3.0 US · {SLIP_LICENSE}",
        )
    if not release.license:
        raise Problem(f"Missing sampling terms for {credit}.")
    terms = f"https://creativecommons.org/licenses/{release.license}/1.0/"
    name = "NonCommercial Sampling Plus" if release.license == "nc-sampling+" else "Sampling Plus"
    return MusicSource(
        url=HttpUrl(WIRED),
        terms=HttpUrl(terms),
        notice=f"CC {name} 1.0. Personal downloads are allowed. Adapting the recording requires highly transformative sampling. Obtain separate permission for ordinary background music.",
        credit=f"{credit} · The WIRED CD · {WIRED}\nCC {name} 1.0 · {terms}",
    )


def offer(key: str, sources: tuple[Credit, ...]) -> MusicSource | None:
    release = BY_ID.get(key)
    if release and any(s.source == release.source for s in sources):
        return origin(release)
    return None


class PublicLinks(HTMLParser):
    """Read only public links on the release pages, never embedded audio players."""

    def __init__(self) -> None:
        super().__init__()
        self.links: set[tuple[str, str]] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            fields = dict(attrs)
            label = fields.get("aria-label") or ""
            if "download" in fields and "song-dl" in (fields.get("class") or "").split():
                label = "Download MP3"
            self.links.add((fields.get("href") or "", label))


def links(url: str) -> frozenset[tuple[str, str]]:
    parser = PublicLinks()
    parser.feed(fetch(url).decode("utf-8"))
    parser.close()
    return frozenset(parser.links)


class ArchiveFile(BaseModel):
    name: str
    source: str | None = None
    format: str | None = None
    size: str | int | None = None


class ArchiveInfo(BaseModel):
    identifier: str
    creator: str
    licenseurl: str
    restricted: bool = Field(alias="access-restricted-item", default=False)


class Archive(BaseModel):
    metadata: ArchiveInfo
    files: list[ArchiveFile]


def slip_files() -> tuple[ArchiveFile, ...]:
    album = Archive.model_validate_json(
        fetch("https://archive.org/metadata/nine_inch_nails_the_slip")
    )
    info = album.metadata
    if (
        info.restricted
        or info.identifier != "nine_inch_nails_the_slip"
        or info.creator != "Nine Inch Nails"
        or info.licenseurl.replace("http://", "https://") != SLIP_LICENSE
    ):
        raise Problem("The Slip metadata or permission has changed. Check the release page.")
    return tuple(album.files)


def wired_files() -> frozenset[str]:
    return frozenset(
        unquote(url.split("/")[-1])
        for url, _ in links(WIRED)
        if url.replace("http://", "https://").startswith(MIRROR)
    )


def artist_releases() -> frozenset[str]:
    return frozenset(
        url.removeprefix(ARTIST_PAGE) for url, _ in links(FATRAT) if url.startswith(ARTIST_PAGE)
    )


def available(source: Collection) -> frozenset[str]:
    if source == "elektronomia":
        return frozenset(
            url.removeprefix(ELEKTRONOMIA)
            for url, _ in links(ELEKTRONOMIA + "releases")
            if url.startswith(ELEKTRONOMIA)
        )
    if source == "gmx-phonk":
        return frozenset(
            url.removeprefix("../tracks/").removesuffix(".html")
            for url, _ in links(GMX)
            if url.startswith("../tracks/") and url.endswith(".html")
        )
    if source == "thefatrat":
        return artist_releases()
    if source == "the-slip":
        return frozenset(item.name for item in slip_files())
    return wired_files()


def entries(source: Collection, platform: str) -> list[Entry]:
    """Keep the original chart ranks separate from these unranked, reviewed recordings."""
    assets = available(source)
    return [
        Entry(song=release.song, listing=Listing(platform=platform, url=origin(release).url))
        for release in RELEASES
        if release.source == source and release.asset in assets
    ]


def audio_url(release: Release) -> str:
    if release.asset not in available(release.source):
        raise Problem(f"The publisher no longer lists {release.song.title} for download.")
    if release.source == "the-slip":
        return "https://archive.org/download/nine_inch_nails_the_slip/" + quote(
            release.asset, safe=""
        )
    if release.source == "wired":
        return MIRROR + quote(release.asset, safe="()',")
    if release.source == "elektronomia":
        page = ELEKTRONOMIA + release.asset
        candidates = [u for u, label in links(page) if label == "Download MP3"]
        if len(candidates) == 1:
            url = urlsplit(candidates[0])
            if (
                url.scheme == "https"
                and url.netloc == "www.dropbox.com"
                and re.fullmatch(r"/scl/fi/[\w-]+/[\w.%-]+\.mp3", url.path)
                and parse_qs(url.query).get("dl") == ["1"]
            ):
                return candidates[0]
        raise Problem(f"The publisher's full MP3 download is unavailable at {page}.")
    if release.source == "gmx-phonk":
        hrefs = {href for href, _ in links(str(origin(release).url))}
        if BY_LICENSE not in hrefs or f"../dl/{release.asset}.mp3" not in hrefs:
            raise Problem(
                f"GMXMusic no longer lists the reviewed CC BY download for {release.song.title}."
            )
        return f"https://gmxmusic.com/dl/{release.asset}.mp3"
    return artist_file(release.asset, "MP3")


def artist_file(asset: str, label: Literal["WAV", "MP3"]) -> str:
    urls = {
        url
        for url, name in links(ARTIST_PAGE + asset)
        if name == label
        and re.fullmatch(rf"https://static\.wixstatic\.com/mp3/[\w-]+\.{label.lower()}", url)
    }
    if len(urls) != 1:
        raise Problem(f"Expected one public {label} link on {ARTIST_PAGE}{asset}.")
    return next(iter(urls))


def lossless_url(release: Release, edition: LosslessEdition) -> str:
    """Recheck the artist's WAV link or the original, unrestricted Archive FLAC listing."""
    if (
        release.source == "thefatrat"
        and edition.format == "WAV"
        and release.asset in artist_releases()
    ):
        return artist_file(release.asset, "WAV")
    if release.source == "the-slip" and edition.format == "FLAC":
        name = Path(release.asset).with_suffix(".flac").name
        for item in slip_files():
            if (
                item.name == name
                and item.source == "original"
                and item.format == "Flac"
                and str(item.size) == str(edition.size_bytes)
            ):
                return "https://archive.org/download/nine_inch_nails_the_slip/" + quote(
                    name, safe=""
                )
    raise Problem(f"The reviewed {edition.format} is no longer listed at {origin(release).url}.")
