"""Check the trash guard over real loopback HTTP against the Immich 3.4.2 routes it relies on.

The server repeats the gaps found in that release: the link list carries one cover per link, albums
filtered by video never mention links, structured search includes trashed videos, and deleting
ignores whether the trash is enabled. No real Immich, key or personal media is involved.
"""

import os
import shutil
import socket
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from typing import Literal, NamedTuple
from uuid import UUID

import httpx2 as httpx
import pytest
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, params
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from videoeditor import gym_guard, immich
from videoeditor.gym_guard import PERMISSIONS, Candidate, candidates, trash
from videoeditor.immich_media import fingerprints
from videoeditor.models import Problem
from videoeditor.storage import database, initialize, now

OWNER = "0a000000-0000-4000-8000-000000000001"
STRANGER = "0b000000-0000-4000-8000-000000000002"
RAW = "1a000000-0000-4000-8000-000000000001"
EDITED = "1b000000-0000-4000-8000-000000000002"
OTHER = "1c000000-0000-4000-8000-000000000003"
FIRST = "2a000000-0000-4000-8000-000000000001"
SECOND = "2b000000-0000-4000-8000-000000000002"
LINK = "3a000000-0000-4000-8000-000000000001"
KEY = "fixture-key-never-logged"
EMAIL = "owner@example.invalid"
type Json = dict[str, object]


class AnyOf(BaseModel):
    any: list[UUID]


class IsVideo(BaseModel):
    eq: Literal["VIDEO"]


class IsNull(BaseModel):
    eq: None


class Online(BaseModel):
    eq: Literal[False]


class Filter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    albumIds: AnyOf
    type: IsVideo
    trashedAt: IsNull | None = None
    isOffline: Online | None = None


class Search(BaseModel):
    size: int
    filter: Filter
    cursor: int = 0


class Deletion(BaseModel):
    ids: list[UUID]
    force: bool = False


def album(key: str, name: str) -> Json:
    owner = {"role": "owner", "user": {"id": OWNER, "email": EMAIL}}
    return {
        "id": key,
        "albumName": name,
        "assetCount": 0,
        "shared": False,
        "hasSharedLink": False,
        "albumUsers": [owner],
    }


@dataclass
class Server:
    """State that a test may change between listing and trashing."""

    assets: dict[str, Json] = field(default_factory=dict)
    albums: list[Json] = field(
        default_factory=lambda: [album(RAW, "Gym_Raw"), album(EDITED, "Gym_Edited")]
    )
    held: dict[str, list[str]] = field(default_factory=lambda: {RAW: [], EDITED: [], OTHER: []})
    links: dict[str, list[str]] = field(default_factory=dict)
    partners: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=lambda: sorted(PERMISSIONS))
    version: tuple[int, int] = (3, 4)
    trash: bool = True
    days: int = 30
    fault: Literal["", "lost", "refused", "redirect", "leaky", "repeat"] = ""
    calls: list[str] = field(default_factory=list)
    deletes: list[Deletion] = field(default_factory=list)


class Lab(NamedTuple):
    root: Path
    server: Server
    address: str


type Change = Callable[[Lab], None]


def immich_api(server: Server) -> FastAPI:
    api = FastAPI()

    def route(permission: str) -> list[params.Depends]:
        def check(request: Request) -> None:
            query = f"?{request.url.query}" if request.url.query else ""
            server.calls.append(f"{request.method} {request.url.path[4:]}{query}")
            if permission and request.headers.get("x-api-key") != KEY:
                raise HTTPException(401)
            if (
                permission not in ("", "key", *server.permissions)
                and "all" not in server.permissions
            ):
                raise HTTPException(403, f"Missing required permission: {permission}")

        return [Depends(check)]

    @api.get("/api/server/version", dependencies=route(""))
    def version() -> Json:
        return {"major": server.version[0], "minor": server.version[1], "patch": 2}

    @api.get("/api/server/features", dependencies=route(""))
    def features() -> Json:
        return {"trash": server.trash}

    @api.get("/api/server/config", dependencies=route(""))
    def config() -> Json:
        return {"trashDays": server.days}

    @api.get("/api/api-keys/me", dependencies=route("key"))
    def key() -> Json:
        return {"id": OTHER, "name": "fixture", "permissions": server.permissions}

    @api.get("/api/partners", dependencies=route("partner.read"))
    def partners(direction: Literal["shared-by", "shared-with"]) -> list[Json]:
        found = server.partners if direction == "shared-by" else []
        return [{"id": partner, "email": EMAIL} for partner in found]

    @api.get("/api/albums", dependencies=route("album.read"), response_model=None)
    def albums(assetId: UUID | None = None) -> list[Json] | Response:
        if server.fault == "redirect":
            return RedirectResponse("/api/elsewhere")
        if assetId is None:
            return server.albums
        return [
            {**item, "shared": False, "hasSharedLink": False}
            for item in server.albums
            if str(assetId) in server.held[str(item["id"])]
        ]

    @api.get("/api/elsewhere", dependencies=route(""))
    def elsewhere() -> list[Json]:
        return server.albums

    @api.post("/api/search/metadata", dependencies=route("asset.read"))
    def search(body: Search) -> Json:
        wanted = {key for item in body.filter.albumIds.any for key in server.held[str(item)]}
        found = [
            asset
            for key, asset in server.assets.items()
            if key in wanted
            and asset["type"] == body.filter.type.eq
            and not (body.filter.isOffline and asset["isOffline"])
            and not (body.filter.trashedAt and asset["isTrashed"])
        ]
        # One video per page makes every listing follow the cursor.
        end = body.cursor + 1
        following = str(end) if end < len(found) else None
        if server.fault == "repeat":
            following = "1"
        return {"assets": {"items": found[body.cursor : end], "nextCursor": following}}

    @api.get("/api/assets/{asset_id}", dependencies=route("asset.read"))
    def asset(asset_id: UUID) -> Json:
        if server.fault == "leaky":
            raise HTTPException(400, f"{EMAIL} {KEY}")
        return server.assets[str(asset_id)]

    @api.get("/api/shared-links", dependencies=route("sharedLink.read"))
    def links() -> list[Json]:
        return [
            {"id": key, "type": "INDIVIDUAL", "assets": [server.assets[found[0]]]}
            for key, found in server.links.items()
        ]

    @api.get("/api/shared-links/{link_id}", dependencies=route("sharedLink.read"))
    def link(link_id: UUID) -> Json:
        found = [server.assets[key] for key in server.links[str(link_id)]]
        return {"id": str(link_id), "assets": [item for item in found if item["exifInfo"]]}

    @api.delete("/api/assets", dependencies=route("asset.delete"))
    def delete(body: Deletion) -> Response:
        server.deletes.append(body)
        if server.fault == "refused":
            raise HTTPException(500, EMAIL)
        for key in body.ids:
            server.assets[str(key)]["isTrashed"] = True
        if server.fault == "lost":
            return StreamingResponse(cut_short(), headers={"Content-Length": "100"})
        return Response(status_code=204)

    return api


async def cut_short() -> AsyncIterator[bytes]:
    """Drop the connection after Immich applied the request but before it confirmed it."""
    yield b"{"
    raise ConnectionResetError


def add_video(lab: Lab, asset_id: str, content: bytes) -> None:
    draft = lab.root / "incoming" / asset_id
    draft.write_bytes(content)
    checksum, digest = fingerprints(draft)
    path = draft.replace(lab.root / "video" / f"{digest}.mov")
    lab.server.held[RAW].append(asset_id)
    lab.server.assets[asset_id] = {
        "id": asset_id,
        "ownerId": OWNER,
        "type": "VIDEO",
        "checksum": checksum,
        "originalFileName": "Private name.MOV",
        "originalPath": "/data/upload/private/path.MOV",
        "localDateTime": "2026-12-28T18:42:11.000Z",
        "fileCreatedAt": "2026-12-29T02:42:11.000Z",
        "fileModifiedAt": "2026-12-29T02:42:11.000Z",
        "duration": 41250,
        "visibility": "timeline",
        "libraryId": None,
        "stack": None,
        "isTrashed": False,
        "isOffline": False,
        "isEdited": False,
        "exifInfo": {"fileSizeInByte": len(content)},
    }
    with database(lab.root) as db:
        db.execute(
            "INSERT INTO immich_originals VALUES(?,?,?,?,?,'{}',?)",
            (lab.address + "/api", asset_id, checksum, digest, f"video/{path.name}", now()),
        )


def pin(lab: Lab, raw: str, edited: str) -> None:
    """Link the albums as the Immich settings would."""
    pins = immich.Albums(raw=UUID(raw), edited=UUID(edited), address=lab.address)
    (lab.root / "immich-albums.json").write_text(pins.model_dump_json(), encoding="utf-8")


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lab]:
    initialize(tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        current = Lab(tmp_path, Server(), f"http://127.0.0.1:{listener.getsockname()[1]}")
        monkeypatch.setenv("IMMICH_URL", current.address)
        monkeypatch.setenv("IMMICH_API_KEY", KEY)
        # The real key lives in the OS keyring. Fail loudly if a test ever reaches for it.
        monkeypatch.setattr("keyring.get_password", None)
        pin(current, RAW, EDITED)
        add_video(current, FIRST, b"first set" * 400)
        add_video(current, SECOND, b"other set" * 400)
        loop = "asyncio:SelectorEventLoop"
        engine = uvicorn.Server(
            uvicorn.Config(immich_api(current.server), loop=loop, log_level="critical")
        )
        worker = Thread(target=engine.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        deadline = monotonic() + 10
        while not engine.started:
            assert monotonic() < deadline
            sleep(0.01)
        yield current
        engine.should_exit = True
        worker.join(10)


def first(lab: Lab) -> Candidate:
    """Both fixture videos start out eligible, so each test isolates one change."""
    listed = candidates(lab.root)
    assert [str(item.asset_id) for item in listed] == [FIRST, SECOND]
    assert all(item.eligible for item in listed)
    return listed[0]


def copy_of(lab: Lab, asset_id: str) -> Path:
    with database(lab.root) as db:
        row = db.execute("SELECT path FROM immich_originals WHERE asset_id=?", (asset_id,))
        return lab.root / str(row.fetchone()["path"])


def refused(lab: Lab, candidate: Candidate) -> None:
    with pytest.raises(Problem):
        trash(lab.root, candidate)
    assert lab.server.deletes == []


def asset_field(name: str, value: object) -> Change:
    def change(lab: Lab) -> None:
        lab.server.assets[FIRST][name] = value

    return change


def setting(name: str, value: object) -> Change:
    def change(lab: Lab) -> None:
        setattr(lab.server, name, value)

    return change


def album_field(position: int, name: str, value: object) -> Change:
    def change(lab: Lab) -> None:
        lab.server.albums[position][name] = value

    return change


def without(permission: str) -> Change:
    return setting("permissions", sorted(PERMISSIONS - {permission}))


def in_another_album(lab: Lab) -> None:
    lab.server.albums.append(album(OTHER, "Favourites"))
    lab.server.held[OTHER].append(FIRST)


def in_edited_album(lab: Lab) -> None:
    lab.server.held[EDITED].append(FIRST)


def left_raw_album(lab: Lab) -> None:
    lab.server.held[RAW].remove(FIRST)


def returned_edit(lab: Lab) -> None:
    """The same asset ID was sent back by this editor under a neutral file name."""
    with database(lab.root) as db:
        server = db.execute("SELECT server FROM immich_originals").fetchone()["server"]
        db.execute("INSERT INTO jobs VALUES('job',json_object('results',json_array(?)))", (FIRST,))
        db.execute(
            "INSERT INTO immich_transfers VALUES('job',?,?,'return','edit','clip.mp4',1,'','')",
            (server, EDITED),
        )


def local_export(lab: Lab) -> None:
    companion = lab.root / "exports" / "OriginalSound"
    companion.mkdir()
    shutil.copyfile(copy_of(lab, FIRST), companion / "neutral.mp4")


def recorded_render(lab: Lab) -> None:
    """A deleted render stays recognizable through the digest saved with its edit."""
    with database(lab.root) as db:
        db.execute(
            "INSERT INTO edits VALUES('edit','clip',NULL,json_object('sha256',?),'')",
            (copy_of(lab, FIRST).stem,),
        )


def changed_copy(lab: Lab) -> None:
    copy_of(lab, FIRST).write_bytes(b"FIRST SET" * 400)


def missing_copy(lab: Lab) -> None:
    copy_of(lab, FIRST).unlink()


def moved_copy(target: str) -> Change:
    def change(lab: Lab) -> None:
        path = copy_of(lab, FIRST)
        place = target.format(name=path.name)
        path.replace(lab.root / place)
        with database(lab.root) as db:
            db.execute("UPDATE immich_originals SET path=? WHERE asset_id=?", (place, FIRST))

    return change


def imported_elsewhere(lab: Lab) -> None:
    with database(lab.root) as db:
        db.execute(
            "UPDATE immich_originals SET server='http://127.0.0.1:1/api' WHERE asset_id=?",
            (FIRST,),
        )


EXCLUDED: dict[str, Change] = {
    "another owner": asset_field("ownerId", STRANGER),
    "not a video": asset_field("type", "IMAGE"),
    "changed on the server": asset_field("checksum", "AAAAAAAAAAAAAAAAAAAAAAAAAAA="),
    "edited in Immich": asset_field("isEdited", True),
    "already trashed": asset_field("isTrashed", True),
    "offline": asset_field("isOffline", True),
    "external library": asset_field("libraryId", OTHER),
    "motion part of a photo": asset_field("visibility", "hidden"),
    "stacked": asset_field("stack", {"id": OTHER}),
    "still processing": asset_field("duration", None),
    "unlisted by link details": asset_field("exifInfo", None),
    "named like an export": asset_field("originalFileName", "VideoEditor-1a2b3c4d.mp4"),
    "in another album": in_another_album,
    "in Gym_Edited": in_edited_album,
    "no longer in Gym_Raw": left_raw_album,
    "behind another link cover": setting("links", {LINK: [SECOND, FIRST]}),
    "returned edit": returned_edit,
    "local export": local_export,
    "recorded render": recorded_render,
    "editor copy changed": changed_copy,
    "editor copy missing": missing_copy,
    "editor copy misplaced": moved_copy("transfers/{name}"),
    "editor copy renamed": moved_copy("video/renamed.mov"),
    "imported from another server": imported_elsewhere,
}


@pytest.mark.parametrize("change", EXCLUDED.values(), ids=EXCLUDED)
def test_unproven_video_is_left_out_and_never_trashed(lab: Lab, change: Change) -> None:
    listed = first(lab)
    change(lab)
    assert FIRST not in [str(item.asset_id) for item in candidates(lab.root)]
    refused(lab, listed)


BLOCKED: dict[str, tuple[Change, str]] = {
    "no delete permission": (without("asset.delete"), "needs asset.delete"),
    "links unreadable": (without("sharedLink.read"), "needs sharedLink.read"),
    "partners unreadable": (without("partner.read"), "needs partner.read"),
    "trash off": (setting("trash", False), "Turn on Immich's trash"),
    "no retention": (setting("days", 0), "at least one day"),
    "partner sharing": (setting("partners", [STRANGER]), "shared with a partner"),
    "unchecked release": (setting("version", (3, 5)), "Immich 3.5"),
}


@pytest.mark.parametrize(("change", "reason"), BLOCKED.values(), ids=BLOCKED)
def test_blocked_video_stays_visible_with_a_reason(lab: Lab, change: Change, reason: str) -> None:
    listed = first(lab)
    change(lab)
    blocked = candidates(lab.root)[0]
    assert not blocked.eligible
    assert reason in blocked.reason
    assert blocked == listed.model_copy(update={"eligible": False, "reason": blocked.reason})
    for attempt in (listed, blocked, blocked.model_copy(update={"eligible": True})):
        refused(lab, attempt)


def test_linked_video_is_left_out_while_trashing_is_blocked(lab: Lab) -> None:
    without("asset.delete")(lab)
    lab.server.links = {LINK: [SECOND, FIRST]}
    assert candidates(lab.root) == ()


ALBUM_CHANGES: dict[str, Change] = {
    "raw album has a link": album_field(0, "hasSharedLink", True),
    "raw album is shared": album_field(0, "shared", True),
    "raw album has another member": album_field(
        0,
        "albumUsers",
        [{"role": "owner", "user": {"id": OWNER}}, {"role": "viewer", "user": {"id": STRANGER}}],
    ),
    "raw album renamed": album_field(0, "albumName", "Gym"),
    "raw album replaced": album_field(0, "id", OTHER),
    "raw album duplicated": lambda lab: lab.server.albums.append(album(OTHER, "Gym_Raw")),
    "never linked": lambda lab: (lab.root / "immich-albums.json").unlink(),
    "linked on another server": lambda lab: pin(
        lab._replace(address="http://127.0.0.1:1"), RAW, EDITED
    ),
    "edited album shared": album_field(1, "shared", True),
    "edited album of another owner": album_field(
        1, "albumUsers", [{"role": "owner", "user": {"id": STRANGER}}]
    ),
}


@pytest.mark.parametrize("change", ALBUM_CHANGES.values(), ids=ALBUM_CHANGES)
def test_needs_both_pinned_private_albums(lab: Lab, change: Change) -> None:
    listed = first(lab)
    change(lab)
    with pytest.raises(Problem, match="album|Gym_"):
        candidates(lab.root)
    refused(lab, listed)


def owned_by_another_account(lab: Lab) -> None:
    for item in lab.server.albums:
        item["albumUsers"] = [{"role": "owner", "user": {"id": STRANGER}}]
    for video in lab.server.assets.values():
        video["ownerId"] = STRANGER


def recreated_raw(lab: Lab) -> None:
    lab.server.albums[0]["id"] = OTHER
    lab.server.held[OTHER] = lab.server.held[RAW]
    pin(lab, OTHER, EDITED)


def recreated_edited(lab: Lab) -> None:
    lab.server.albums[1]["id"] = OTHER
    pin(lab, RAW, OTHER)


RELINKED: dict[str, Change] = {
    "another account": owned_by_another_account,
    "raw album recreated": recreated_raw,
    "edited album recreated": recreated_edited,
}


@pytest.mark.parametrize("change", RELINKED.values(), ids=RELINKED)
def test_relinking_outdates_earlier_candidates(lab: Lab, change: Change) -> None:
    listed = first(lab)
    change(lab)
    current = first(lab)
    assert current.scope != listed.scope
    assert current == listed.model_copy(update={"scope": current.scope})
    refused(lab, listed)


@pytest.fixture
def in_process_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Lab, TestClient]]:
    initialize(tmp_path)
    current = Lab(tmp_path, Server(), "http://testserver")
    pins = immich.Albums(raw=UUID(RAW), edited=UUID(EDITED), address=current.address)
    add_video(current, FIRST, b"editor copy")
    add_video(current, SECOND, b"another copy")
    with TestClient(
        immich_api(current.server), base_url=current.address + "/api", headers={"x-api-key": KEY}
    ) as client:

        @contextmanager
        def connected(root: Path) -> Iterator[tuple[httpx.Client, immich.Albums]]:
            assert root == current.root
            yield client, pins

        monkeypatch.setattr(gym_guard, "connected", connected)
        yield current, client


def test_empty_raw_album_retains_only_its_verified_scope(
    in_process_guard: tuple[Lab, TestClient],
) -> None:
    current, _ = in_process_guard
    binding = first(current).scope
    current.server.held[RAW].clear()
    assert gym_guard.inventory(current.root) == (binding, ())
    owned_by_another_account(current)
    other, empty = gym_guard.inventory(current.root)
    assert other and other != binding and not empty


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing")
def test_trash_keeps_verified_copy_open(in_process_guard: tuple[Lab, TestClient]) -> None:
    current, client = in_process_guard
    listed = first(current)
    path = copy_of(current, FIRST)
    other = current.root / "replacement"
    other.write_bytes(b"replacement")
    denied: list[str] = []

    def try_replacing(request: httpx.Request) -> None:
        if other.exists():
            try:
                other.replace(path)
            except PermissionError:
                denied.append(request.method)
                with pytest.raises(PermissionError), path.open("r+b"):
                    pytest.fail("Editor copy was writable")

    client.event_hooks["request"].append(try_replacing)
    trash(current.root, listed)
    assert current.server.deletes == [Deletion(ids=[UUID(FIRST)], force=False)]
    assert path.read_bytes() == b"editor copy"
    assert denied[0] == "GET" and denied[-2:] == ["DELETE", "GET"]
    other.replace(path)


def test_trash_refuses_link_added_during_review(in_process_guard: tuple[Lab, TestClient]) -> None:
    current, client = in_process_guard
    listed = first(current)
    path = copy_of(current, FIRST)
    alias = current.root / "alias"

    def add_link(request: httpx.Request) -> None:
        if "assetId" in request.url.params:
            alias.hardlink_to(path)

    client.event_hooks["request"].append(add_link)
    refused(current, listed)
    assert alias.samefile(path) and path.read_bytes() == b"editor copy"


def test_trashes_exactly_one_video_after_repeating_every_check(lab: Lab) -> None:
    listed = first(lab)
    original = copy_of(lab, FIRST)
    lab.server.links = {LINK: [SECOND]}
    lab.server.calls.clear()
    trash(lab.root, listed)
    assert lab.server.calls == [
        "GET /albums",
        "GET /api-keys/me",
        "GET /shared-links",
        f"GET /shared-links/{LINK}",
        "GET /server/version",
        "GET /server/features",
        "GET /server/config",
        "GET /partners?direction=shared-by",
        f"GET /assets/{FIRST}",
        f"GET /albums?assetId={FIRST}",
        "DELETE /assets",
        f"GET /assets/{FIRST}",
    ]
    assert lab.server.deletes == [Deletion(ids=[UUID(FIRST)], force=False)]
    assert not lab.server.assets[SECOND]["isTrashed"]
    assert fingerprints(original).digest == listed.sha256


def test_accepts_an_unrestricted_key(lab: Lab) -> None:
    lab.server.permissions = ["all"]
    trash(lab.root, first(lab))
    assert lab.server.assets[FIRST]["isTrashed"]


def test_stops_when_immich_repeats_a_page(lab: Lab) -> None:
    lab.server.fault = "repeat"
    with pytest.raises(Problem, match="repeated a page"):
        candidates(lab.root)


def test_rereads_the_editor_copy_even_if_its_timestamps_match(lab: Lab) -> None:
    listed = first(lab)
    path = copy_of(lab, FIRST)
    before = path.stat()
    changed_copy(lab)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    refused(lab, listed)


@pytest.mark.parametrize(("fault", "trashed"), [("lost", True), ("refused", False)])
def test_sends_an_unconfirmed_delete_only_once(lab: Lab, fault: str, trashed: bool) -> None:
    listed = first(lab)
    setting("fault", fault)(lab)
    if trashed:
        trash(lab.root, listed)
    else:
        with pytest.raises(Problem, match="not confirmed"):
            trash(lab.root, listed)
    assert len(lab.server.deletes) == 1
    assert lab.server.assets[FIRST]["isTrashed"] is trashed


@pytest.mark.parametrize(
    "stale", [{"sha256": "0" * 64}, {"scope": "0" * 64}, {"label": "2020-01-01 00:00 · 0:01"}]
)
def test_refuses_a_candidate_it_did_not_list(lab: Lab, stale: dict[str, str]) -> None:
    refused(lab, first(lab).model_copy(update=stale))


def test_label_and_scope_reveal_no_identifiers(lab: Lab) -> None:
    listed = first(lab)
    assert listed.label == "2026-12-28 18:42 · 0:41"
    visible = listed.model_dump_json(exclude={"asset_id"})
    for private in (FIRST, OWNER, RAW, EDITED, EMAIL, KEY, "Private name", "upload"):
        assert private not in visible


def test_ignores_proxies_and_redirects(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_PROXY", raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    listed = first(lab)
    lab.server.fault = "redirect"
    refused(lab, listed)
    assert "GET /elsewhere" not in lab.server.calls


def test_sends_the_key_only_to_a_loopback_address(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hosts file can point any name elsewhere, so even localhost is refused."""
    named = lab._replace(address=lab.address.replace("127.0.0.1", "localhost"))
    monkeypatch.setenv("IMMICH_URL", named.address)
    pin(named, RAW, EDITED)
    with pytest.raises(Problem, match="loopback"):
        candidates(lab.root)
    assert lab.server.calls == []


def test_errors_and_logs_stay_private(lab: Lab, caplog: pytest.LogCaptureFixture) -> None:
    listed = first(lab)
    path = copy_of(lab, FIRST)
    lab.server.fault = "refused"
    with pytest.raises(Problem) as unconfirmed:
        trash(lab.root, listed)
    lab.server.fault = "leaky"
    with pytest.raises(Problem, match="HTTP 400") as rejected:
        candidates(lab.root)
    lab.server.fault = ""
    lab.server.albums[0]["albumUsers"] = EMAIL
    with pytest.raises(Problem, match="unexpected response") as malformed:
        candidates(lab.root)
    lab.server.albums[0] = album(RAW, "Gym_Raw")
    path.unlink()
    path.mkdir()
    with pytest.raises(Problem, match="Could not read") as unreadable:
        candidates(lab.root)
    shown = caplog.text
    for failure in (unconfirmed, rejected, malformed, unreadable):
        shown += str(failure.value)
        assert failure.value.__context__ is None
    for private in (KEY, EMAIL, FIRST, path.stem, str(lab.root)):
        assert private not in shown
