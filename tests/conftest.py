"""Keeps test events out of the real analytics database."""
import pytest

import db


@pytest.fixture(autouse=True)
def temp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "analytics.db"))
    db.init_db()
