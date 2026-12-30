"""Opt-in integration with an isolated restartable HTTP range server, never the Studio stack."""

import os
import re
import socket
import subprocess
import sys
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
from threading import Event, Timer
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
        original_instance = self.headers.get('X-Interrupt-Instance')
        paused = original_instance == instance.decode()
        if self.headers.get('X-Expect-Resume') or (original_instance and not paused):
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
        if paused:
            self.wfile.write(data[:1048576])
            self.wfile.flush()
            Event().wait(30)
            return
        self.wfile.write(data[offset:])

server = http.server.ThreadingHTTPServer(('0.0.0.0', 8080), Original)
# An aborted test runner must not leave a listening service behind.
watchdog = Timer(240, server.shutdown)
watchdog.daemon = True
watchdog.start()
server.serve_forever()
"""


def docker(*args: str) -> str:
    result = subprocess.run(
        [*DOCKER, *args],
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=180 if args[0] == "run" else 30,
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


def cleanup(label: str, expected: str | None) -> None:
    """Recover a lost run reply using both the per-run label and the exact unique name."""
    if re.fullmatch("[0-9a-f]{32}", label) is None:
        raise RuntimeError("Invalid disposable service label.")
    for attempt in range(5):
        listing = docker(
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label=videoeditor.fixture={label}",
            "--format",
            "{{.ID}} {{.Names}} {{.State}}",
        )
        if listing:
            break
        if expected is not None or attempt == 4:
            return
        sleep(0.5)
    fields = listing.split()
    if len(fields) != 3 or fields[1] != f"videoeditor-range-{label}":
        raise RuntimeError("Ambiguous test container. Check the disposable fixture label.")
    container, _, state = fields
    if expected is not None and container != expected:
        raise RuntimeError("The disposable container identity changed during startup.")
    identity(container, label)
    if state == "created":
        # A container that never started has no process to trigger --rm.
        docker("rm", container)
    elif state in {"running", "restarting"}:
        docker("stop", "--time", "2", container)
    elif state not in {"removing", "exited"}:
        raise RuntimeError("Unexpected test container state. Check Docker Desktop.")


@contextmanager
def service(movie: Path) -> Iterator[tuple[str, str, str]]:
    label = uuid4().hex
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    container: str | None = None
    try:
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
        identity(container, label)
        assert docker("port", container, "8080/tcp") == f"127.0.0.1:{port}"
        yield container, label, f"http://127.0.0.1:{port}/api"
    finally:
        cleanup(label, container)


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
    reason="Opt-in isolated Docker startup failure",
)
def test_lost_container_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let Docker launch a real disposable service, then lose the response to the caller."""
    movie = tmp_path / "camera.mp4"
    movie.write_bytes(b"range fixture")
    original = docker
    labels: list[str] = []

    def lose_reply(*args: str) -> str:
        result = original(*args)
        if args[0] == "run":
            labels.append(args[args.index("--label") + 1])
            raise subprocess.TimeoutExpired("docker run", 180)
        return result

    monkeypatch.setattr(sys.modules[__name__], "docker", lose_reply)
    with pytest.raises(subprocess.TimeoutExpired), service(movie):
        pytest.fail("A lost response cannot identify a running server.")
    assert len(labels) == 1
    deadline = monotonic() + 12
    while original("ps", "--all", "--filter", "label=" + labels[0], "--quiet"):
        assert monotonic() < deadline, "The disposable service was not removed."
        sleep(0.3)


@pytest.mark.skipif(
    os.getenv("VIDEOEDITOR_TEST_DOCKER_RECOVERY") != "1",
    reason="Opt-in isolated Docker range fixture",
)
def test_range_after_container_restart(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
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
        running = ready(base)
        assert running != before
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

        # Cut an active HTTP response at the server. The client must recover on its own.
        fresh = tmp_path / "lost-response"
        storage.prepare_storage(fresh)
        client = immich.Session(base, {"X-Fixture": "ok", "X-Interrupt-Instance": running})
        restarts: list[str] = []

        def restart_server(progress: float, message: str) -> None:
            if not restarts:
                assert 0 < progress < 1 and not tuple((fresh / "video").iterdir())
                identity(container, label)
                docker("restart", "--time", "2", container)
                restarts.append(ready(base))

        caplog.clear()
        recovered = immich_media.download(fresh, client, asset, restart_server)
        assert len(restarts) == 1 and restarts[0] != running
        assert any(record.msg == "retry_transport" for record in caplog.records)
        assert immich_media.fingerprints(recovered.path) == original_hash
        assert not immich_media.partial_path(fresh, client, asset).exists()
