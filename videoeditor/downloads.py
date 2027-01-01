"""Stream a reviewed recording into the ordinary local music index without transcoding."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal, NamedTuple

import httpx2 as httpx

from . import shared
from .catalog import catalog, track_by_id
from .library import index_audio
from .media import InputFile, discard_upload, stage_audio
from .models import PublicProblem, Track
from .network import NetworkProblem, public_read, retry_read
from .pose import Progress
from .releases import BY_ID, LosslessEdition, Release, audio_url, lossless_url, origin
from .storage import verified_music_file

MAX_BYTES = 32 * 1024 * 1024
type AudioFormat = Literal["MP3", "WAV", "FLAC"]
MIME: dict[str, tuple[str, ...]] = {
    "MP3": ("audio/mpeg", "audio/mp3"),
    "M4A": ("audio/mp4",),
    "AAC": ("audio/aac",),
    "WAV": ("audio/wav", "audio/x-wav"),
    "FLAC": ("audio/flac", "audio/x-flac"),
}


class Asset(NamedTuple):
    url: str
    format: AudioFormat
    sha256: str
    limit: int


def chunks(response: httpx.Response, limit: int) -> Iterator[bytes]:
    total = 0
    for chunk in response.iter_bytes(chunk_size=256 * 1024):
        total += len(chunk)
        if total > limit:
            raise PublicProblem("Download exceeds the reviewed size. Check the release page.")
        yield chunk


def receive(root: Path, release: Release, asset: Asset) -> InputFile:
    """Use only the reviewed publisher's media host. Keep temporary links out of messages."""
    target = httpx.URL(asset.url)
    for hop in range(4):
        with public_read(target, 35) as response:
            if response.has_redirect_location:
                target = target.join(response.headers["location"])
                archive = release.source == "the-slip" and target.host.endswith(".archive.org")
                artist = (
                    release.source == "elektronomia"
                    and hop == 0
                    and target.host.endswith(".dl.dropboxusercontent.com")
                )
                if (
                    not (archive or artist)
                    or target.scheme != "https"
                    or target.port not in (443, None)
                    or target.userinfo
                ):
                    raise PublicProblem("Unexpected music redirect. Check the release page.")
                continue
            response.raise_for_status()
            kind = response.headers.get("content-type", "").partition(";")[0].lower()
            artist_binary = release.source == "elektronomia" and kind == "application/binary"
            if response.status_code != 200 or (
                kind not in MIME[asset.format] and not artist_binary
            ):
                raise PublicProblem(
                    f"Expected a complete {asset.format}. Check the publisher's release page."
                )
            name = release_name(release, asset.format)
            return stage_audio(root, name, chunks(response, asset.limit))
    raise PublicProblem("Too many music redirects. Check the release page.")


def release_name(release: Release, format_name: AudioFormat) -> str:
    return f"{release.song.artist} - {release.song.title}.{format_name.lower()}".replace("?", "")


def verified_asset(root: Path, release: Release, asset: Asset) -> InputFile:
    try:
        upload = retry_read(lambda: receive(root, release, asset), "GET")
    except httpx.HTTPStatusError as exc:
        raise PublicProblem(
            f"Music download returned HTTP {exc.response.status_code}. "
            "Retry later or check the release page."
        ) from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        raise PublicProblem(
            "Music download failed. Check the connection and retry the track."
        ) from None
    if upload.digest != asset.sha256:
        discard_upload(upload)
        raise PublicProblem(
            f"The {asset.format} differs from the reviewed recording. Check the release page."
        )
    return upload


def reviewed_url(resolve: Callable[[], str]) -> str:
    """Release-page checks can fail before the download starts. Keep provider text private."""
    try:
        return resolve()
    except NetworkProblem:
        raise PublicProblem(
            "Cannot reach the release page. Check the connection and retry."
        ) from None
    except ValueError:
        raise PublicProblem(
            "The reviewed download could not be verified. Check the release page or import permitted audio."
        ) from None


def verified_file(root: Path, release: Release) -> InputFile:
    url = reviewed_url(lambda: audio_url(release))
    return verified_asset(root, release, Asset(url, "MP3", release.sha256, MAX_BYTES))


def verified_lossless(root: Path, release: Release, edition: LosslessEdition) -> InputFile:
    url = reviewed_url(lambda: lossless_url(release, edition))
    asset = Asset(url, edition.format, edition.sha256, edition.size_bytes)
    return verified_asset(root, release, asset)


def checked_release(track: Track) -> Release:
    release = BY_ID.get(track.id)
    if track.blocked:
        raise PublicProblem("Unblock this song before downloading it.")
    if not release or not (track.download or track.origin):
        raise PublicProblem(
            "No full track download is available here. Import permitted audio or use a social export."
        )
    return release


def checked_lossless(root: Path, track: Track) -> tuple[Release, LosslessEdition]:
    release = checked_release(track)
    if not release.lossless or not track.lossless:
        raise PublicProblem("There is no verified lossless download for this recording.")
    if track.local and not track.lossless.local and not shared.enabled(root):
        raise PublicProblem("Enable the shared music library before upgrading an existing MP3.")
    return release, release.lossless


def lossless_path(root: Path, edition: LosslessEdition) -> Path:
    path = shared.below(root / "audio", f"{edition.sha256}.{edition.format.lower()}")
    if not verified_music_file(path, edition.sha256):
        raise PublicProblem(
            f"Missing or changed {edition.format}. Restore the verified lossless download."
        )
    return path


def download_lossless(root: Path, key: str, progress: Progress) -> list[str]:
    track = track_by_id(catalog(root), key)
    release, edition = checked_lossless(root, track)
    if track.lossless and track.lossless.local:
        return [key]
    progress(0.08, f"Checking the publisher’s {edition.format} download")
    upload = verified_lossless(root, release, edition)
    result = import_release(root, key, release, upload, progress)
    lossless_path(root, edition)
    return result


def download_track(root: Path, key: str, progress: Progress) -> list[str]:
    """Recheck availability inside the queue, including concurrent imports and blocks."""
    track = track_by_id(catalog(root), key)
    release = checked_release(track)
    if track.local:
        return [key]
    if not track.download:
        raise PublicProblem("Restore the original format or rescan your organized library.")
    progress(0.08, "Checking the publisher’s download page")
    return import_release(root, key, release, verified_file(root, release), progress)


def import_release(
    root: Path, key: str, release: Release, upload: InputFile, progress: Progress
) -> list[str]:
    try:
        progress(0.58, "Full track verified · analyzing rhythm and energy")
        result = index_audio(root, upload, release.song, origin(release))
        if result.id != key:
            raise PublicProblem(
                "This recording is already indexed with different tags. Check your local library."
            )
        return [result.id]
    finally:
        discard_upload(upload)
