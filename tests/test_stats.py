"""Tests for usage statistics. No network access."""
import sqlite3

import app as app_module
import db

URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
SID = "0123456789abcdef"


def client():
    app_module.limiter.reset()
    return app_module.app.test_client()


def test_events_from_one_load_are_grouped():
    c = client()
    c.get("/stitch?lang=zh")
    for kind in ("load", "download"):
        res = c.post("/api/event?lang=zh", json={"type": kind, "session_id": SID, "youtube_url": URL})
        assert res.status_code == 204
    db.log_generate("Title", URL, "6", "6", True, session_id=SID, lang="zh")

    stats = db.get_stats()
    assert len(stats["sessions"]) == 1
    session = stats["sessions"][0]
    assert (session["title"], session["lang"], session["captures"], session["downloads"]) == ("Title", "zh", 1, 1)
    totals = stats["totals"]
    assert (totals["visits"], totals["visitors"], totals["visits_zh"], totals["loads"]) == (1, 1, 1, 1)
    assert c.get("/admin").status_code in (200, 401)


def test_bad_event_is_rejected():
    res = client().post("/api/event", json={"type": "load", "youtube_url": "https://example.com/x"})
    assert res.status_code == 400


def test_old_database_is_migrated(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,"
                 " created_at TEXT NOT NULL, video_title TEXT, video_url TEXT, start_time TEXT,"
                 " end_time TEXT, success INTEGER, filename TEXT)")
    conn.execute("INSERT INTO events (event_type, created_at, video_url, success)"
                 " VALUES ('generate', '2026-01-01T00:00:00+00:00', ?, 1)", (URL,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    db.init_db()
    assert db.get_stats()["totals"]["captures"] == 1
