import json
import logging
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime
from functools import wraps
from zoneinfo import ZoneInfo

from flask import current_app, jsonify, redirect, request, session, url_for
from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

# Timezone Configuration
EST = ZoneInfo("America/New_York")

# Helper for null-to-zero conversions
n = lambda x: x if x is not None else 0

# Unified Data Directory Layout
DATA_DIR = "data"
GARMIN_DATA_DIR = os.path.join(DATA_DIR, "garmin")
NEWSPAPER_DATA_DIR = os.path.join(DATA_DIR, "newspaper")
TASKS_DATA_DIR = os.path.join(DATA_DIR, "tasks")
COMPANION_DATA_DIR = os.path.join(DATA_DIR, "companion")

# Settings & Nutrition Paths
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
FOOD_LOGS_FILE = os.path.join(DATA_DIR, "food_logs.json")
CUSTOM_FOODS_FILE = os.path.join(DATA_DIR, "custom_foods.json")
DEFAULT_SETTINGS = {
    "ai_model": "gemini-4-hydrogen",
    "pb_start_year": 2025,
    "athlete_ftp": 250,
}


def _safe_move_path(src, dst):
    """Move a file or directory from src to dst only if src exists and dst does not."""
    if not os.path.exists(src) or os.path.exists(dst):
        return
    try:
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.move(src, dst)
        logger.info(f"Migrated {src} -> {dst}")
    except Exception as e:
        logger.warning(f"Could not migrate {src} -> {dst}: {e}")


def migrate_legacy_data_dirs():
    """Idempotently migrate legacy garmin_cache/ and root JSON files into data/."""
    os.makedirs(DATA_DIR, exist_ok=True)

    # 1. Root-level JSON/cache files -> data/
    _safe_move_path("settings.json", SETTINGS_FILE)
    _safe_move_path("food_logs.json", FOOD_LOGS_FILE)
    _safe_move_path("custom_foods.json", CUSTOM_FOODS_FILE)
    _safe_move_path("ai_memory_cache.json", os.path.join(GARMIN_DATA_DIR, "ai_memory_cache.json"))
    _safe_move_path("polyline_cache.pkl", os.path.join(GARMIN_DATA_DIR, "polyline_cache.pkl"))

    # 2. Legacy garmin_cache/ subdirectories & companion files -> data/*
    legacy_dir = "garmin_cache"
    if os.path.isdir(legacy_dir):
        _safe_move_path(os.path.join(legacy_dir, "newspaper"), NEWSPAPER_DATA_DIR)
        _safe_move_path(os.path.join(legacy_dir, "tasks"), TASKS_DATA_DIR)
        _safe_move_path(
            os.path.join(legacy_dir, "companion_settings.json"),
            os.path.join(COMPANION_DATA_DIR, "settings.json"),
        )
        _safe_move_path(
            os.path.join(legacy_dir, "companion_ai_cache.json"),
            os.path.join(COMPANION_DATA_DIR, "ai_cache.json"),
        )

        # Move remaining Garmin-specific files/dirs into data/garmin/
        for entry in os.listdir(legacy_dir):
            src = os.path.join(legacy_dir, entry)
            dst = os.path.join(GARMIN_DATA_DIR, entry)
            _safe_move_path(src, dst)

        # Remove garmin_cache/ only if completely empty
        try:
            if not os.listdir(legacy_dir):
                os.rmdir(legacy_dir)
                logger.info("Removed empty legacy garmin_cache/ directory")
        except Exception:
            pass


migrate_legacy_data_dirs()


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
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    try:
        data_to_dump = dict(data) if isinstance(data, dict) else (list(data) if isinstance(data, list) else data)
    except Exception:
        data_to_dump = data
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data_to_dump, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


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


_MODEL_COOLDOWN_LOCK = threading.Lock()
_MODEL_COOLDOWNS = {}


def is_gemini_model_in_cooldown(model_name):
    """Return True if a Gemini model is temporarily cooled down due to 429/503/timeout."""
    now = time.time()
    with _MODEL_COOLDOWN_LOCK:
        expiry = _MODEL_COOLDOWNS.get(model_name, 0)
        if expiry > now:
            return True
        if model_name in _MODEL_COOLDOWNS:
            del _MODEL_COOLDOWNS[model_name]
        return False


def mark_gemini_model_cooldown(model_name, err_str):
    """Put a Gemini model on temporary cooldown based on error type."""
    err_lower = str(err_str).lower()
    if "429" in err_lower or "resource_exhausted" in err_lower or "quota" in err_lower:
        cooldown_secs = 600
    elif any(k in err_lower for k in ("503", "504", "unavailable", "overloaded", "timeout", "timed out")):
        cooldown_secs = 120
    else:
        return
    with _MODEL_COOLDOWN_LOCK:
        _MODEL_COOLDOWNS[model_name] = time.time() + cooldown_secs


def create_gemini_client(api_key=None, timeout_ms=20000):
    """Create a genai.Client configured with a bounded HTTP timeout (in milliseconds)."""
    key = api_key or os.getenv("GEMINI_API_KEY")
    try:
        return genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout_ms))
    except Exception:
        return genai.Client(api_key=key)


def generate_gemini_content(client, model, contents, config=None, fallback_models=None, max_total_seconds=35):
    """
    Call Gemini with bounded total time, model cooldown tracking, and automatic fallback
    to alternate models if the primary model hits 503 (high demand), 429 (quota), or timeout.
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

    all_candidates = [model] + [m for m in fallback_models if m != model]
    models_to_try = [m for m in all_candidates if not is_gemini_model_in_cooldown(m)]
    if not models_to_try:
        # If every model is in cooldown, try the lighter/reliable fallbacks anyway
        models_to_try = [m for m in all_candidates if "2.5-flash" in m] or all_candidates[-2:]

    start_ts = time.time()
    last_exception = None
    for m in models_to_try:
        if time.time() - start_ts >= max_total_seconds:
            logger.warning(f"Gemini total time budget ({max_total_seconds}s) exceeded; stopping fallback chain.")
            break
        max_retries = 2
        for attempt in range(max_retries):
            if attempt > 0 and (time.time() - start_ts >= max_total_seconds):
                break
            try:
                if config:
                    return client.models.generate_content(model=m, contents=contents, config=config)
                else:
                    return client.models.generate_content(model=m, contents=contents)
            except Exception as e:
                last_exception = e
                err_str = str(e)
                err_lower = err_str.lower()
                is_quota = "429" in err_str or "resource_exhausted" in err_lower or "quota" in err_lower
                is_timeout = "timeout" in err_lower or "timed out" in err_lower or "504" in err_str
                is_transient = any(
                    code in err_lower
                    for code in ["503", "overloaded", "unavailable", "service unavailable"]
                )
                if is_quota or is_timeout:
                    mark_gemini_model_cooldown(m, err_str)
                    logger.warning(f"Gemini model {m} skipped ({e}). Moving to next fallback model...")
                    break
                if is_transient and attempt < max_retries - 1 and (time.time() - start_ts + 2.0 < max_total_seconds):
                    wait_secs = 1.0 * (attempt + 1)
                    logger.warning(
                        f"Gemini {m} transient error (attempt {attempt+1}/{max_retries}): {e}. Retrying in {wait_secs}s..."
                    )
                    time.sleep(wait_secs)
                else:
                    if is_transient:
                        mark_gemini_model_cooldown(m, err_str)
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
            if request.is_json or "/api/" in request.path:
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
