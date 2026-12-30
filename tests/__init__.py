"""VideoEditor integration checks."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient

from videoeditor.api import create_app, launch_code


@contextmanager
def studio_client(root: Path) -> Iterator[TestClient]:
    """Sign in using the same one-time exchange as the Windows launcher."""
    with TestClient(
        create_app(root), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    ) as client:
        client.headers["Origin"] = "http://127.0.0.1"
        response = client.post(
            "/api/session", headers={"X-VideoEditor-Launch": launch_code(root, 80)}
        ).raise_for_status()
        client.headers["X-VideoEditor-Session"] = response.headers["X-VideoEditor-Session"]
        yield client
