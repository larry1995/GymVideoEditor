"""Check iPhone snapshots, confirmations and removals over HTTP with a synthetic Immich guard."""

import hashlib
import json
import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context
from pathlib import Path
from threading import Event
from time import sleep
from unittest.mock import patch
from uuid import NAMESPACE_OID, uuid5

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from videoeditor import gym_reconcile
from videoeditor.gym_guard import Candidate
from videoeditor.gym_reconcile import Item, Reconciliation
from videoeditor.models import Missing, Problem

API = "/api/gym/reconciliation"
HOUR = timedelta(hours=1)


def digest(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def video(name: str) -> Candidate:
    return Candidate(
        asset_id=uuid5(NAMESPACE_OID, name),
        sha256=digest(name),
        scope="synthetic album",
        label=f"{name}.MOV",
        eligible=True,
        reason="Backed up",
    )


class Studio:
    """The real router, database and lock around a synthetic guard and a movable clock."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.now = datetime(2026, 12, 1, 9, tzinfo=UTC)
        self.phone_offset = timedelta()
        self.listed = [video(name) for name in ("squat", "bench")]
        self.empty_scope = ""
        self.requests: list[Candidate] = []
        self.asked = Event()
        self.failure: Exception | None = None
        app = FastAPI()
        app.include_router(gym_reconcile.router(root))

        @app.exception_handler(Problem)
        @app.exception_handler(ValidationError)
        async def refused(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=422)

        @app.exception_handler(Missing)
        async def missing(_: Request, exc: Missing) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        self.client = TestClient(app, headers={"Origin": "http://testserver"})

    def inventory(self, root: Path) -> tuple[str, tuple[Candidate, ...]]:
        assert root == self.root
        return (self.listed[0].scope if self.listed else self.empty_scope), tuple(self.listed)

    def trash(self, root: Path, candidate: Candidate) -> None:
        assert root == self.root
        self.requests.append(candidate)
        self.asked.set()
        sleep(0.2)
        if self.failure:
            raise self.failure

    def report(self) -> Reconciliation:
        return Reconciliation.model_validate(self.client.get(API).raise_for_status().json())

    def item(self, name: str) -> Item:
        return next(item for item in self.report().items if item.label == f"{name}.MOV")

    def payload(self, *names: str) -> dict[str, object]:
        return {
            "album": "Gym_Raw",
            "captured_at": (self.now + self.phone_offset).isoformat(),
            "complete": True,
            "full_access": True,
            "count": len(names),
            "sha256": [digest(name) for name in names],
        }

    def snapshot(self, *names: str) -> None:
        self.client.post(f"{API}/snapshot", json=self.payload(*names)).raise_for_status()

    def act(self, name: str, step: str) -> int:
        path = f"{API}/{self.item(name).key}/{step}"
        return self.client.post(path, json={"confirmed": True}).status_code

    def track(self, *names: str) -> None:
        self.snapshot(*names)
        for name in names:
            assert self.item(name).can_confirm
            assert self.act(name, "confirm") == 200
            assert not self.item(name).can_confirm

    def lose(self, *remaining: str) -> None:
        """Pass two absences and the full waiting period."""
        self.now += HOUR
        self.snapshot(*remaining)
        self.now += 24 * HOUR
        self.snapshot(*remaining)


@pytest.fixture
def studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Studio:
    studio = Studio(tmp_path)
    monkeypatch.setattr(gym_reconcile, "inventory", studio.inventory)
    monkeypatch.setattr(gym_reconcile, "trash", studio.trash)
    monkeypatch.setattr(gym_reconcile, "clock", lambda: studio.now)
    monkeypatch.setenv("VIDEOEDITOR_GYM_RECONCILE", "confirm")
    monkeypatch.delenv("VIDEOEDITOR_GYM_GRACE_HOURS", raising=False)
    return studio


def test_reviewed_removal(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only two absences, the waiting period, a new snapshot and an operator lead to a removal."""
    assert studio.client.get(API).json() == {
        "mode": "confirm",
        "grace_hours": 24,
        "snapshots": 0,
        "last_snapshot": None,
        "items": [
            {
                "can_confirm": False,
                "key": studio.item(name).key,
                "label": f"{name}.MOV",
                "state": "unmapped",
                "absences": 0,
                "eligible_at": None,
                "reason": "The latest iPhone snapshot does not list this exact file.",
            }
            for name in ("squat", "bench")
        ],
        "audit": [],
    }
    assert studio.act("squat", "confirm") == 422
    studio.track("squat", "bench")
    before = studio.report()
    assert studio.act("squat", "confirm") == 200 and studio.report() == before

    studio.now += HOUR
    first = studio.now
    studio.snapshot("bench")
    missing = studio.item("squat")
    assert (missing.state, missing.absences) == ("pending", 1)
    assert missing.eligible_at == first + 24 * HOUR
    studio.now += HOUR
    studio.snapshot("bench")
    assert (studio.item("squat").state, studio.item("squat").absences) == ("pending", 2)
    studio.now = first + 24 * HOUR
    assert studio.item("squat").state == "pending" and studio.act("squat", "trash") == 422
    studio.snapshot("bench")
    assert studio.item("squat").state == "review"

    monkeypatch.delenv("VIDEOEDITOR_GYM_RECONCILE")
    assert studio.report().mode == "dry-run" and studio.act("squat", "trash") == 422
    monkeypatch.setenv("VIDEOEDITOR_GYM_RECONCILE", "confirm")
    studio.now += 25 * HOUR
    assert studio.act("squat", "trash") == 422
    studio.snapshot("bench")
    for _ in range(3):
        gym_reconcile.tick(studio.root)
    assert not studio.requests
    assert studio.act("squat", "trash") == 200
    assert studio.requests == [video("squat")]
    assert studio.act("squat", "trash") == 422 and studio.act("squat", "confirm") == 422
    studio.listed = [video("bench")]
    assert studio.item("squat").state == "trashed" and studio.item("bench").state == "present"
    assert len(studio.requests) == 1
    steps = [entry.event for entry in studio.report().audit if entry.event.startswith("squat")]
    assert [step.partition(". ")[0] for step in reversed(steps)] == [
        "squat.MOV: unmapped → present",
        "squat.MOV: present → pending",
        "squat.MOV: pending → review",
        "squat.MOV: trash requested by the operator.",
        "squat.MOV: review → trashed",
    ]


def test_last_removal_keeps_only_the_verified_bindings_receipt(studio: Studio) -> None:
    studio.listed = [video("squat")]
    studio.snapshot("squat", "bench")
    assert studio.act("squat", "confirm") == 200
    studio.lose("bench")
    assert studio.act("squat", "trash") == 200
    receipt = studio.report()
    studio.empty_scope = studio.listed[0].scope
    studio.listed = []
    gym_reconcile.tick(studio.root)
    assert studio.report() == receipt and studio.item("squat").state == "trashed"
    assert any("trash requested" in event.event for event in receipt.audit)
    studio.empty_scope = "another account"
    other = studio.report()
    assert not other.audit and not other.items and not other.snapshots
    studio.empty_scope = video("squat").scope
    assert studio.report() == receipt and studio.requests == [video("squat")]


def test_binding_reconnect_does_not_count_foreign_absences(studio: Studio) -> None:
    studio.track("squat", "bench")
    original = studio.listed
    before = studio.report()
    studio.listed = [item.model_copy(update={"scope": "other binding"}) for item in original]
    studio.lose("bench")
    gym_reconcile.tick(studio.root)
    other = studio.report()
    studio.listed = original
    assert studio.act("squat", "trash") == 422
    assert not studio.requests and studio.report() == before
    assert other.snapshots == 2 and all(item.absences == 0 for item in other.items)
    studio.lose("bench")
    assert studio.item("squat").state == "review"
    assert not studio.requests
    path = f"{API}/{studio.item('squat').key}/trash"
    assert studio.client.post(path, json={"confirmed": False}).status_code == 422
    studio.now -= HOUR
    assert studio.act("squat", "trash") == 422
    studio.now += HOUR
    assert not studio.requests
    assert studio.act("squat", "trash") == 200 and studio.requests == [video("squat")]


def test_binding_isolates_presence_and_freshness_but_keeps_global_quota(studio: Studio) -> None:
    original = studio.listed
    other = [item.model_copy(update={"scope": "other binding"}) for item in original]
    studio.track("squat", "bench")
    studio.listed = other
    second = studio.report()
    assert (second.snapshots, second.last_snapshot, second.audit) == (0, None, ())
    assert not any(item.can_confirm for item in second.items)
    assert studio.act("squat", "confirm") == 422
    studio.track("squat", "bench")
    studio.lose("bench")
    studio.listed = original
    studio.lose("bench")
    studio.listed = other
    assert studio.item("squat").state == "review"
    assert studio.act("squat", "trash") == 422
    studio.now += HOUR
    studio.snapshot("bench")
    assert studio.act("squat", "trash") == 200
    studio.listed = original
    assert studio.item("squat").state == "review"
    assert len(studio.report().items) == len(original)
    assert not any("trash requested" in event.event for event in studio.report().audit)
    assert studio.act("squat", "trash") == 422
    assert studio.requests == [other[0]]


def test_binding_requires_one_verified_scope(studio: Studio) -> None:
    studio.track("squat", "bench")
    original = studio.listed
    before = studio.report()
    other = original[0].model_copy(update={"scope": "other binding"})
    studio.now += HOUR
    for listing in ([], [other, original[1]], [other.model_copy(update={"scope": ""})]):
        studio.listed = listing
        assert (
            studio.client.post(f"{API}/snapshot", json=studio.payload("bench")).status_code == 422
        )
        gym_reconcile.tick(studio.root)
    studio.listed = original
    assert studio.report() == before and not studio.requests


def test_binding_legacy_snapshot_and_review_require_fresh_confirmation(studio: Studio) -> None:
    """The old videos table pins identity, but its phone evidence has no trustworthy origin."""
    item = video("squat")
    key = gym_reconcile.opaque_key(item)
    folder = studio.root / "gym-worker"
    folder.mkdir()
    now = studio.now.isoformat()
    phone = {"number": 3, "captured": now, "received": now, "digests": [digest("bench")]}
    absence = {
        "count": 2,
        "since": (studio.now - 24 * HOUR).isoformat(),
        "checked": now,
        "held": False,
    }
    with closing(sqlite3.connect(folder / "reconcile.sqlite3")) as db, db:
        db.executescript("""
            CREATE TABLE phone(id INTEGER PRIMARY KEY CHECK(id=1), record TEXT NOT NULL) STRICT;
            CREATE TABLE videos(key TEXT PRIMARY KEY, asset_id TEXT NOT NULL, scope TEXT NOT NULL,
                sha256 TEXT NOT NULL, label TEXT NOT NULL, state TEXT NOT NULL, absence TEXT,
                removal TEXT, UNIQUE(scope,asset_id)) STRICT;
            CREATE TABLE audit(id INTEGER PRIMARY KEY, at TEXT NOT NULL, event TEXT NOT NULL) STRICT;
        """)
        db.execute("INSERT INTO phone VALUES(1,?)", (json.dumps(phone),))
        db.execute("INSERT INTO audit VALUES(1,?,'unscoped history')", (now,))
        db.execute(
            "INSERT INTO videos VALUES(?,?,?,?,?,'review',?,NULL)",
            (key, str(item.asset_id), item.scope, item.sha256, item.label, json.dumps(absence)),
        )
    assert studio.act("squat", "trash") == 422 and not studio.requests
    assert studio.report().snapshots == 0 and not studio.report().audit
    assert not studio.item("bench").can_confirm
    studio.lose("bench")
    assert studio.item("squat").absences == 0 and studio.act("squat", "trash") == 422
    studio.now += HOUR
    studio.track("squat", "bench")
    assert studio.item("squat").absences == 0
    studio.lose("bench")
    assert studio.item("squat").state == "review" and not studio.requests
    assert studio.act("squat", "trash") == 200 and studio.requests == [item]
    with closing(sqlite3.connect(folder / "reconcile.sqlite3")) as db:
        assert db.execute("SELECT event FROM audit").fetchall() == [("unscoped history",)]
        assert db.execute("SELECT record FROM phone").fetchone() == (json.dumps(phone),)
        assert db.execute("SELECT absence FROM videos WHERE key=?", (key,)).fetchone() == (
            json.dumps(absence),
        )


def test_rejected_snapshots(studio: Studio) -> None:
    """A doubtful snapshot leaves every video, count and audit entry as it was."""
    studio.track("squat", "bench")
    accepted = studio.now
    studio.now += HOUR
    one = [digest("bench")]
    before = studio.report()
    changes: list[dict[str, object]] = [
        {"complete": False},
        {"complete": 1},
        {"full_access": False},
        {"count": 2},
        {"count": 0, "sha256": []},
        {"count": 2, "sha256": one * 2},
        {"count": 1, "sha256": one * 2},
        {"sha256": [one[0].upper()]},
        {"album": "Gym_Edited"},
        {"device": "iPhone"},
        {"captured_at": accepted.isoformat()},
        {"captured_at": (accepted - HOUR).isoformat()},
        {"captured_at": (studio.now + HOUR).isoformat()},
        {"captured_at": studio.now.replace(tzinfo=None).isoformat()},
        {"captured_at": studio.now.timestamp()},
        {"captured_at": str(int(studio.now.timestamp()))},
        {"captured_at": "yesterday"},
    ]
    for change in changes:
        response = studio.client.post(f"{API}/snapshot", json={**studio.payload("bench"), **change})
        assert response.status_code == 422, change
        assert studio.report() == before, change
    large = {**studio.payload("bench"), "sha256": one * 16_000}
    assert studio.client.post(f"{API}/snapshot", json=large).status_code == 413
    studio.now += 25 * HOUR
    late = {**studio.payload("bench"), "captured_at": (accepted + HOUR / 2).isoformat()}
    assert studio.client.post(f"{API}/snapshot", json=late).status_code == 422
    assert studio.report() == before


def test_local_json_writes(studio: Studio) -> None:
    studio.snapshot("squat", "bench")
    path = f"{API}/{studio.item('squat').key}/confirm"
    body = '{"confirmed":true}'
    json_type = {"Content-Type": "application/json"}
    for origin in ("https://example.com", "null", "http://testserver:81"):
        headers = {**json_type, "Origin": origin}
        assert studio.client.post(path, content=body, headers=headers).status_code == 403
    del studio.client.headers["Origin"]
    assert studio.client.post(path, content=body, headers=json_type).status_code == 403
    studio.client.headers["Origin"] = "http://testserver"
    text = {"Content-Type": "text/plain"}
    assert studio.client.post(path, content=body, headers=text).status_code == 415
    for refused in ("", "{}", '{"confirmed":false}', '{"confirmed":1}'):
        assert studio.client.post(path, content=refused, headers=json_type).status_code == 422
    unknown = f"{API}/{digest('unknown')}/confirm"
    assert studio.client.post(unknown, json={"confirmed": True}).status_code == 404
    assert studio.item("squat").state == "unmapped"


def test_reappearance_cancels(studio: Studio) -> None:
    studio.track("squat", "bench")
    studio.lose("bench")
    assert studio.item("squat").state == "review"
    studio.now += HOUR
    studio.snapshot("squat", "bench")
    back = studio.item("squat")
    assert (back.state, back.absences, back.eligible_at) == ("present", 0, None)
    assert studio.act("squat", "trash") == 422
    studio.now += HOUR
    studio.snapshot("bench")
    again = studio.item("squat")
    assert (again.state, again.absences, again.eligible_at) == (
        "pending",
        1,
        studio.now + 24 * HOUR,
    )
    assert not studio.requests


def test_phone_time_never_shortens_the_wait(studio: Studio) -> None:
    """The PC's clock starts the wait. A fast phone or a late file cannot end it or prove a loss."""
    studio.track("squat", "bench")
    studio.now += 12 * HOUR
    studio.phone_offset = -6 * HOUR
    studio.snapshot("bench")
    due = studio.now + 24 * HOUR
    assert studio.item("squat").eligible_at == due
    studio.now = due + 5 * HOUR
    studio.snapshot("bench")
    assert (studio.item("squat").state, studio.item("squat").absences) == ("pending", 2)
    studio.now += HOUR
    studio.phone_offset = timedelta(minutes=5)
    studio.snapshot("squat", "bench")
    studio.now += HOUR
    studio.snapshot("bench")
    due = studio.now + 24 * HOUR
    studio.now = due - timedelta(minutes=1)
    studio.snapshot("bench")
    assert studio.item("squat").state == "pending"
    studio.now = due
    studio.snapshot("bench")
    assert studio.item("squat").state == "review"
    studio.now += 30 * HOUR
    studio.phone_offset = -20 * HOUR
    studio.snapshot("bench")
    studio.now += 5 * HOUR
    assert studio.item("squat").state == "review" and studio.act("squat", "trash") == 422
    studio.phone_offset = timedelta()
    studio.snapshot("bench")
    assert not studio.requests and studio.act("squat", "trash") == 200


def test_bulk_loss_is_held(studio: Studio) -> None:
    """Two of eight videos may leave together. A third one blocks all of them until they return."""
    names = [f"set {number}" for number in range(8)]
    studio.listed = [video(name) for name in names]
    studio.track(*names)
    studio.lose(*names[2:])
    assert [studio.item(name).state for name in names[:3]] == ["review", "review", "present"]
    studio.now += HOUR
    studio.snapshot(*names[5:])
    assert {studio.item(name).state for name in names[:5]} == {"blocked"}
    studio.lose(*names[4:])
    assert [studio.item(name).state for name in names[3:6]] == ["blocked", "present", "present"]
    assert studio.act(names[0], "trash") == 422 and not studio.requests


def test_ambiguous_files_stay_blocked(studio: Studio) -> None:
    """Only one Immich video with an exact match in a current snapshot can be confirmed."""
    squat, bench = studio.listed
    twin = video("twin").model_copy(update={"sha256": squat.sha256})
    studio.listed = [squat, twin, video("deadlift")]
    studio.snapshot("squat", "bench")
    for name in ("squat", "twin"):
        assert studio.item(name).state == "blocked" and studio.act(name, "confirm") == 422
    assert studio.item("deadlift").state == "unmapped"
    assert studio.act("deadlift", "confirm") == 422
    studio.listed = [squat, squat.model_copy(update={"sha256": bench.sha256})]
    assert studio.item("squat").state == "blocked" and studio.act("squat", "confirm") == 422
    studio.listed = [squat, bench]
    studio.now += 25 * HOUR
    assert studio.act("squat", "confirm") == 422
    studio.track("squat", "bench")
    studio.lose("bench")
    studio.listed = [squat, twin, bench]
    assert studio.item("squat").state == "blocked" and studio.act("squat", "trash") == 422
    studio.listed = [squat, bench]
    assert studio.item("squat").state == "review" and not studio.requests


def test_confirmed_identity(studio: Studio) -> None:
    """SQLite keeps the exact asset and scope. Nothing can change them and no caller sees them."""
    squat, bench = studio.listed
    studio.track("squat", "bench")
    identity = (str(squat.asset_id), squat.scope, squat.sha256)
    query = "SELECT asset_id,scope,sha256 FROM videos WHERE label='squat.MOV'"
    with closing(sqlite3.connect(studio.root / "gym-worker/reconcile.sqlite3")) as db:
        assert db.execute(query).fetchall() == [identity]
        for change in (
            f"UPDATE videos SET asset_id='{bench.asset_id}x'",
            "UPDATE videos SET scope='another album'",
            f"UPDATE videos SET sha256='{digest('replaced')}'",
            "DELETE FROM videos",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="A confirmed video keeps its"):
                db.execute(change)

    replaced = squat.model_copy(update={"sha256": digest("replaced")})
    studio.listed = [replaced, bench]
    studio.now += HOUR
    studio.snapshot("squat", "replaced", "bench")
    assert "different file" in studio.item("squat").reason
    assert studio.act("squat", "confirm") == 422
    studio.lose("replaced", "bench")
    refused = studio.client.post(
        f"{API}/{studio.item('squat').key}/trash", json={"confirmed": True}
    )
    assert refused.status_code == 422 and studio.item("squat").state == "blocked"
    studio.listed = [squat.model_copy(update={"scope": "another album"}), bench]
    assert studio.item("squat").state == "unmapped"
    studio.listed = [squat, bench]
    answer = studio.client.get(API)
    assert studio.item("squat").state == "review" and not studio.requests
    for private in identity:
        assert private not in answer.text + refused.text
    with closing(sqlite3.connect(studio.root / "gym-worker/reconcile.sqlite3")) as db:
        assert db.execute(query).fetchall() == [identity]


def test_saved_identity_is_rechecked(studio: Studio) -> None:
    """A matching key is not enough if the saved asset or scope differs from what Immich lists."""
    studio.track("squat", "bench")
    studio.lose("bench")
    squat = studio.listed[0]
    for column, saved, wrong in (
        ("asset_id", str(squat.asset_id), str(video("other").asset_id)),
        ("scope", squat.scope, "another album"),
    ):
        for value, state in ((wrong, "blocked"), (saved, "review")):
            with closing(sqlite3.connect(studio.root / "gym-worker/reconcile.sqlite3")) as db, db:
                db.execute("DROP TRIGGER confirmed_identity")
                change = f"UPDATE videos SET {column}=? WHERE label='squat.MOV'"
                assert db.execute(change, (value,)).rowcount == 1
            assert studio.item("squat").state == state
            if state == "blocked":
                assert studio.act("squat", "trash") == 422 and not studio.requests


def test_dry_run_without_trash_permission(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing permission withholds only the removal, never the confirmation or the count."""
    monkeypatch.delenv("VIDEOEDITOR_GYM_RECONCILE")
    reason = "The Immich key cannot trash videos."
    allowed = studio.listed
    studio.listed = [
        item.model_copy(update={"eligible": False, "reason": reason}) for item in allowed
    ]
    studio.track("squat", "bench")
    assert studio.item("squat").state == "present"
    studio.now += HOUR
    studio.snapshot("bench")
    assert (studio.item("squat").state, studio.item("squat").absences) == ("pending", 1)
    studio.now += 24 * HOUR
    studio.snapshot("bench")
    finished = studio.item("squat")
    assert (finished.state, finished.absences) == ("review", 2) and reason in finished.reason
    assert studio.act("squat", "trash") == 422
    monkeypatch.setenv("VIDEOEDITOR_GYM_RECONCILE", "confirm")
    assert studio.item("squat").state == "blocked" and reason in studio.item("squat").reason
    assert studio.act("squat", "trash") == 422 and not studio.requests
    gym_reconcile.tick(studio.root)
    assert studio.report().audit[0].event.startswith("squat.MOV: review → blocked")
    studio.listed = allowed
    assert studio.act("squat", "trash") == 200 and studio.requests == [video("squat")]


def test_one_removal_per_day(studio: Studio) -> None:
    """Simultaneous work waits for an open request. A failed request also uses up the day."""
    names = [f"set {number}" for number in range(8)]
    studio.listed = [video(name) for name in names]
    studio.track(*names)
    studio.lose(*names[2:])
    with ThreadPoolExecutor(max_workers=5) as pool:
        clicks = pool.map(lambda name: studio.act(name, "trash"), names[:2] * 2)
        assert studio.asked.wait(30)
        pool.submit(gym_reconcile.tick, studio.root).result()
    assert sorted(clicks) == [200, 422, 422, 422] and len(studio.requests) == 1
    assert not any("did not finish" in entry.event for entry in studio.report().audit)
    kept = next(name for name in names[:2] if studio.item(name).state == "review")
    studio.now += 24 * HOUR
    studio.snapshot(*names[2:])
    studio.failure = Problem("Immich is offline")
    path = f"{API}/{studio.item(kept).key}/trash"
    assert studio.client.post(path, json={"confirmed": True}).json() == {
        "detail": "Immich is offline"
    }
    assert studio.item(kept).state == "review"
    assert "did not finish" in studio.report().audit[0].event
    studio.failure = None
    assert studio.act(kept, "trash") == 422 and len(studio.requests) == 2
    studio.now += 24 * HOUR
    assert studio.act(kept, "trash") == 200 and studio.item(kept).state == "trashed"


def crash_during_removal(root: Path, now: datetime, key: str) -> None:
    """Runs in its own process, which ends as soon as the guard receives the request."""
    with (
        patch.object(
            gym_reconcile,
            "inventory",
            lambda _: ("synthetic album", (video("squat"), video("bench"))),
        ),
        patch.object(gym_reconcile, "clock", lambda: now),
        patch.object(gym_reconcile, "trash", lambda *_: os._exit(7)),
    ):
        gym_reconcile.discard(root, key)


@pytest.mark.parametrize("remaining", [(), ("squat", "bench")])
def test_crash_during_removal(studio: Studio, remaining: tuple[str, ...]) -> None:
    """A lost answer never repeats the request that day or claims that the video is gone."""
    studio.track("squat", "bench")
    studio.lose("bench")
    process = get_context("spawn").Process(
        target=crash_during_removal, args=(studio.root, studio.now, studio.item("squat").key)
    )
    process.start()
    process.join(60)
    assert process.exitcode == 7
    assert studio.item("squat").state == "blocked"
    studio.empty_scope = video("squat").scope
    studio.listed = [video(name) for name in remaining]
    gym_reconcile.tick(studio.root)
    assert any("did not finish" in entry.event for entry in studio.report().audit)
    assert studio.item("squat").state == ("review" if remaining else "blocked")
    assert studio.act("squat", "trash") == 422
    studio.listed = [video("bench")]
    gym_reconcile.tick(studio.root)
    assert studio.item("squat").state == "blocked" and not studio.requests


def test_operator_settings(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEOEDITOR_GYM_GRACE_HOURS", "48")
    studio.track("squat", "bench")
    studio.lose("bench")
    waiting = studio.item("squat")
    assert (waiting.state, waiting.eligible_at) == ("pending", studio.now + 24 * HOUR)
    studio.listed = [video("bench")]
    gym_reconcile.tick(studio.root)
    assert studio.report().audit[0].event.startswith("squat.MOV: pending → blocked")
    for name, value in (("RECONCILE", "auto"), ("GRACE_HOURS", "23"), ("GRACE_HOURS", "soon")):
        with monkeypatch.context() as wrong:
            wrong.setenv(f"VIDEOEDITOR_GYM_{name}", value)
            assert studio.client.get(API).status_code == 422
    assert not studio.requests


@pytest.mark.parametrize(
    "suffix", [".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal", ".lock"]
)
def test_hardlinked_ledger_is_refused_before_writes(studio: Studio, suffix: str) -> None:
    target = studio.root / "studio.sqlite3"
    with closing(sqlite3.connect(target)) as db:
        db.execute("CREATE TABLE unrelated(value TEXT)")
    before = target.read_bytes()
    link = studio.root / "gym-worker" / ("reconcile" + suffix)
    link.parent.mkdir()
    link.hardlink_to(target)
    response = studio.client.post(f"{API}/snapshot", json=studio.payload("bench"))
    assert response.status_code == 422 and not studio.requests
    assert link.samefile(target) and target.read_bytes() == before
    assert target.stat().st_nlink == 2 and str(studio.root) not in response.text


def test_linked_storage_is_refused(studio: Studio, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    link = ["cmd", "/c", "mklink", "/J", str(tmp_path / "gym-worker"), str(outside)]
    subprocess.run(link, check=True, capture_output=True)
    assert studio.client.get(API).status_code == 422
    assert not list(outside.iterdir())
