import copy
import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import TASKS_DATA_DIR

try:
    EST = ZoneInfo("America/New_York")
except Exception:
    EST = timezone(timedelta(hours=-5))

BASE_DIR = TASKS_DATA_DIR
TASKS_FILE = os.path.join(BASE_DIR, "tasks.json")
PROJECTS_FILE = os.path.join(BASE_DIR, "projects.json")
COMPLETIONS_FILE = os.path.join(BASE_DIR, "completions.json")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")

_storage_lock = threading.RLock()

DEFAULT_SETTINGS = {
    "daily_points_goal": 100,
    "habits_daily_goal": 50,
    "life_weekly_goal": 100,
    "work_weekly_goal": 250,
    "weekend_sat_hours": 8.0,
    "weekend_sun_hours": 4.0,
    "work_week_hours": 25.0,
    "sound_enabled": True,
    "show_weekday_house_chores": False,
    "last_weekend_plan_for": None,
    "last_week_plan_for": None,
}


def get_today_date():
    """Return today's date in Eastern Time."""
    return datetime.now(EST).date()


def get_today_str():
    """Return today's date string (YYYY-MM-DD) in Eastern Time."""
    return get_today_date().isoformat()


def get_now_iso():
    """Return current ISO timestamp in Eastern Time."""
    return datetime.now(EST).isoformat(timespec="seconds")


def _ensure_dirs():
    os.makedirs(BASE_DIR, exist_ok=True)


def _read_json(path, default):
    with _storage_lock:
        if not os.path.exists(path):
            return default() if callable(default) else copy.deepcopy(default)
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default() if callable(default) else copy.deepcopy(default)


def _write_json(path, data):
    with _storage_lock:
        _ensure_dirs()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, path)
            return True
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            raise


def load_tasks():
    """Load all tasks list."""
    data = _read_json(TASKS_FILE, list)
    return data if isinstance(data, list) else []


def save_tasks(tasks):
    """Persist tasks list atomically."""
    if not isinstance(tasks, list):
        raise ValueError("tasks must be a list")
    _write_json(TASKS_FILE, tasks)
    return tasks


def load_projects():
    """Load work projects list."""
    data = _read_json(PROJECTS_FILE, list)
    return data if isinstance(data, list) else []


def save_projects(projects):
    """Persist projects list atomically."""
    if not isinstance(projects, list):
        raise ValueError("projects must be a list")
    _write_json(PROJECTS_FILE, projects)
    return projects


def load_completions():
    """Load daily completion log keyed by YYYY-MM-DD."""
    data = _read_json(COMPLETIONS_FILE, dict)
    return data if isinstance(data, dict) else {}


def save_completions(completions):
    """Persist completions dict atomically."""
    if not isinstance(completions, dict):
        raise ValueError("completions must be a dict")
    _write_json(COMPLETIONS_FILE, completions)
    return completions


def load_settings():
    """Load task manager settings merged with defaults."""
    saved = _read_json(SETTINGS_FILE, dict)
    merged = copy.deepcopy(DEFAULT_SETTINGS)
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k in merged and v is not None:
                merged[k] = v
    return merged


def save_settings(updates):
    """Validate and save settings updates."""
    current = load_settings()
    if not isinstance(updates, dict):
        return current

    for int_key, lo, hi in [
        ("daily_points_goal", 10, 1000),
        ("habits_daily_goal", 5, 500),
        ("life_weekly_goal", 10, 1000),
        ("work_weekly_goal", 10, 2000),
    ]:
        if int_key in updates:
            try:
                current[int_key] = max(lo, min(hi, int(updates[int_key])))
            except (TypeError, ValueError):
                pass

    for float_key, lo, hi in [
        ("weekend_sat_hours", 0.5, 16.0),
        ("weekend_sun_hours", 0.5, 16.0),
        ("work_week_hours", 1.0, 80.0),
    ]:
        if float_key in updates:
            try:
                current[float_key] = round(max(lo, min(hi, float(updates[float_key]))), 1)
            except (TypeError, ValueError):
                pass

    for bool_key in ("sound_enabled", "show_weekday_house_chores"):
        if bool_key in updates:
            current[bool_key] = bool(updates[bool_key])

    for str_key in ("last_weekend_plan_for", "last_week_plan_for"):
        if str_key in updates:
            val = updates[str_key]
            current[str_key] = str(val).strip()[:10] if val else None

    _write_json(SETTINGS_FILE, current)
    return current


def export_backup():
    """Return full JSON snapshot of Task Manager data."""
    return {
        "exported_at": get_now_iso(),
        "settings": load_settings(),
        "projects": load_projects(),
        "tasks": load_tasks(),
        "completions": load_completions(),
    }
