"""Run one music sync without starting an HTTP server or interrupting video jobs."""

from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock

from dotenv import load_dotenv

from . import collection, shared
from .media import check_tools
from .models import Problem
from .storage import editor_root, prepare_storage


def prepare_library() -> Path:
    load_dotenv(Path(".env"))
    root = editor_root()
    if not shared.enabled(root):
        raise Problem("Enable VIDEOEDITOR_MUSIC_LIBRARY to use the shared music library.")
    check_tools()
    prepare_storage(root)
    shared.setup(root)
    return root


def scan_once(root: Path) -> None:
    player = collection.refresh(root, Lock(), datetime.now(UTC), Event().is_set)
    result = collection.status(root, False, player)
    print(
        f"{result.ready} ready, {result.duplicates} duplicates, {result.review} for review, "
        f"{result.errors} errors."
    )
    for issue in result.issues:
        print(f"{issue.name}  {issue.message}")
    if result.message:
        print(result.message)
    if player:
        print(f"Navidrome  {player}")
    if result.errors or result.message:
        raise SystemExit(1)


if __name__ == "__main__":
    scan_once(prepare_library())
