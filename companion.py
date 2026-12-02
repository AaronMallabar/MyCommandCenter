import copy
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

try:
    EST = ZoneInfo("America/New_York")
except Exception:
    EST = timezone(timedelta(hours=-5))

SETTINGS_FILE = os.path.join("garmin_cache", "companion_settings.json")
FOOD_LOGS_FILE = "food_logs.json"

VALID_ANIMALS = ("penguin", "fox", "cat", "shiba", "frog")
VALID_PERSONALITIES = ("cheerleader", "sarcastic", "zen")

DEFAULT_COMPANION_SETTINGS = {
    "animal": "penguin",
    "name": "Pip",
    "personality": "cheerleader",
    "calorie_target": 2200,
    "minimized": False,
    "nudges_enabled": True,
}

_settings_lock = threading.RLock()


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
        return merged


def save_companion_settings(updates):
    """Validate and atomically persist companion settings."""
    with _settings_lock:
        current = load_companion_settings()
        if isinstance(updates, dict):
            if "animal" in updates and str(updates["animal"]).lower() in VALID_ANIMALS:
                current["animal"] = str(updates["animal"]).lower()
            if "personality" in updates and str(updates["personality"]).lower() in VALID_PERSONALITIES:
                current["personality"] = str(updates["personality"]).lower()
            if "name" in updates and updates["name"] is not None:
                clean_name = str(updates["name"]).strip()[:24]
                if clean_name:
                    current["name"] = clean_name
            if "calorie_target" in updates:
                try:
                    current["calorie_target"] = max(800, min(6000, int(updates["calorie_target"])))
                except (TypeError, ValueError):
                    pass
            if "minimized" in updates:
                current["minimized"] = bool(updates["minimized"])
            if "nudges_enabled" in updates:
                current["nudges_enabled"] = bool(updates["nudges_enabled"])

        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp_path = f"{SETTINGS_FILE}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, SETTINGS_FILE)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            raise
        return current


def _load_today_nutrition(today_str, calorie_target):
    """Read food_logs.json for today's calories, protein, and meal count."""
    calories_in = 0.0
    protein_g = 0.0
    meals_count = 0
    try:
        if os.path.exists(FOOD_LOGS_FILE):
            with open(FOOD_LOGS_FILE, "r", encoding="utf-8") as f:
                logs = json.load(f)
            if isinstance(logs, list):
                for entry in logs:
                    if isinstance(entry, dict) and entry.get("date") == today_str:
                        meals_count += 1
                        calories_in += float(entry.get("calories") or 0)
                        protein_g += float(entry.get("protein") or 0)
    except Exception as e:
        logger.debug(f"Companion nutrition read skipped: {e}")

    calories_in = round(calories_in)
    protein_g = round(protein_g)
    hour = datetime.now(EST).hour

    if calories_in > calorie_target * 1.15:
        hunger_state = "overeaten"
    elif (
        (hour >= 10 and calories_in == 0)
        or (hour >= 13 and calories_in < calorie_target * 0.30)
        or (hour >= 18 and calories_in < calorie_target * 0.55)
    ):
        hunger_state = "hungry"
    else:
        hunger_state = "satisfied"

    fullness_pct = min(100, round((calories_in / max(1, calorie_target)) * 100)) if calories_in > 0 else 0
    return {
        "calories_in": calories_in,
        "calorie_target": calorie_target,
        "protein_g": protein_g,
        "meals_count": meals_count,
        "hunger_state": hunger_state,
        "fullness_pct": fullness_pct,
    }


def _load_fitness_state(today_str):
    """Load cached Garmin readiness & latest activity without network calls."""
    readiness_score = None
    readiness_category = ""
    worked_out_today = False
    latest_activity_name = ""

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
                if str(act.get("date") or "")[:10] == today_str:
                    worked_out_today = True
    except Exception as e:
        logger.debug(f"Companion Garmin snapshot skipped: {e}")

    hour = datetime.now(EST).hour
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
        "energy_pct": energy_pct,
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
        pending_today = [t for t in tasks if t.get("show_in_today") and not t.get("completed_today")]
        pending_habits = [t for t in pending_today if t.get("section") == "habits"]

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
            "pending_habits": pending_habits,
            "task_score_pct": task_score_pct,
        }
    except Exception as e:
        logger.debug(f"Companion tasks read skipped: {e}")
        return {
            "summary": {"done_today": 0, "due_today": 0, "points_today": 0, "daily_goal": 100, "streak": 0, "overdue_count": 0, "today_minutes_left": 0},
            "prompts": {},
            "overdue_tasks": [],
            "pending_today": [],
            "pending_habits": [],
            "task_score_pct": 100,
        }


def _determine_mood(fitness, nutrition, task_data):
    """Priority-ordered unified mood calculation across Fitness, Nutrition, and Tasks."""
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
    if overdue_count >= 2 or (hour >= 19 and due_today > 0 and done_today == 0):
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


def _build_nudges_and_quips(personality, mood, fitness, nutrition, task_data):
    """Generate personality-flavored nudges and pet lines grounded in live user data."""
    p = personality if personality in VALID_PERSONALITIES else "cheerleader"
    s = task_data["summary"]
    prompts = task_data["prompts"]
    nudges = []

    def _pick(cheer, sarc, zen):
        return {"cheerleader": cheer, "sarcastic": sarc, "zen": zen}[p]

    # 1. Overdue tasks nudge
    overdue = task_data["overdue_tasks"]
    if overdue:
        top = overdue[0]
        title = top.get("title", "a task")
        days = int(top.get("days_overdue", 1) or 1)
        sec_tab = "house" if top.get("section") == "house" else "work"
        nudges.append({
            "text": _pick(
                f"Hey! '{title}' is {days}d overdue — want to knock it out or push it?",
                f"'{title}' has been waiting {days}d. Are we doing it or pushing the deadline?",
                f"'{title}' slipped {days}d behind. Gently finish it or reschedule with peace.",
            ),
            "action_label": "Open Task",
            "action_url": f"/tasks/?tab={sec_tab}",
        })

    # 2. Pending habit nudge
    habits = task_data["pending_habits"]
    if habits:
        h = habits[0]
        htitle = h.get("title", "your habit")
        tpd = int(h.get("times_per_day", 1) or 1)
        cnt = int(h.get("today_count", 0) or 0)
        prog = f" ({cnt}/{tpd})" if tpd > 1 else ""
        nudges.append({
            "text": _pick(
                f"Quick win alert! Don't forget '{htitle}'{prog} today!",
                f"Psst — '{htitle}'{prog} isn't going to check itself off.",
                f"A small mindful step: '{htitle}'{prog} is waiting for you today.",
            ),
            "action_label": "Check Off",
            "action_url": "/tasks/?tab=today",
        })

    # 3. Hunger / Overeaten nudge
    if nutrition["hunger_state"] == "hungry":
        kcal = nutrition["calories_in"]
        nudges.append({
            "text": _pick(
                f"My tummy's rumbling! Only {kcal} kcal logged so far — grab some fuel!",
                f"Running on {kcal} kcal today? Bold strategy. Maybe log a meal.",
                f"Your body has {kcal} kcal logged today. Nourish yourself when ready.",
            ),
            "action_label": "Log Food",
            "action_url": "/fitness#section-nutrition",
        })
    elif nutrition["hunger_state"] == "overeaten":
        nudges.append({
            "text": _pick(
                "Oof, I'm stuffed! A cozy walk later will feel great.",
                "Food coma achieved. Don't look at me for burpees right now.",
                "Plenty of fuel today — let digestion settle and rest easy.",
            ),
            "action_label": "Nutrition",
            "action_url": "/fitness#section-nutrition",
        })

    # 4. Workout / Readiness nudge
    if fitness["worked_out_today"]:
        aname = fitness["latest_activity_name"] or "your workout"
        nudges.append({
            "text": _pick(
                f"You crushed {aname} today! Feeling unstoppable!",
                f"Look at you finishing {aname}. Show-off. (Nice job though.)",
                f"Well moved today with {aname}. Honor your recovery.",
            ),
            "action_label": "Fitness",
            "action_url": "/fitness",
        })
    elif fitness["readiness_score"] is not None and fitness["readiness_score"] < 45:
        nudges.append({
            "text": _pick(
                f"Readiness is {fitness['readiness_score']} — keep things light and hydrate!",
                f"Readiness {fitness['readiness_score']}. Even I'm yawning. Take a rest day.",
                f"Readiness sits at {fitness['readiness_score']}. Slow down and restore energy.",
            ),
            "action_label": "Readiness",
            "action_url": "/fitness#readiness-hero-section",
        })

    # 5. Weekend / Week planner nudge
    if prompts.get("show_weekend_prompt"):
        nudges.append({
            "text": _pick(
                "Weekend's almost here! Want to plan chores around the weather?",
                "Weekend won't plan itself. Let's pick chores before Saturday hits.",
                "Take a calm minute to sketch your weekend chores around the forecast.",
            ),
            "action_label": "Plan Weekend",
            "action_url": "/tasks/?planner=weekend",
        })
    elif prompts.get("show_week_prompt"):
        lbl = prompts.get("week_planner_label", "Plan My Week")
        nudges.append({
            "text": _pick(
                f"Ready for a fresh work sprint? Let's run {lbl}!",
                "Work list looking chaotic? Time to banish extra stuff to Backlog.",
                "Pause and align your top work priorities for the week ahead.",
            ),
            "action_label": lbl,
            "action_url": "/tasks/?planner=week",
        })

    # 6. Fallback happy / celebrating nudge if empty
    if not nudges:
        if mood == "celebrating":
            nudges.append({
                "text": _pick(
                    "100% dialed in today! You're crushing life right now!",
                    "Wait, everything's actually done? Who are you and what did you do with Aaron?",
                    "Balance achieved across body, fuel, and focus. Enjoy the stillness.",
                ),
                "action_label": "View Stats",
                "action_url": "/tasks/?tab=stats",
            })
        else:
            done = int(s.get("done_today", 0) or 0)
            due = int(s.get("due_today", 0) or 0)
            nudges.append({
                "text": _pick(
                    f"Doing great! {done}/{due} Today tasks checked off so far.",
                    f"{done}/{due} done. Not bad, keep the momentum rolling.",
                    f"Steady rhythm today ({done}/{due} complete). One step at a time.",
                ),
                "action_label": "Open Tasks",
                "action_url": "/tasks/",
            })

    pet_lines = {
        "cheerleader": [
            "High-five! You've got this! ✨",
            "Sending maximum good vibes your way!",
            "One small check-off at a time — proud of you!",
        ],
        "sarcastic": [
            "Yes, yes, I'm adorable. Now go check something off.",
            "Oh, a head pat? I accept payment in completed tasks too.",
            "Look at us, thriving against all odds.",
        ],
        "zen": [
            "Breathe in focus, breathe out clutter.",
            "Progress is quiet and steady. Thank you for the pat.",
            "May your coffee be warm and your backlog light.",
        ],
    }[p]

    return nudges, pet_lines


def get_companion_state():
    """Return complete companion mood, stats, nudges, and settings."""
    now = datetime.now(EST)
    today_str = now.date().isoformat()
    settings = load_companion_settings()

    fitness = _load_fitness_state(today_str)
    nutrition = _load_today_nutrition(today_str, settings["calorie_target"])
    task_data = _load_tasks_state()
    mood = _determine_mood(fitness, nutrition, task_data)
    nudges, pet_lines = _build_nudges_and_quips(
        settings["personality"], mood, fitness, nutrition, task_data
    )

    mood_labels = {
        "celebrating": "Celebrating ✨",
        "sad": "Droopy / Missing Tasks",
        "overwhelmed": "Overwhelmed 😅",
        "overeaten": "Food Coma 🍽️",
        "hungry": "Hungry 🍎",
        "tired": "Sleepy 💤",
        "happy": "Thriving 😊",
    }

    return {
        "settings": settings,
        "mood": mood,
        "mood_label": mood_labels.get(mood, "Happy"),
        "stats": {
            "energy_pct": fitness["energy_pct"],
            "readiness_score": fitness["readiness_score"],
            "readiness_category": fitness["readiness_category"],
            "worked_out_today": fitness["worked_out_today"],
            "latest_activity_name": fitness["latest_activity_name"],
            "fullness_pct": nutrition["fullness_pct"],
            "calories_in": nutrition["calories_in"],
            "calorie_target": nutrition["calorie_target"],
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
        "nudges": nudges,
        "pet_lines": pet_lines,
    }
