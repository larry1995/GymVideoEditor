"""Keep direct pytest runs and their spawned workers on disposable editor data."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_studio(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    for key in (
        "VIDEOEDITOR_REFRESH",
        "VIDEOEDITOR_IMMICH_SYNC",
        "VIDEOEDITOR_MUSIC_LIBRARY",
        "VIDEOEDITOR_MUSIC_AUTOSCAN",
        "VIDEOEDITOR_MUSICBRAINZ",
    ):
        monkeypatch.setenv(key, "off")
    for key in (
        "VIDEOEDITOR_INCOMING",
        "VIDEOEDITOR_GYM_RECONCILE",
        "VIDEOEDITOR_GYM_GRACE_HOURS",
        "VIDEOEDITOR_GYM_ENCODER",
        "ACE_STEP_URL",
        "ACE_STEP_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    if request.node.get_closest_marker("live_immich") is None:
        monkeypatch.setenv("VIDEOEDITOR_DATA", str(tmp_path / "editor"))
        monkeypatch.delenv("IMMICH_URL", raising=False)
        monkeypatch.delenv("IMMICH_API_KEY", raising=False)
