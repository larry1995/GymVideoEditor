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

from .api import SERVER_LOOP, create_app
from .models import Problem
from .storage import editor_root


def open_dashboard(url: str) -> None:
    if not webbrowser.open_new_tab(url):
        raise Problem(f"Could not launch your browser. Open {url} manually.")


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
    host = "127.0.0.1"
    url = f"http://{host}:{port}/"
    dashboard = url + ("#music" if options.open == "music" else "")
    # Bind before touching the job database so a second launch cannot interrupt an active edit.
    try:
        listener = socket.create_server((host, port))
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, 10048):
            raise
        probe = httpx.get(url + "api/health", timeout=5, trust_env=False)
        if probe.status_code != 200 or probe.text != "VideoEditor":
            raise Problem(f"Port {port} is busy. Set VIDEOEDITOR_PORT in .env.") from exc
        print(f"VideoEditor is already running at {url}")
        if options.open:
            open_dashboard(dashboard)
        return
    with listener:
        server = uvicorn.Server(
            uvicorn.Config(create_app(data), host=host, port=port, loop=SERVER_LOOP)
        )
        print(f"VideoEditor  {url}  |  Press Ctrl+C in this window to stop.", flush=True)
        if options.open:
            open_dashboard(dashboard)
        server.run(sockets=[listener])
        if not server.started:
            raise Problem("VideoEditor could not start. Check the startup error above.")


if __name__ == "__main__":
    main()
