"""Provide an isolated local studio and media fixtures for the Playwright flow."""

import json
import shutil
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from videoeditor.api import SERVER_LOOP, create_app, launch_code

from .media_samples import percussion, video


def wait_for_runner(server: uvicorn.Server) -> None:
    """Closing the test runner's pipe ends the server before cleaning the temporary library."""
    sys.stdin.buffer.read(1)
    server.should_exit = True


def count_video_ranges(app: ASGIApp, root: Path) -> ASGIApp:
    """Count successful native range responses even when WebKit bypasses browser hooks."""

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        async def observe(message: Message) -> None:
            if (
                message["type"] == "http.response.start"
                and message["status"] == 206
                and scope["path"].endswith("/preview")
            ):
                with (root / "video-ranges").open("ab") as counter:
                    counter.write(b".")
            await send(message)

        await app(scope, receive, observe)

    return serve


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
            count_video_ranges(create_app(root), root),
            host=host,
            port=port,
            loop=SERVER_LOOP,
            access_log=False,
        )
        server = uvicorn.Server(config)
        (root / "browser-launch").write_text(launch_code(root, port), encoding="ascii")
        Thread(target=wait_for_runner, args=(server,), daemon=True).start()
        print(json.dumps({"url": f"http://{host}:{port}", "folder": str(root)}), flush=True)
        server.run(sockets=[listener])
        if not server.started:
            raise RuntimeError("The isolated browser fixture could not start.")


if __name__ == "__main__":
    fixtures = Path(".checks") / "browser"
    fixtures.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=fixtures) as scratch:
        root = Path(scratch).resolve() / "studio"
        root.mkdir()
        serve_fixture(root)
