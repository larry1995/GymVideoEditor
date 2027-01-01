"""Single local Gym_Raw session worker. Neither polling nor regeneration uploads media."""

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

import httpx2 as httpx
from dotenv import load_dotenv
from filelock import FileLock, Timeout
from keyring.errors import KeyringError
from pydantic import Field, TypeAdapter, ValidationError

from . import gym_preview, immich, network
from .immich_media import download, fingerprints
from .media import InputFile, discard_upload, publish_upload
from .models import GymReceipt, Problem, Record
from .storage import database, editor_root, now, prepare_storage

type Stage = Literal["idle", "settling", "running", "done", "failed", "interrupted"]
Receipt = GymReceipt


class AlbumChanged(Problem):
    """The next complete observation must settle before automatically restarting."""


class Input(Record):
    id: UUID
    recovery: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    checksum: str
    name: str = Field(pattern=r"^[a-f0-9]{64}\.(mov|mp4|m4v)$")


class State(Record):
    session: str | None = None
    state: Stage = "idle"
    stage: str = "Idle"
    last_sync: str | None = None
    pending: int = 0
    completed: int = 0
    previews: int = 0
    owner: int | None = None


def directory(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts)
    if target.resolve() != target or not target.is_relative_to(root):
        raise Problem("Use a local directory without links or junctions.")
    target.mkdir(parents=True, exist_ok=True)
    return target


def save(path: Path, content: str) -> None:
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    # Windows readers can hold a brief sharing lock on the old status file.
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.03 * (attempt + 1))


def read_state(work: Path) -> State:
    file = work / "state.json"
    return State.model_validate_json(file.read_bytes()) if file.is_file() else State()


def busy(lock: Path) -> bool:
    try:
        with FileLock(lock, timeout=0):
            return False
    except Timeout:
        return True


def status(work: Path) -> str:
    polling = busy(work / "poll.lock")
    processing = busy(work / "run.lock")
    state = read_state(work)
    pid = state.owner if processing else None
    if not processing and polling and (work / "poll.pid").is_file():
        pid = int((work / "poll.pid").read_text())
    if not processing and state.state == "running":
        state = state.model_copy(update={"state": "interrupted", "stage": "Retry now to recover"})
    return json.dumps(
        {
            **state.model_dump(exclude={"owner"}),
            "worker_running": polling,
            "processing": processing,
            "pid": pid,
        }
    )


def album(api: immich.Session, identifier: UUID) -> list[immich.AlbumItem]:
    cursor: str | None = None
    seen: set[str | None] = set()
    items: list[immich.AlbumItem] = []
    while cursor not in seen:
        seen.add(cursor)
        page = immich.search(api, "", cursor, identifier)
        items.extend(page.items)
        cursor = page.next
        if not cursor:
            return items
    raise Problem("Repeated album page. Retry the sync.")


def latest(api: immich.Session, bound: immich.Albums, work: Path) -> tuple[immich.AlbumItem, ...]:
    edited = album(api, bound.edited)
    blocked = {item.checksum for item in edited}
    ids = {item.id for item in edited}
    for receipt in work.glob("*/published.json"):
        blocked.update(TypeAdapter(list[str]).validate_json(receipt.read_bytes()))
    source = sorted(
        album(api, bound.raw),
        key=lambda a: (datetime.fromisoformat(a.fileCreatedAt), str(a.id)),
        reverse=True,
    )
    selected: list[immich.AlbumItem] = []
    for item in source:
        if item.id in ids or item.checksum in blocked or not item.checksum:
            continue
        if (
            selected
            and (
                datetime.fromisoformat(selected[-1].fileCreatedAt)
                - datetime.fromisoformat(item.fileCreatedAt)
            ).total_seconds()
            > 5400
        ):
            break
        selected.append(item)
        blocked.add(item.checksum)
        ids.add(item.id)
    return tuple(reversed(selected))


def identifier(checksums: tuple[str, ...]) -> str:
    return hashlib.sha256(",".join(checksums).encode("ascii")).hexdigest()[:12]


def original_path(root: Path, item: Input) -> Path:
    parent = root / "gym-worker" / "recovered" / item.recovery if item.recovery else root / "video"
    path = parent / item.name
    if path.resolve() != path or path.is_symlink():
        raise Problem("Unsafe link in the video library.")
    return path


def intact(root: Path, item: Input) -> bool:
    path = original_path(root, item)
    if not path.is_file():
        return False
    hashes = fingerprints(path)
    return hashes.digest == path.stem and hashes.checksum == item.checksum


def sources(root: Path, folder: Path) -> tuple[Input, ...]:
    result = TypeAdapter(tuple[Input, ...]).validate_json((folder / "inputs.json").read_bytes())
    if not result or identifier(tuple(i.checksum for i in result)) != folder.name:
        raise Problem("The saved session does not match its original inputs.")
    if not all(intact(root, i) for i in result):
        raise Problem("Missing or damaged original. Synchronize the session before regenerating.")
    return result


def studio_copy(root: Path, api: immich.Session, item: immich.AlbumItem) -> Input | None:
    db = root / "studio.sqlite3"
    if not db.is_file() or db.resolve() != db:
        return None
    connection = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT path,digest FROM immich_originals WHERE server=? AND asset_id=? AND checksum=?",
            (api.base, str(item.id), item.checksum),
        ).fetchone()
    finally:
        connection.close()
    if not row or (root / row[0]).parent != root / "video" or Path(row[0]).stem != row[1]:
        return None
    entry = Input(id=item.id, checksum=item.checksum, name=Path(row[0]).name)
    return entry if intact(root, entry) else None


def retrieve(
    root: Path,
    folder: Path,
    api: immich.Session,
    bound: immich.Albums,
    items: tuple[immich.AlbumItem, ...],
) -> None:
    file = folder / "inputs.json"
    cached = (
        TypeAdapter(tuple[Input, ...]).validate_json(file.read_bytes()) if file.exists() else ()
    )
    previous = {(e.id, e.checksum): e for e in cached}
    records: list[Input] = []
    for item in items:
        saved = previous.get((item.id, item.checksum))
        if saved and intact(root, saved):
            records.append(saved)
            continue
        existing = studio_copy(root, api, item)
        if existing:
            records.append(existing)
            continue
        # Serialize network transfers with the dashboard. Never replace a changed file.
        with FileLock(root / "studio.lock", timeout=0):
            if immich.checked_albums(root, api) != bound or item not in latest(
                api, bound, folder.parent
            ):
                raise AlbumChanged("The album changed during download.")
            original = immich.inspect_original(api, item.id)
            if original.checksum != item.checksum:
                raise AlbumChanged("Asset changed during download.")
            spool = directory(folder.parent, "spool")
            for part in ("video", "transfers"):
                directory(spool, part)
            prepare_storage(spool)
            copy = download(spool, api, original, lambda value, message: None)
            if copy.path.resolve() != copy.path or copy.path.parent != spool / "video":
                raise Problem("Unsafe transfer spool.")
            staged = InputFile(copy.digest, copy.path.name, copy.path, copy.path.lstat())
            entry = Input(id=item.id, checksum=item.checksum, name=copy.path.name)
            directory(root, "video")
            dest = original_path(root, entry)
            if dest.exists() and not intact(root, entry):
                entry = entry.model_copy(update={"recovery": uuid4().hex})
                dest = original_path(root, entry)
                directory(root, "gym-worker", "recovered", str(entry.recovery))
            publish_upload(staged, dest)
            if not intact(root, entry):
                raise Problem("Verified copy conflicts with the editor library.")
            discard_upload(staged)
            records.append(entry)
    if tuple(records) != cached:
        save(file, TypeAdapter(list[Input]).dump_json(records).decode())


def register(
    root: Path,
    folder: Path,
    api: immich.Session,
    bound: immich.Albums,
    items: tuple[immich.AlbumItem, ...],
) -> None:
    """Share only verified copies with the editor. Its active scanner owns its own database."""
    if busy(root / "studio.lock"):
        return
    with FileLock(root / "studio.lock", timeout=0):
        if not (root / "studio.sqlite3").is_file():
            prepare_storage(root)
        inputs = TypeAdapter(tuple[Input, ...]).validate_json((folder / "inputs.json").read_bytes())
        with database(root) as db:
            known = {
                row[0]
                for row in db.execute(
                    "SELECT asset_id FROM immich_originals WHERE server=?", (api.base,)
                )
            }
        staged: list[tuple[str, ...]] = []
        for item in inputs:
            if str(item.id) in known or item.recovery:
                continue
            asset = immich.inspect_original(api, item.id)
            if asset.checksum != item.checksum or not intact(root, item):
                raise AlbumChanged("Original changed before registration.")
            staged.append(
                (
                    api.base,
                    str(item.id),
                    item.checksum,
                    Path(item.name).stem,
                    str(Path("video") / item.name),
                    asset.model_dump_json(exclude_unset=True),
                    now(),
                )
            )
        if not staged:
            return
        if immich.checked_albums(root, api) != bound or items != latest(api, bound, folder.parent):
            raise AlbumChanged("Album changed before registration.")
        with database(root) as db:
            db.executemany(
                """INSERT OR IGNORE INTO immich_originals
                (server,asset_id,checksum,digest,path,metadata,updated)
                VALUES(?,?,?,?,?,?,?)""",
                staged,
            )


def build(root: Path, folder: Path, state: State, action: str) -> None:
    work = folder.parent
    library = sources(root, folder)
    paths = tuple(original_path(root, i) for i in library)
    media = tuple(gym_preview.inspect(p) for p in paths)
    plan = gym_preview.selection(folder, paths, media)
    # Keep verified revisions for identical decisions until an explicit regeneration.
    digest = hashlib.sha256(plan.model_dump_json().encode()).hexdigest()
    receipt = folder / "receipt.json"
    destination = directory(root, "exports", "Gym", folder.name)
    if receipt.exists() and action != "regenerate":
        old = Receipt.model_validate_json(receipt.read_bytes())
        prior = destination / old.revision
        if (
            old.recipe == digest
            and len(old.digests) == len(gym_preview.PRESETS)
            and all(
                (prior / f"{preset}.mp4").is_file()
                and (prior / f"{preset}.mp4").resolve() == prior / f"{preset}.mp4"
                and fingerprints(prior / f"{preset}.mp4").digest == expected
                for preset, expected in zip(gym_preview.PRESETS, old.digests, strict=True)
            )
        ):
            save(
                work / "state.json",
                state.model_copy(
                    update={
                        "state": "done",
                        "stage": "Verified existing previews",
                        "pending": 0,
                        "previews": 3,
                        "owner": None,
                    }
                ).model_dump_json(),
            )
            return
    revision = uuid4().hex[:12]
    target = directory(destination, revision)
    verified: list[str] = []

    def report(stage: str) -> None:
        save(
            work / "state.json",
            state.model_copy(update={"stage": stage, "previews": len(verified)}).model_dump_json(),
        )

    for preset in gym_preview.PRESETS:
        path = gym_preview.render(target, paths, media, plan, preset, report)
        verified.append(fingerprints(path).digest)
    sources(root, folder)
    if gym_preview.selection(folder, paths, media) != plan:
        raise Problem("Recipe changed during rendering. Regenerate the session.")
    done = Receipt(revision=revision, digests=tuple(verified), recipe=digest)
    save(target / "verified.json", done.model_dump_json())
    save(receipt, done.model_dump_json())
    save(
        work / "state.json",
        state.model_copy(
            update={
                "state": "done",
                "stage": "Verified all previews",
                "pending": 0,
                "previews": len(verified),
                "completed": state.completed + 1,
                "owner": None,
            }
        ).model_dump_json(),
    )


def connection(root: Path) -> tuple[immich.Session, immich.Albums]:
    proxy = (
        not hasattr(network, "direct")
        and any(k in urllib.request.getproxies() for k in ("all", "http"))
        and not urllib.request.proxy_bypass("127.0.0.1")
    )
    if immich.status(root).address != immich.MANAGED_ADDRESS or proxy:
        raise Problem("Use the local Immich Studio connection without system proxies.")
    api = immich.connect(root)
    if api.base != immich.MANAGED_ADDRESS + "/api":
        raise Problem("The Immich connection changed.")
    bound = immich.checked_albums(root, api)
    if bound.raw == bound.edited:
        raise Problem("Input and output albums must differ.")
    return api, bound


def execute(root: Path, work: Path, command: str, session: str | None) -> None:
    current = read_state(work)
    state = current.model_copy(
        update={
            "owner": os.getpid(),
            "state": "running",
            "stage": "Checking verified inputs",
            "session": session,
            "previews": 0,
            "pending": 1,
        }
    )
    save(work / "state.json", state.model_dump_json())
    if command == "regenerate":
        if (
            not session
            or not re.fullmatch("[a-f0-9]{12}", session)
            or not (work / session / "inputs.json").is_file()
        ):
            raise Problem("Unknown saved session.")
        folder = directory(work, session)
        scope = folder / "albums.json"
        if scope.is_file() or immich.status(root).albums:
            api, bound = connection(root)
            if scope.is_file() and immich.Albums.model_validate_json(scope.read_bytes()) != bound:
                raise Problem("Recheck the original source album for this session.")
            raw = {(x.id, x.checksum) for x in album(api, bound.raw)}
            edited = album(api, bound.edited)
            excluded = {x.checksum for x in edited}
            returned = {x.id for x in edited}
            if any(
                (x.id, x.checksum) not in raw or x.checksum in excluded or x.id in returned
                for x in sources(root, folder)
            ):
                raise Problem("The session contains an ineligible or removed video.")
    else:
        api, bound = connection(root)
        items = latest(api, bound, work)
        if not items:
            save(work / "observed.json", "empty")
            save(
                work / "state.json",
                current.model_copy(
                    update={
                        "last_sync": now(),
                        "state": "idle",
                        "stage": "No eligible Gym_Raw videos",
                        "session": None,
                        "previews": 0,
                        "pending": 0,
                        "owner": None,
                    }
                ).model_dump_json(),
            )
            return
        session = identifier(tuple(v.checksum for v in items))
        folder = directory(work, session)
        state = state.model_copy(update={"session": session, "last_sync": now()})
        if command == "start" and not (folder / "receipt.json").is_file():
            first = work / "observed.json"
            if not first.exists() or first.read_text() != session:
                save(first, session)
            if time.time() - first.stat().st_mtime < 120:
                save(
                    work / "state.json",
                    state.model_copy(
                        update={
                            "state": "settling",
                            "stage": "Waiting for stable uploads",
                            "previews": 0,
                            "owner": None,
                        }
                    ).model_dump_json(),
                )
                return
        save(
            work / "state.json",
            state.model_copy(
                update={"stage": "Checking original media", "previews": 0}
            ).model_dump_json(),
        )
        retrieve(root, folder, api, bound, items)
        if immich.checked_albums(root, api) != bound or items != latest(api, bound, work):
            raise AlbumChanged("Album changed before render. Retry synchronization.")
        register(root, folder, api, bound, items)
        save(folder / "albums.json", bound.model_dump_json())
    state = state.model_copy(update={"session": session, "previews": 0})
    build(root, folder, state, command)


def transient(error: BaseException) -> bool:
    for exc in (error, error.__cause__, error.__context__):
        if isinstance(exc, httpx.TransportError):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in (408, 429) or exc.response.status_code >= 500
    return False


def run_job(root: Path, work: Path, command: str, session: str | None) -> int:
    try:
        with FileLock(work / "run.lock", timeout=0):
            try:
                execute(root, work, command, session)
            except (AlbumChanged, Timeout) as exc:
                save(work / "observed.json", "waiting")
                message = (
                    "Album changed. Waiting for stable uploads."
                    if isinstance(exc, AlbumChanged)
                    else "Waiting for the current studio transfer."
                )
                save(
                    work / "state.json",
                    read_state(work)
                    .model_copy(
                        update={"state": "settling", "stage": message, "pending": 1, "owner": None}
                    )
                    .model_dump_json(),
                )
                return 3
            except (
                OSError,
                ValueError,
                Problem,
                KeyringError,
                sqlite3.Error,
                httpx.HTTPError,
            ) as exc:
                retry = command == "start" and transient(exc)
                stage = read_state(work).stage
                failure = f"{stage} failed ({type(exc).__name__}). " + (
                    "Check the FFmpeg build, encoder and storage."
                    if stage.startswith(("Rendering", "Verifying"))
                    else "Check the private albums, connection and original files."
                )
                save(
                    work / "state.json",
                    read_state(work)
                    .model_copy(
                        update={"state": "failed", "stage": failure, "owner": None, "pending": 0}
                    )
                    .model_dump_json(),
                )
                if retry:
                    save(work / "observed.json", "waiting")
                return 4 if retry else 1
            return 0
    except Timeout:
        return 3


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "progress", "start", "now"):
        commands.add_parser(name)
    commands.add_parser("regenerate").add_argument("session")
    args = parser.parse_args()
    if args.command == "regenerate" and not re.fullmatch("[a-f0-9]{12}", args.session):
        parser.error("Expected a 12-character session code.")
    load_dotenv(Path(".env"))
    root = editor_root()
    work = directory(root, "gym-worker")
    if args.command in ("status", "progress"):
        print(status(work))
        return 0
    if args.command == "start":
        try:
            with FileLock(work / "poll.lock", timeout=0):
                save(work / "poll.pid", str(os.getpid()))
                failures = 0
                while True:
                    result = run_job(root, work, "start", None)
                    print(status(work), flush=True)
                    if result == 4 and failures < 3:
                        delay = 15 * (2**failures)
                        failures += 1
                        logging.warning(
                            "gym_sync_retry", extra={"attempt": failures, "delay_seconds": delay}
                        )
                        time.sleep(delay)
                        continue
                    if result in (1, 4):
                        return 1
                    failures = 0
                    time.sleep(60)
        except Timeout:
            print(status(work))
            return 3
        except KeyboardInterrupt:
            return 0
    result = run_job(root, work, args.command, getattr(args, "session", None))
    print(status(work))
    return result


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, sqlite3.Error, Problem, ValidationError, ValueError) as error:
        print(json.dumps({"state": "failed", "stage": type(error).__name__}))
        raise SystemExit(1) from None
