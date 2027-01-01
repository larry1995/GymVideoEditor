"""A paused local copy and a synthetic Immich stream compete for the same space."""

from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import Literal, NamedTuple
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi import UploadFile

from videoeditor import api, immich, immich_media, inbox, media, storage
from videoeditor.models import PublicProblem

from .test_ingestion import asset


class Capacity(NamedTuple):
    free: int


@pytest.mark.parametrize("channel", ["browser", "inbox"])
def test_immich_cannot_spend_a_local_staging_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: Literal["browser", "inbox"]
) -> None:
    root = tmp_path / "editor"
    storage.initialize(root)
    payload = b"synthetic" * 16384
    local = tmp_path / "local.mov"
    local.write_bytes(payload)
    original = immich.Original.model_validate(asset(local, str(uuid4())))
    part = root / "transfers" / "remote.part"
    client = immich.Session("http://testserver/api", {})
    reserve = storage.system_settings(root).reserve_gb << 30
    paused, release, receiving = Event(), Event(), Event()
    stage = media.stage_at

    def capacity(directory: Path) -> Capacity:
        used = sum(p.stat().st_size for p in (directory / "incoming").iterdir())
        return Capacity(
            reserve + len(payload) - used - (part.stat().st_size if part.exists() else 0)
        )

    def pause_after_check(folder: Path, name: str, chunks: Iterable[bytes]) -> media.InputFile:
        paused.set()
        assert release.wait(10)
        return stage(folder, name, chunks)

    def copy() -> media.InputFile:
        if channel == "inbox":
            return inbox.copy_video(root, local, inbox.revision(local))
        upload = UploadFile(BytesIO(payload), filename=local.name, size=len(payload))
        return api.upload_source(root, upload, "video")

    @contextmanager
    def response(request: httpx.Request, _timeout: float) -> Iterator[httpx.Response]:
        receiving.set()
        yield httpx.Response(200, content=payload, request=request)

    monkeypatch.setattr(storage, "disk_usage", capacity)
    monkeypatch.setattr(media, "stage_at", pause_after_check)
    monkeypatch.setattr(immich_media, "direct", response)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(copy)
        try:
            assert paused.wait(10)
            remote = pool.submit(
                immich_media.resume_stream, root, client, original, part, lambda _n, _s: None
            )
            assert receiving.wait(10)
            with pytest.raises(TimeoutError):
                remote.result(timeout=0.25)
        finally:
            release.set()
        staged = pending.result(timeout=10)
        with pytest.raises(PublicProblem, match="space"):
            remote.result(timeout=10)
    assert staged.temp.read_bytes() == local.read_bytes() == payload
    assert part.read_bytes() == b"" and capacity(root).free == reserve
    media.discard_upload(staged)
    immich_media.resume_stream(root, client, original, part, lambda _n, _s: None)
    assert part.read_bytes() == payload and capacity(root).free == reserve
