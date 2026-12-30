"""Opt-in integration with an isolated restartable HTTP range server, never the Studio stack."""

import os
import re
import socket
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx2 as httpx
import pytest

from videoeditor import immich, immich_media, storage
from videoeditor.media import FFMPEG, run
from videoeditor.models import Problem

# The official Python 3.12 Alpine index, pinned for this disposable test service.
IMAGE = "docker.io/library/python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"
DOCKER = ("docker", "--context", "desktop-linux")
SERVER = """
import http.server
import re
from pathlib import Path
from uuid import uuid4

instance = uuid4().hex.encode()
data = Path('/camera.mp4').read_bytes()

class Original(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == '/api/server/ping':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(instance)
            return
        if self.headers.get('X-Fixture') != 'ok':
            self.send_error(401)
            return
        if not re.fullmatch(r'/api/assets/[0-9a-f-]+/original[?]edited=false', self.path):
            self.send_error(404)
            return
        offset = 0
        if self.headers.get('X-Expect-Resume'):
            if self.headers.get('Range') != 'bytes=1048576-':
                self.send_error(416)
                return
            offset = 1048576
        self.send_response(206 if offset else 200)
        if offset:
            self.send_header('Content-Range', f'bytes {offset}-{len(data)-1}/{len(data)}')
        self.send_header('Content-Type', 'video/mp4')
        self.send_header('Content-Length', str(len(data)-offset))
        self.end_headers()
        self.wfile.write(data[offset:])

http.server.ThreadingHTTPServer(('0.0.0.0', 8080), Original).serve_forever()
"""


def docker(*args: str) -> str:
    result = subprocess.run(
        [*DOCKER, *args], capture_output=True, text=True, encoding="utf8", timeout=180
    )
    if result.returncode:
        raise RuntimeError(
            f"Disposable range server {args[0]} failed. Check Docker Desktop and the pinned image."
        )
    return result.stdout.strip()


def identity(container: str, label: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", container):
        raise RuntimeError("Docker did not return a full disposable container ID.")
    actual = docker(
        "inspect",
        "--type",
        "container",
        "--format",
        '{{index .Config.Labels "videoeditor.fixture"}}',
        container,
    )
    if actual != label:
        raise RuntimeError("Refusing to operate on a container outside this test.")


@contextmanager
def service(movie: Path) -> Iterator[tuple[str, str, str]]:
    label = uuid4().hex
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    container = docker(
        "run",
        "--detach",
        "--rm",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65534:65534",
        "--name",
        f"videoeditor-range-{label}",
        "--label",
        f"videoeditor.fixture={label}",
        "--memory=96m",
        "--cpus=0.5",
        "--pids-limit=24",
        "--publish",
        f"127.0.0.1:{port}:8080",
        "--mount",
        f"type=bind,source={movie},target=/camera.mp4,readonly",
        IMAGE,
        "python",
        "-I",
        "-B",
        "-u",
        "-c",
        SERVER,
    )
    try:
        identity(container, label)
        assert docker("port", container, "8080/tcp") == f"127.0.0.1:{port}"
        yield container, label, f"http://127.0.0.1:{port}/api"
    finally:
        identity(container, label)
        docker("stop", "--time", "2", container)


def ready(base: str) -> str:
    deadline = monotonic() + 30
    with httpx.Client(timeout=2, trust_env=False, follow_redirects=False) as client:
        while True:
            try:
                return client.get(base + "/server/ping").raise_for_status().text
            except httpx.TransportError:
                if monotonic() > deadline:
                    raise
                sleep(0.3)


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_DOCKER_RECOVERY") != "1",
    reason="Opt-in isolated Docker range fixture",
)
def test_range_after_container_restart(tmp_path: Path) -> None:
    source = tmp_path / "camera.mp4"
    run(
        [
            *FFMPEG,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=960x540:r=30:d=3",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-qp",
            "0",
            "-an",
            str(source),
        ],
        90,
    )
    assert source.stat().st_size > immich_media.CHUNK
    original_hash = immich_media.fingerprints(source)
    asset = immich.Original(
        id=uuid4(),
        type="VIDEO",
        originalFileName=source.name,
        duration=3000,
        isOffline=False,
        isTrashed=False,
        checksum=original_hash.checksum,
        fileCreatedAt="2026-01-01T00:00:00Z",
        fileModifiedAt="2026-01-01T00:00:00Z",
    )
    root = tmp_path / "studio"
    root.mkdir()
    storage.prepare_storage(root)

    def interrupt(progress: float, message: str) -> None:
        raise InterruptedError("Interrupt a real download after one block")

    with service(source) as (container, label, base):
        before = ready(base)
        unauthenticated = immich.Session(base, {})
        with pytest.raises(Problem, match="401|permission|credential|key"):
            immich_media.download(root, unauthenticated, asset, interrupt)
        first = immich.Session(base, {"X-Fixture": "ok"})
        with pytest.raises(InterruptedError):
            immich_media.download(root, first, asset, interrupt)
        part = immich_media.partial_path(root, first, asset)
        assert part.stat().st_size == immich_media.CHUNK
        assert not tuple((root / "video").iterdir())
        identity(container, label)
        docker("restart", "--time", "2", container)
        assert ready(base) != before
        storage.prepare_storage(root)
        second = immich.Session(base, {"X-Fixture": "ok", "X-Expect-Resume": "yes"})
        copy = immich_media.download(root, second, asset, lambda _progress, _message: None)
        assert not part.exists()
        assert copy.digest == original_hash.digest
        assert (
            immich_media.fingerprints(copy.path)
            == immich_media.fingerprints(source)
            == original_hash
        )
