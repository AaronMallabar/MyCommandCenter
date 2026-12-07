from datetime import datetime
import logging
import os
from functools import wraps
from flask import current_app, jsonify, redirect, render_template, request, session, url_for

from . import engine, storage

logger = logging.getLogger(__name__)

from . import newspaper_bp


def newspaper_login_required(f):
    """Mirror MyCommandCenter session/token authentication without importing app.py."""
    @wraps(f)
    def decorated(*args, **kwargs):
        api_key = (
            request.args.get("key")
            or request.args.get("token")
            or request.args.get("api_key")
            or request.headers.get("X-API-Key")
        )
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            api_key = auth_header.split(" ", 1)[1].strip()

        app_password = os.getenv("APP_PASSWORD", "admin")
        flask_secret = os.getenv("FLASK_SECRET_KEY") or current_app.secret_key
        if api_key and (api_key == app_password or (flask_secret and api_key == flask_secret)):
            session["logged_in"] = True
            return f(*args, **kwargs)

        if not session.get("logged_in"):
            if request.is_json or "/api/" in request.path:
                return jsonify({
                    "error": "Unauthorized",
                    "message": "Authentication required. Pass session cookie or ?key=APP_PASSWORD",
                }), 401
            return redirect(url_for("login", next=request.url))
        return f(*args, **kwargs)

    return decorated


@newspaper_bp.route("/")
@newspaper_login_required
def index():
    settings = storage.load_editorial_settings()
    return render_template(
        "newspaper/index.html",
        masthead_title=settings.get("masthead_title", "The Daily Dispatch"),
        masthead_subtitle=settings.get("masthead_subtitle", "All the News & Curiosity Fit to Print"),
    )


@newspaper_bp.route("/api/edition", methods=["GET"])
@newspaper_login_required
def get_edition():
    date_param = (request.args.get("date") or "").strip()
    refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes")
    wait = request.args.get("wait", "").lower() in ("1", "true", "yes")
    today_str = storage.get_today_str()

    try:
        if date_param and date_param != today_str:
            edition = storage.get_edition(date_param)
            if not edition:
                return jsonify({"error": f"No cached edition found for {date_param}"}), 404
            if engine._comics_need_embed(edition.get("comics")):
                engine.trigger_background_comics_heal(date_param, edition)
            edition["is_past_edition"] = True
            edition["athlete_corner_live"] = False
            return jsonify(edition)

        def _attach_live_garmin(ed_obj):
            try:
                live_snap = engine._load_latest_garmin_snapshot()
                if isinstance(live_snap, dict) and (live_snap.get("readiness_score") or live_snap.get("latest_activity")):
                    ed_obj["garmin_corner"] = live_snap
                    ed_obj["athlete_corner_live"] = True
                    ed_obj["athlete_corner_refreshed_at"] = datetime.now(storage.EST).strftime("%I:%M %p").lstrip("0")
            except Exception as ge:
                logger.debug(f"Live Athlete Corner refresh skipped: {ge}")
            return ed_obj

        if wait:
            edition = engine.build_daily_edition(force_refresh=refresh)
            edition["is_past_edition"] = False
            return jsonify(_attach_live_garmin(edition))

        if refresh:
            engine.trigger_background_edition_build(force_refresh=True)
            return jsonify({
                "status": "printing",
                "date": today_str,
                "message": "Printing a fresh Special Edition — ready in ~10–15 seconds...",
            }), 202

        if engine.is_edition_printing():
            return jsonify({
                "status": "printing",
                "date": today_str,
                "message": "Typesetting today's morning edition — ready in ~10–15 seconds...",
            }), 202

        cached = storage.get_edition(today_str)
        if cached:
            if engine._comics_need_embed(cached.get("comics")):
                engine.trigger_background_comics_heal(today_str, cached)
            cached["is_past_edition"] = False
            return jsonify(_attach_live_garmin(cached))

        engine.trigger_background_edition_build(force_refresh=False)
        return jsonify({
            "status": "printing",
            "date": today_str,
            "message": "Typesetting today's morning edition — ready in ~10–15 seconds...",
        }), 202
    except Exception as e:
        logger.error(f"Error getting newspaper edition: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/edition/archive", methods=["POST"])
@newspaper_login_required
def archive_edition():
    try:
        data = request.get_json() or {}
        date_str = data.get("date") or storage.get_today_str()
        archived = data.get("archived", True)
        note = data.get("note")
        edition = storage.set_edition_archived(date_str, archived=archived, note=note)
        if not edition:
            return jsonify({"error": f"Edition {date_str} not found"}), 404
        return jsonify({"success": True, "date": date_str, "archived": edition["archived"], "archive_note": edition.get("archive_note", "")})
    except Exception as e:
        logger.error(f"Error archiving edition: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/archive", methods=["GET"])
@newspaper_login_required
def get_archive():
    try:
        clips = storage.get_clips()
        editions = storage.list_archived_editions()
        return jsonify({"clips": clips, "editions": editions})
    except Exception as e:
        logger.error(f"Error loading archive: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/clips", methods=["POST"])
@newspaper_login_required
def create_clip():
    try:
        data = request.get_json()
        if not data:
            return jsonify({"error": "No clipping data provided"}), 400
        clip = storage.save_clip(data)
        return jsonify({"success": True, "clip": clip}), 201
    except Exception as e:
        logger.error(f"Error saving clip: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/clips/<clip_id>", methods=["PUT"])
@newspaper_login_required
def update_clip_route(clip_id):
    try:
        data = request.get_json() or {}
        updated = storage.update_clip(clip_id, notes=data.get("notes"), tags=data.get("tags"))
        if not updated:
            return jsonify({"error": "Clipping not found"}), 404
        return jsonify({"success": True, "clip": updated})
    except Exception as e:
        logger.error(f"Error updating clip {clip_id}: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/clips/<clip_id>", methods=["DELETE"])
@newspaper_login_required
def delete_clip_route(clip_id):
    try:
        deleted = storage.delete_clip(clip_id)
        if not deleted:
            return jsonify({"error": "Clipping not found"}), 404
        return jsonify({"success": True, "id": clip_id})
    except Exception as e:
        logger.error(f"Error deleting clip {clip_id}: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/feedback", methods=["POST"])
@newspaper_login_required
def submit_feedback():
    try:
        data = request.get_json() or {}
        sentiment = data.get("sentiment")
        topic = data.get("topic") or data.get("section") or ""
        title = data.get("title") or ""
        if sentiment not in ("like", "dislike"):
            return jsonify({"error": "sentiment must be 'like' or 'dislike'"}), 400
        res = storage.record_topic_feedback(topic, title, sentiment)
        return jsonify({"success": True, **res})
    except Exception as e:
        logger.error(f"Error recording feedback: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/deep_dive", methods=["POST"])
@newspaper_login_required
def create_deep_dive():
    try:
        data = request.get_json() or {}
        topic_query = data.get("topic") or ""
        date_str = data.get("date") or storage.get_today_str()
        settings = storage.load_editorial_settings()
        dive = engine.generate_custom_deep_dive(topic_query, settings, date_str=date_str)
        return jsonify({"success": True, "deep_dive": dive})
    except Exception as e:
        logger.error(f"Error generating deep dive: {e}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/shuffle_wikipedia", methods=["POST"])
@newspaper_login_required
def shuffle_wikipedia():
    try:
        data = request.get_json() or {}
        date_str = data.get("date") or storage.get_today_str()
        articles = engine.fetch_random_wikipedia_articles(3)
        edition = storage.get_edition(date_str)
        if edition and articles:
            wiki = edition.get("wikipedia") or {}
            wiki["random_articles"] = articles
            edition["wikipedia"] = wiki
            storage.save_edition(date_str, edition)
        return jsonify({"success": True, "random_articles": articles})
    except Exception as e:
        logger.error(f"Error shuffling Wikipedia articles: {e}")
        return jsonify({"error": str(e)}), 500


@newspaper_bp.route("/api/read_later", methods=["GET", "POST", "DELETE"])
@newspaper_login_required
def read_later_topics_route():
    if request.method == "GET":
        settings = storage.load_editorial_settings()
        return jsonify({"topics": settings.get("read_later_topics", [])})
    data = request.get_json(silent=True) or {}
    topic = (data.get("topic") or "").strip()
    if request.method == "POST":
        if not topic:
            return jsonify({"error": "Topic is required"}), 400
        topics = storage.add_read_later_topic(topic)
        return jsonify({"success": True, "topics": topics})
    topics = storage.remove_read_later_topic(topic)
    return jsonify({"success": True, "topics": topics})


@newspaper_bp.route("/api/settings", methods=["GET", "POST"])
@newspaper_login_required
def editorial_settings():
    if request.method == "GET":
        settings = storage.load_editorial_settings()
        return jsonify(settings)
    try:
        data = request.get_json() or {}
        saved = storage.save_editorial_settings(data)
        today_path = os.path.join(storage.EDITIONS_DIR, f"{storage.get_today_str()}.json")
        if os.path.exists(today_path):
            try:
                os.remove(today_path)
            except Exception as ce:
                logger.warning(f"Could not clear cached edition after settings save: {ce}")
        return jsonify({"success": True, "settings": saved})
    except Exception as e:
        logger.error(f"Error saving editorial settings: {e}")
        return jsonify({"error": str(e)}), 500
