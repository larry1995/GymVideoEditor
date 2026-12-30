"""Run with uv run python -m videoeditor from the project directory."""

import argparse
import errno
import os
import socket
import webbrowser
from pathlib import Path

import httpx2 as httpx
import uvicorn
from dotenv import load_dotenv

from .api import SERVER_LOOP, create_app, launch_code
from .models import Problem
from .storage import editor_root


def open_dashboard(root: Path, port: int, page: str) -> None:
    code = launch_code(root, port)
    if not webbrowser.open_new_tab(f"http://127.0.0.1:{port}/launch#{code}/{page}"):
        raise Problem("Could not launch your browser. Check the default browser and retry.")


def main() -> None:
    parser = argparse.ArgumentParser(description="VideoEditor local editing studio")
    parser.add_argument(
        "--open",
        choices=("studio", "music"),
        nargs="?",
        const="studio",
        help="Open the dashboard or music picker in your browser",
    )
    options = parser.parse_args()
    load_dotenv(Path(".env"))
    data = editor_root()
    port = int(os.getenv("VIDEOEDITOR_PORT", "8731"))
    if not 1 <= port <= 65535:
        raise Problem("Set VIDEOEDITOR_PORT to a port between 1 and 65535.")
    host = "127.0.0.1"
    url = f"http://{host}:{port}/"
    # Bind before touching the job database so a second launch cannot interrupt an active edit.
    try:
        listener = socket.create_server((host, port))
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, 10048):
            raise
        probe = httpx.get(url + "api/health", timeout=5, trust_env=False, follow_redirects=False)
        if probe.status_code != 200 or probe.text != "VideoEditor":
            raise Problem(f"Port {port} is busy. Set VIDEOEDITOR_PORT in .env.") from exc
        print(f"VideoEditor is already running at {url}")
        if options.open:
            open_dashboard(data, port, options.open)
        return
    with listener:
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(data),
                host=host,
                port=port,
                loop=SERVER_LOOP,
                access_log=False,
                proxy_headers=False,
            )
        )
        print(f"VideoEditor  {url}  |  Press Ctrl+C in this window to stop.", flush=True)
        if options.open:
            open_dashboard(data, port, options.open)
        server.run(sockets=[listener])
        if not server.started:
            raise Problem("VideoEditor could not start. Check the startup error above.")


if __name__ == "__main__":
    main()
