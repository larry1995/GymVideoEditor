"""Stream original bytes over Immich's API. The managed library mount is never opened."""

import base64
import hashlib
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from shutil import disk_usage
from typing import Literal, NamedTuple
from uuid import UUID

import httpx2 as httpx
from pydantic import BaseModel, TypeAdapter

from .immich import Original, Session, inspect_original
from .models import Problem
from .network import request, retry_read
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
    with httpx.stream("GET", url, headers=headers, timeout=90) as response:
        if response.status_code == 416 and offset:
            # A full but corrupt partial must never be appended to.
            part.unlink()
            raise httpx.ReadError(
                f"Immich rejected byte {offset} for {asset.id}. Restarting at zero."
            )
        if not response.is_success:
            response.read()
            response.raise_for_status()
        if response.status_code == 206:
            span = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not span or int(span[1]) != offset or int(span[2]) + 1 != int(span[3]):
                raise Problem(f"Invalid Immich Content-Range for {asset.id} at byte {offset}.")
            total = int(span[3])
        elif response.status_code == 200:
            if offset:
                logger.warning(
                    "range_not_supported", extra={"asset_id": str(asset.id), "offset": offset}
                )
            offset = 0
            total = int(response.headers.get("Content-Length", "0"))
        else:
            raise Problem(
                f"Unexpected original response for {asset.id}: HTTP {response.status_code}."
            )
        available = disk_usage(part.parent).free
        if not offset and part.exists():
            available += part.stat().st_size
        if total - offset > available:
            raise Problem(
                f"Insufficient space for {asset.originalFileName}. "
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
            raise httpx.ReadError(
                f"Short Immich response for {asset.id}: {received} of {total} bytes."
            )


def download(root: Path, client: Session, asset: Original, progress: Progress) -> LocalCopy:
    """Keep resumable data across crashes and install a file only after verification."""
    suffix = check_extension(asset.originalFileName, "video")
    part = partial_path(root, client, asset)

    def attempt() -> Fingerprints:
        resume_stream(client, asset, part, progress)
        hashes = fingerprints(part)
        if hashes.checksum != asset.checksum:
            part.unlink()
            raise httpx.ReadError(f"Original checksum mismatch on Immich asset {asset.id}.")
        return hashes

    try:
        hashes = retry_read(attempt, f"{client.base}/assets/{asset.id}/original")
    except httpx.HTTPStatusError as exc:
        raise Problem(
            f"Immich original {asset.id}, HTTP {exc.response.status_code}: {exc.response.text[:200]}"
        ) from exc
    except httpx.TransportError as exc:
        raise Problem(f"Immich original {asset.id} could not be verified: {exc}") from exc
    previous = find_clip(root, hashes.digest)
    path = previous[0] if previous else root / "video" / (hashes.digest + suffix)
    if path.exists():
        if fingerprints(path) != hashes:
            raise Problem(f"An existing editor copy failed verification: {path.name}.")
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
        raise Problem("Immich returned an unexpected checksum lookup. Upload stopped.")
    decision = decisions[0]
    if decision.action == "accept":
        return None
    if decision.isTrashed:
        raise Problem("This exact video is in Immich trash. Restore it in Immich before retrying.")
    if decision.reason != "duplicate" or not decision.assetId:
        raise Problem(f"Immich rejected this video during checksum lookup: {decision.reason}.")
    return decision.assetId


def upload_file(client: Session, path: Path, filename: str, created: str, modified: str) -> UUID:
    """A failed upload restarts only after checking whether Immich accepted the prior request."""
    checksum = fingerprints(path).checksum
    media_type = "video/quicktime" if path.suffix.lower() == ".mov" else "video/mp4"
    url = client.base + "/assets"
    fields = {"fileCreatedAt": created, "fileModifiedAt": modified, "filename": filename}

    def attempt() -> UUID:
        existing = remote_duplicate(client, checksum)
        if existing:
            return existing
        with path.open("rb") as stream:
            response = httpx.post(
                url,
                headers={**client.headers, "x-immich-checksum": checksum},
                data=fields,
                files={"assetData": (filename, stream, media_type)},
                timeout=180,
            )
            return Uploaded.model_validate_json(response.raise_for_status().content).id

    try:
        found = retry_read(attempt, url)
    except httpx.HTTPStatusError as exc:
        raise Problem(
            f"Immich upload {filename}, HTTP {exc.response.status_code}: {exc.response.text[:240]}"
        ) from exc
    except httpx.TransportError as exc:
        raise Problem(f"Could not transfer {filename} to Immich: {exc}") from exc
    if inspect_original(client, found).checksum != checksum:
        raise Problem(f"Immich upload {found} did not match the local checksum.")
    return found


def add_to_album(client: Session, album: UUID, asset: UUID) -> None:
    response = request(
        "PUT",
        f"{client.base}/albums/{album}/assets",
        {**client.headers, "Content-Type": "application/json"},
        json.dumps({"ids": [str(asset)]}).encode(),
    )
    entries = TypeAdapter(list[Added]).validate_json(response)
    if len(entries) != 1 or entries[0].id != asset:
        raise Problem(f"Immich did not confirm that asset {asset} was added to album {album}.")
    if not entries[0].success and entries[0].error != "duplicate":
        raise Problem(f"Could not add asset {asset} to album {album}: {entries[0].error}.")
