"""Verify a live WAL backup while a writer owns an unfinished change."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from videoeditor.models import Problem
from videoeditor.snapshot import snapshot, verify
from videoeditor.storage import database, prepare_storage


def test_recovery_point(tmp_path: Path) -> None:
    with pytest.raises(Problem, match="missing"):
        snapshot(tmp_path)
    assert not (tmp_path / "studio.sqlite3").exists()
    prepare_storage(tmp_path)
    with database(tmp_path) as live:
        assert live.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        live.execute("INSERT INTO jobs VALUES('example', 'committed')")
        live.commit()
        live.execute("UPDATE jobs SET record='unfinished' WHERE id='example'")
        first = snapshot(tmp_path)
        live.execute("UPDATE jobs SET record='completed' WHERE id='example'")
        live.commit()
        second = snapshot(tmp_path)
    assert first != second
    for checkpoint, value in ((first, "committed"), (second, "completed")):
        with closing(sqlite3.connect(checkpoint.as_uri() + "?mode=ro", uri=True)) as db:
            verify(db)
            assert db.execute("SELECT record FROM jobs WHERE id='example'").fetchone() == (value,)
    source = tmp_path / "studio.sqlite3"
    (tmp_path / "alias").hardlink_to(source)
    with pytest.raises(Problem, match="links"):
        snapshot(tmp_path)
    assert set(first.parent.iterdir()) == {first, second}
