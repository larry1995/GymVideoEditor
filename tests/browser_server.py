"""Provide an isolated local studio and media fixtures for the Playwright flow."""

import json
import shutil
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn

from videoeditor.api import SERVER_LOOP, create_app

from .media_samples import percussion, video


def wait_for_runner(server: uvicorn.Server) -> None:
    """Closing the test runner's pipe ends the server before cleaning the temporary library."""
    sys.stdin.buffer.read(1)
    server.should_exit = True


def serve_fixture(root: Path) -> None:
    video(root / "motion.mp4")
    for bpm in (120, 150):
        percussion(root / f"Signal - {bpm}.wav", bpm, 40)
    cached = Path("data/models/pose_landmarker_lite.task")
    if cached.is_file():
        (root / "models").mkdir()
        shutil.copyfile(cached, root / "models" / cached.name)
    host = "127.0.0.1"
    with socket.create_server((host, 0)) as listener:
        port = int(listener.getsockname()[1])
        config = uvicorn.Config(
            create_app(root), host=host, port=port, loop=SERVER_LOOP, access_log=False
        )
        server = uvicorn.Server(config)
        Thread(target=wait_for_runner, args=(server,), daemon=True).start()
        print(json.dumps({"url": f"http://{host}:{port}", "folder": str(root)}), flush=True)
        server.run(sockets=[listener])
        if not server.started:
            raise RuntimeError("The isolated browser fixture could not start.")


if __name__ == "__main__":
    fixtures = Path(".checks") / "browser"
    fixtures.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=fixtures) as scratch:
        serve_fixture(Path(scratch).resolve())
