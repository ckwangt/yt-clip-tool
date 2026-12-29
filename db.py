"""SQLite event logging for the admin dashboard.

Event types:
- 'visit':    a page view of / or /stitch
- 'load':     a video loaded on the stitch page
- 'generate': a screenshot request (/process or /api/frame), successful or not
- 'save_as':  an image download

Events from one video load share a session_id, so the dashboard can group them.
Visitors are counted by a hash of the IP and a random salt that changes daily;
old salts are deleted and raw IPs are never stored.
"""

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "data", "analytics.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    created_at TEXT NOT NULL,      -- ISO 8601 UTC timestamp
    video_title TEXT,
    video_url TEXT,
    start_time TEXT,
    end_time TEXT,
    success INTEGER,               -- 1/0, only meaningful for 'generate'
    filename TEXT                  -- downloaded filename, only for 'save_as'
);
CREATE TABLE IF NOT EXISTS salts (day TEXT PRIMARY KEY, salt TEXT NOT NULL);
"""

# Added after the first release; existing databases get them on startup.
NEW_COLUMNS = ("session_id", "lang", "visitor")


@contextmanager
def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        existing = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
        for column in NEW_COLUMNS:
            if column not in existing:
                try:
                    conn.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):  # another worker added it
                        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _insert(**fields):
    fields["created_at"] = _now()
    columns = ", ".join(fields)  # keys come from this module only
    marks = ", ".join("?" * len(fields))
    with get_conn() as conn:
        conn.execute(f"INSERT INTO events ({columns}) VALUES ({marks})", tuple(fields.values()))


def visitor_hash(ip: str) -> str:
    day = _now()[:10]
    with get_conn() as conn:
        conn.execute("DELETE FROM salts WHERE day < ?", (day,))
        conn.execute("INSERT OR IGNORE INTO salts VALUES (?, ?)", (day, secrets.token_hex(16)))
        salt = conn.execute("SELECT salt FROM salts WHERE day=?", (day,)).fetchone()[0]
    return hashlib.sha256(f"{salt}|{ip}".encode()).hexdigest()[:16]


def log_visit(lang, ip):
    _insert(event_type="visit", lang=lang, visitor=visitor_hash(ip or ""))


def log_load(video_url, session_id=None, lang=None):
    _insert(event_type="load", video_url=video_url, session_id=session_id, lang=lang)


def log_generate(video_title, video_url, start_time, end_time, success, session_id=None, lang=None):
    _insert(event_type="generate", video_title=video_title, video_url=video_url,
            start_time=start_time, end_time=end_time, success=int(bool(success)),
            session_id=session_id, lang=lang)


def log_save_as(filename, video_title=None, video_url=None, session_id=None, lang=None):
    _insert(event_type="save_as", filename=filename, video_title=video_title,
            video_url=video_url, session_id=session_id, lang=lang)


def _group_sessions(rows, limit):
    """Groups events (newest first) by session_id; events without one stand alone."""
    sessions = {}
    for row in rows:
        key = row["session_id"] or f"event-{row['id']}"
        sessions.setdefault(key, []).append(row)
    result = []
    for events in list(sessions.values())[:limit]:
        events.reverse()  # oldest first inside a session
        result.append({
            "started_at": events[0]["created_at"],
            "title": next((e["video_title"] for e in events if e["video_title"]), None),
            "url": next((e["video_url"] for e in events if e["video_url"]), None),
            "lang": next((e["lang"] for e in events if e["lang"]), None),
            "captures": sum(1 for e in events if e["event_type"] == "generate" and e["success"]),
            "downloads": sum(1 for e in events if e["event_type"] == "save_as"),
            "events": [e for e in events if e["event_type"] != "load"],
        })
    return result


def get_stats(session_limit=100, day_limit=30):
    with get_conn() as conn:
        conn.row_factory = sqlite3.Row
        daily = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   SUM(event_type='visit') AS visits,
                   COUNT(DISTINCT visitor) AS visitors,
                   SUM(event_type='visit' AND lang='en') AS visits_en,
                   SUM(event_type='visit' AND lang='zh') AS visits_zh,
                   SUM(event_type='load') AS loads,
                   SUM(event_type='generate' AND success=1) AS captures,
                   SUM(event_type='generate' AND success=0) AS failed,
                   SUM(event_type='save_as') AS downloads
            FROM events GROUP BY day ORDER BY day DESC
            """
        ).fetchall()
        rows = conn.execute(
            "SELECT * FROM events WHERE event_type != 'visit' ORDER BY id DESC LIMIT 2000"
        ).fetchall()
    totals = {k: sum(d[k] or 0 for d in daily)
              for k in ("visits", "visitors", "visits_en", "visits_zh", "loads",
                        "captures", "failed", "downloads")}
    return {
        "totals": totals,
        "daily": [dict(d) for d in daily[:day_limit]],
        "sessions": _group_sessions([dict(r) for r in rows], session_limit),
    }
