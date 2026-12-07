import json
import logging
import os
import time
from datetime import datetime
from functools import wraps
from zoneinfo import ZoneInfo

from flask import current_app, jsonify, redirect, request, session, url_for

logger = logging.getLogger(__name__)

# Timezone Configuration
EST = ZoneInfo("America/New_York")

# Helper for null-to-zero conversions
n = lambda x: x if x is not None else 0

# Settings management
SETTINGS_FILE = "settings.json"
DEFAULT_SETTINGS = {
    "ai_model": "gemini-4-hydrogen",
    "pb_start_year": 2025,
    "athlete_ftp": 250,
}


def get_today():
    """Get today's date in Eastern Standard Time."""
    return datetime.now(EST).date()


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        data_to_dump = dict(data) if isinstance(data, dict) else (list(data) if isinstance(data, list) else data)
    except Exception:
        data_to_dump = data
    with open(path, "w") as f:
        json.dump(data_to_dump, f, indent=2)


def load_settings():
    """Load settings from JSON file, return defaults if not found."""
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r") as f:
                return json.load(f)
    except Exception as e:
        logger.warning(f"Failed to load settings: {e}")
    return DEFAULT_SETTINGS.copy()


def save_settings(settings):
    """Save settings to JSON file."""
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(settings, f, indent=2)
        return True
    except Exception as e:
        logger.error(f"Failed to save settings: {e}")
        return False


def generate_gemini_content(client, model, contents, config=None, fallback_models=None):
    """
    Call Gemini with exponential backoff for transient errors, and automatically fall back
    to an alternate model (gemini-2.5-flash or gemini-2.5-flash-lite) if the primary
    model hits 503 (high demand) or 429 (quota exhausted).
    """
    if fallback_models is None:
        candidates = [
            "gemini-4-hydrogen",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemini-3-flash-preview",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
        ]
        fallback_models = [m for m in candidates if m != model]

    models_to_try = [model] + [m for m in fallback_models if m != model]

    last_exception = None
    for m in models_to_try:
        max_retries = 2
        for attempt in range(max_retries):
            try:
                if config:
                    return client.models.generate_content(model=m, contents=contents, config=config)
                else:
                    return client.models.generate_content(model=m, contents=contents)
            except Exception as e:
                last_exception = e
                err_str = str(e)
                is_transient = any(
                    code in err_str
                    for code in [
                        "503",
                        "504",
                        "overloaded",
                        "unavailable",
                        "Service Unavailable",
                        "UNAVAILABLE",
                        "resource_exhausted",
                        "RESOURCE_EXHAUSTED",
                        "429",
                    ]
                )
                if is_transient and attempt < max_retries - 1:
                    wait_secs = 1.5 * (attempt + 1)
                    logger.warning(
                        f"Gemini {m} transient error (attempt {attempt+1}/{max_retries}): {e}. Retrying in {wait_secs}s..."
                    )
                    time.sleep(wait_secs)
                else:
                    logger.warning(f"Gemini model {m} failed ({e}). Attempting next fallback model...")
                    break
    if last_exception:
        raise last_exception
    raise RuntimeError("All Gemini models failed")


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Allow API key / token auth via query parameter or header for automated agents (Gemini Spark)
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
            if request.is_json or request.path.startswith("/api/"):
                return (
                    jsonify(
                        {
                            "error": "Unauthorized",
                            "message": "Authentication required. Pass session cookie or ?key=APP_PASSWORD",
                        }
                    ),
                    401,
                )
            return redirect(url_for("login", next=request.url))
        return f(*args, **kwargs)

    return decorated_function
