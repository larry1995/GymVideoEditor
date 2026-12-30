"""Verify the project lease against the installed Orchestra runtime's own process view."""

import json
import os
from pathlib import Path


def check_manager(root: Path) -> None:
    directory = root / ".orchestrate"
    lease: int = json.loads((directory / "driver.lock").read_text(encoding="utf-8"))["pid"]
    state: int = json.loads((directory / "state.json").read_text(encoding="utf-8"))["run"][
        "manager"
    ]["pid"]
    if type(lease) is not int or lease <= 0 or lease != state:
        raise SystemExit("No matching driver lease.")
    process = Path("/proc") / str(lease)
    if (process / "cwd").resolve(strict=True) != root:
        raise SystemExit("The driver belongs to a different checkout.")
    arguments = (process / "cmdline").read_bytes().split(b"\0")
    if (
        len(arguments) < 3
        or Path(os.fsdecode(arguments[1])).name not in {"orch", "orch_main.py"}
        or arguments[2] != b"autopilot"
    ):
        raise SystemExit("The registered process is not the Orchestra manager.")
    context = (process / "environ").read_bytes().split(b"\0")
    if b"HERDR_SESSION=VideoEditor" not in context or any(
        item.startswith(b"HERDR_SOCKET_PATH=") for item in context
    ):
        raise SystemExit("The manager has no unambiguous VideoEditor session binding.")


if __name__ == "__main__":
    check_manager(Path.cwd())
