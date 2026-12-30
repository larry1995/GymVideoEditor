"""Provider responses are evidence of a listing only. Preview media URLs are never imported."""

import os
import re
from collections.abc import Callable
from functools import partial
from typing import NamedTuple
from urllib.parse import quote, urlencode

from pydantic import BaseModel, Field, HttpUrl

from . import releases
from .models import Entry, Listing, Problem, Song, Source
from .network import fetch, request


class Feed(NamedTuple):
    info: Source
    read: Callable[[], list[Entry]] | None


class AppleGenre(BaseModel):
    genreId: str
    name: str


class AppleTrack(BaseModel):
    name: str
    artistName: str
    url: HttpUrl
    genres: list[AppleGenre]
    releaseDate: str | None = None
    artworkUrl100: HttpUrl | None = None


class AppleSongs(BaseModel):
    updated: str
    results: list[AppleTrack]


class AppleResponse(BaseModel):
    feed: AppleSongs


class ITunesLabel(BaseModel):
    label: str


class ITunesItem(BaseModel):
    title: ITunesLabel = Field(alias="im:name")
    artist: ITunesLabel = Field(alias="im:artist")
    release: ITunesLabel | None = Field(alias="im:releaseDate", default=None)
    images: list[ITunesLabel] = Field(alias="im:image")
    category: dict[str, dict[str, str]]
    id: ITunesLabel


class ITunesList(BaseModel):
    updated: ITunesLabel
    entry: list[ITunesItem]


class ITunesResponse(BaseModel):
    feed: ITunesList


class StoreSong(BaseModel):
    trackName: str
    artistName: str
    primaryGenreName: str
    trackViewUrl: HttpUrl
    trackTimeMillis: int | None = None
    releaseDate: str | None = None


class SearchResults(BaseModel):
    results: list[StoreSong]


def style_search(url: str, keyword: str) -> list[Entry]:
    """Search is not a chart. Only include named versions and retain Apple's original genre."""
    results = SearchResults.model_validate_json(fetch(url))
    return [
        Entry(
            song=Song(
                title=track.trackName,
                artist=track.artistName,
                genres=(track.primaryGenreName,),
                duration=track.trackTimeMillis / 1000 if track.trackTimeMillis else None,
                release_date=track.releaseDate[:10] if track.releaseDate else None,
            ),
            listing=Listing(platform="iTunes US", url=track.trackViewUrl),
        )
        for track in results.results
        if re.search(rf"\b{keyword}\b", track.trackName, re.I)
    ]


def apple_chart(url: str, country: str) -> list[Entry]:
    feed = AppleResponse.model_validate_json(fetch(url)).feed
    # Keep localized classifications where Apple has a more specific genre than our filters.
    return [
        Entry(
            song=Song(
                title=item.name,
                artist=item.artistName,
                release_date=item.releaseDate,
                artwork=item.artworkUrl100,
                genres=tuple(g.name for g in item.genres if g.genreId != "34"),
            ),
            listing=Listing(
                platform=f"Apple Music {country.upper()}",
                url=item.url,
                rank=index,
                as_of=feed.updated,
            ),
        )
        for index, item in enumerate(feed.results, 1)
    ]


def itunes_chart(url: str) -> list[Entry]:
    feed = ITunesResponse.model_validate_json(fetch(url)).feed
    return [
        Entry(
            song=Song(
                title=item.title.label,
                artist=item.artist.label,
                release_date=item.release.label[:10] if item.release else None,
                genres=(item.category["attributes"]["label"],),
                artwork=HttpUrl(item.images[-1].label) if item.images else None,
            ),
            listing=Listing(
                platform="iTunes US",
                url=HttpUrl(item.id.label),
                rank=index,
                as_of=feed.updated.label,
            ),
        )
        for index, item in enumerate(feed.entry, 1)
    ]


def shazam_entries(raw: bytes, url: HttpUrl | None) -> list[Entry]:
    rows = raw.decode("utf-8-sig").strip().splitlines()
    if len(rows) < 3 or rows[1] != "Rank,Artist,Title":
        raise Problem("Unexpected Shazam CSV header. Expected Rank,Artist,Title.")
    # Shazam's downloadable CSV uses unescaped quotes inside some titles.
    entries: list[Entry] = []
    for line in rows[2:]:
        parsed = re.fullmatch(r'(\d+),"(.*?)","(.*)"', line)
        if not parsed:
            raise Problem("Unexpected Shazam row. Check the CSV format.")
        rank, artist, title = parsed.groups()
        entries.append(
            Entry(
                song=Song(title=title.replace('""', '"'), artist=artist.replace('""', '"')),
                listing=Listing(
                    platform="Shazam", url=url, rank=int(rank), as_of=rows[0].strip('"')
                ),
            )
        )
    return entries


def shazam_chart(chart: str) -> list[Entry]:
    raw = fetch(f"https://www.shazam.com/services/charts/csv/{chart}/world")
    return shazam_entries(raw, HttpUrl(f"https://www.shazam.com/charts/{chart}/world"))


class Artwork(BaseModel):
    url: str


class MusicAttributes(BaseModel):
    name: str
    artistName: str
    genreNames: list[str]
    url: HttpUrl
    releaseDate: str | None = None
    durationInMillis: int | None = None
    artwork: Artwork | None = None


class MusicItem(BaseModel):
    type: str
    attributes: MusicAttributes | None = None


class MusicPage(BaseModel):
    data: list[MusicItem]
    next: str | None = None


def playlist(identifier: str) -> list[Entry]:
    base = "https://api.music.apple.com"
    path = f"/v1/catalog/us/playlists/{identifier}/tracks"
    link: str | None = path
    items: list[Entry] = []
    seen: set[str] = set()
    while link:
        if link in seen or link.split("?")[0] != path:
            raise Problem("Unexpected playlist pagination. Check the provider format.")
        seen.add(link)
        raw = request(
            "GET", base + link, {"Authorization": "Bearer " + os.environ["APPLE_MUSIC_TOKEN"]}, None
        )
        page = MusicPage.model_validate_json(raw)
        for item in page.data:
            attr = item.attributes
            if item.type != "songs" or not attr:
                continue
            cover = (
                attr.artwork.url.replace("{w}", "100").replace("{h}", "100")
                if attr.artwork
                else None
            )
            song = Song(
                title=attr.name,
                artist=attr.artistName,
                genres=tuple(attr.genreNames),
                duration=attr.durationInMillis / 1000 if attr.durationInMillis else None,
                release_date=attr.releaseDate,
                artwork=HttpUrl(cover) if cover else None,
            )
            # A playlist order is not a popularity rank.
            items.append(Entry(song=song, listing=Listing(platform="Apple Music US", url=attr.url)))
        link = page.next
    return items


class TikTokAccess(BaseModel):
    access_token: str


class TikTokSong(BaseModel):
    rank_position: int
    commercial_music_name: str
    artist: str
    duration: int
    genres: list[str]


class TikTokData(BaseModel):
    list: tuple[TikTokSong, ...]


class TikTokResponse(BaseModel):
    data: TikTokData


TIKTOK_URL = "https://ads.tiktok.com/creative/creativeCenter/trends"


def tiktok_chart() -> list[Entry]:
    form = urlencode(
        {
            "grant_type": "client_credentials",
            "client_key": os.environ["TIKTOK_CLIENT_KEY"],
            "client_secret": os.environ["TIKTOK_CLIENT_SECRET"],
        }
    )
    raw = request(
        "POST",
        "https://open.tiktokapis.com/v2/oauth/token/",
        {"Content-Type": "application/x-www-form-urlencoded"},
        form.encode(),
    )
    token = TikTokAccess.model_validate_json(raw).access_token
    endpoint = "https://open.tiktokapis.com/v2/discovery/cml/trending_list/?country_code=US&date_range=7DAY"
    data = request("GET", endpoint, {"Authorization": "Bearer " + token}, None)
    return [
        Entry(
            song=Song(
                title=row.commercial_music_name,
                artist=row.artist,
                duration=row.duration,
                genres=tuple(g.replace("_", " ") for g in row.genres),
            ),
            listing=Listing(platform="TikTok CML", rank=row.rank_position, url=HttpUrl(TIKTOK_URL)),
        )
        for row in TikTokResponse.model_validate_json(data).data.list
    ]


class VideoSnippet(BaseModel):
    title: str
    channelTitle: str


class YoutubeItem(BaseModel):
    id: str
    snippet: VideoSnippet


class YoutubeChart(BaseModel):
    items: list[YoutubeItem]


def youtube_chart() -> list[Entry]:
    url = (
        "https://www.googleapis.com/youtube/v3/videos?part=snippet&chart=mostPopular"
        "&regionCode=US&videoCategoryId=10&maxResults=50"
    )
    raw = request("GET", url, {"X-Goog-Api-Key": os.environ["YOUTUBE_API_KEY"]}, None)
    # Video titles and upload channels are not verified song credits.
    return [
        Entry(
            song=Song(title=item.snippet.title),
            listing=Listing(
                platform="YouTube Music videos",
                rank=index,
                url=HttpUrl(f"https://www.youtube.com/watch?v={quote(item.id)}"),
            ),
        )
        for index, item in enumerate(YoutubeChart.model_validate_json(raw).items, 1)
    ]


class BillboardDetail(BaseModel):
    title: str
    display_artist_name: str
    release_date: str | None = None


class BillboardRank(BaseModel):
    id: str
    rank: int


class BillboardChart(BaseModel):
    chart_name: str
    chart_owner: str
    entity_type: str
    location: str
    chart_week: str
    ranking: list[BillboardRank]


BILLBOARD_URL = "https://www.billboard.com/charts/hot-100/"


def billboard_chart() -> list[Entry]:
    headers = {
        "x-api-key": os.environ["LUMINATE_API_KEY"],
        "authorization": os.environ["LUMINATE_AUTHORIZATION"],
    }
    chart_id = quote(os.environ["LUMINATE_HOT100_ID"], safe="")
    api = "https://api.luminatedata.com"
    chart = BillboardChart.model_validate_json(
        request("GET", f"{api}/charts/{chart_id}", headers, None)
    )
    if (
        chart.chart_owner.lower() != "billboard"
        or chart.entity_type != "SONG"
        or chart.location != "US"
        or not re.fullmatch(r"(?:the )?(?:billboard )?hot 100", chart.chart_name, re.I)
    ):
        raise Problem("Configured Luminate chart is not the US Hot 100.")
    entries: list[Entry] = []
    for item in chart.ranking:
        url = f"{api}/songs/{quote(item.id, safe='')}?id_type=luminate"
        detail = BillboardDetail.model_validate_json(request("GET", url, headers, None))
        entries.append(
            Entry(
                song=Song(
                    title=detail.title,
                    artist=detail.display_artist_name,
                    release_date=detail.release_date,
                ),
                listing=Listing(
                    platform="Billboard",
                    rank=item.rank,
                    url=HttpUrl(BILLBOARD_URL),
                    as_of=chart.chart_week,
                ),
            )
        )
    return entries


PLAYLISTS = {
    "viral-workout": ("Viral Workout", "pl.ee26872314e349ddaa91050dadbbaaff"),
    "hip-hop-workout": ("Hip-Hop Workout", "pl.4c62f568a0d64293a9c362037175c09b"),
    "gym-workout-phonk": ("Gym Workout Phonk · DashGo", "pl.b1a6d674cc0f4997a66006646248b37b"),
    "hard-dance": ("Hard Dance", "pl.8baf6b90826b4e438e71fc55caed92ac"),
}
ITUNES_GENRES = {
    "50": "Fitness & Workout",
    "18": "Hip-Hop/Rap",
    "17": "Dance",
    "21": "Rock",
    "1253": "Mandopop",
    "1251": "Cantopop",
    "15": "R&B/Soul",
    "16": "Soundtrack",
}


def feeds() -> list[Feed]:
    """Evaluate credential availability when starting the service. No sign-in by default."""
    sources: list[Feed] = []

    def register(
        key: str,
        label: str,
        url: str,
        interval: int | None,
        note: str,
        required: tuple[str, ...],
        read: Callable[[], list[Entry]] | None,
    ) -> Feed:
        return Feed(
            Source(
                id=key,
                label=label,
                url=HttpUrl(url),
                interval_hours=interval,
                note=note,
                enabled=read is not None and all(os.environ.get(key) for key in required),
            ),
            read,
        )

    for country in ("us", "cn", "jp", "kr"):
        url = f"https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/100/songs.json"
        sources.append(
            register(
                f"apple-{country}",
                f"Apple Music · {country.upper()}",
                url,
                24,
                "Most played songs by storefront. Provided by Apple.",
                (),
                partial(apple_chart, url, country),
            )
        )
    for chart, label in (("viral", "Global Viral"), ("top-200", "Global Top 200")):
        sources.append(
            register(
                f"shazam-{chart}",
                f"Shazam · {label}",
                f"https://www.shazam.com/charts/{chart}/world",
                24,
                "Seven-day global chart. Viral reflects growth on screens and social media, across platforms.",
                (),
                partial(shazam_chart, chart),
            )
        )
    for genre, label in ITUNES_GENRES.items():
        url = f"https://itunes.apple.com/us/rss/topsongs/limit=50/genre={genre}/json"
        sources.append(
            register(
                f"itunes-{genre}",
                f"iTunes · {label}",
                url,
                24,
                "US store genre chart. Provided by Apple.",
                (),
                partial(itunes_chart, url),
            )
        )
    for keyword in ("phonk", "hardstyle"):
        url = f"https://itunes.apple.com/search?term={keyword}&country=us&media=music&entity=song&limit=50"
        sources.append(
            register(
                f"style-{keyword}",
                f"iTunes · {keyword.title()} versions",
                url,
                168,
                "Unranked search results with the style in the song title. Provided by Apple.",
                (),
                partial(style_search, url, keyword),
            )
        )
    for slug, (name, playlist_id) in PLAYLISTS.items():
        sources.append(
            register(
                slug,
                f"Apple Music · {name}",
                f"https://music.apple.com/us/playlist/{slug}/{playlist_id}",
                168,
                "Playlist membership only. Requires APPLE_MUSIC_TOKEN (developer token).",
                ("APPLE_MUSIC_TOKEN",),
                partial(playlist, playlist_id),
            )
        )
    return [
        *sources,
        register(
            "elektronomia",
            "Elektronomia · Artist releases",
            releases.ELEKTRONOMIA + "releases",
            168,
            "Selected dance singles with full MP3 downloads and artist credits.",
            (),
            partial(releases.entries, "elektronomia", "Elektronomia"),
        ),
        register(
            "gmx-phonk",
            "GMXMusic · Phonk",
            releases.GMX,
            168,
            "Selected artist releases with a public MP3 link and CC BY 4.0 credit.",
            (),
            partial(releases.entries, "gmx-phonk", "GMXMusic"),
        ),
        register(
            "thefatrat",
            "TheFatRat · Artist downloads",
            releases.FATRAT,
            168,
            "Selected MP3 and WAV releases from the artist. Check credit and usage terms per track.",
            (),
            partial(releases.entries, "thefatrat", "TheFatRat"),
        ),
        register(
            "the-slip",
            "Nine Inch Nails · The Slip",
            releases.SLIP,
            168,
            "Selected MP3 and original FLAC tracks from Internet Archive under CC BY-NC-SA 3.0 US.",
            (),
            partial(releases.entries, "the-slip", "Internet Archive"),
        ),
        register(
            "wired",
            "Creative Commons · The WIRED CD",
            releases.WIRED,
            168,
            "Full songs under sampling licenses. Check permission for video use.",
            (),
            partial(releases.entries, "wired", "Creative Commons"),
        ),
        register(
            "audius",
            "Audius · Trending",
            "https://audius.co/trending",
            None,
            "Use the artist's download option on Audius when enabled, then import your file. API caching is session-only.",
            (),
            None,
        ),
        register(
            "ncs",
            "NCS · Music",
            "https://ncs.io/music",
            None,
            "Download on NCS and import the file here. Check the release's usage policy and copy its credit.",
            (),
            None,
        ),
        register(
            "tiktok-cml",
            "TikTok · Commercial Music Library",
            TIKTOK_URL,
            24,
            "US 7-day CML only. Requires TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET with discovery.cml.read approval.",
            ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"),
            tiktok_chart,
        ),
        register(
            "youtube",
            "YouTube · Trending Music videos",
            "https://charts.youtube.com/",
            24,
            "US mostPopular music videos, separate from Top Songs on Shorts. Requires YOUTUBE_API_KEY.",
            ("YOUTUBE_API_KEY",),
            youtube_chart,
        ),
        register(
            "billboard",
            "Billboard · Hot 100",
            BILLBOARD_URL,
            168,
            "Licensed Luminate access. Set LUMINATE_API_KEY, LUMINATE_AUTHORIZATION and LUMINATE_HOT100_ID. Up to 101 calls per refresh.",
            ("LUMINATE_API_KEY", "LUMINATE_AUTHORIZATION", "LUMINATE_HOT100_ID"),
            billboard_chart,
        ),
        register(
            "spotify",
            "Spotify Charts",
            "https://charts.spotify.com/",
            None,
            "Import your chart CSV. No supported public Spotify Charts API verified.",
            (),
            None,
        ),
        register(
            "instagram",
            "Instagram Reels",
            "https://about.fb.com/news/2023/04/instagram-reels-trending-audio-and-gifts-updates/",
            None,
            "Find trending audio in Instagram and add a song or CSV here.",
            (),
            None,
        ),
    ]
