"""Tests for the stitch page and frame API. No network access: yt-dlp and ffmpeg are stubbed."""
import pytest

import app as app_module
import core

URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.db, "log_generate", lambda *a, **k: None)
    monkeypatch.setattr(core, "get_video_info", lambda url: {"title": "t", "duration": 100, "direct_url": "x"})
    monkeypatch.setattr(core, "capture_frame", lambda url, at, out, headers=None: str(tmp_path / "frame.jpg"))
    core._INFO_CACHE.clear()
    app_module.limiter.reset()
    return app_module.app.test_client()


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_page_renders(client, lang):
    assert client.get(f"/stitch?lang={lang}").status_code == 200


def test_capture_ok(client):
    res = client.post("/api/frame", json={"youtube_url": URL, "time": 12.5})
    assert res.status_code == 200
    assert res.get_json()["frame_url"] == "/outputs/frame.jpg"


@pytest.mark.parametrize("payload", [
    {"youtube_url": URL, "time": -1},
    {"youtube_url": URL, "time": 100},
    {"youtube_url": URL, "time": "nan"},
    {"youtube_url": URL, "time": "abc"},
    {"youtube_url": URL},
    {"youtube_url": "https://example.com/v", "time": 1},
    [1],
])
def test_capture_rejects_bad_input(client, payload):
    assert client.post("/api/frame", json=payload).status_code == 400


def test_video_info_is_cached(client, monkeypatch):
    calls = []
    monkeypatch.setattr(core, "get_video_info",
                        lambda url: calls.append(url) or {"title": "t", "duration": 100, "direct_url": "x"})
    for t in (1, 2, 3):
        client.post("/api/frame", json={"youtube_url": URL, "time": t})
    assert len(calls) == 1


def test_failed_capture_resolves_again_once(client, monkeypatch, tmp_path):
    urls = iter(["stale", "fresh"])
    monkeypatch.setattr(core, "get_video_info",
                        lambda url: {"title": "t", "duration": 100, "direct_url": next(urls)})

    def capture(url, at, out, headers=None):
        if url == "stale":
            raise core.ExtractError("403 Forbidden")
        return str(tmp_path / "frame.jpg")

    monkeypatch.setattr(core, "capture_frame", capture)
    assert client.post("/api/frame", json={"youtube_url": URL, "time": 1}).status_code == 200


def test_rate_limit_key_uses_forwarded_client_ip():
    from app import app, get_remote_address

    seen = []
    app.before_request_funcs.setdefault(None, []).append(lambda: seen.append(get_remote_address()))
    try:
        app.test_client().get("/stitch", headers={"X-Forwarded-For": "203.0.113.7"})
    finally:
        app.before_request_funcs[None].pop()
    assert seen == ["203.0.113.7"]


def test_cleanup_removes_only_old_frames(tmp_path):
    import os
    import time

    old = tmp_path / "frame_old.jpg"
    new = tmp_path / "frame_new.jpg"
    other = tmp_path / "keep.txt"
    for path in (old, new, other):
        path.write_bytes(b"x")
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    os.utime(old, (two_days_ago, two_days_ago))
    os.utime(other, (two_days_ago, two_days_ago))

    assert core.cleanup_old_frames(str(tmp_path)) == 1
    assert not old.exists() and new.exists() and other.exists()
