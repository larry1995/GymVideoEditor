"""Immich account, album and metadata operations. Originals are read through the API."""

import hashlib
import json
import os
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import keyring
from pydantic import BaseModel, HttpUrl, SecretStr, StrictBool, TypeAdapter, ValidationError

from .models import Problem, PublicProblem, Record
from .network import request

RAW_ALBUM = "Gym_Raw"
EDITED_ALBUM = "Gym_Edited"
MANAGED_PORT = 2284
MANAGED_ADDRESS = f"http://127.0.0.1:{MANAGED_PORT}"
WIFI_FILE = (
    Path(__file__).resolve().parents[1] / "infrastructure" / "immich" / "studio" / "wifi.local"
)


class Item(BaseModel):
    id: UUID


class Member(BaseModel):
    user: Item
    role: str


class Album(Item):
    albumName: str
    shared: StrictBool
    assetCount: int
    hasSharedLink: StrictBool
    albumUsers: list[Member]


class Albums(Record):
    raw: UUID
    edited: UUID
    address: str


class Connection(Record):
    url: HttpUrl
    key: SecretStr


class Status(Record):
    configured: bool
    address: str | None
    environment: bool
    managed_address: str = MANAGED_ADDRESS
    error: str | None = None
    albums: Albums | None = None


class AlbumItem(BaseModel):
    id: UUID
    type: str
    originalFileName: str
    fileCreatedAt: str
    localDateTime: datetime | None = None
    duration: str | int | None
    isOffline: bool
    isTrashed: bool
    checksum: str
    fileModifiedAt: str


class Exif(BaseModel):
    model_config = {"extra": "allow"}
    make: str | None = None
    model: str | None = None


class Original(AlbumItem):
    """Preserve additional server metadata in the editor's separate SQLite database."""

    model_config = {"extra": "allow"}
    exifInfo: Exif | None = None


class AssetPage(BaseModel):
    items: list[AlbumItem]
    nextCursor: str | None = None
    nextPage: str | None = None


class Results(BaseModel):
    assets: AssetPage


class Videos(Record):
    items: list[AlbumItem]
    next: str | None


class ServerVersion(BaseModel):
    major: int
    minor: int


class Session(NamedTuple):
    base: str
    headers: dict[str, str]


def session(config: Connection) -> Session:
    url = config.url
    if url.username or url.password or url.query or url.fragment:
        raise PublicProblem("Enter the base Immich URL without credentials or query parameters.")
    base = str(url).rstrip("/").removesuffix("/api")
    api_key = config.key.get_secret_value().strip()
    if not api_key or not api_key.isascii() or not api_key.isprintable():
        raise PublicProblem("Provide a valid Immich API key.")
    return Session(base + "/api", {"x-api-key": api_key})


def connection_status(root: Path) -> Status:
    if os.getenv("IMMICH_URL") or os.getenv("IMMICH_API_KEY"):
        if not os.getenv("IMMICH_URL") or not os.getenv("IMMICH_API_KEY"):
            return Status(
                configured=False,
                address=None,
                environment=True,
                error="Set both IMMICH_URL and IMMICH_API_KEY, or remove both to use Preferences. Restart VideoEditor after editing .env.",
            )
        try:
            client = session(
                Connection(
                    url=HttpUrl(os.environ["IMMICH_URL"]),
                    key=SecretStr(os.environ["IMMICH_API_KEY"]),
                )
            )
        except (Problem, ValidationError):
            return Status(
                configured=False,
                address=None,
                environment=True,
                error="Check IMMICH_URL and IMMICH_API_KEY in .env. Use a plain server URL without embedded credentials, then restart VideoEditor.",
            )
        return Status(configured=True, address=client.base.removesuffix("/api"), environment=True)
    marker = root / "immich-url.txt"
    if not marker.exists():
        return Status(configured=False, address=None, environment=False)
    try:
        url = HttpUrl(marker.read_text(encoding="utf-8").strip())
        if url.username or url.password or url.query or url.fragment:
            raise Problem("Invalid saved server address.")
    except (OSError, ValueError):
        return Status(
            configured=False,
            address=None,
            environment=False,
            error="Cannot read the saved Immich URL. Reconnect in Preferences.",
        )
    return Status(configured=True, address=str(url).rstrip("/"), environment=False)


def status(root: Path) -> Status:
    current = connection_status(root)
    marker = root / "immich-albums.json"
    if not current.configured or not marker.exists():
        return current
    try:
        data = Albums.model_validate_json(marker.read_bytes())
    except (OSError, ValidationError):
        return current.model_copy(
            update={"error": "Could not read the saved training albums. Link them again."}
        )
    if data.address != current.address:
        return current
    return current.model_copy(update={"albums": data})


def vault_id(root: Path) -> str:
    suffix = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return "VideoEditor.Immich." + suffix


def phone_address(root: Path) -> str:
    """Only advertise the private address explicitly bound by the Windows launcher."""
    if status(root).address != MANAGED_ADDRESS or not WIFI_FILE.is_file():
        raise PublicProblem("Run Start-Immich.cmd on a trusted private Wi-Fi network first.")
    try:
        ip = IPv4Address(WIFI_FILE.read_text(encoding="ascii").strip())
    except (ValueError, OSError) as exc:
        raise PublicProblem(
            "Could not read the Wi-Fi address. Run Start-Immich.cmd again."
        ) from exc
    if not any(ip in IPv4Network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")):
        raise PublicProblem("Expected a private Wi-Fi address. Run Start-Immich.cmd again.")
    return f"http://{ip}:{MANAGED_PORT}"


def connect(root: Path) -> Session:
    current = connection_status(root)
    if current.error:
        raise PublicProblem(current.error)
    if not current.address:
        raise PublicProblem("Connect your Immich server in Preferences first.")
    api_key = (
        os.environ["IMMICH_API_KEY"]
        if current.environment
        else keyring.get_password(vault_id(root), current.address)
    )
    if not api_key:
        raise PublicProblem(
            "Immich key missing from the OS credential store. Reconnect in Preferences."
        )
    return session(Connection(url=HttpUrl(current.address), key=SecretStr(api_key)))


def remove_credential(root: Path, address: str) -> None:
    """A user may have already cleared the vault entry outside the application."""
    service = vault_id(root)
    if keyring.get_password(service, address) is not None:
        keyring.delete_password(service, address)


def configure(root: Path, config: Connection) -> Status:
    current = status(root)
    if current.environment:
        raise PublicProblem(
            "Immich is configured using environment variables. Update those settings to reconnect."
        )
    client = session(config)
    search(client, "", None, None)
    address = client.base.removesuffix("/api")
    keyring.set_password(vault_id(root), address, config.key.get_secret_value().strip())
    (root / "immich-albums.json").unlink(missing_ok=True)
    temp = root / "immich-url.tmp"
    temp.write_text(address, encoding="utf-8")
    temp.replace(root / "immich-url.txt")
    if current.address and current.address != address:
        remove_credential(root, current.address)
    return status(root)


def disconnect(root: Path) -> Status:
    current = status(root)
    if current.environment:
        raise PublicProblem("Remove the Immich environment variables to disconnect.")
    if current.address:
        remove_credential(root, current.address)
        (root / "immich-albums.json").unlink(missing_ok=True)
        (root / "immich-url.txt").unlink()
    return status(root)


def list_albums(client: Session) -> list[Album]:
    data = request("GET", client.base + "/albums", client.headers, None)
    try:
        return TypeAdapter(list[Album]).validate_json(data)
    except ValidationError as exc:
        raise PublicProblem(
            "Cannot verify private album membership. Check Immich and retry."
        ) from exc


def personal_album(items: list[Album], name: str) -> Album | None:
    selected = [a for a in items if a.albumName == name]
    if len(selected) > 1:
        raise PublicProblem("Multiple training albums have the same name. Rename the extra albums.")
    if not selected:
        return None
    album = selected[0]
    if (
        album.shared
        or album.hasSharedLink
        or [member.role for member in album.albumUsers] != ["owner"]
    ):
        raise PublicProblem("A training album is shared. Make both training albums private.")
    if sum(item.id == album.id for item in items) != 1:
        raise PublicProblem("Duplicate training album ID. Check your private albums and relink.")
    return album


def album_owner(items: list[Album], pins: Albums) -> UUID:
    """Use the unfiltered album list. Asset membership alone does not reveal shared links."""
    owners: set[UUID] = set()
    for name, target in ((RAW_ALBUM, pins.raw), (EDITED_ALBUM, pins.edited)):
        item = personal_album(items, name)
        if not item or item.id != target:
            raise PublicProblem(
                f"{name} changed or is missing. Check your private albums and relink."
            )
        owners.add(item.albumUsers[0].user.id)
    if pins.raw == pins.edited or len(owners) != 1:
        raise PublicProblem("Link two distinct private training albums owned by the same account.")
    return next(iter(owners))


def create_album(client: Session, name: str) -> Album:
    payload = json.dumps({"albumName": name}).encode()
    raw = request(
        "POST",
        client.base + "/albums",
        {**client.headers, "Content-Type": "application/json"},
        payload,
    )
    return Album.model_validate_json(raw)


def bind_albums(root: Path) -> Albums:
    client = connect(root)
    albums = list_albums(client)
    raw = personal_album(albums, RAW_ALBUM)
    edited = personal_album(albums, EDITED_ALBUM)
    if not raw or not edited or raw.id == edited.id:
        raise PublicProblem(
            f"Create distinct private {RAW_ALBUM} and {EDITED_ALBUM} albums in Immich first."
        )
    bound = Albums(raw=raw.id, edited=edited.id, address=client.base.removesuffix("/api"))
    album_owner(albums, bound)
    search(client, "", None, raw.id)
    temp = root / "immich-albums.tmp"
    temp.write_text(bound.model_dump_json(), encoding="utf-8")
    temp.replace(root / "immich-albums.json")
    return bound


def checked_albums(root: Path, client: Session) -> Albums:
    selected = status(root).albums
    if not selected or selected.raw == selected.edited or selected.address + "/api" != client.base:
        raise PublicProblem("Link your private training albums in Immich settings.")
    album_owner(list_albums(client), selected)
    if status(root).albums != selected:
        raise PublicProblem(
            "The linked training albums changed during verification. Check Settings."
        )
    return selected


def search(client: Session, query: str, cursor: str | None, album: UUID | None) -> Videos:
    version = ServerVersion.model_validate_json(
        request("GET", client.base + "/server/version", client.headers, None)
    )
    params: dict[str, object] = {"size": 24}
    current = (version.major, version.minor) >= (3, 2)
    if current:
        filters: dict[str, object] = {"type": {"eq": "VIDEO"}, "isOffline": {"eq": False}}
        if album:
            filters["albumIds"] = {"any": [str(album)]}
        if query:
            filters["originalFileName"] = {"like": query}
        params["filter"] = filters
        if cursor:
            params["cursor"] = cursor
    else:
        if album:
            raise PublicProblem(
                "Album sync needs Immich 3.2 or newer. Older versions support manual selection."
            )
        params["type"] = "VIDEO"
        if cursor and (not cursor.isdecimal() or len(cursor) > 9):
            raise PublicProblem("Invalid page. Start a new Immich search.")
        params["page"] = int(cursor) if cursor else 1
        if query:
            params["originalFileName"] = query
    body = json.dumps(params).encode()
    raw = request(
        "POST",
        client.base + "/search/metadata",
        {**client.headers, "Content-Type": "application/json"},
        body,
    )
    page = Results.model_validate_json(raw).assets
    return Videos(
        items=[v for v in page.items if v.type == "VIDEO" and not v.isOffline and not v.isTrashed],
        next=page.nextCursor if current else page.nextPage,
    )


def thumbnail(root: Path, asset_id: UUID) -> bytes:
    client = connect(root)
    url = f"{client.base}/assets/{asset_id}/thumbnail?size=thumbnail"
    return request("GET", url, client.headers, None)


def inspect_original(client: Session, asset_id: UUID) -> Original:
    url = f"{client.base}/assets/{asset_id}"
    asset = Original.model_validate_json(request("GET", url, client.headers, None))
    if asset.id != asset_id or asset.type != "VIDEO" or asset.isTrashed or asset.isOffline:
        raise PublicProblem("Choose an available, non-trashed Immich video.")
    return asset
