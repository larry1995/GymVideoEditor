"""Stream original bytes over Immich's API. The managed library mount is never opened."""

import base64
import hashlib
import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from shutil import disk_usage
from typing import Literal, NamedTuple
from uuid import UUID

import httpx2 as httpx
from pydantic import BaseModel, TypeAdapter

from .editing import check_open_export, verified_export
from .immich import Albums, Original, Session, checked_albums, inspect_original
from .models import Edit, PublicProblem
from .network import direct, network_errors, request, retry_read
from .pose import Progress
from .storage import check_extension, find_clip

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
    """Immich v3 returns base64 SHA-1. Use SHA-256 as the editor's content identity."""
    sha1 = hashlib.sha1(usedforsecurity=False)
    sha256 = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK):
            sha1.update(chunk)
            sha256.update(chunk)
    return Fingerprints(base64.b64encode(sha1.digest()).decode("ascii"), sha256.hexdigest())


def partial_path(root: Path, client: Session, asset: Original) -> Path:
    identity = f"{client.base}/{asset.id}/{asset.checksum}"
    return root / "transfers" / (hashlib.sha256(identity.encode()).hexdigest() + ".part")


def resume_stream(client: Session, asset: Original, part: Path, progress: Progress) -> None:
    offset = part.stat().st_size if part.exists() else 0
    if offset and fingerprints(part).checksum == asset.checksum:
        return
    url = f"{client.base}/assets/{asset.id}/original?edited=false"
    headers = {**client.headers, "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with direct(httpx.Request("GET", url, headers=headers), 90) as response:
        if response.status_code == 416 and offset:
            # A full but corrupt partial must never be appended to.
            part.unlink()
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
            total = int(response.headers.get("Content-Length", "0"))
        else:
            raise PublicProblem(f"Unexpected original response. HTTP {response.status_code}.")
        available = disk_usage(part.parent).free
        if not offset and part.exists():
            available += part.stat().st_size
        if total - offset > available:
            raise PublicProblem(
                "Insufficient space for this original. "
                f"Free at least {total - offset - available:,} more bytes before retrying."
            )
        received = offset
        with part.open("ab" if offset else "wb") as output:
            for chunk in response.iter_bytes(CHUNK):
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
    """Keep resumable data across crashes and install a file only after verification."""
    suffix = check_extension(asset.originalFileName, "video")
    part = partial_path(root, client, asset)

    def attempt() -> Fingerprints:
        resume_stream(client, asset, part, progress)
        hashes = fingerprints(part)
        if hashes.checksum != asset.checksum:
            part.unlink()
            raise httpx.ReadError("Immich original checksum mismatch.")
        return hashes

    with network_errors("Immich original download"):
        hashes = retry_read(attempt, "Immich original")
    previous = find_clip(root, hashes.digest)
    path = previous[0] if previous else root / "video" / (hashes.digest + suffix)
    if path.exists():
        if fingerprints(path) != hashes:
            raise PublicProblem("An existing editor copy failed verification. Check the library.")
        part.unlink()
    else:
        modified = datetime.fromisoformat(asset.fileModifiedAt).timestamp()
        os.utime(part, (part.stat().st_atime, modified))
        part.replace(path)
    return LocalCopy(path, hashes.digest)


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


def upload_file(root: Path, client: Session, albums: Albums, edit: Edit) -> UUID:
    """Retry via the queue only. Check for a prior acceptance before any new upload."""
    filename = f"VideoEditor-{edit.id[:12]}.mp4"
    with verified_export(root, edit.filename, edit.sha256) as source:
        info = os.fstat(source.fileno())
        checksum = base64.b64encode(hashlib.file_digest(source, hashlib.sha1).digest()).decode(
            "ascii"
        )
        source.seek(0)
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
