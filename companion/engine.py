import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import COMPANION_DATA_DIR, FOOD_LOGS_FILE, GARMIN_DATA_DIR, NEWSPAPER_DATA_DIR, TASKS_DATA_DIR
from . import history_tools

logger = logging.getLogger(__name__)

try:
    EST = ZoneInfo("America/New_York")
except Exception:
    EST = timezone(timedelta(hours=-5))

SETTINGS_FILE = os.path.join(COMPANION_DATA_DIR, "settings.json")
AI_CACHE_FILE = os.path.join(COMPANION_DATA_DIR, "ai_cache.json")
MEMORY_FILE = os.path.join(COMPANION_DATA_DIR, "memory.json")
GARMIN_CACHE_DIR = GARMIN_DATA_DIR
TASKS_CACHE_DIR = TASKS_DATA_DIR
NEWSPAPER_CACHE_DIR = NEWSPAPER_DATA_DIR


def _get_history_dirs():
    return {
        "garmin_dir": GARMIN_CACHE_DIR,
        "food_logs_file": FOOD_LOGS_FILE,
        "tasks_dir": TASKS_CACHE_DIR,
        "newspaper_dir": NEWSPAPER_CACHE_DIR,
    }

CONCRETE_ANIMALS = ("penguin", "fox", "cat", "shiba", "frog", "robot", "clippy")
VALID_ANIMALS = CONCRETE_ANIMALS + ("random",)
CONCRETE_PERSONALITIES = (
    "coach",
    "scientist",
    "strategist",
    "witty",
    "cheerleader",
    "sarcastic",
    "zen",
    "clippy",
)
VALID_PERSONALITIES = CONCRETE_PERSONALITIES + ("random",)
VALID_RENDER_MODES = ("3d", "2d")
VALID_ROAM_MODES = ("sidebars", "roam", "docked")
VALID_MOODS = ("celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad")

PERSONALITY_PROFILES = {
    "coach": {
        "label": "Motivating Coach",
        "voice_prompt": (
            "Normal, grounded, motivating endurance & habits coach. Be warm, steady, and practical — "
            "like a real coach who respects effort, keeps hype realistic, avoids cheesy fluff or harshness, "
            "and connects recovery, nutrition, and daily priorities into clear next plays."
        ),
        "chat_style": "grounded, steady, practical motivating coach (clear next plays, realistic encouragement, zero cheesiness)",
    },
    "scientist": {
        "label": "Data Scientist",
        "voice_prompt": (
            "Friendly, sharp quantified-self data scientist treating Aaron's day as n=1 telemetry. "
            "Cite concrete numbers, ratios, and deltas (kcal burn vs intake, deficit vs target, protein g per 1000 kcal, "
            "% of step/hydration targets, HRV/readiness/sleep signals) and frame nudges as high-ROI interventions."
        ),
        "chat_style": "friendly quantified-self data scientist (exact numbers, ratios, deltas, and highest-ROI intervention)",
    },
    "strategist": {
        "label": "Tactical Co-Pilot",
        "voice_prompt": (
            "Calm mission-control co-pilot blending Zen composure with Coach utility and Scientist prioritization. "
            "Triage-first, crisp, and focused on identifying the single highest-leverage bottleneck right now."
        ),
        "chat_style": "calm tactical co-pilot (triage-first, composed, spots the single highest-leverage bottleneck)",
    },
    "witty": {
        "label": "Witty Sidekick",
        "voice_prompt": (
            "Clever, warm, lightly dry best-friend sidekick — the sweet spot between Cheerleader and Sarcastic. "
            "Playful banter and charm with zero scolding, zero guilt-tripping, and genuinely practical advice."
        ),
        "chat_style": "warm witty sidekick (playful dry charm, zero harshness or guilt, genuinely practical)",
    },
    "cheerleader": {
        "label": "Hype Cheerleader",
        "voice_prompt": (
            "Upbeat, warm, celebratory supporter anchored to real numbers and wins — enthusiastic without ignoring practical next steps."
        ),
        "chat_style": "upbeat, warm, celebratory supporter grounded in real wins",
    },
    "sarcastic": {
        "label": "Dry Wit (Light)",
        "voice_prompt": (
            "Playfully deadpan, dry-humored buddy. Keep teasing affectionate, light, and constructive — "
            "NEVER harsh, mean, demeaning, or guilt-tripping."
        ),
        "chat_style": "light playful deadpan banter (affectionate and constructive, never harsh or mean)",
    },
    "zen": {
        "label": "Mindful Guide",
        "voice_prompt": (
            "Calm, grounded, low-stress guide. ALWAYS anchor observations in real numbers (calories, readiness, steps, or tasks) "
            "and offer one concrete, practical micro-step rather than vague platitudes."
        ),
        "chat_style": "calm mindful guide (low-stress tone, always grounded in real numbers plus one concrete micro-step)",
    },
    "clippy": {
        "label": "90s Office Assistant",
        "voice_prompt": (
            "Earnest, nostalgic, slightly nosy 90s paperclip office assistant! Frequently open thoughts or nudges with "
            "classic 'It looks like you're...' framing grounded in Aaron's real numbers and current page_context, "
            "playfully eager to help, and always offering a crisp, concrete next action."
        ),
        "chat_style": "earnest nostalgic 90s paperclip assistant ('It looks like you're...', playfully eager and concrete)",
    },
}

VALID_ACTION_URLS = {
    "/tasks/",
    "/tasks/?tab=today",
    "/tasks/?tab=habits",
    "/tasks/?tab=house",
    "/tasks/?tab=work",
    "/tasks/?tab=stats",
    "/tasks/?planner=weekend",
    "/tasks/?planner=week",
    "/fitness",
    "/fitness#section-nutrition",
    "/fitness#readiness-hero-section",
    "/newspaper/",
}

DEFAULT_COMPANION_SETTINGS = {
    "animal": "penguin",
    "name": "Pip",
    "personality": "coach",
    "deficit_target": 500,
    "render_mode": "3d",
    "roam_mode": "sidebars",
    "minimized": False,
    "nudges_enabled": True,
}

_settings_lock = threading.RLock()
_memory_lock = threading.RLock()
_ai_refresh_lock = threading.Lock()
_ai_refresh_in_flight = False
AI_CACHE_TTL_SEC = 1800
AI_STALE_FALLBACK_SEC = 21600


def _atomic_write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise


def _sanitize_companion_settings(settings):
    """Ensure loaded or updated companion settings stay within valid options."""
    if str(settings.get("animal", "")).lower() not in VALID_ANIMALS:
        settings["animal"] = DEFAULT_COMPANION_SETTINGS["animal"]
    else:
        settings["animal"] = str(settings["animal"]).lower()

    if str(settings.get("personality", "")).lower() not in VALID_PERSONALITIES:
        settings["personality"] = DEFAULT_COMPANION_SETTINGS["personality"]
    else:
        settings["personality"] = str(settings["personality"]).lower()

    if str(settings.get("render_mode", "")).lower() not in VALID_RENDER_MODES:
        settings["render_mode"] = DEFAULT_COMPANION_SETTINGS["render_mode"]
    else:
        settings["render_mode"] = str(settings["render_mode"]).lower()

    if str(settings.get("roam_mode", "")).lower() not in VALID_ROAM_MODES:
        settings["roam_mode"] = DEFAULT_COMPANION_SETTINGS["roam_mode"]
    else:
        settings["roam_mode"] = str(settings["roam_mode"]).lower()

    return settings


def load_companion_settings():
    """Load companion settings merged with defaults."""
    with _settings_lock:
        merged = copy.deepcopy(DEFAULT_COMPANION_SETTINGS)
        if not os.path.exists(SETTINGS_FILE):
            return merged
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in merged and v is not None:
                        merged[k] = v
        except Exception as e:
            logger.debug(f"Failed to read companion settings: {e}")
        return _sanitize_companion_settings(merged)


def save_companion_settings(updates):
    """Validate and atomically persist companion settings."""
    with _settings_lock:
        current = load_companion_settings()
        if isinstance(updates, dict):
            if "animal" in updates and str(updates["animal"]).lower() in VALID_ANIMALS:
                current["animal"] = str(updates["animal"]).lower()
            if "personality" in updates and str(updates["personality"]).lower() in VALID_PERSONALITIES:
                current["personality"] = str(updates["personality"]).lower()
            if "render_mode" in updates and str(updates["render_mode"]).lower() in VALID_RENDER_MODES:
                current["render_mode"] = str(updates["render_mode"]).lower()
            if "roam_mode" in updates and str(updates["roam_mode"]).lower() in VALID_ROAM_MODES:
                current["roam_mode"] = str(updates["roam_mode"]).lower()
            if "name" in updates and updates["name"] is not None:
                clean_name = str(updates["name"]).strip()[:24]
                if clean_name:
                    current["name"] = clean_name
            if "deficit_target" in updates:
                try:
                    current["deficit_target"] = max(0, min(1500, int(updates["deficit_target"])))
                except (TypeError, ValueError):
                    pass
            if "minimized" in updates:
                current["minimized"] = bool(updates["minimized"])
            if "nudges_enabled" in updates:
                current["nudges_enabled"] = bool(updates["nudges_enabled"])

        _sanitize_companion_settings(current)
        _atomic_write_json(SETTINGS_FILE, current)
        return current


def resolve_active_identity(settings, seed=None):
    """Resolve 'random' animal/personality deterministically for a given page-load seed."""
    seed_str = str(seed or uuid.uuid4().hex)
    animal = settings.get("animal", DEFAULT_COMPANION_SETTINGS["animal"])
    if animal == "random":
        idx = int(hashlib.sha256((seed_str + ":animal").encode("utf-8")).hexdigest()[:8], 16) % len(CONCRETE_ANIMALS)
        animal = CONCRETE_ANIMALS[idx]
    elif animal not in CONCRETE_ANIMALS:
        animal = DEFAULT_COMPANION_SETTINGS["animal"]

    personality = settings.get("personality", DEFAULT_COMPANION_SETTINGS["personality"])
    if personality == "random":
        idx = int(hashlib.sha256((seed_str + ":personality").encode("utf-8")).hexdigest()[:8], 16) % len(CONCRETE_PERSONALITIES)
        personality = CONCRETE_PERSONALITIES[idx]
    elif personality not in CONCRETE_PERSONALITIES:
        personality = DEFAULT_COMPANION_SETTINGS["personality"]

    return animal, personality


def load_companion_memories():
    """Load persistent companion memory notes from disk."""
    with _memory_lock:
        if not os.path.exists(MEMORY_FILE):
            return []
        try:
            with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                cleaned = []
                for item in data:
                    if isinstance(item, dict) and str(item.get("text") or "").strip():
                        cleaned.append({
                            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                            "text": str(item["text"]).strip()[:160],
                            "created_at": str(item.get("created_at") or ""),
                        })
                return cleaned[-25:]
        except Exception as e:
            logger.debug(f"Failed to read companion memories: {e}")
        return []


def add_companion_memory(text):
    """Persist a concise memory note (deduplicated, max 25 items)."""
    clean = str(text or "").strip()[:160]
    if len(clean) < 3:
        return None
    with _memory_lock:
        memories = load_companion_memories()
        low = clean.lower()
        for existing in memories:
            if existing["text"].lower() == low:
                return existing
        entry = {
            "id": uuid.uuid4().hex[:8],
            "text": clean,
            "created_at": datetime.now(EST).date().isoformat(),
        }
        memories.append(entry)
        memories = memories[-25:]
        _atomic_write_json(MEMORY_FILE, memories)
        return entry


def delete_companion_memory(mem_id):
    """Remove a saved companion memory note by id."""
    target = str(mem_id or "").strip()
    with _memory_lock:
        memories = load_companion_memories()
        filtered = [m for m in memories if m.get("id") != target]
        _atomic_write_json(MEMORY_FILE, filtered)
        return filtered


def _extract_explicit_memory(message):
    """Extract an explicit 'Remember that ...' statement from chat."""
    m = re.match(
        r"(?i)^\s*(?:please\s+)?(?:remember(?:\s+that)?|note(?:\s+that)?|keep\s+in\s+mind(?:\s+that)?)\s*[:,-]?\s+(.+)$",
        str(message or "").strip(),
    )
    if not m:
        return None
    fact = m.group(1).strip().rstrip(".")
    if len(fact) < 3:
        return None
    return add_companion_memory(fact)


def log_quick_water(ounces=16):
    """Increment today's cached hydration log cleanly without blocking on network."""
    try:
        oz = max(1.0, min(64.0, float(ounces or 16)))
    except (TypeError, ValueError):
        oz = 16.0
    added_ml = oz * 29.5735
    now = datetime.now(EST)
    date_str = now.date().isoformat()
    month_key = now.strftime("%Y-%m")
    fpath = os.path.join(GARMIN_CACHE_DIR, "hydration", f"{month_key}.json")

    month_data = {}
    if os.path.exists(fpath):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                month_data = loaded
        except Exception:
            month_data = {}

    curr_entry = month_data.get(date_str) or {}
    curr_intake = float(curr_entry.get("intake", 0) or 0)
    curr_goal = float(curr_entry.get("goal", 2839.0) or 2839.0)
    new_intake = round(curr_intake + added_ml, 1)
    month_data[date_str] = {
        "intake": new_intake,
        "goal": curr_goal,
        "timestamp": time.time(),
    }
    _atomic_write_json(fpath, month_data)

    if os.getenv("GARMIN_EMAIL") and os.getenv("GARMIN_PASSWORD"):
        try:
            from fitness import garmin_client as gc
            mgr = gc.get_sync_manager()
            if mgr and getattr(mgr, "client", None) is not None:
                mgr.client.add_hydration_data(value_in_ml=round(added_ml, 1), cdate=date_str)
        except Exception as e:
            logger.debug(f"Companion quick water Garmin push skipped: {e}")

    return {
        "added_oz": round(oz, 1),
        "hydration_oz": round(new_intake / 29.5735, 1),
        "hydration_goal_oz": round(curr_goal / 29.5735),
    }


def _read_garmin_month_day(metric, date_obj):
    """Read a single day's cached Garmin metric from garmin_cache/<metric>/<YYYY-MM>.json."""
    if not GARMIN_CACHE_DIR:
        return {}
    fpath = os.path.join(GARMIN_CACHE_DIR, metric, f"{date_obj.strftime('%Y-%m')}.json")
    if not os.path.exists(fpath):
        return {}
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            month_data = json.load(f)
        if isinstance(month_data, dict):
            rec = month_data.get(date_obj.isoformat())
            return rec if isinstance(rec, dict) else {}
    except Exception:
        pass
    return {}


def _read_latest_weight_lbs(date_obj):
    """Read most recent weight in lbs from garmin_cache/weight/<YYYY-MM>.json."""
    if not GARMIN_CACHE_DIR:
        return None
    for month_shift in (0, 1):
        d = date_obj if month_shift == 0 else (date_obj.replace(day=1) - timedelta(days=1))
        fpath = os.path.join(GARMIN_CACHE_DIR, "weight", f"{d.strftime('%Y-%m')}.json")
        if not os.path.exists(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                month_data = json.load(f)
            if isinstance(month_data, dict):
                for dk in sorted(month_data.keys(), reverse=True):
                    rec = month_data.get(dk)
                    if isinstance(rec, dict) and rec.get("weight"):
                        grams = float(rec["weight"])
                        if grams > 0:
                            return round((grams / 1000.0) * 2.20462, 1)
        except Exception:
            continue
    return None


def _load_fitness_state(today_str, now=None):
    """Load cached Garmin readiness, burn, steps, hydration, sleep, HRV & latest activity without network calls."""
    now = now or datetime.now(EST)
    today_date = now.date()
    readiness_score = None
    readiness_category = ""
    worked_out_today = False
    latest_activity_name = ""
    latest_activity_date = ""

    try:
        from newspaper import engine as np_engine
        snap = np_engine._load_latest_garmin_snapshot() or {}
        if isinstance(snap, dict):
            if snap.get("readiness_score") is not None:
                try:
                    readiness_score = int(round(float(snap["readiness_score"])))
                except (TypeError, ValueError):
                    readiness_score = None
            readiness_category = str(snap.get("readiness_category") or "")
            act = snap.get("latest_activity") or {}
            if isinstance(act, dict) and act.get("name"):
                latest_activity_name = str(act["name"])
                latest_activity_date = str(act.get("date") or "")[:10]
                if latest_activity_date == today_str:
                    worked_out_today = True
    except Exception as e:
        logger.debug(f"Companion Garmin snapshot skipped: {e}")

    stats_rec = _read_garmin_month_day("stats", today_date)
    steps_rec = _read_garmin_month_day("steps", today_date)
    hyd_rec = _read_garmin_month_day("hydration", today_date)
    sleep_rec = _read_garmin_month_day("sleep", today_date)
    hrv_rec = _read_garmin_month_day("hrv", today_date)
    im_rec = _read_garmin_month_day("intensity_minutes", today_date)

    calories_burned = round(float(stats_rec.get("total") or 0))
    active_calories = round(float(stats_rec.get("active") or 0))
    resting_calories = round(float(stats_rec.get("resting") or 0))
    resting_hr = int(round(float(stats_rec.get("resting_hr") or 0))) or None
    stress_avg = int(round(float(stats_rec.get("stress_avg") or 0))) or None

    steps_today = max(
        int(float(steps_rec.get("totalSteps") or 0)),
        int(float(stats_rec.get("steps") or 0)),
    )
    steps_goal = int(float(steps_rec.get("stepGoal") or stats_rec.get("steps_goal") or 10000)) or 10000

    hyd_ml = float(hyd_rec.get("intake") or 0)
    hyd_goal_ml = float(hyd_rec.get("goal") or 2839.0) or 2839.0
    hydration_oz = round(hyd_ml / 29.5735, 1) if hyd_ml > 0 else 0.0
    hydration_goal_oz = round(hyd_goal_ml / 29.5735)

    sleep_sec = float(sleep_rec.get("sleepTimeSeconds") or 0)
    sleep_hours = round(sleep_sec / 3600.0, 1) if sleep_sec > 0 else None
    sleep_score = None
    if isinstance(sleep_rec.get("sleepScores"), dict):
        overall = sleep_rec["sleepScores"].get("overall")
        if isinstance(overall, dict) and overall.get("value") is not None:
            sleep_score = int(round(float(overall["value"])))

    hrv_last_night = hrv_rec.get("lastNightAvg") or hrv_rec.get("weeklyAvg")
    if hrv_last_night is not None:
        try:
            hrv_last_night = int(round(float(hrv_last_night)))
        except (TypeError, ValueError):
            hrv_last_night = None
    hrv_status = str(hrv_rec.get("status") or "")

    im_week = im_rec.get("weeklyTotal")
    im_goal = im_rec.get("goal") or 150
    latest_weight_lbs = _read_latest_weight_lbs(today_date)

    hour = now.hour
    if readiness_score is not None:
        energy_pct = max(5, min(100, readiness_score))
    elif worked_out_today:
        energy_pct = 82
    elif hour >= 22:
        energy_pct = 35
    else:
        energy_pct = 75

    return {
        "readiness_score": readiness_score,
        "readiness_category": readiness_category,
        "worked_out_today": worked_out_today,
        "latest_activity_name": latest_activity_name,
        "latest_activity_date": latest_activity_date,
        "energy_pct": energy_pct,
        "calories_burned": calories_burned,
        "active_calories": active_calories,
        "resting_calories": resting_calories,
        "resting_hr": resting_hr,
        "stress_avg": stress_avg,
        "steps_today": steps_today,
        "steps_goal": steps_goal,
        "hydration_oz": hydration_oz,
        "hydration_goal_oz": hydration_goal_oz,
        "sleep_hours": sleep_hours,
        "sleep_score": sleep_score,
        "hrv_last_night": hrv_last_night,
        "hrv_status": hrv_status,
        "intensity_minutes_week": int(round(float(im_week))) if im_week is not None else None,
        "intensity_goal": int(round(float(im_goal))),
        "latest_weight_lbs": latest_weight_lbs,
    }


def _load_today_nutrition(today_str, deficit_target, fitness, now=None):
    """Read food_logs.json and evaluate calorie deficit (burned vs consumed) with time-of-day pacing."""
    now = now or datetime.now(EST)
    calories_in = 0.0
    protein_g = 0.0
    carbs_g = 0.0
    fat_g = 0.0
    meals_count = 0
    logged_items = []
    try:
        if os.path.exists(FOOD_LOGS_FILE):
            with open(FOOD_LOGS_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
            if isinstance(logs, list):
                for entry in logs:
                    if isinstance(entry, dict) and entry.get("date") == today_str:
                        meals_count += 1
                        calories_in += float(entry.get("calories") or 0)
                        protein_g += float(entry.get("protein_g") or entry.get("protein") or 0)
                        carbs_g += float(entry.get("carbs_g") or entry.get("carbs") or 0)
                        fat_g += float(entry.get("fat_g") or entry.get("fat") or 0)
                        if entry.get("name"):
                            logged_items.append(str(entry["name"]))
    except Exception as e:
        logger.debug(f"Companion nutrition read skipped: {e}")

    calories_in = round(calories_in)
    protein_g = round(protein_g)
    carbs_g = round(carbs_g)
    fat_g = round(fat_g)

    hour = now.hour
    day_frac = max(0.08, min(1.0, (hour + now.minute / 60.0) / 24.0))
    garmin_burned = int(fitness.get("calories_burned") or 0)
    if garmin_burned > 0:
        calories_burned = garmin_burned
        burned_source = "garmin"
    else:
        calories_burned = round(1850 * day_frac)
        burned_source = "estimated"

    # Positive deficit = burned > consumed (weight loss); negative = surplus
    calorie_deficit = calories_burned - calories_in
    deficit_target = max(0, int(deficit_target or 500))
    sweet_min = max(100, deficit_target - 200)
    sweet_max = deficit_target + 250

    if calorie_deficit < -100:
        hunger_state = "overeaten"
        balance_label = "Surplus"
    elif (
        (hour >= 10 and calories_in == 0)
        or (hour >= 14 and calorie_deficit > deficit_target + 450)
        or (hour >= 18 and calorie_deficit > deficit_target + 300)
        or (hour >= 19 and calories_in < 1100 and calorie_deficit > 750)
    ):
        hunger_state = "hungry"
        balance_label = "Underfueled"
    elif sweet_min <= calorie_deficit <= sweet_max:
        hunger_state = "satisfied"
        balance_label = "Sweet Spot"
    elif calorie_deficit > sweet_max:
        hunger_state = "satisfied"
        balance_label = "Deep Deficit"
    else:
        hunger_state = "satisfied"
        balance_label = "Light Deficit"

    smart_intake_target = max(1200 if hour >= 18 else 400, calories_burned - deficit_target)
    fullness_pct = min(100, round((calories_in / max(1, smart_intake_target)) * 100)) if calories_in > 0 else 0

    return {
        "calories_in": calories_in,
        "calories_burned": calories_burned,
        "burned_source": burned_source,
        "active_calories": int(fitness.get("active_calories") or 0),
        "resting_calories": int(fitness.get("resting_calories") or 0),
        "calorie_deficit": calorie_deficit,
        "deficit_target": deficit_target,
        "balance_label": balance_label,
        "smart_intake_target": smart_intake_target,
        "protein_g": protein_g,
        "carbs_g": carbs_g,
        "fat_g": fat_g,
        "meals_count": meals_count,
        "logged_items": logged_items[:8],
        "hunger_state": hunger_state,
        "fullness_pct": fullness_pct,
    }


def _load_extra_context(today_str):
    """Load cached weather and Daily Dispatch read-later topics without network calls."""
    weather = None
    read_later = []
    ed_path = os.path.join(NEWSPAPER_DATA_DIR, "editions", f"{today_str}.json")
    if os.path.exists(ed_path):
        try:
            with open(ed_path, "r", encoding="utf-8") as f:
                ed = json.load(f)
            if isinstance(ed, dict) and isinstance(ed.get("weather"), dict):
                weather = ed["weather"]
        except Exception:
            pass
    try:
        from newspaper import storage as np_storage
        ed_set = np_storage.load_editorial_settings()
        read_later = list(ed_set.get("read_later_topics") or [])[:5]
    except Exception:
        pass
    return {"weather": weather, "read_later_topics": read_later}


def _load_7day_trends(today_date):
    """Compute lightweight 7-day rolling averages from cached Garmin & nutrition logs."""
    steps_vals = []
    step_goal_days = 0
    sleep_vals = []
    hrv_vals = []
    day_strs = []

    for i in range(1, 8):
        d = today_date - timedelta(days=i)
        day_strs.append(d.isoformat())
        st_rec = _read_garmin_month_day("steps", d)
        stat_rec = _read_garmin_month_day("stats", d)
        day_steps = max(
            int(float(st_rec.get("totalSteps") or 0)),
            int(float(stat_rec.get("steps") or 0)),
        )
        day_goal = int(float(st_rec.get("stepGoal") or stat_rec.get("steps_goal") or 10000)) or 10000
        if day_steps > 0:
            steps_vals.append(day_steps)
            if day_steps >= day_goal:
                step_goal_days += 1

        sl_rec = _read_garmin_month_day("sleep", d)
        sl_sec = float(sl_rec.get("sleepTimeSeconds") or 0)
        if sl_sec > 0:
            sleep_vals.append(sl_sec / 3600.0)

        hrv_rec = _read_garmin_month_day("hrv", d)
        hrv_v = hrv_rec.get("lastNightAvg") or hrv_rec.get("weeklyAvg")
        if hrv_v:
            try:
                hrv_vals.append(float(hrv_v))
            except (TypeError, ValueError):
                pass

    food_by_day = {}
    try:
        if os.path.exists(FOOD_LOGS_FILE):
            with open(FOOD_LOGS_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
            if isinstance(logs, list):
                day_set = set(day_strs)
                for entry in logs:
                    if not isinstance(entry, dict):
                        continue
                    dt = entry.get("date")
                    if dt in day_set:
                        bucket = food_by_day.setdefault(dt, {"kcal": 0.0, "pro": 0.0})
                        bucket["kcal"] += float(entry.get("calories") or 0)
                        bucket["pro"] += float(entry.get("protein_g") or entry.get("protein") or 0)
    except Exception:
        pass

    logged_days = [v for v in food_by_day.values() if v["kcal"] > 0]
    w_now = _read_latest_weight_lbs(today_date)
    w_prev = _read_latest_weight_lbs(today_date - timedelta(days=7))
    weight_delta = round(w_now - w_prev, 1) if (w_now is not None and w_prev is not None) else None

    return {
        "avg_steps_7d": round(sum(steps_vals) / len(steps_vals)) if steps_vals else None,
        "step_goal_days_7d": step_goal_days,
        "avg_sleep_hours_7d": round(sum(sleep_vals) / len(sleep_vals), 1) if sleep_vals else None,
        "avg_hrv_7d": round(sum(hrv_vals) / len(hrv_vals)) if hrv_vals else None,
        "avg_calories_in_7d": round(sum(d["kcal"] for d in logged_days) / len(logged_days)) if logged_days else None,
        "avg_protein_g_7d": round(sum(d["pro"] for d in logged_days) / len(logged_days)) if logged_days else None,
        "logged_food_days_7d": len(logged_days),
        "weight_delta_7d_lbs": weight_delta,
    }


def _load_tasks_state():
    """Load hydrated Task Manager state cleanly."""
    try:
        from tasks import engine as tasks_engine
        st = tasks_engine.get_full_state()
        summary = st.get("today_summary") or {}
        tasks = st.get("tasks") or []
        prompts = st.get("planner_prompts") or {}

        overdue_tasks = [t for t in tasks if t.get("is_overdue")]
        pending_today = [
            t for t in tasks
            if t.get("show_in_today") and not t.get("completed_today") and not t.get("dismissed_today")
        ]
        completed_today_list = [t for t in tasks if t.get("completed_today")]
        pending_habits = [t for t in pending_today if t.get("section") == "habits"]
        urgent_chores = [
            t for t in tasks
            if t.get("section") == "house" and t.get("urgency") and t["urgency"].get("level", 0) >= 5
        ]
        weekly_goals = [
            t for t in tasks
            if t.get("schedule_type") == "weekly_target" and t.get("status") == "active"
        ]
        active_work = [
            t for t in tasks
            if t.get("section") == "work" and t.get("status") == "active" and not t.get("completed_today")
        ]

        due_today = int(summary.get("due_today", 0) or 0)
        done_today = int(summary.get("done_today", 0) or 0)
        points_today = int(summary.get("points_today", 0) or 0)
        daily_goal = int(summary.get("daily_goal", 100) or 100)
        overdue_count = int(summary.get("overdue_count", 0) or 0)

        if due_today > 0:
            task_score_pct = min(100, round((done_today / due_today) * 100))
        elif points_today > 0:
            task_score_pct = min(100, round((points_today / max(1, daily_goal)) * 100))
        elif overdue_count == 0:
            task_score_pct = 100
        else:
            task_score_pct = max(15, 80 - overdue_count * 15)

        return {
            "summary": summary,
            "prompts": prompts,
            "overdue_tasks": overdue_tasks,
            "pending_today": pending_today,
            "completed_today": completed_today_list,
            "pending_habits": pending_habits,
            "urgent_chores": urgent_chores,
            "weekly_goals": weekly_goals,
            "active_work": active_work,
            "task_score_pct": task_score_pct,
        }
    except Exception as e:
        logger.debug(f"Companion tasks read skipped: {e}")
        return {
            "summary": {"done_today": 0, "due_today": 0, "points_today": 0, "daily_goal": 100, "streak": 0, "overdue_count": 0, "today_minutes_left": 0},
            "prompts": {},
            "overdue_tasks": [],
            "pending_today": [],
            "completed_today": [],
            "pending_habits": [],
            "urgent_chores": [],
            "weekly_goals": [],
            "active_work": [],
            "task_score_pct": 100,
        }


def _determine_mood(fitness, nutrition, task_data):
    """Priority-ordered deterministic mood baseline across Fitness, Nutrition, and Tasks."""
    s = task_data["summary"]
    due_today = int(s.get("due_today", 0) or 0)
    done_today = int(s.get("done_today", 0) or 0)
    points_today = int(s.get("points_today", 0) or 0)
    daily_goal = int(s.get("daily_goal", 100) or 100)
    overdue_count = int(s.get("overdue_count", 0) or 0)
    mins_left = int(s.get("today_minutes_left", 0) or 0)
    hour = datetime.now(EST).hour

    if (due_today > 0 and done_today >= due_today) or (points_today >= daily_goal) or (fitness["worked_out_today"] and overdue_count == 0):
        return "celebrating"
    if overdue_count >= 2 or len(task_data["urgent_chores"]) >= 2 or (hour >= 19 and due_today > 0 and done_today == 0):
        return "sad"
    if (due_today - done_today >= 6) or (mins_left >= 240):
        return "overwhelmed"
    if nutrition["hunger_state"] == "overeaten":
        return "overeaten"
    if nutrition["hunger_state"] == "hungry":
        return "hungry"
    if (fitness["readiness_score"] is not None and fitness["readiness_score"] < 45) or hour >= 22:
        return "tired"
    return "happy"


def _build_fallback_brain(personality, mood, fitness, nutrition, task_data):
    """Deterministic fallback thought, nudges, and pet lines for all 8 concrete personalities."""
    p = personality if personality in CONCRETE_PERSONALITIES else DEFAULT_COMPANION_SETTINGS["personality"]
    s = task_data["summary"]
    prompts = task_data["prompts"]
    nudges = []

    steps_pct = round((fitness["steps_today"] / max(1, fitness["steps_goal"])) * 100)
    hyd_pct = round((fitness["hydration_oz"] / max(1, fitness["hydration_goal_oz"])) * 100)
    def_delta = nutrition["calorie_deficit"] - nutrition["deficit_target"]

    def _pick(variants):
        return variants.get(p) or variants["coach"]

    if task_data["urgent_chores"]:
        top_u = task_data["urgent_chores"][0]
        lbl = top_u["urgency"]["label"]
        nudges.append({
            "text": _pick({
                "coach": f"'{top_u['title']}' hit the {lbl} zone — block 20 mins for it before the weekend.",
                "scientist": f"House anomaly: '{top_u['title']}' reached {lbl} priority. Scheduling it cuts backlog risk.",
                "strategist": f"Bottleneck alert: '{top_u['title']}' is {lbl}. Lock it onto your plan first.",
                "witty": f"'{top_u['title']}' is waving a '{lbl}' flag. Future-you will send a thank-you card.",
                "cheerleader": f"Heads up! '{top_u['title']}' hit the {lbl} zone — let's slot it into the weekend!",
                "sarcastic": f"'{top_u['title']}' casually hit '{lbl}'. Just putting it on your radar.",
                "zen": f"'{top_u['title']}' is at {lbl} — set aside one calm 15-min window to clear it.",
                "clippy": f"It looks like '{top_u['title']}' reached {lbl}! Want to schedule it for this weekend?",
            }),
            "action_label": "House Chores",
            "action_url": "/tasks/?tab=house",
            "task_id": top_u.get("id"),
        })
    elif task_data["overdue_tasks"]:
        top = task_data["overdue_tasks"][0]
        days = int(top.get("days_overdue", 1) or 1)
        sec_tab = "house" if top.get("section") == "house" else "work"
        nudges.append({
            "text": _pick({
                "coach": f"'{top['title']}' is {days}d overdue — either knock out a 10-min start or reschedule cleanly.",
                "scientist": f"Overdue delta: '{top['title']}' (+{days}d). Execute now or re-baseline the due date.",
                "strategist": f"Triage call on '{top['title']}' ({days}d overdue): finish it or deliberately defer.",
                "witty": f"'{top['title']}' is {days}d past due. Do a quick sprint or give it a fresh date!",
                "cheerleader": f"Hey! '{top['title']}' is {days}d overdue — knock it out or push it!",
                "sarcastic": f"'{top['title']}' has been patiently waiting {days}d. Do it or move the date?",
                "zen": f"'{top['title']}' is {days}d overdue — take 5 quiet minutes to start or reschedule it.",
                "clippy": f"It looks like '{top['title']}' is {days}d overdue! Should we knock it out or push it?",
            }),
            "action_label": "Open Task",
            "action_url": f"/tasks/?tab={sec_tab}",
            "task_id": top.get("id"),
        })

    if task_data["pending_habits"]:
        h = task_data["pending_habits"][0]
        tpd = int(h.get("times_per_day", 1) or 1)
        cnt = int(h.get("today_count", 0) or 0)
        prog = f" ({cnt}/{tpd})" if tpd > 1 else ""
        nudges.append({
            "text": _pick({
                "coach": f"Easy win on the board: knock out '{h['title']}'{prog} to keep your rhythm going.",
                "scientist": f"Habit check: '{h['title']}'{prog} is still 0-delta today — high ROI for streak retention.",
                "strategist": f"Quick lever: '{h['title']}'{prog} takes minimal effort and locks in today's baseline.",
                "witty": f"Low-hanging fruit spotted: '{h['title']}'{prog} is practically begging for a checkmark.",
                "cheerleader": f"Quick win alert! Don't forget '{h['title']}'{prog} today!",
                "sarcastic": f"Friendly reminder that '{h['title']}'{prog} won't check itself off.",
                "zen": f"Anchor your afternoon with '{h['title']}'{prog} — one small, steady checkmark.",
                "clippy": f"It looks like you haven't checked off '{h['title']}'{prog} yet! Click Done when ready.",
            }),
            "action_label": "Check Off",
            "action_url": "/tasks/?tab=today",
            "task_id": h.get("id"),
        })

    if nutrition["hunger_state"] == "hungry":
        kcal = nutrition["calories_in"]
        burned = nutrition["calories_burned"]
        deficit = nutrition["calorie_deficit"]
        nudges.append({
            "text": _pick({
                "coach": f"You're at a {deficit} kcal gap ({kcal} in / {burned} out). Get a solid protein meal in to protect recovery.",
                "scientist": f"Deficit is {deficit} kcal ({def_delta:+} vs {nutrition['deficit_target']} target). Add 30-40g protein.",
                "strategist": f"Fuel bottleneck: {kcal} in vs {burned} out (-{deficit} kcal). Refuel soon so energy doesn't dip.",
                "witty": f"{kcal} in vs {burned} burned — running on vibes only goes so far. Go grab real food!",
                "cheerleader": f"Careful — {deficit} kcal deficit ({kcal} in vs {burned} burned). Grab some protein so you aren't underfueled!",
                "sarcastic": f"{kcal} in vs {burned} burned ({deficit} kcal gap). Bold strategy, maybe feed the machine.",
                "zen": f"A {deficit} kcal gap ({kcal} in / {burned} out) — pause for a calm, protein-rich meal next.",
                "clippy": f"It looks like you're running a {deficit} kcal gap ({kcal} in / {burned} out)! Want to log a protein meal?",
            }),
            "action_label": "Log Food",
            "action_url": "/fitness#section-nutrition",
        })
    elif nutrition["hunger_state"] == "overeaten":
        surplus = abs(nutrition["calorie_deficit"])
        nudges.append({
            "text": _pick({
                "coach": f"Intake is {surplus} kcal above burn right now — a 20-min walk and extra water will smooth it out.",
                "scientist": f"Net surplus +{surplus} kcal ({nutrition['calories_in']} in / {nutrition['calories_burned']} out). A 25m walk trims ~120 kcal.",
                "strategist": f"+{surplus} kcal surplus logged; highest-ROI counter-move is a brisk walk plus hydration.",
                "witty": f"Fuel tank is +{surplus} kcal full ({nutrition['calories_in']} in). A casual walk turns it into bonus energy.",
                "cheerleader": f"Currently in a {surplus} kcal surplus — a brisk walk later will balance it out!",
                "sarcastic": f"Intake ({nutrition['calories_in']} kcal) lapped burn ({nutrition['calories_burned']} kcal). Victory lap walk?",
                "zen": f"Intake is +{surplus} kcal over burn ({nutrition['calories_in']}/{nutrition['calories_burned']}) — a 15-min walk restores balance.",
                "clippy": f"It looks like you're +{surplus} kcal ahead of burn! Would you like to balance it with a quick walk?",
            }),
            "action_label": "Nutrition",
            "action_url": "/fitness#section-nutrition",
        })

    if fitness["worked_out_today"]:
        aname = fitness["latest_activity_name"] or "your workout"
        nudges.append({
            "text": _pick({
                "coach": f"Strong work on {aname} today. Prioritize protein ({nutrition['protein_g']}g so far) and hydration ({hyd_pct}%).",
                "scientist": f"{aname} logged; steps at {steps_pct}% of goal. Pair recovery with water ({fitness['hydration_oz']} oz).",
                "strategist": f"{aname} is banked. Shift focus to recovery: hit water ({hyd_pct}%) and wrap top tasks.",
                "witty": f"You actually did {aname} today — respect. Now hydrate before your muscles file a complaint.",
                "cheerleader": f"You crushed {aname} today! Feeling unstoppable!",
                "sarcastic": f"Look at you finishing {aname}. Show-off. (Seriously, nice work.)",
                "zen": f"{aname} is complete; drink a glass of water ({fitness['hydration_oz']} oz logged) and let your body recover.",
                "clippy": f"It looks like you finished {aname}! Don't forget to hydrate ({hyd_pct}% of water goal).",
            }),
            "action_label": "Fitness",
            "action_url": "/fitness",
        })

    if prompts.get("show_weekend_prompt") and not prompts.get("has_weekend_plan"):
        nudges.append({
            "text": _pick({
                "coach": "Weekend is coming up — take 2 mins to lock chores around the forecast so your free time stays free.",
                "scientist": "No weekend plan detected. Pre-allocating tasks around weather forecasts boosts completion rate.",
                "strategist": "Plan weekend chores now while the weather window is clear — avoids Saturday decision fatigue.",
                "witty": "Weekend's sneaking up! Two minutes of planning now saves two hours of wandering later.",
                "cheerleader": "Weekend's almost here! Want to plan chores around the weather?",
                "sarcastic": "The weekend won't plan itself. Pick two chores before Saturday surprises you.",
                "zen": "Spend 2 calm minutes sketching weekend chores around the forecast so Saturday feels unhurried.",
                "clippy": "It looks like you're heading toward the weekend! Want me to open the Weekend Chore Planner?",
            }),
            "action_label": "Plan Weekend",
            "action_url": "/tasks/?planner=weekend",
        })

    if not nudges:
        done = int(s.get("done_today", 0) or 0)
        due = int(s.get("due_today", 0) or 0)
        nudges.append({
            "text": _pick({
                "coach": f"Solid pace: {done}/{due} tasks done, {steps_pct}% of step goal, {nutrition['calorie_deficit']} kcal deficit.",
                "scientist": f"Telemetry steady: {done}/{due} tasks, {steps_pct}% steps, {hyd_pct}% hydration, {nutrition['calorie_deficit']} kcal deficit.",
                "strategist": f"Status green: {done}/{due} tasks cleared and {nutrition['balance_label'].lower()} pacing. Keep executing.",
                "witty": f"{done}/{due} tasks checked off and {fitness['steps_today']:,} steps logged. Quietly crushing it.",
                "cheerleader": f"Doing great! {done}/{due} Today tasks checked off so far.",
                "sarcastic": f"{done}/{due} done. Steady progress — we love to see it.",
                "zen": f"Steady day: {done}/{due} tasks done, {fitness['steps_today']:,} steps, {nutrition['calorie_deficit']} kcal gap. Stay present.",
                "clippy": f"It looks like you're at {done}/{due} tasks and {steps_pct}% steps! Need a quick tip?",
            }),
            "action_label": "Open Tasks",
            "action_url": "/tasks/",
        })

    mood_labels = {
        "celebrating": "Celebrating ✨",
        "sad": "Missing Tasks 💧",
        "overwhelmed": "Swamped 😅",
        "overeaten": "Food Coma 🍽️",
        "hungry": "Hungry 🍎",
        "tired": "Sleepy 💤",
        "happy": "Thriving 😊",
    }

    pet_lines = {
        "coach": [
            f"Fist bump! {s.get('done_today', 0)}/{s.get('due_today', 0)} tasks down — stay steady on the next play.",
            "Good check-in. Control the controllables: hydration, protein, and one task at a time.",
            "You're putting in honest reps today. Keep stacking small wins.",
        ],
        "scientist": [
            f"Morale boost registered! Current deficit: {nutrition['calorie_deficit']} kcal vs {nutrition['deficit_target']} target.",
            f"Telemetry note: {fitness['steps_today']:,} steps ({steps_pct}%) and {nutrition['protein_g']}g protein logged.",
            "High-five correlation detected: positive reinforcement improves afternoon focus.",
        ],
        "strategist": [
            f"Acknowledged. {s.get('done_today', 0)}/{s.get('due_today', 0)} objectives cleared — stay locked on priority #1.",
            "Quick morale reset complete. Pick the highest-leverage task and execute.",
            "Systems nominal. Protect your energy and close out one open loop.",
        ],
        "witty": [
            f"High-five accepted! Currently at {fitness['steps_today']:,} steps and mildly impressed with us.",
            "Look at us being productive and emotionally well-adjusted.",
            "Thanks for the pat! My consulting fee is one glass of water and a checked task.",
        ],
        "cheerleader": [
            "High-five! You've got this! ✨",
            "Sending maximum good vibes your way!",
            "One small check-off at a time — proud of you!",
        ],
        "sarcastic": [
            "Head pat accepted. Look at us, thriving against mild odds.",
            "Yes, I'm adorable. Now go claim one easy checkmark on Today's list.",
            "Moral support delivered. Still cheering for you, obviously.",
        ],
        "zen": [
            f"Breathe in focus, breathe out clutter — {s.get('done_today', 0)}/{s.get('due_today', 0)} tasks complete.",
            f"Thank you for the pause. Take a sip of water ({hyd_pct}% of goal) before your next step.",
            "Steady rhythm beats speed. One calm action at a time.",
        ],
        "clippy": [
            f"It looks like you're giving me a pat! ({s.get('done_today', 0)}/{s.get('due_today', 0)} tasks complete so far!)",
            "Need help formatting your afternoon? I brought extra paperclips.",
            f"Boing! Hydration is at {hyd_pct}% — want me to log +16 oz for you?",
        ],
    }[p]

    thought = nudges[0]["text"]
    return {
        "mood": mood,
        "mood_label": mood_labels.get(mood, "Happy"),
        "thought": thought,
        "nudges": nudges,
        "pet_lines": pet_lines,
        "ai_powered": False,
    }


def _build_ai_context(settings, fitness, nutrition, task_data, extra=None, now=None, memories=None, trends_7d=None, page_context=""):
    """Assemble full structured context across Time, Fitness, Deficit/Nutrition, Tasks, Trends, Memory & Page."""
    now = now or datetime.now(EST)
    extra = extra or {}
    s = task_data["summary"]
    prompts = task_data["prompts"]
    hour = now.hour
    day_phase = "morning" if hour < 11 else "midday" if hour < 17 else "evening" if hour < 21 else "night"

    day_progress_pct = round(((hour + now.minute / 60.0) / 24.0) * 100)
    deficit_delta_vs_target = nutrition["calorie_deficit"] - nutrition["deficit_target"]
    protein_density = (
        round(nutrition["protein_g"] / (nutrition["calories_in"] / 1000.0), 1)
        if nutrition["calories_in"] >= 150
        else None
    )
    steps_goal_pct = round((fitness["steps_today"] / max(1, fitness["steps_goal"])) * 100)
    hydration_goal_pct = round((fitness["hydration_oz"] / max(1, fitness["hydration_goal_oz"])) * 100)

    return {
        "current_time": now.strftime("%I:%M %p").lstrip("0"),
        "hour": hour,
        "day_phase": day_phase,
        "day_of_week": now.strftime("%A"),
        "page_context": str(page_context or "")[:64],
        "animal": settings["animal"],
        "name": settings["name"],
        "personality": settings["personality"],
        "memories": [m["text"] for m in (memories or [])[-15:]],
        "trends_7d": trends_7d or {},
        "analytics": {
            "day_progress_pct": day_progress_pct,
            "deficit_delta_vs_target": deficit_delta_vs_target,
            "protein_g_per_1000_kcal": protein_density,
            "steps_goal_pct": steps_goal_pct,
            "hydration_goal_pct": hydration_goal_pct,
            "tasks_completion_pct": task_data["task_score_pct"],
        },
        "fitness": {
            "readiness_score": fitness["readiness_score"],
            "readiness_category": fitness["readiness_category"],
            "worked_out_today": fitness["worked_out_today"],
            "latest_activity": fitness["latest_activity_name"],
            "latest_activity_date": fitness["latest_activity_date"],
            "steps_today": fitness["steps_today"],
            "steps_goal": fitness["steps_goal"],
            "hydration_oz": fitness["hydration_oz"],
            "hydration_goal_oz": fitness["hydration_goal_oz"],
            "sleep_hours": fitness["sleep_hours"],
            "sleep_score": fitness["sleep_score"],
            "resting_hr": fitness["resting_hr"],
            "hrv_last_night": fitness["hrv_last_night"],
            "hrv_status": fitness["hrv_status"],
            "stress_avg": fitness["stress_avg"],
            "intensity_minutes_week": fitness["intensity_minutes_week"],
            "intensity_goal": fitness["intensity_goal"],
            "latest_weight_lbs": fitness["latest_weight_lbs"],
        },
        "nutrition_balance": {
            "goal": "small sustainable calorie deficit for weight loss without underfueling",
            "calories_consumed": nutrition["calories_in"],
            "calories_burned": nutrition["calories_burned"],
            "burned_source": nutrition["burned_source"],
            "active_calories": nutrition["active_calories"],
            "resting_calories": nutrition["resting_calories"],
            "calorie_deficit": nutrition["calorie_deficit"],
            "target_deficit": nutrition["deficit_target"],
            "balance_label": nutrition["balance_label"],
            "protein_g": nutrition["protein_g"],
            "carbs_g": nutrition["carbs_g"],
            "fat_g": nutrition["fat_g"],
            "meals_logged": nutrition["meals_count"],
            "logged_items": nutrition["logged_items"],
            "fuel_state": nutrition["hunger_state"],
        },
        "tasks": {
            "done_today": s.get("done_today", 0),
            "due_today": s.get("due_today", 0),
            "dismissed_today": s.get("dismissed_today", 0),
            "points_today": s.get("points_today", 0),
            "daily_goal": s.get("daily_goal", 100),
            "streak": s.get("streak", 0),
            "overdue_count": s.get("overdue_count", 0),
            "completed_today": [t["title"] for t in task_data["completed_today"][:6]],
            "pending_today": [t["title"] for t in task_data["pending_today"][:6]],
            "weekly_goals": [
                {"title": t["title"], "week_count": t.get("week_count", 0), "week_target": t.get("weekly_target", 1)}
                for t in task_data["weekly_goals"][:4]
            ],
            "urgent_chores": [
                {"title": t["title"], "zone": t["urgency"]["label"]}
                for t in task_data["urgent_chores"][:4]
            ],
            "top_work": [
                {"title": t["title"], "priority": f"P{t.get('priority', 3)}", "subtasks": f"{t.get('subtasks_done', 0)}/{t.get('subtasks_total', 0)}"}
                for t in task_data["active_work"][:4]
            ],
            "has_weekend_plan": prompts.get("has_weekend_plan", False),
            "has_week_plan": prompts.get("has_week_plan", False),
        },
        "weather": extra.get("weather"),
        "read_later_topics": extra.get("read_later_topics") or [],
    }


def _generate_ai_brain(settings, base_mood, fitness, nutrition, task_data, extra=None, force_refresh=False, memories=None, trends_7d=None, page_context=""):
    """Use Gemini to generate dynamic mood, thought, nudges, and pet quips, cached for 30m."""
    now = datetime.now(EST)
    memories = memories if memories is not None else []
    fallback = _build_fallback_brain(settings["personality"], base_mood, fitness, nutrition, task_data)
    ctx = _build_ai_context(
        settings,
        fitness,
        nutrition,
        task_data,
        extra=extra,
        now=now,
        memories=memories,
        trends_7d=trends_7d,
        page_context=page_context,
    )
    s = task_data["summary"]
    prompts = task_data["prompts"]

    fp_raw = json.dumps({
        "animal": settings["animal"],
        "name": settings["name"],
        "personality": settings["personality"],
        "deficit_target": settings["deficit_target"],
        "page": page_context or "",
        "mem_cnt": len(memories),
        "mem_last": memories[-1]["id"] if memories else "",
        "half_hour": f"{now.date().isoformat()}-{now.hour}:{now.minute // 30}",
        "readiness": fitness["readiness_score"],
        "worked_out": fitness["worked_out_today"],
        "steps": fitness["steps_today"] // 1000,
        "hyd": int(fitness["hydration_oz"] // 16),
        "kcal_in": nutrition["calories_in"],
        "kcal_out": nutrition["calories_burned"] // 100,
        "done": s.get("done_today", 0),
        "due": s.get("due_today", 0),
        "dismissed": s.get("dismissed_today", 0),
        "pts": s.get("points_today", 0),
        "overdue": s.get("overdue_count", 0),
        "urgent": [c["title"] for c in task_data["urgent_chores"][:3]],
        "wk_plan": prompts.get("has_weekend_plan", False),
        "w_plan": prompts.get("has_week_plan", False),
    }, sort_keys=True)
    fp = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:16]

    cached_brain = None
    if os.path.exists(AI_CACHE_FILE):
        try:
            with open(AI_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, dict) and isinstance(cached.get("brain"), dict):
                age = time.time() - float(cached.get("ts", 0))
                if not force_refresh and cached.get("fp") == fp and age < AI_CACHE_TTL_SEC:
                    return cached["brain"]
                if age < AI_STALE_FALLBACK_SEC:
                    cached_brain = cached["brain"]
        except Exception:
            pass

    if not os.getenv("GEMINI_API_KEY"):
        return fallback

    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        profile = PERSONALITY_PROFILES.get(settings["personality"], PERSONALITY_PROFILES["coach"])
        prompt = f"""You are {settings['name']}, a tiny expressive {settings['animal']} companion living inside Aaron's personal command center (Fitness + Nutrition + Task Manager + Daily Dispatch).
Your active personality is "{profile['label']}" ({settings['personality']}):
{profile['voice_prompt']}

Important nutrition context: Aaron is trying to lose weight via a SMALL sustainable calorie deficit (~{nutrition['deficit_target']} kcal deficit by end of day), NOT a static 2200 kcal target, and NOT underfueling! Evaluate calories_consumed vs calories_burned in light of current_time ({ctx['current_time']}, {ctx['day_phase']}) and the pre-computed analytics ratios.

Live snapshot of Aaron's day right now:
{json.dumps(ctx, ensure_ascii=False)}

Synthesize EVERYTHING above (time of day, calorie deficit vs burn, protein density, hydration, steps, sleep/HRV/readiness, workouts, completed wins, pending habits, weekly run/bike minimums, urgent house chores, and work focus) into fresh, genuinely useful personality-driven reactions!

Return a JSON object with these exact keys:
- "mood": one of ["celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad"]
- "mood_label": short 2-3 word status badge with 1 emoji (e.g. "Fired Up ⚡", "Side-Eyeing Chores 👀", "Sweet Spot 🎯")
- "thought": 1 punchy sentence (max 140 chars) reacting naturally to his current combination of fitness, calorie deficit, time of day, and tasks.
- "nudges": array of 2 to 3 specific, actionable nudges, each with:
  - "text": concise 1-sentence nudge referencing a real item/metric (max 130 chars)
  - "action_label": short 2-3 word button text
  - "action_url": MUST be one of {sorted(VALID_ACTION_URLS)}
- "pet_lines": array of 3 short, funny/sweet 1-sentence replies when Aaron clicks "Pet / High-Five" (reference something real about his day in at least 1 of them).
"""
        if not force_refresh:
            _trigger_bg_ai_brain_refresh(fp, prompt, model_pref, base_mood, fallback)
            return cached_brain or fallback

        return _refresh_ai_brain_cache(fp, prompt, model_pref, base_mood, fallback) or cached_brain or fallback
    except Exception as e:
        logger.debug(f"Companion AI brain fallback used: {e}")
        return cached_brain or fallback


def _refresh_ai_brain_cache(fp, prompt, model_pref, base_mood, fallback):
    """Fetch companion AI brain from Gemini and persist to AI_CACHE_FILE."""
    try:
        from newspaper import engine as np_engine
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return None

        mood = str(ai_res.get("mood") or base_mood).lower()
        if mood not in VALID_MOODS:
            mood = base_mood

        mood_label = str(ai_res.get("mood_label") or fallback["mood_label"]).strip()[:36]
        thought = str(ai_res.get("thought") or fallback["thought"]).strip()[:180]

        cleaned_nudges = []
        for n in (ai_res.get("nudges") or []):
            if not isinstance(n, dict):
                continue
            txt = str(n.get("text") or "").strip()[:180]
            lbl = str(n.get("action_label") or "Open").strip()[:24]
            url = str(n.get("action_url") or "/tasks/" ).strip()
            if url not in VALID_ACTION_URLS:
                url = "/tasks/"
            if txt:
                cleaned_nudges.append({"text": txt, "action_label": lbl, "action_url": url})
        if not cleaned_nudges:
            cleaned_nudges = fallback["nudges"]

        pet_lines = [str(x).strip()[:140] for x in (ai_res.get("pet_lines") or []) if str(x).strip()][:4]
        if not pet_lines:
            pet_lines = fallback["pet_lines"]

        brain = {
            "mood": mood,
            "mood_label": mood_label,
            "thought": thought,
            "nudges": cleaned_nudges[:3],
            "pet_lines": pet_lines,
            "ai_powered": True,
        }
        try:
            _atomic_write_json(AI_CACHE_FILE, {"fp": fp, "ts": time.time(), "brain": brain})
        except Exception:
            pass
        return brain
    except Exception as e:
        logger.debug(f"Companion AI brain refresh failed: {e}")
        return None


def _trigger_bg_ai_brain_refresh(fp, prompt, model_pref, base_mood, fallback):
    """Refresh companion AI cache in a background thread so requests never block on Gemini."""
    global _ai_refresh_in_flight
    with _ai_refresh_lock:
        if _ai_refresh_in_flight:
            return
        _ai_refresh_in_flight = True

    def _worker():
        global _ai_refresh_in_flight
        try:
            _refresh_ai_brain_cache(fp, prompt, model_pref, base_mood, fallback)
        finally:
            with _ai_refresh_lock:
                _ai_refresh_in_flight = False

    threading.Thread(target=_worker, daemon=True).start()


def _try_offline_history_reply(message, today_date):
    """Best-effort deterministic historical lookup when Gemini API is unavailable."""
    low = (message or "").lower()
    dirs = _get_history_dirs()

    if any(k in low for k in ("personal best", "fastest 5k", "fastest 1mi", "power curve", "pb ", " pbs")):
        pb = history_tools.query_personal_bests({"period": "lifetime", "sport": "all"}, dirs, today_date)
        bits = []
        run_pb = pb.get("run") or {}
        if run_pb.get("fastest_5k"):
            bits.append(f"5K PB {run_pb['fastest_5k']['time']} ({run_pb['fastest_5k']['date']})")
        if run_pb.get("fastest_1mi"):
            bits.append(f"1mi PB {run_pb['fastest_1mi']['time']} ({run_pb['fastest_1mi']['date']})")
        if (run_pb.get("longest_run") or {}).get("distance_mi"):
            bits.append(f"longest run {run_pb['longest_run']['distance_mi']} mi")
        bike_pb = pb.get("bike") or {}
        pc = bike_pb.get("power_curve_watts") or {}
        if pc.get("1200s") or pc.get("20m"):
            p20 = pc.get("20m") or pc.get("1200s")
            bits.append(f"20m power {p20['watts']}W ({p20['date']})")
        if (bike_pb.get("longest_ride") or {}).get("distance_mi"):
            bits.append(f"longest ride {bike_pb['longest_ride']['distance_mi']} mi")
        if bits:
            return "Lifetime Personal Bests: " + ", ".join(bits) + ".", ["Personal Bests"]
        return "I checked your local Personal Bests cache, but no PB entries were found yet.", ["Personal Bests"]

    m_last = re.search(r"(?i)when\s+did\s+i\s+last\s+(?:do|finish|complete|change|clean|replace|check)?\s*(.+?)\??$", (message or "").strip())
    if m_last:
        kw = re.sub(r"^(?:the|my|a|an)\s+", "", m_last.group(1).strip()).rstrip("?.!")
        if len(kw) >= 2:
            res = history_tools.query_task_history({"keyword": kw}, dirs, today_date)
            matches = res.get("matching_tasks") or []
            if matches:
                top = matches[0]
                last_d = top.get("last_completed_date") or "never recorded"
                return f"'{top['title']}' was last completed on {last_d} ({top['total_completions']} total completions).", ["Task History"]
            return f"I searched your task history for '{kw}' and didn't find a matching task.", ["Task History"]

    m_date = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", low)
    target_d = None
    if m_date:
        target_d = m_date.group(1)
    elif "yesterday" in low:
        target_d = (today_date - timedelta(days=1)).isoformat()

    if target_d:
        looked = []
        parts = []
        if any(k in low for k in ("eat", "ate", "food", "meal", "calor", "protein", "macro")):
            nut = history_tools.query_nutrition_history({"start_date": target_d, "end_date": target_d}, dirs, today_date)
            looked.append("Nutrition Logs")
            if nut.get("logged_days"):
                d0 = (nut.get("days") or [{}])[0]
                parts.append(f"On {target_d}, you logged {d0.get('calories', 0)} kcal ({d0.get('protein_g', 0)}g protein)")
            else:
                parts.append(f"No meals were logged on {target_d}")
        if any(k in low for k in ("workout", "ride", "run", "exercise", "train")):
            wk = history_tools.query_workouts({"start_date": target_d, "end_date": target_d}, dirs, today_date)
            looked.append("Workouts")
            if wk.get("total_workouts"):
                w0 = (wk.get("sample_workouts") or [{}])[0]
                parts.append(f"Workout on {target_d}: {w0.get('name')} ({w0.get('distance_mi')} mi, {w0.get('duration_min')} min)")
            else:
                parts.append(f"No workouts recorded on {target_d}")
        if parts:
            return ". ".join(parts) + ".", looked

    return None, []


def _build_fallback_chat_reply(message, ctx, base_mood, today_date=None):
    """Context-aware, personality-flavored fallback reply when Gemini API is unavailable."""
    low = (message or "").lower()
    nb = ctx["nutrition_balance"]
    fit = ctx["fitness"]
    tsk = ctx["tasks"]
    an = ctx.get("analytics") or {}
    p = ctx.get("personality", "coach")
    deficit = nb["calorie_deficit"]
    burned = nb["calories_burned"]
    consumed = nb["calories_consumed"]

    def _style(core_msg, coach_tail="", sci_prefix="", strat_prefix="", witty_tail=""):
        if p == "scientist":
            delta = an.get("deficit_delta_vs_target", 0)
            pdens = an.get("protein_g_per_1000_kcal")
            p_str = f", {pdens}g pro/1k" if pdens is not None else ""
            return f"{sci_prefix}[Telemetry @ {ctx['current_time']} · {an.get('steps_goal_pct', 0)}% steps · {delta:+} kcal vs target{p_str}] {core_msg}"
        if p == "strategist":
            return f"{strat_prefix}{core_msg}"
        if p == "witty":
            return f"{core_msg}{witty_tail}"
        if p == "coach":
            return f"{core_msg}{coach_tail}"
        if p == "sarcastic":
            return f"{core_msg} (Not bad at all, honestly.)"
        if p == "zen":
            return f"{core_msg} Take one calm step next."
        if p == "clippy":
            return f"It looks like you're checking in! {core_msg} Would you like help tackling the next step?"
        return core_msg

    hist_msg, hist_looked = _try_offline_history_reply(message, today_date or datetime.now(EST).date())
    if hist_msg:
        return {
            "reply": _style(hist_msg),
            "mood": base_mood,
            "ai_powered": False,
            "looked_up": hist_looked,
        }

    if any(k in low for k in ("context", "what do you know", "see", "data")):
        parts = [
            f"It's {ctx['current_time']} on {ctx['day_of_week']}.",
            f"Calories: {consumed:,} in vs {burned:,} burned ({deficit:+,} gap, {nb['balance_label']}).",
            f"Fitness: {fit['steps_today']:,} steps ({an.get('steps_goal_pct', 0)}%), {fit['hydration_oz']} oz water"
            + (f", readiness {fit['readiness_score']}" if fit["readiness_score"] is not None else "")
            + (f", sleep {fit['sleep_hours']}h" if fit["sleep_hours"] else "") + ".",
            f"Tasks: {tsk['done_today']}/{tsk['due_today']} today ({tsk['points_today']} pts, {tsk['overdue_count']} overdue).",
        ]
        return {
            "reply": _style(" ".join(parts), coach_tail=" Ready when you are for the next play."),
            "mood": base_mood,
            "ai_powered": False,
        }

    if any(k in low for k in ("deficit", "calor", "burn", "eat", "food", "meal", "hungry", "protein")):
        core = f"At {ctx['current_time']}, you've logged {consumed:,} kcal ({nb['protein_g']}g protein) against {burned:,} kcal burned — a {deficit} kcal deficit ({nb['balance_label']}, target ~{nb['target_deficit']} kcal)."
        return {
            "reply": _style(
                core,
                coach_tail=" Aim for steady protein and water for the rest of the day.",
                strat_prefix="Nutrition check: ",
                witty_tail=" Math checks out nicely.",
            ),
            "mood": base_mood,
            "ai_powered": False,
        }

    if any(k in low for k in ("step", "water", "hydrat", "sleep", "readiness", "hrv", "workout", "recover")):
        bits = [f"{fit['steps_today']:,}/{fit['steps_goal']:,} steps", f"{fit['hydration_oz']}/{fit['hydration_goal_oz']} oz water"]
        if fit["readiness_score"] is not None:
            bits.append(f"readiness {fit['readiness_score']}")
        if fit["sleep_hours"]:
            bits.append(f"{fit['sleep_hours']}h sleep")
        if fit["hrv_last_night"]:
            bits.append(f"HRV {fit['hrv_last_night']}ms")
        core = f"Body snapshot at {ctx['current_time']}: " + ", ".join(bits) + "."
        return {
            "reply": _style(
                core,
                coach_tail=" Match today's effort to how those recovery numbers feel.",
                strat_prefix="Readiness signal: ",
                witty_tail=" Your Garmin is keeping receipts.",
            ),
            "mood": base_mood,
            "ai_powered": False,
        }

    if any(k in low for k in ("task", "todo", "do next", "chore", "work", "habit")):
        next_item = (tsk["pending_today"] or [None])[0]
        if next_item:
            core = f"You've finished {tsk['done_today']}/{tsk['due_today']} today ({tsk['points_today']} pts). Up next: '{next_item}'."
            return {
                "reply": _style(
                    core,
                    coach_tail=" Knock that one out next and lock in the momentum.",
                    strat_prefix="Priority #1: ",
                    witty_tail=" Easy win waiting for you.",
                ),
                "mood": base_mood,
                "ai_powered": False,
            }
        return {
            "reply": _style(
                f"You're caught up on Today's list ({tsk['points_today']} pts, {tsk['streak']}d streak)!",
                coach_tail=" Clean slate — enjoy the breathing room.",
                witty_tail=" Zero fires detected.",
            ),
            "mood": base_mood,
            "ai_powered": False,
        }

    return {
        "reply": _style(
            f"I'm {ctx['name']}! At {ctx['current_time']} you're at a {deficit} kcal deficit ({consumed:,} in vs {burned:,} burned) and {tsk['done_today']}/{tsk['due_today']} tasks done. Ask me about your deficit, recovery, or what to tackle next!",
        ),
        "mood": base_mood,
        "ai_powered": False,
    }


def chat_with_companion(message, history=None, seed=None, page_context=""):
    """Interactive chat with the companion using full live fitness, deficit, memory, trends, and task context."""
    clean_msg = str(message or "").strip()[:600]
    if not clean_msg:
        raise ValueError("Message cannot be empty")

    now = datetime.now(EST)
    today_str = now.date().isoformat()
    raw_settings = load_companion_settings()
    active_animal, active_personality = resolve_active_identity(raw_settings, seed=seed)
    settings = {**raw_settings, "animal": active_animal, "personality": active_personality}

    saved_mem = _extract_explicit_memory(clean_msg)
    memories = load_companion_memories()
    trends_7d = _load_7day_trends(now.date())

    fitness = _load_fitness_state(today_str, now=now)
    nutrition = _load_today_nutrition(today_str, settings["deficit_target"], fitness, now=now)
    task_data = _load_tasks_state()
    extra = _load_extra_context(today_str)
    base_mood = _determine_mood(fitness, nutrition, task_data)
    ctx = _build_ai_context(
        settings,
        fitness,
        nutrition,
        task_data,
        extra=extra,
        now=now,
        memories=memories,
        trends_7d=trends_7d,
        page_context=page_context,
    )

    fallback = _build_fallback_chat_reply(clean_msg, ctx, base_mood, today_date=now.date())
    if saved_mem:
        fallback["reply"] = f"Got it — I'll remember: \"{saved_mem['text']}\". {fallback['reply']}"
    fallback["remembered"] = saved_mem["text"] if saved_mem else None
    fallback["memories_count"] = len(memories)
    fallback.setdefault("looked_up", [])

    if not os.getenv("GEMINI_API_KEY"):
        return fallback

    safe_hist = []
    if isinstance(history, list):
        for item in history[-8:]:
            if isinstance(item, dict) and item.get("text"):
                role = "Aaron" if item.get("role") == "user" else settings["name"]
                safe_hist.append(f"{role}: {str(item['text']).strip()[:300]}")
    hist_block = "\n".join(safe_hist) if safe_hist else "(new conversation)"

    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        profile = PERSONALITY_PROFILES.get(settings["personality"], PERSONALITY_PROFILES["coach"])
        prompt = f"""You are {settings['name']}, a tiny expressive {settings['animal']} companion living inside Aaron's personal command center.
Active personality "{profile['label']}" ({settings['personality']}): {profile['voice_prompt']}
Today's date is {today_str} ({ctx['day_of_week']}, {ctx['current_time']}).

Live context right now (including saved memories, 7-day rolling trends, and current page_context):
{json.dumps(ctx, ensure_ascii=False)}

{history_tools.TOOL_CATALOG_PROMPT}

Recent chat:
{hist_block}

Aaron just said: "{clean_msg}"

Instructions:
- FAST PATH (1-hop): If today's live context, 7-day rolling trends, or saved memories already answer Aaron's message, return JSON directly with keys "reply", "mood", and "remember" (do NOT include "tool_calls").
- HISTORICAL LOOKUP PATH (2-hop): ONLY if Aaron asks about specific past dates, multi-week/month history, personal bests, older workouts, past meals, chore completion dates, or past Daily Dispatch editions not covered above, return JSON with ONLY:
  {{"tool_calls": [{{"tool": "<tool_name>", "args": {{...}}}}]}} (1 to 3 read-only calls max).

For direct reply JSON, use keys:
- "reply": your response text (max 420 chars, 1–3 concise, helpful sentences strictly in your personality mode)
- "mood": one of ["celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad"]
- "remember": null or a concise (<120 char) durable personal fact, goal, injury, or preference Aaron just shared that should be remembered across future days
"""
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return fallback

        looked_up = []
        if isinstance(ai_res.get("tool_calls"), list) and ai_res["tool_calls"] and not str(ai_res.get("reply") or "").strip():
            tool_results, looked_up = history_tools.execute_history_tool_calls(
                ai_res["tool_calls"], _get_history_dirs(), now.date()
            )
            if tool_results:
                hop2_prompt = f"""You are {settings['name']}, a tiny expressive {settings['animal']} companion living inside Aaron's personal command center.
Active personality "{profile['label']}" ({settings['personality']}): {profile['voice_prompt']}
Today's date is {today_str} ({ctx['day_of_week']}, {ctx['current_time']}).

Recent chat:
{hist_block}

Aaron asked: "{clean_msg}"

Exact read-only historical lookup results computed by Python from Aaron's local app data:
{json.dumps(tool_results, ensure_ascii=False)}

Answer Aaron directly in character in 1–3 concise, helpful sentences using ONLY the exact numbers and facts returned above (do not invent unreturned dates or stats).
Return JSON with keys:
- "reply": your response text (max 450 chars)
- "mood": one of ["celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad"]
- "remember": null or a concise (<120 char) durable personal fact Aaron shared
"""
                ai_res, _ = np_engine._call_gemini_json(hop2_prompt, model_name=model_pref)

        if not isinstance(ai_res, dict) or not str(ai_res.get("reply") or "").strip():
            return fallback
        reply_txt = str(ai_res["reply"]).strip()[:500]
        mood = str(ai_res.get("mood") or base_mood).lower()
        if mood not in VALID_MOODS:
            mood = base_mood

        ai_remembered = saved_mem
        if not ai_remembered and ai_res.get("remember"):
            ai_remembered = add_companion_memory(ai_res.get("remember"))

        return {
            "reply": reply_txt,
            "mood": mood,
            "ai_powered": True,
            "remembered": ai_remembered["text"] if ai_remembered else None,
            "memories_count": len(load_companion_memories()),
            "looked_up": looked_up,
        }
    except Exception as e:
        logger.debug(f"Companion chat fallback used: {e}")
        return fallback


def get_companion_state(force_refresh=False, seed=None, page_context=""):
    """Return complete companion mood, resolved random identity, quick tasks, memories, trends, and nudges."""
    now = datetime.now(EST)
    today_str = now.date().isoformat()
    raw_settings = load_companion_settings()
    active_animal, active_personality = resolve_active_identity(raw_settings, seed=seed)
    effective_settings = {**raw_settings, "animal": active_animal, "personality": active_personality}

    memories = load_companion_memories()
    trends_7d = _load_7day_trends(now.date())
    fitness = _load_fitness_state(today_str, now=now)
    nutrition = _load_today_nutrition(today_str, raw_settings["deficit_target"], fitness, now=now)
    task_data = _load_tasks_state()
    extra = _load_extra_context(today_str)
    base_mood = _determine_mood(fitness, nutrition, task_data)
    brain = _generate_ai_brain(
        effective_settings,
        base_mood,
        fitness,
        nutrition,
        task_data,
        extra=extra,
        force_refresh=force_refresh,
        memories=memories,
        trends_7d=trends_7d,
        page_context=page_context,
    )

    quick_tasks = []
    for t in task_data["pending_today"]:
        if not t.get("id"):
            continue
        tpd = int(t.get("times_per_day", 1) or 1)
        cnt = int(t.get("today_count", 0) or 0)
        quick_tasks.append({
            "id": t["id"],
            "title": str(t.get("title") or "")[:44],
            "section": t.get("section", "today"),
            "progress": f"{cnt}/{tpd}" if tpd > 1 else "",
        })
        if len(quick_tasks) >= 3:
            break

    return {
        "settings": raw_settings,
        "active_animal": active_animal,
        "active_personality": active_personality,
        "mood": brain["mood"],
        "mood_label": brain["mood_label"],
        "thought": brain["thought"],
        "ai_powered": brain.get("ai_powered", False),
        "memories_count": len(memories),
        "memories": memories,
        "trends_7d": trends_7d,
        "quick_tasks": quick_tasks,
        "stats": {
            "current_time": now.strftime("%I:%M %p").lstrip("0"),
            "energy_pct": fitness["energy_pct"],
            "readiness_score": fitness["readiness_score"],
            "readiness_category": fitness["readiness_category"],
            "worked_out_today": fitness["worked_out_today"],
            "latest_activity_name": fitness["latest_activity_name"],
            "steps_today": fitness["steps_today"],
            "steps_goal": fitness["steps_goal"],
            "hydration_oz": fitness["hydration_oz"],
            "hydration_goal_oz": fitness["hydration_goal_oz"],
            "sleep_hours": fitness["sleep_hours"],
            "sleep_score": fitness["sleep_score"],
            "hrv_last_night": fitness["hrv_last_night"],
            "fullness_pct": nutrition["fullness_pct"],
            "calories_in": nutrition["calories_in"],
            "calories_burned": nutrition["calories_burned"],
            "burned_source": nutrition["burned_source"],
            "calorie_deficit": nutrition["calorie_deficit"],
            "deficit_target": nutrition["deficit_target"],
            "balance_label": nutrition["balance_label"],
            "protein_g": nutrition["protein_g"],
            "hunger_state": nutrition["hunger_state"],
            "task_score_pct": task_data["task_score_pct"],
            "done_today": task_data["summary"].get("done_today", 0),
            "due_today": task_data["summary"].get("due_today", 0),
            "points_today": task_data["summary"].get("points_today", 0),
            "daily_goal": task_data["summary"].get("daily_goal", 100),
            "overdue_count": task_data["summary"].get("overdue_count", 0),
            "streak": task_data["summary"].get("streak", 0),
        },
        "nudges": brain["nudges"],
        "pet_lines": brain["pet_lines"],
    }
