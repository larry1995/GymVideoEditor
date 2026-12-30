"""Read-only delivery checks for the first page of the private Studio output album."""

import re
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import httpx2 as httpx
from dotenv import load_dotenv
from keyring.errors import KeyringError
from PIL import Image

from . import immich, network
from .models import PublicProblem
from .storage import editor_root


class Probe(NamedTuple):
    label: str
    resource: str
    validate: Callable[[httpx.Response], bool]
    headers: tuple[tuple[str, str], ...]


def range_available(response: httpx.Response) -> bool:
    """Do not download a whole video when a server ignores the byte range."""
    interval = re.fullmatch(r"bytes 0-1023/(\d+)", response.headers.get("Content-Range", ""))
    if response.status_code != 206 or not interval or int(interval[1]) < 1024:
        return False
    total = 0
    for chunk in response.iter_bytes(1024):
        total += len(chunk)
        if total > 1024:
            return False
    return total == 1024


def image_available(response: httpx.Response) -> bool:
    if response.status_code != 200 or not response.headers.get("Content-Type", "").startswith(
        "image/"
    ):
        return False
    data = BytesIO()
    for chunk in response.iter_bytes(65536):
        if data.tell() + len(chunk) > 16 * 1024 * 1024:
            return False
        data.write(chunk)
    data.seek(0)
    try:
        with Image.open(data) as image:
            if image.width * image.height > 4096 * 4096:
                return False
            image.verify()
        # JPEG verify() can succeed with missing scan lines. Decode the bounded image too.
        data.seek(0)
        with Image.open(data) as image:
            image.load()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        return False
    return True


def available(client: immich.Session, asset: UUID, probe: Probe) -> bool:
    def check() -> bool:
        headers = {**client.headers, **dict(probe.headers)}
        message = httpx.Request(
            "GET", f"{client.base}/assets/{asset}/{probe.resource}", headers=headers
        )
        with network.direct(message, 15) as response:
            if response.status_code == 404:
                return False
            response.raise_for_status()
            return probe.validate(response)

    with network.network_errors("Immich delivery check"):
        return network.retry_read(check, "GET")


def check_returns(root: Path) -> int:
    client = immich.connect(root)
    if client.base != immich.MANAGED_ADDRESS + "/api":
        raise PublicProblem("Check the Studio loopback URL before testing delivery.")
    albums = immich.checked_albums(root, client)
    page = immich.search(client, "", None, albums.edited)
    if not page.items:
        print("No available output videos on this page. There is no playback evidence.")
        return 2
    if page.next:
        print("Sampling only the first page of Gym_Edited.")
    headers = (("Range", "bytes=0-1023"),)
    streams = (
        Probe("Original ranges", "original?edited=false", range_available, headers),
        Probe("Playback ranges", "video/playback", range_available, headers),
    )
    covers = (
        Probe("Thumbnail images", "thumbnail?size=thumbnail", image_available, ()),
        Probe("Preview images", "thumbnail?size=preview", image_available, ()),
    )
    missing = set[Probe]()
    for probe in (*streams, *covers):
        count = sum(available(client, item.id, probe) for item in page.items)
        print(f"{probe.label}  {count}/{len(page.items)}")
        if count != len(page.items):
            missing.add(probe)
    if immich.checked_albums(root, client) != albums:
        raise PublicProblem("The private albums changed. Recheck delivery.")
    if missing.intersection(streams):
        print("Check the output videos in Immich before retrying a return. Retain local exports.")
    if missing.intersection(covers):
        print(
            "Check thumbnail processing in Immich. Missing covers alone do not require a new upload."
        )
    return 1 if missing else 0


def main() -> int:
    load_dotenv(Path(".env"))
    try:
        return check_returns(editor_root())
    except PublicProblem as error:
        raise SystemExit(str(error)) from None
    except (OSError, KeyringError, ValueError) as error:
        raise SystemExit(
            f"Delivery check failed ({type(error).__name__}). Check the saved Studio connection."
        ) from None


if __name__ == "__main__":
    raise SystemExit(main())
