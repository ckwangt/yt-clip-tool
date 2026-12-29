import os
import re
import secrets
import tempfile
import uuid
from functools import wraps

from flask import Flask, jsonify, render_template, request, send_from_directory, url_for, Response
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from core import process_clip, capture_single_frame, validate_youtube_url, ExtractError
from i18n import get_translations, normalize_lang, DEFAULT_LANG
import db

app = Flask(__name__)
# Production sits behind one Nginx proxy: take the client IP from the
# X-Forwarded-For header it sets. Only safe while the app port is not public.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

# Rate limiting: prevents a single source from hammering the service and
# draining bandwidth/CPU.
# Behind Nginx the client IP comes from X-Forwarded-For (see ProxyFix above
# and the Nginx config example in the README).
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=["60 per hour"],
    storage_uri="memory://",  # For a shared quota across multiple machines/workers, switch to redis:// — see README
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "outputs")
os.makedirs(OUTPUT_DIR, exist_ok=True)

db.init_db()

# Set ADMIN_PASSWORD in the environment (e.g. via docker-compose) to protect
# /admin with HTTP Basic Auth. If it's unset, /admin is left unprotected —
# fine for local dev, NOT recommended once this is exposed to the internet.
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")


def requires_admin_auth(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not ADMIN_PASSWORD:
            return view(*args, **kwargs)
        auth = request.authorization
        valid = (
            auth
            and secrets.compare_digest(auth.username, ADMIN_USER)
            and secrets.compare_digest(auth.password, ADMIN_PASSWORD)
        )
        if not valid:
            return Response(
                "Authentication required", 401,
                {"WWW-Authenticate": 'Basic realm="Admin"'},
            )
        return view(*args, **kwargs)
    return wrapped


_FILENAME_UNSAFE_RE = re.compile(r'[\\/:*?"<>|]+')


def sanitize_filename_part(text: str, max_len: int = 40) -> str:
    """Strips characters invalid in Windows/Unix filenames and collapses whitespace"""
    text = _FILENAME_UNSAFE_RE.sub("-", text.strip())
    text = re.sub(r"\s+", "_", text)
    return text[:max_len].strip("_-") or "clip"


def build_download_filename(title: str, start_sec: float, end_sec: float, subtitle_lang: str) -> str:
    title_part = sanitize_filename_part(title, max_len=30)
    start_part = f"{start_sec:g}"
    end_part = f"{end_sec:g}"
    lang_part = subtitle_lang or "nosub"
    return f"{title_part}_{start_part}_{end_part}_{lang_part}.jpg"


def parse_time_to_seconds(raw: str) -> float:
    """Accepts plain seconds (90) or mm:ss / hh:mm:ss format"""
    raw = raw.strip()
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return float(raw)
    parts = raw.split(":")
    parts = [float(p) for p in parts]
    if len(parts) == 2:
        m, s = parts
        return m * 60 + s
    if len(parts) == 3:
        h, m, s = parts
        return h * 3600 + m * 60 + s
    raise ValueError(f"Could not parse time format: {raw}")


_SESSION_ID_RE = re.compile(r"[0-9a-f-]{8,40}")


def clean_session_id(raw):
    """Returns the client-supplied session id, or None if it isn't well formed"""
    return raw if isinstance(raw, str) and _SESSION_ID_RE.fullmatch(raw) else None


def log_event(log, *args, **kwargs):
    try:
        log(*args, **kwargs)
    except Exception:
        app.logger.exception("Analytics logging failed")  # never break the actual feature


@app.route("/", methods=["GET"])
def index():
    lang = normalize_lang(request.args.get("lang", DEFAULT_LANG))
    t = get_translations(lang)
    log_event(db.log_visit, lang, get_remote_address())
    return render_template("index.html", t=t, lang=lang)


@app.route("/process", methods=["POST"])
@limiter.limit("10 per hour")  # This route runs yt-dlp + ffmpeg and is resource-intensive, so it's rate-limited more tightly
def process():
    lang = normalize_lang(request.form.get("lang", DEFAULT_LANG))
    t = get_translations(lang)

    youtube_url = request.form.get("youtube_url", "").strip()
    start_raw = request.form.get("start_time", "").strip()
    end_raw = request.form.get("end_time", "").strip()

    error = None
    result = None
    video_title = None
    session_id = str(uuid.uuid4())  # groups this result with its download

    if not youtube_url or not start_raw or not end_raw:
        error = t["error_missing_fields"]
    else:
        try:
            start_sec = parse_time_to_seconds(start_raw)
            end_sec = parse_time_to_seconds(end_raw)
            data = process_clip(youtube_url, start_sec, end_sec, OUTPUT_DIR)
            video_title = data["title"]

            frame_filename = os.path.basename(data["frame_path"])
            download_filename = build_download_filename(
                data["title"], start_sec, end_sec, data["subtitle_lang"]
            )
            result = {
                "title": data["title"],
                "frame_url": url_for("serve_output", filename=frame_filename),
                "download_url": url_for(
                    "serve_output", filename=frame_filename, dl=download_filename,
                    sid=session_id, lang=lang,
                ),
                "download_filename": download_filename,
                "subtitle_text": data["subtitle_text"],
                "subtitle_lang": data["subtitle_lang"],
                "subtitle_is_auto": data["subtitle_is_auto"],
                "start_raw": start_raw,
                "end_raw": end_raw,
            }
        except (ExtractError, ValueError) as e:
            error = str(e)
        except Exception as e:
            error = t["error_unexpected"].format(error=e)

    log_event(db.log_generate, video_title, youtube_url, start_raw, end_raw,
              success=result is not None, session_id=session_id, lang=lang)

    return render_template(
        "index.html",
        t=t,
        lang=lang,
        error=error,
        result=result,
        youtube_url=youtube_url,
        start_time=start_raw,
        end_time=end_raw,
    )


@app.route("/stitch", methods=["GET"])
def stitch():
    lang = normalize_lang(request.args.get("lang", DEFAULT_LANG))
    log_event(db.log_visit, lang, get_remote_address())
    return render_template("stitch.html", t=get_translations(lang), lang=lang)


@app.route("/api/frame", methods=["POST"])
@limiter.limit("60 per hour")  # One ffmpeg capture per call; a stitched image needs several
def api_frame():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Invalid request"), 400
    youtube_url = str(data.get("youtube_url", "")).strip()
    session_id = clean_session_id(data.get("session_id"))
    lang = normalize_lang(request.args.get("lang", DEFAULT_LANG))

    def log_failure():
        log_event(db.log_generate, None, youtube_url[:200], str(data.get("time"))[:20], str(data.get("time"))[:20],
                  success=False, session_id=session_id, lang=lang)

    try:
        at_second = float(data.get("time"))
        result = capture_single_frame(youtube_url, at_second, OUTPUT_DIR)
    except (TypeError, ValueError):
        return jsonify(error="Invalid timestamp"), 400
    except ExtractError as e:
        log_failure()
        return jsonify(error=str(e)), 400
    except Exception:
        app.logger.exception("Frame capture failed")
        log_failure()
        return jsonify(error="Frame capture failed"), 500

    log_event(db.log_generate, result["title"], youtube_url, f"{at_second:g}", f"{at_second:g}",
              success=True, session_id=session_id, lang=lang)

    filename = os.path.basename(result["frame_path"])
    return jsonify(title=result["title"], frame_url=url_for("serve_output", filename=filename))


@app.route("/api/event", methods=["POST"])
@limiter.limit("120 per hour")
def api_event():
    """Records what happens only in the browser: loading a video and downloading the stitched image"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("type") not in ("load", "download"):
        return jsonify(error="Invalid request"), 400
    try:
        youtube_url = validate_youtube_url(str(data.get("youtube_url", ""))[:200])
    except ExtractError:
        return jsonify(error="Invalid request"), 400
    session_id = clean_session_id(data.get("session_id"))
    lang = normalize_lang(request.args.get("lang", DEFAULT_LANG))
    if data["type"] == "load":
        log_event(db.log_load, youtube_url, session_id=session_id, lang=lang)
    else:
        log_event(db.log_save_as, "stitch", video_url=youtube_url, session_id=session_id, lang=lang)
    return "", 204


@app.errorhandler(429)
def ratelimit_handler(e):
    lang = normalize_lang(request.values.get("lang", DEFAULT_LANG))
    t = get_translations(lang)
    if request.path.startswith("/api/"):
        return jsonify(error=t["stitch_error_rate_limit"]), 429
    return render_template(
        "index.html",
        t=t,
        lang=lang,
        error=t["error_rate_limit"],
    ), 429


@app.route("/outputs/<path:filename>")
@limiter.limit("600 per hour")  # Static files; the default 60/hour is too low once a page loads many frames
def serve_output(filename):
    download_name = request.args.get("dl")
    if download_name:
        # A distinct URL (query string) from the plain <img src> one, and a
        # server-set Content-Disposition, so the suggested filename doesn't
        # depend on the browser reusing its cached response for the <img>
        # fetch and falling back to the raw on-disk filename.
        # This is also the URL the "Save image" button/link points at, so a
        # request here is exactly a "save as" click — log it.
        log_event(db.log_save_as, download_name,
                  session_id=clean_session_id(request.args.get("sid")),
                  lang=normalize_lang(request.args.get("lang", DEFAULT_LANG)))
        return send_from_directory(OUTPUT_DIR, filename, as_attachment=True, download_name=download_name)
    return send_from_directory(OUTPUT_DIR, filename)


@app.route("/admin")
@requires_admin_auth
def admin_dashboard():
    stats = db.get_stats()
    return render_template("admin.html", stats=stats)


if __name__ == "__main__":
    # For local development; use gunicorn in production (see README)
    app.run(host="0.0.0.0", port=5000, debug=False)
