"""Stream original bytes over Immich's API. The managed library mount is never opened."""

import base64
import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BufferedRandom, BufferedReader
from pathlib import Path
from typing import Literal, NamedTuple
from uuid import UUID, uuid4

import httpx2 as httpx
from pydantic import BaseModel, TypeAdapter

from .editing import check_open_export, verified_export
from .immich import Albums, Original, Session, checked_albums, inspect_original
from .media import InputFile, checked_media, discard_upload, publish_upload, staging_directory
from .models import Edit, PublicProblem
from .network import direct, network_errors, request, retry_read
from .pose import Progress
from .storage import check_extension, database, find_clip, require_space, reserve_video_space

logger = logging.getLogger(__name__)
CHUNK = 1024 * 1024


class Fingerprints(NamedTuple):
    checksum: str
    digest: str


class LocalCopy(NamedTuple):
    path: Path
    digest: str


class Decision(BaseModel):
    id: str
    action: Literal["accept", "reject"]
    assetId: UUID | None = None
    reason: str | None = None
    isTrashed: bool | None = None


class Decisions(BaseModel):
    results: list[Decision]


class Uploaded(BaseModel):
    id: UUID
    status: Literal["created", "duplicate"]


class Added(BaseModel):
    id: UUID
    success: bool
    error: str | None = None


def fingerprints(path: Path) -> Fingerprints:
    with checked_media(path.absolute()) as stream:
        return stream_fingerprints(stream)


def stream_fingerprints(stream: BufferedReader) -> Fingerprints:
    """Immich v3 returns base64 SHA-1. Use SHA-256 as the editor's content identity."""
    sha1 = hashlib.sha1(usedforsecurity=False)
    sha256 = hashlib.sha256()
    while chunk := stream.read(CHUNK):
        sha1.update(chunk)
        sha256.update(chunk)
    return Fingerprints(base64.b64encode(sha1.digest()).decode("ascii"), sha256.hexdigest())


def partial_path(root: Path, client: Session, asset: Original) -> Path:
    identity = f"{client.base}/{asset.id}/{asset.checksum}"
    key = hashlib.sha256(identity.encode()).hexdigest()
    folder = root / "transfers"
    name = key + ".part"
    with database(root) as db:
        saved = db.execute(
            """SELECT name FROM partial_downloads WHERE name=? OR name GLOB ?
               ORDER BY rowid DESC LIMIT 1""",
            (name, f"{key}.*.part"),
        ).fetchone()
    if saved:
        registered = str(saved["name"])
        if not re.fullmatch(rf"{key}(?:\.[a-f0-9]{{32}})?\.part", registered):
            raise PublicProblem("Invalid partial download name. Check the transfer database.")
        return folder / registered
    # A legacy download or a crash before the ownership commit may have left this name.
    # Preserve those bytes and let the next registered transfer resume on its own path.
    part = folder / name
    if not part.exists():
        return part
    info = part.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PublicProblem("Linked partial download. Check the transfers folder.")
    logger.warning("unclaimed_partial_preserved")
    return folder / f"{key}.{uuid4().hex}.part"


@contextmanager
def owned_partial(root: Path, part: Path) -> Iterator[BufferedRandom]:
    """Never append, truncate or clean up a file that the queue did not create."""
    if part.is_symlink() or part.is_junction() or part.resolve() != part:
        raise PublicProblem("Unsafe partial download. Check the transfers folder.")
    created = not part.exists()
    with part.open("x+b" if created else "r+b") as stream:
        info = os.fstat(stream.fileno())
        identity = f"{info.st_dev}:{info.st_ino}"
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not os.path.samestat(info, part.lstat())
        ):
            raise PublicProblem("Linked partial download. Check the transfers folder.")
        with database(root) as db:
            if created:
                db.execute(
                    "INSERT OR REPLACE INTO partial_downloads VALUES(?,?)", (part.name, identity)
                )
            elif not db.execute(
                "SELECT 1 FROM partial_downloads WHERE name=? AND identity=?", (part.name, identity)
            ).fetchone():
                raise PublicProblem("Unrecognized partial download. Check the transfers folder.")
        yield stream


def resume_stream(
    root: Path, client: Session, asset: Original, part: Path, progress: Progress
) -> None:
    with owned_partial(root, part) as stream:
        offset = os.fstat(stream.fileno()).st_size
    if offset and fingerprints(part).checksum == asset.checksum:
        return
    url = f"{client.base}/assets/{asset.id}/original?edited=false"
    headers = {**client.headers, "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with direct(httpx.Request("GET", url, headers=headers), 90) as response:
        if response.status_code == 416 and offset:
            # A full but corrupt partial must never be appended to.
            with owned_partial(root, part) as file:
                file.truncate(0)
            raise httpx.ReadError("Immich rejected the partial download. Restarting at zero.")
        if not response.is_success:
            response.raise_for_status()
        if response.status_code == 206:
            span = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not span or int(span[1]) != offset or int(span[2]) + 1 != int(span[3]):
                raise PublicProblem("Invalid Immich Content-Range. Check the server and retry.")
            total = int(span[3])
        elif response.status_code == 200:
            if offset:
                logger.warning("range_not_supported", extra={"offset": offset})
            offset = 0
            length = response.headers.get("Content-Length", "0")
            if not length.isdecimal() or len(length) > 20:
                raise PublicProblem("Invalid original size. Check Immich and retry.")
            total = int(length)
        else:
            raise PublicProblem(f"Unexpected original response. HTTP {response.status_code}.")
        received = offset
        with reserve_video_space(root, max(0, total - offset)), owned_partial(root, part) as output:
            output.seek(offset)
            output.truncate()
            for chunk in response.iter_bytes(CHUNK):
                if total and received + len(chunk) > total:
                    raise PublicProblem("Immich sent more bytes than expected. Check the original.")
                require_space(root, len(chunk))
                output.write(chunk)
                received += len(chunk)
                if received == offset + len(chunk) or received // (8 * CHUNK) != (
                    received - len(chunk)
                ) // (8 * CHUNK):
                    ratio = min(1.0, received / total) if total else 0.0
                    progress(0.02 + 0.36 * ratio, f"Copying original · {received:,} bytes")
            output.flush()
            os.fsync(output.fileno())
        if total and total != received:
            raise httpx.ReadError("Incomplete Immich original.")


def download(root: Path, client: Session, asset: Original, progress: Progress) -> LocalCopy:
    """The standalone gym worker already checks membership for its own isolated spool."""
    return download_checked(root, client, asset, progress, lambda: None, lambda _hashes: None)


def download_checked(
    root: Path,
    client: Session,
    asset: Original,
    progress: Progress,
    revalidate: Callable[[], None],
    accept: Callable[[Fingerprints], None],
) -> LocalCopy:
    """Reauthorize every resumed read and verify both hashes before atomic publication."""
    suffix = check_extension(asset.originalFileName, "video")
    part = partial_path(root, client, asset)

    def attempt() -> Fingerprints:
        revalidate()
        resume_stream(root, client, asset, part, progress)
        hashes = fingerprints(part)
        if hashes.checksum != asset.checksum:
            with owned_partial(root, part) as stream:
                stream.truncate(0)
            raise httpx.ReadError("Immich original checksum mismatch.")
        return hashes

    with staging_directory(part.parent):
        with network_errors("Immich original download"):
            hashes = retry_read(attempt, "Immich original")
        progress(0.39, "Verifying original bytes")
        revalidate()
        accept(hashes)
        previous = find_clip(root, hashes.digest)
        path = previous[0] if previous else root / "video" / (hashes.digest + suffix)
        if path.parent != root / "video" or path.stem != hashes.digest:
            raise PublicProblem("Unexpected original location. Check the library.")
        with owned_partial(root, part) as source:
            info = os.fstat(source.fileno())
            modified = datetime.fromisoformat(asset.fileModifiedAt).timestamp()
            os.utime(part, (info.st_atime, modified))
        upload = InputFile(hashes.digest, asset.originalFileName, part, info)
        publish_upload(upload, path)
        discard_upload(upload)
        with database(root) as db:
            db.execute("DELETE FROM partial_downloads WHERE name=?", (part.name,))
        return LocalCopy(path, hashes.digest)


def exclude(root: Path, server: str, asset_id: str, checksum: str) -> None:
    """An accepted or attempted return must never become an input, even after album changes."""
    with database(root) as db:
        db.execute(
            "INSERT OR IGNORE INTO excluded_assets VALUES(?,?,?)", (server, asset_id, checksum)
        )


def remote_duplicate(client: Session, checksum: str) -> UUID | None:
    payload = json.dumps({"assets": [{"id": "edit", "checksum": checksum}]}).encode()
    response = request(
        "POST",
        client.base + "/assets/bulk-upload-check",
        {**client.headers, "Content-Type": "application/json"},
        payload,
    )
    decisions = Decisions.model_validate_json(response).results
    if len(decisions) != 1 or decisions[0].id != "edit":
        raise PublicProblem("Immich returned an unexpected checksum lookup. Upload stopped.")
    decision = decisions[0]
    if decision.action == "accept":
        return None
    if decision.isTrashed:
        raise PublicProblem(
            "This exact video is in Immich trash. Restore it in Immich before retrying."
        )
    if decision.reason != "duplicate" or not decision.assetId:
        raise PublicProblem("Immich rejected this video during checksum lookup. Check permissions.")
    return decision.assetId


def require_destination(root: Path, client: Session, albums: Albums) -> None:
    if checked_albums(root, client) != albums:
        raise PublicProblem("Training albums changed. Check the private albums before retrying.")


def export_checksum(source: BufferedReader) -> str:
    checksum = base64.b64encode(hashlib.file_digest(source, hashlib.sha1).digest()).decode("ascii")
    source.seek(0)
    return checksum


def upload_file(root: Path, client: Session, albums: Albums, edit: Edit) -> UUID:
    """Retry via the queue only. Check for a prior acceptance before any new upload."""
    filename = f"VideoEditor-{edit.id[:12]}.mp4"
    with verified_export(root, edit.filename, edit.sha256) as source:
        info = os.fstat(source.fileno())
        checksum = export_checksum(source)
        exclude(root, client.base, "", checksum)
        found = remote_duplicate(client, checksum)
        if found is None:
            fields = {
                "fileCreatedAt": edit.created,
                "fileModifiedAt": datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
                "filename": filename,
            }
            require_destination(root, client, albums)
            check_open_export(root, root / "exports" / edit.filename, source)
            if os.fstat(source.fileno()).st_mtime_ns != info.st_mtime_ns:
                raise PublicProblem("Export changed before upload. Render this cut again.")
            with network_errors("Immich upload"):
                upload = httpx.Request(
                    "POST",
                    client.base + "/assets",
                    headers={**client.headers, "x-immich-checksum": checksum},
                    data=fields,
                    files={"assetData": (filename, source, "video/mp4")},
                )
                with direct(upload, 180) as response:
                    found = Uploaded.model_validate_json(response.raise_for_status().read()).id
        exclude(root, client.base, str(found), checksum)
        if inspect_original(client, found).checksum != checksum:
            raise PublicProblem("Immich upload did not match the local checksum. Check the server.")
        return found


def add_to_album(root: Path, client: Session, albums: Albums, asset: UUID) -> None:
    def link() -> bytes:
        require_destination(root, client, albums)
        update = httpx.Request(
            "PUT",
            f"{client.base}/albums/{albums.edited}/assets",
            headers=client.headers,
            json={"ids": [str(asset)]},
        )
        with direct(update, 25) as result:
            return result.raise_for_status().read()

    with network_errors("Immich album update"):
        response = retry_read(link, "Immich album update")
    entries = TypeAdapter(list[Added]).validate_json(response)
    if len(entries) != 1 or entries[0].id != asset:
        raise PublicProblem("Immich did not confirm the album update. Check the destination.")
    if not entries[0].success and entries[0].error != "duplicate":
        raise PublicProblem("Could not update Gym_Edited. Check the album permissions.")
