"""Prove that a Gym_Raw video may go to Immich's trash, then move exactly one there.

Endpoints, permissions and response gaps were checked against the Immich 3.4.2 source. Nothing here
deletes permanently, empties the trash or decides what to remove. The caller still needs the user's
confirmed phone source, its freshness, a quota, a second snapshot and the grace period.
"""

import hashlib
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from functools import lru_cache, partial
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import httpx2 as httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from . import immich
from .immich import Item
from .immich_media import Fingerprints, fingerprints, stream_fingerprints
from .media import checked_media
from .models import Problem, PublicProblem, Record
from .network import retry_read
from .storage import database

logger = logging.getLogger(__name__)
CHECKED_VERSION = (3, 4)
PERMISSIONS = frozenset(
    {"album.read", "asset.delete", "asset.read", "partner.read", "sharedLink.read"}
)
# Downloads, returned edits and their original-sound companions all share this file name prefix.
EXPORT_PREFIX = "videoeditor-"


class Candidate(Record):
    """A raw video with a verified editor copy. `scope` pins the server, owner and both albums."""

    asset_id: UUID
    sha256: str
    scope: str
    label: str
    eligible: bool
    reason: str


class Asset(Item):
    """Fields without a default must be present, so a changed API stops the check."""

    ownerId: UUID
    type: str
    checksum: str
    originalFileName: str
    localDateTime: datetime
    duration: int | None
    visibility: str
    libraryId: UUID | None
    stack: Item | None
    isTrashed: bool
    isOffline: bool
    isEdited: bool
    exifInfo: object | None = None


class SharedLink(Item):
    assets: list[Item]


class ApiKey(BaseModel):
    permissions: list[str]


class Features(BaseModel):
    trash: bool


class Config(BaseModel):
    trashDays: int


class Account(NamedTuple):
    scope: str
    owner: UUID
    raw: UUID
    linked: frozenset[UUID]
    blocked: str | None


class Original(NamedTuple):
    path: Path
    recorded: Fingerprints


@contextmanager
def connected(root: Path) -> Iterator[tuple[httpx.Client, immich.Albums]]:
    """Send the key only to this computer, without environment proxies or redirects."""
    session = immich.connect(root)
    pins = immich.status(root).albums
    if pins is None or pins.address + "/api" != session.base or pins.raw == pins.edited:
        raise Problem("Link your private training albums in Immich settings first.")
    if httpx.URL(session.base).host not in ("127.0.0.1", "::1"):
        raise Problem(f"Trashing needs a loopback connection. Use {immich.MANAGED_ADDRESS}.")
    with httpx.Client(
        base_url=session.base,
        headers=session.headers,
        trust_env=False,
        follow_redirects=False,
        timeout=25,
    ) as client:
        yield client, pins


def read[T](kind: type[T], label: str, send: Callable[[], httpx.Response]) -> T:
    """Report a failed check without repeating its URL, response or personal fields."""
    try:
        raw = retry_read(lambda: send().raise_for_status().content, f"Immich {label} check")
        return TypeAdapter(kind).validate_json(raw)
    except httpx.HTTPStatusError as exc:
        detail = f"HTTP {exc.response.status_code}"
    except httpx.RequestError as exc:
        detail = type(exc).__name__
    except ValidationError:
        detail = "unexpected response"
    raise Problem(f"The Immich {label} check failed ({detail}). Check the server, then retry.")


def blocker(client: httpx.Client, missing: frozenset[str]) -> str | None:
    """Explain the first condition that keeps every video in this account out of the trash."""
    version = read(immich.ServerVersion, "version", partial(client.get, "/server/version"))
    if (version.major, version.minor) != CHECKED_VERSION:
        return f"Not yet checked with Immich {version.major}.{version.minor}. Trashing is off."
    if missing:
        return f"The Immich API key also needs {', '.join(sorted(missing))}."
    # Deleting ignores this setting. With the trash off, a nightly job purges the video for good.
    enabled = read(Features, "trash", partial(client.get, "/server/features")).trash
    if not enabled or read(Config, "trash", partial(client.get, "/server/config")).trashDays < 1:
        return "Turn on Immich's trash and keep deleted videos for at least one day."
    # A partner can link or collect these videos in places the owner's key cannot list.
    partners = partial(client.get, "/partners", params={"direction": "shared-by"})
    if read(list[Item], "partner", partners):
        return "This Immich library is shared with a partner. Stop sharing it first."
    return None


def linked_assets(client: httpx.Client) -> frozenset[UUID]:
    """The list carries one cover per link. Only the single-link route returns every video."""
    links = read(list[Item], "shared link", partial(client.get, "/shared-links"))
    return frozenset(
        asset.id
        for link in links
        for asset in read(
            SharedLink, "shared link", partial(client.get, f"/shared-links/{link.id}")
        ).assets
    )


def survey(client: httpx.Client, pins: immich.Albums) -> Account:
    """Read everything that applies to the whole account before looking at single videos."""
    albums = read(list[immich.Album], "album", partial(client.get, "/albums"))
    owner = immich.album_owner(albums, pins)
    identity = "\n".join(map(str, (pins.address, owner, pins.raw, pins.edited)))
    granted = read(ApiKey, "permission", partial(client.get, "/api-keys/me")).permissions
    missing = frozenset[str]() if "all" in granted else PERMISSIONS.difference(granted)
    return Account(
        scope=hashlib.sha256(identity.encode()).hexdigest(),
        owner=owner,
        raw=pins.raw,
        linked=frozenset() if "sharedLink.read" in missing else linked_assets(client),
        blocked=blocker(client, missing),
    )


def raw_videos(client: httpx.Client, album: UUID) -> tuple[UUID, ...]:
    """Structured search returns trashed videos too unless the filter rules them out."""
    filters = {
        "albumIds": {"any": [str(album)]},
        "type": {"eq": "VIDEO"},
        "trashedAt": {"eq": None},
    }
    body: dict[str, object] = {"size": 250, "filter": filters}
    found: dict[UUID, None] = {}
    cursors: set[str] = set()
    while True:
        search = partial(client.post, "/search/metadata", json=body)
        page = read(immich.Results, "album", search).assets
        found.update(dict.fromkeys(item.id for item in page.items))
        if not page.nextCursor:
            return tuple(found)
        if page.nextCursor in cursors:
            raise Problem(f"Immich repeated a page of {immich.RAW_ALBUM}. Try again.")
        cursors.add(page.nextCursor)
        body = {**body, "cursor": page.nextCursor}


def originals(root: Path, server: str) -> dict[UUID, Original]:
    """Index imported originals, except assets or bytes that this editor produced itself."""
    with database(root) as db:
        rows = db.execute(
            """SELECT asset_id,checksum,digest,path FROM immich_originals o WHERE server=?
               AND NOT EXISTS (
                   SELECT 1 FROM excluded_assets x WHERE x.checksum=o.checksum
                   OR (x.server=o.server AND x.asset_id=o.asset_id))
               AND NOT EXISTS (
                   SELECT 1 FROM edits WHERE json_extract(record,'$.sha256')=o.digest
                   OR json_extract(record,'$.original_sha256')=o.digest)
               AND NOT EXISTS (
                   SELECT 1 FROM immich_transfers t JOIN jobs j ON j.id=t.job_id,
                       json_each(j.record,'$.results') r
                   WHERE t.server=o.server AND t.direction='return' AND r.value=o.asset_id)""",
            (server,),
        ).fetchall()
    return {
        UUID(row["asset_id"]): Original(
            root / row["path"], Fingerprints(row["checksum"], row["digest"])
        )
        for row in rows
    }


@lru_cache(maxsize=1024)
def remembered(path: Path, revision: tuple[int, int, int, int]) -> Fingerprints:
    """Like `storage.recording_digest`, with the SHA-1 that Immich compares."""
    return fingerprints(path)


def listed_hashes(path: Path) -> Fingerprints:
    """Reread a file for the list only after it changes. Trashing never uses this cache."""
    info = path.stat()
    return remembered(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def intact(root: Path, source: Original, measure: Callable[[Path], Fingerprints]) -> bool:
    """Accept only real bytes at `video/<sha256>.*` that match the import and no export."""
    path, recorded = source
    if path.stem != recorded.digest or path.resolve() != root.resolve() / "video" / path.name:
        return False
    try:
        size = path.stat().st_size
        return measure(path) == recorded and not any(
            item.is_file() and item.stat().st_size == size and fingerprints(item) == recorded
            for item in (root / "exports").rglob("*")
        )
    except FileNotFoundError:
        return False
    except PublicProblem:
        reason = "unsafe media path"
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
    raise Problem(f"Could not read an editor copy or export ({reason}). Close it, then retry.")


def review(
    client: httpx.Client, account: Account, asset_id: UUID, source: Original
) -> Candidate | None:
    """Return nothing unless this is the owner's unchanged video, held by Gym_Raw alone."""
    asset = read(Asset, "video", partial(client.get, f"/assets/{asset_id}"))
    # This filtered list never reports links. It only shows which albums hold the video.
    holders = partial(client.get, "/albums", params={"assetId": str(asset_id)})
    if not (
        asset.id == asset_id
        and asset.ownerId == account.owner
        and asset.type == "VIDEO"
        and asset.checksum == source.recorded.checksum
        and not asset.originalFileName.casefold().startswith(EXPORT_PREFIX)
        and asset.visibility == "timeline"
        and asset.libraryId is None
        and asset.stack is None
        and not (asset.isTrashed or asset.isOffline or asset.isEdited)
        # A link's details omit videos without EXIF data, so such a link would go unnoticed.
        and asset.exifInfo is not None
        and asset.duration is not None
        and asset_id not in account.linked
        and [album.id for album in read(list[Item], "album", holders)] == [account.raw]
    ):
        return None
    minutes, seconds = divmod(round(asset.duration / 1000), 60)
    return Candidate(
        asset_id=asset_id,
        sha256=source.recorded.digest,
        scope=account.scope,
        label=f"{asset.localDateTime:%Y-%m-%d %H:%M} · {minutes}:{seconds:02}",
        eligible=account.blocked is None,
        reason=account.blocked or "The editor keeps a verified copy of this original.",
    )


def inventory(root: Path) -> tuple[str, tuple[Candidate, ...]]:
    """Return the verified account binding even after its final video leaves the raw album.

    The first call reads every matching original in full, so run it off the request thread.
    """
    with connected(root) as (client, pins):
        account = survey(client, pins)
        known = originals(root, pins.address + "/api")
        reviewed = [
            review(client, account, asset_id, known[asset_id])
            for asset_id in raw_videos(client, account.raw)
            if asset_id in known and intact(root, known[asset_id], listed_hashes)
        ]
    return account.scope, tuple(item for item in reviewed if item)


def candidates(root: Path) -> tuple[Candidate, ...]:
    """List verified raw videos, newest first. A blocked one says what stops its removal."""
    return inventory(root)[1]


def trash(root: Path, candidate: Candidate) -> None:
    """Repeat every check, then ask Immich once to move this one video to its trash."""
    if not candidate.eligible:
        raise Problem(candidate.reason)
    with connected(root) as (client, pins), ExitStack() as held:
        source = originals(root, pins.address + "/api").get(candidate.asset_id)
        if source is None or source.path.parent != root / "video":
            raise Problem("Restore the verified editor copy before retrying.")
        try:
            stream = held.enter_context(checked_media(source.path.absolute()))
        except OSError as exc:
            raise Problem("Cannot lock the editor copy. Close the file and retry.") from exc
        # Rereading a large original takes a while, so the live checks come after it.
        if (
            not intact(root, source, lambda _: stream_fingerprints(stream))
            or review(client, survey(client, pins), candidate.asset_id, source) != candidate
        ):
            raise Problem("This video or its protection changed. Refresh the list, then retry.")
        # Windows read sharing blocks replacement and writes, but a second link can still appear.
        try:
            current = source.path.lstat()
        except OSError as exc:
            raise Problem("Cannot recheck the editor copy. Refresh the list and retry.") from exc
        if current.st_nlink != 1 or not os.path.samestat(current, os.fstat(stream.fileno())):
            raise Problem("The editor copy was linked or exchanged. Restore it and retry.")
        payload = {"ids": [str(candidate.asset_id)], "force": False}
        try:
            client.request("DELETE", "/assets", json=payload).raise_for_status()
        except httpx.HTTPError as exc:
            # Never send it twice. Immich may have applied it before the answer was lost.
            logger.warning("immich_trash_unconfirmed", extra={"reason": type(exc).__name__})
        lookup = partial(client.get, f"/assets/{candidate.asset_id}")
        result = read(Asset, "video", lookup)
        if (
            result.id != candidate.asset_id
            or result.checksum != source.recorded.checksum
            or not result.isTrashed
        ):
            raise Problem("Immich has not confirmed the move to its trash. Refresh the list.")
