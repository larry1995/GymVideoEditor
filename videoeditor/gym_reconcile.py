"""Track which Gym_Raw originals are still on the iPhone. Only an operator can trash a server copy."""

import hashlib
import json
import os
import sqlite3
import stat
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from filelock import FileLock, Timeout
from pydantic import AwareDatetime, ConfigDict, Field, ValidationError, field_validator

from .gym_guard import Candidate, inventory, trash
from .media import staging_directory
from .models import Key, Missing, Problem, PublicProblem, Record
from .shared import Digest, below

type State = Literal["unmapped", "present", "pending", "review", "blocked", "trashed"]
MAX_VIDEOS = 10_000
MAX_BODY = 1_000_000
# A snapshot stays current for one day. Two trash requests are at least one day apart.
DAY = timedelta(days=1)
CLOCK_SKEW = timedelta(minutes=5)
SCHEMA = """
PRAGMA foreign_keys=ON;
BEGIN IMMEDIATE;
-- Legacy phone, videos.absence and audit records have no proven binding. Leave them archived.
CREATE TABLE IF NOT EXISTS scoped_phone (
    scope TEXT PRIMARY KEY, record TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS videos (
    key TEXT PRIMARY KEY, asset_id TEXT NOT NULL, scope TEXT NOT NULL, sha256 TEXT NOT NULL,
    label TEXT NOT NULL, state TEXT NOT NULL, absence TEXT, removal TEXT,
    UNIQUE (scope, asset_id)
) STRICT;
CREATE TABLE IF NOT EXISTS confirmed_sources (
    key TEXT PRIMARY KEY REFERENCES videos(key), absence TEXT
) STRICT;
CREATE TRIGGER IF NOT EXISTS confirmed_identity
BEFORE UPDATE OF key,asset_id,scope,sha256,label ON videos
BEGIN SELECT RAISE(ABORT, 'A confirmed video keeps its identity.'); END;
CREATE TRIGGER IF NOT EXISTS confirmed_history BEFORE DELETE ON videos
BEGIN SELECT RAISE(ABORT, 'A confirmed video keeps its history.'); END;
CREATE TABLE IF NOT EXISTS scoped_audit (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, at TEXT NOT NULL, event TEXT NOT NULL
) STRICT;
"""


class Snapshot(Record):
    """Hashes of every original file in the iPhone album at one moment."""

    model_config = ConfigDict(strict=True, str_strip_whitespace=False)

    album: Literal["Gym_Raw"]
    captured_at: AwareDatetime
    complete: bool
    full_access: bool
    count: int = Field(ge=1, le=MAX_VIDEOS)
    sha256: tuple[Digest, ...] = Field(min_length=1, max_length=MAX_VIDEOS)

    @field_validator("captured_at", mode="before")
    @classmethod
    def iso_text(cls, value: object) -> object:
        """Pydantic would also read a string of digits as a Unix time."""
        return datetime.fromisoformat(value) if isinstance(value, str) else value


class Confirmation(Record):
    model_config = ConfigDict(strict=True)

    confirmed: bool


class Policy(Record):
    mode: Literal["dry-run", "confirm"]
    grace_hours: int = Field(ge=24, le=8760)

    @property
    def grace(self) -> timedelta:
        return timedelta(hours=self.grace_hours)


class Item(Record):
    can_confirm: bool
    key: Key
    label: str
    state: State
    absences: int
    eligible_at: AwareDatetime | None
    reason: str


class Event(Record):
    at: AwareDatetime
    event: str


class Reconciliation(Policy):
    snapshots: int
    last_snapshot: AwareDatetime | None
    items: tuple[Item, ...]
    audit: tuple[Event, ...]


class Phone(Record):
    """The newest accepted snapshot and count for one server, owner and album pair."""

    number: int
    captured: AwareDatetime
    received: AwareDatetime
    digests: frozenset[Digest]


class Absence(Record):
    """Consecutive snapshots without a file. The PC's clock starts the waiting period."""

    count: int
    since: AwareDatetime
    checked: AwareDatetime
    held: bool


class Removal(Record):
    at: AwareDatetime
    outcome: Literal["started", "failed", "trashed"]


class Video(Record):
    """One Immich original. Confirming its iPhone source saves these exact identifiers for good."""

    model_config = ConfigDict(str_strip_whitespace=False)

    key: Key
    asset_id: UUID
    scope: str
    sha256: str
    label: str
    state: State
    source: Literal["unseen", "found", "confirmed"]
    absence: Absence | None
    removal: Removal | None


class Listing(NamedTuple):
    """The guard's current answer. An asset or file listed twice has no one-to-one match."""

    videos: dict[str, Candidate]
    ambiguous: frozenset[str]
    scope: str | None


class Verdict(NamedTuple):
    state: State
    reason: str


def clock() -> datetime:
    return datetime.now(UTC)


def policy() -> Policy:
    """Only the operator's environment can allow removals or change the waiting period."""
    try:
        return Policy.model_validate_strings(
            {
                "mode": os.getenv("VIDEOEDITOR_GYM_RECONCILE", "dry-run"),
                "grace_hours": os.getenv("VIDEOEDITOR_GYM_GRACE_HOURS", "24"),
            }
        )
    except ValidationError as exc:
        raise Problem(
            "Set VIDEOEDITOR_GYM_RECONCILE to dry-run or confirm and "
            "VIDEOEDITOR_GYM_GRACE_HOURS to whole hours from 24 to 8760."
        ) from exc


def location(root: Path, name: str) -> Path:
    try:
        path = below(root, f"gym-worker/{name}")
    except Problem as exc:
        raise Problem("The gym-worker data folder cannot contain links or junctions.") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Problem("Use independent regular files for reconciliation. Check gym-worker links.")
    return path


@contextmanager
def ledger(root: Path) -> Iterator[sqlite3.Connection]:
    """One immediate transaction, so every decision and its audit entry are saved together."""
    path = location(root, "reconcile.sqlite3")
    with staging_directory(path.parent):
        # SQLite may read, modify or remove a sidecar as soon as it opens the database.
        for suffix in ("-wal", "-shm", "-journal"):
            location(root, path.name + suffix)
        with closing(sqlite3.connect(path, timeout=30)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.executescript(SCHEMA)
            yield connection


def opaque_key(item: Candidate) -> str:
    """Name an Immich asset for the dashboard without revealing its ID, scope or hash."""
    return hashlib.sha256(f"{item.scope}\n{item.asset_id}".encode()).hexdigest()


def ask_guard(root: Path) -> Listing:
    scope, reviewed = inventory(root)
    verified = scope if scope and all(item.scope == scope for item in reviewed) else None
    found = [(opaque_key(item), item) for item in reviewed]
    assets = Counter(key for key, _ in found)
    files = Counter(item.sha256 for _, item in found)
    repeated = (key for key, item in found if assets[key] > 1 or files[item.sha256] > 1)
    return Listing(dict(found), frozenset(repeated), verified)


@contextmanager
def exclusive(root: Path) -> Iterator[Listing]:
    """Give one thread or process at a time a current guard listing to act on."""
    try:
        with FileLock(location(root, "reconcile.lock"), timeout=10):
            yield ask_guard(root)
    except Timeout as exc:
        raise Problem("Another Gym_Raw check is running. Retry shortly.") from exc


def newest(db: sqlite3.Connection, live: Listing) -> Phone | None:
    row = db.execute("SELECT record FROM scoped_phone WHERE scope=?", (live.scope,)).fetchone()
    return Phone.model_validate_json(row["record"]) if row else None


def current(phone: Phone | None) -> bool:
    return phone is not None and -CLOCK_SKEW <= clock() - phone.captured <= DAY


def stored(db: sqlite3.Connection, live: Listing) -> list[Video]:
    """Include a live key with inconsistent saved scope so mismatch can block it as corrupt."""
    if live.scope is None:
        return []
    rows = db.execute(
        """SELECT json_object('key',key,'asset_id',asset_id,'scope',scope,'sha256',sha256,
             'label',label,'source',CASE WHEN c.key IS NULL THEN 'unseen' ELSE 'confirmed' END,
             'state',state,'absence',json(c.absence),'removal',json(removal)) AS record
           FROM videos LEFT JOIN confirmed_sources c USING(key)
           WHERE scope=? OR key IN (SELECT value FROM json_each(?))""",
        (live.scope, json.dumps(list(live.videos))),
    ).fetchall()
    return [Video.model_validate_json(row["record"]) for row in rows]


def enroll(db: sqlite3.Connection, item: Video) -> Video:
    """Insert the confirmed identifiers. No later statement may change them."""
    db.execute(
        """INSERT INTO videos(key,asset_id,scope,sha256,label,state) VALUES(?,?,?,?,?,?)
           ON CONFLICT(key) DO NOTHING""",
        (item.key, str(item.asset_id), item.scope, item.sha256, item.label, item.state),
    )
    db.execute("INSERT INTO confirmed_sources(key) VALUES(?)", (item.key,))
    return item.model_copy(update={"source": "confirmed"})


def save(db: sqlite3.Connection, item: Video) -> None:
    absence = item.absence.model_dump_json() if item.absence else None
    removal = item.removal.model_dump_json() if item.removal else None
    db.execute(
        "UPDATE videos SET state=?,removal=? WHERE key=?",
        (item.state, removal, item.key),
    )
    db.execute("UPDATE confirmed_sources SET absence=? WHERE key=?", (absence, item.key))


def note(db: sqlite3.Connection, scope: str, event: str) -> None:
    db.execute(
        "INSERT INTO scoped_audit(scope,at,event) VALUES(?,?,?)",
        (scope, clock().isoformat(), event),
    )


def visible(db: sqlite3.Connection, live: Listing) -> list[Video]:
    """Show what Immich lists now. A removal stays visible after its video is gone."""
    known = {item.key: item for item in stored(db, live)}
    phone = newest(db, live)
    digests = phone.digests if phone else frozenset()
    listed: list[Video] = []
    for key, item in live.videos.items():
        saved = known.get(key) or Video(
            key=key,
            asset_id=item.asset_id,
            scope=item.scope,
            sha256=item.sha256,
            label=item.label,
            state="unmapped",
            source="unseen",
            absence=None,
            removal=None,
        )
        if saved.source == "unseen" and saved.sha256 in digests:
            saved = saved.model_copy(update={"source": "found"})
        listed.append(saved)
    return listed + [
        item
        for item in known.values()
        if item.scope == live.scope and item.removal and item.key not in live.videos
    ]


def find(items: Iterable[Video], key: Key) -> Video:
    for item in items:
        if item.key == key:
            return item
    raise Missing("This video is no longer listed. Reload the page.")


def mismatch(item: Video, live: Listing) -> str | None:
    """Recheck every saved identifier. A matching key alone proves nothing about the file."""
    candidate = live.videos.get(item.key)
    if candidate is None:
        return "Immich no longer lists this video in Gym_Raw."
    saved = (item.asset_id, item.scope, item.sha256)
    if saved != (candidate.asset_id, candidate.scope, candidate.sha256):
        return "Immich now lists a different file for this confirmed video."
    if item.key in live.ambiguous:
        return "Immich lists this exact file more than once."
    return None


def assess(item: Video, live: Listing, settings: Policy) -> Verdict:
    """Decide from saved evidence only. A restart or a repeated request changes nothing."""
    outcome = item.removal.outcome if item.removal else None
    if outcome == "trashed":
        return Verdict("trashed", "Moved to Immich trash at your request.")
    if outcome == "started":
        return Verdict("blocked", "A trash request is still open. Check this video in Immich.")
    if problem := mismatch(item, live):
        return Verdict("blocked", problem)
    if item.source == "unseen":
        return Verdict("unmapped", "The latest iPhone snapshot does not list this exact file.")
    if item.source == "found":
        return Verdict("unmapped", "The iPhone lists this exact file. Check Photos, then confirm.")
    absence = item.absence
    if absence is None:
        return Verdict("present", "The latest iPhone snapshot lists this exact file.")
    if absence.held:
        return Verdict(
            "blocked",
            "It disappeared together with many other videos. "
            "Put it back in Gym_Raw on the iPhone or manage it in Immich.",
        )
    if absence.count < 2 or absence.checked < absence.since + settings.grace:
        return Verdict(
            "pending", "Missing on the iPhone. Take another snapshot after the waiting period."
        )
    candidate = live.videos[item.key]
    if not candidate.eligible:
        # A dry run finishes counting without trash permission. Confirm mode offers nothing here.
        return Verdict(
            "review" if settings.mode == "dry-run" else "blocked",
            f"Still missing after the waiting period, but removal is not allowed. {candidate.reason}",
        )
    return Verdict(
        "review", "Still missing after the waiting period. Check Photos and Immich before removal."
    )


def observe(item: Video, phone: Phone, mass: bool) -> Video:
    """Count another absence, or forget all of them once the file is back."""
    if item.sha256 in phone.digests:
        return item.model_copy(update={"absence": None})
    earlier = item.absence
    absence = Absence(
        count=earlier.count + 1 if earlier else 1,
        since=earlier.since if earlier else phone.received,
        checked=min(phone.captured, phone.received),
        held=mass or (earlier is not None and earlier.held),
    )
    return item.model_copy(update={"absence": absence})


def settle(db: sqlite3.Connection, live: Listing, settings: Policy, items: Iterable[Video]) -> None:
    """Save changed evidence and audit every new state. Call this only while holding the lock."""
    for item in items:
        if item.scope != live.scope:
            continue
        updated = item
        if item.removal and item.removal.outcome == "started":
            # The lock holder is not waiting for an answer, so this request failed or was cut off.
            note(db, item.scope, f"{item.label}: the trash request did not finish. Check Immich.")
            failed = item.removal.model_copy(update={"outcome": "failed"})
            updated = item.model_copy(update={"removal": failed})
        state, reason = assess(updated, live, settings)
        if state != item.state:
            note(db, item.scope, f"{item.label}: {item.state} → {state}. {reason}")
        save(db, updated.model_copy(update={"state": state}))


def describe(item: Video, live: Listing, settings: Policy, phone: Phone | None) -> Item:
    state, reason = assess(item, live, settings)
    waiting = item.absence if state in ("pending", "review") else None
    return Item(
        can_confirm=state == "unmapped" and item.source == "found" and current(phone),
        key=item.key,
        label=item.label,
        state=state,
        absences=item.absence.count if item.absence else 0,
        eligible_at=waiting.since + settings.grace if waiting else None,
        reason=reason,
    )


def report(db: sqlite3.Connection, live: Listing, settings: Policy) -> Reconciliation:
    phone = newest(db, live)
    events = db.execute(
        "SELECT at,event FROM scoped_audit WHERE scope=? ORDER BY id DESC LIMIT 100", (live.scope,)
    ).fetchall()
    return Reconciliation(
        **settings.model_dump(),
        snapshots=phone.number if phone else 0,
        last_snapshot=phone.captured if phone else None,
        items=tuple(describe(item, live, settings, phone) for item in visible(db, live)),
        audit=tuple(Event(at=row["at"], event=row["event"]) for row in events),
    )


def overview(root: Path) -> Reconciliation:
    live = ask_guard(root)
    with ledger(root) as db:
        return report(db, live, policy())


def full_album(snapshot: Snapshot) -> frozenset[str]:
    """A missing file only means something if the iPhone listed the whole album."""
    digests = frozenset(snapshot.sha256)
    if not snapshot.full_access:
        raise PublicProblem("Allow full photo access on the iPhone, then take a new snapshot.")
    if not snapshot.complete or snapshot.count != len(snapshot.sha256):
        raise PublicProblem("This snapshot is incomplete. Take a new one on the iPhone.")
    if len(digests) != snapshot.count:
        raise PublicProblem("This snapshot lists a file twice. Remove the duplicate from Gym_Raw.")
    return digests


def receive(root: Path, snapshot: Snapshot) -> Reconciliation:
    """Accept only a current snapshot that is newer than the last one."""
    settings = policy()
    digests = full_album(snapshot)
    with exclusive(root) as live, ledger(root) as db:
        if live.scope is None or not live.videos:
            raise PublicProblem(
                "Verify a Gym_Raw video under one account before taking a snapshot."
            )
        received = clock()
        previous = newest(db, live)
        if not -CLOCK_SKEW <= received - snapshot.captured_at <= DAY:
            raise Problem(
                "This snapshot is over a day old or dated in the future. "
                "Check the clocks and take a new one."
            )
        if previous and snapshot.captured_at <= previous.captured:
            raise PublicProblem("This snapshot is not newer than the last one. Take a new one.")
        lost = previous.digests - digests if previous else frozenset()
        # Losing over a quarter of the album at once points to a bad snapshot or a bulk cleanup.
        mass = previous is not None and len(lost) > max(1, len(previous.digests) // 4)
        phone = Phone(
            number=previous.number + 1 if previous else 1,
            captured=snapshot.captured_at,
            received=received,
            digests=digests,
        )
        db.execute(
            "INSERT OR REPLACE INTO scoped_phone VALUES(?,?)", (live.scope, phone.model_dump_json())
        )
        note(
            db,
            live.scope,
            f"iPhone snapshot accepted: {snapshot.count} listed, {len(lost)} gone since the last."
            + (" Too many at once, so missing videos are blocked." if mass else ""),
        )
        observed = (
            observe(item, phone, mass)
            for item in stored(db, live)
            if item.scope == live.scope and item.source == "confirmed"
        )
        settle(db, live, settings, observed)
        return report(db, live, settings)


def confirm(root: Path, key: Key) -> Reconciliation:
    """Track a video whose exact file is on the iPhone. This needs no permission to trash it."""
    settings = policy()
    with exclusive(root) as live, ledger(root) as db:
        item = find(visible(db, live), key)
        state, reason = assess(item, live, settings)
        if state == "unmapped":
            if item.source != "found" or not current(newest(db, live)):
                raise Problem("Take a new iPhone snapshot that lists this video, then confirm it.")
            settle(db, live, settings, [enroll(db, item)])
        elif state != "present":
            raise Problem(reason)
        return report(db, live, settings)


def discard(root: Path, key: Key) -> Reconciliation:
    """Trash one reviewed video. The attempt is saved first and counts for the day if it fails."""
    settings = policy()
    if settings.mode != "confirm":
        raise Problem(
            "Dry run is on, so nothing was removed. "
            "Set VIDEOEDITOR_GYM_RECONCILE=confirm and restart to allow single removals."
        )
    with exclusive(root) as live:
        with ledger(root) as db:
            settle(db, live, settings, stored(db, live))
            items = visible(db, live)
            item = find(items, key)
            state, reason = assess(item, live, settings)
            if state != "review":
                raise Problem(f"Only a video in review can be removed. {reason}")
            phone = newest(db, live)
            if (
                phone is None
                or not current(phone)
                or item.sha256 in phone.digests
                or not item.absence
                or item.absence.checked != min(phone.captured, phone.received)
            ):
                raise Problem("Take a new iPhone snapshot to confirm that this video is missing.")
            started = clock()
            # Changing accounts must not reset the operator's daily removal limit.
            attempts = db.execute("SELECT removal FROM videos WHERE removal IS NOT NULL")
            if any(
                started - Removal.model_validate_json(row["removal"]).at < DAY for row in attempts
            ):
                raise Problem("Only one removal per day is allowed. Try again tomorrow.")
            item = item.model_copy(update={"removal": Removal(at=started, outcome="started")})
            save(db, item)
            note(db, item.scope, f"{item.label}: trash requested by the operator.")
        try:
            trash(root, live.videos[key])
            item = item.model_copy(update={"removal": Removal(at=started, outcome="trashed")})
        finally:
            with ledger(root) as db:
                settle(db, live, settings, [item])
        with ledger(root) as db:
            return report(db, live, settings)


def tick(root: Path) -> None:
    """Audit guard changes and unfinished requests between snapshots. This never removes a video."""
    with exclusive(root) as live, ledger(root) as db:
        settle(db, live, policy(), stored(db, live))


async def dashboard_json(request: Request) -> bytes:
    """Accept JSON only from the dashboard's own origin. A missing origin is refused too."""
    if request.headers.get("origin") != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "Use the local VideoEditor dashboard.")
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "Send this request as application/json.")
    return await request.body()


def require_confirmation(raw: Annotated[bytes, Depends(dashboard_json)]) -> None:
    if not Confirmation.model_validate_json(raw).confirmed:
        raise PublicProblem("Confirm this step before continuing.")


def router(root: Path) -> APIRouter:
    api = APIRouter(prefix="/api/gym/reconciliation", max_body_size=MAX_BODY)

    @api.get("")
    def show() -> Reconciliation:
        return overview(root)

    @api.post("/snapshot")
    def add_snapshot(raw: Annotated[bytes, Depends(dashboard_json)]) -> Reconciliation:
        return receive(root, Snapshot.model_validate_json(raw))

    @api.post("/{key}/confirm", dependencies=[Depends(require_confirmation)])
    def confirm_source(key: Key) -> Reconciliation:
        return confirm(root, key)

    @api.post("/{key}/trash", dependencies=[Depends(require_confirmation)])
    def move_to_trash(key: Key) -> Reconciliation:
        return discard(root, key)

    return api
