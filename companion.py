import copy
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

try:
    EST = ZoneInfo("America/New_York")
except Exception:
    EST = timezone(timedelta(hours=-5))

SETTINGS_FILE = os.path.join("garmin_cache", "companion_settings.json")
AI_CACHE_FILE = os.path.join("garmin_cache", "companion_ai_cache.json")
FOOD_LOGS_FILE = "food_logs.json"

VALID_ANIMALS = ("penguin", "fox", "cat", "shiba", "frog")
VALID_PERSONALITIES = ("cheerleader", "sarcastic", "zen")
VALID_MOODS = ("celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad")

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
    "personality": "cheerleader",
    "calorie_target": 2200,
    "minimized": False,
    "nudges_enabled": True,
}

_settings_lock = threading.RLock()
AI_CACHE_TTL_SEC = 1800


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

        _atomic_write_json(SETTINGS_FILE, current)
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
        "latest_activity_date": latest_activity_date,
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
    """Deterministic fallback thought, nudges, and pet lines."""
    p = personality if personality in VALID_PERSONALITIES else "cheerleader"
    s = task_data["summary"]
    prompts = task_data["prompts"]
    nudges = []

    def _pick(cheer, sarc, zen):
        return {"cheerleader": cheer, "sarcastic": sarc, "zen": zen}[p]

    if task_data["urgent_chores"]:
        top_u = task_data["urgent_chores"][0]
        lbl = top_u["urgency"]["label"]
        nudges.append({
            "text": _pick(
                f"Heads up! '{top_u['title']}' hit the {lbl} zone — let's slot it into the weekend!",
                f"'{top_u['title']}' is screaming '{lbl}'. Just saying.",
                f"'{top_u['title']}' has reached {lbl}. Give it a mindful home on your calendar.",
            ),
            "action_label": "House Chores",
            "action_url": "/tasks/?tab=house",
        })
    elif task_data["overdue_tasks"]:
        top = task_data["overdue_tasks"][0]
        days = int(top.get("days_overdue", 1) or 1)
        sec_tab = "house" if top.get("section") == "house" else "work"
        nudges.append({
            "text": _pick(
                f"Hey! '{top['title']}' is {days}d overdue — knock it out or push it!",
                f"'{top['title']}' has been waiting {days}d. Doing it or pushing the deadline?",
                f"'{top['title']}' slipped {days}d behind. Gently finish it or reschedule.",
            ),
            "action_label": "Open Task",
            "action_url": f"/tasks/?tab={sec_tab}",
        })

    if task_data["pending_habits"]:
        h = task_data["pending_habits"][0]
        tpd = int(h.get("times_per_day", 1) or 1)
        cnt = int(h.get("today_count", 0) or 0)
        prog = f" ({cnt}/{tpd})" if tpd > 1 else ""
        nudges.append({
            "text": _pick(
                f"Quick win alert! Don't forget '{h['title']}'{prog} today!",
                f"Psst — '{h['title']}'{prog} isn't going to check itself off.",
                f"A small mindful step: '{h['title']}'{prog} is waiting for you.",
            ),
            "action_label": "Check Off",
            "action_url": "/tasks/?tab=today",
        })

    if nutrition["hunger_state"] == "hungry":
        kcal = nutrition["calories_in"]
        nudges.append({
            "text": _pick(
                f"My tummy's rumbling! Only {kcal} kcal logged so far — grab some fuel!",
                f"Running on {kcal} kcal today? Bold strategy. Maybe log a meal.",
                f"Only {kcal} kcal logged today. Nourish yourself when ready.",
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

    if prompts.get("show_weekend_prompt") and not prompts.get("has_weekend_plan"):
        nudges.append({
            "text": _pick(
                "Weekend's almost here! Want to plan chores around the weather?",
                "Weekend won't plan itself. Pick chores before Saturday hits.",
                "Take a calm minute to sketch your weekend chores around the forecast.",
            ),
            "action_label": "Plan Weekend",
            "action_url": "/tasks/?planner=weekend",
        })

    if not nudges:
        done = int(s.get("done_today", 0) or 0)
        due = int(s.get("due_today", 0) or 0)
        nudges.append({
            "text": _pick(
                f"Doing great! {done}/{due} Today tasks checked off so far.",
                f"{done}/{due} done. Keep the momentum rolling.",
                f"Steady rhythm today ({done}/{due} complete). One step at a time.",
            ),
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

    thought = nudges[0]["text"]
    return {
        "mood": mood,
        "mood_label": mood_labels.get(mood, "Happy"),
        "thought": thought,
        "nudges": nudges,
        "pet_lines": pet_lines,
        "ai_powered": False,
    }


def _generate_ai_brain(settings, base_mood, fitness, nutrition, task_data, force_refresh=False):
    """Use Gemini to generate dynamic mood, thought, nudges, and pet quips, cached for 30m."""
    now = datetime.now(EST)
    fallback = _build_fallback_brain(settings["personality"], base_mood, fitness, nutrition, task_data)

    # Compact context snapshot for fingerprinting + prompt
    s = task_data["summary"]
    prompts = task_data["prompts"]
    ctx = {
        "hour": now.hour,
        "day_of_week": now.strftime("%A"),
        "animal": settings["animal"],
        "name": settings["name"],
        "personality": settings["personality"],
        "fitness": {
            "readiness_score": fitness["readiness_score"],
            "readiness_category": fitness["readiness_category"],
            "worked_out_today": fitness["worked_out_today"],
            "latest_activity": fitness["latest_activity_name"],
            "latest_activity_date": fitness["latest_activity_date"],
        },
        "nutrition": {
            "calories_in": nutrition["calories_in"],
            "calorie_target": nutrition["calorie_target"],
            "protein_g": nutrition["protein_g"],
            "meals_count": nutrition["meals_count"],
            "hunger_state": nutrition["hunger_state"],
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
    }

    fp_raw = json.dumps({
        "animal": settings["animal"],
        "name": settings["name"],
        "personality": settings["personality"],
        "half_hour": f"{now.date().isoformat()}-{now.hour}:{now.minute // 30}",
        "readiness": fitness["readiness_score"],
        "worked_out": fitness["worked_out_today"],
        "kcal": nutrition["calories_in"],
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

    if not force_refresh and os.path.exists(AI_CACHE_FILE):
        try:
            with open(AI_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if (
                isinstance(cached, dict)
                and cached.get("fp") == fp
                and (time.time() - float(cached.get("ts", 0))) < AI_CACHE_TTL_SEC
                and isinstance(cached.get("brain"), dict)
            ):
                return cached["brain"]
        except Exception:
            pass

    if not os.getenv("GEMINI_API_KEY"):
        return fallback

    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        prompt = f"""You are {settings['name']}, a tiny expressive {settings['animal']} companion living inside Aaron's personal dashboard suite (Fitness + Nutrition + Task Manager).
Your personality mode is: {settings['personality']}
- cheerleader: upbeat, warm, enthusiastic, celebratory
- sarcastic: dry humor, playfully dramatic, teasing but genuinely supportive
- zen: calm, grounded, gentle, concise

Live snapshot of Aaron's day right now:
{json.dumps(ctx, ensure_ascii=False)}

Synthesize EVERYTHING above (fitness readiness/workouts, hunger/food logs, completed wins, pending habits, weekly run/bike minimums, urgent house chores, and work focus) into fresh, natural personality-driven reactions — NOT generic templates!

Return a JSON object with these exact keys:
- "mood": one of ["celebrating", "happy", "hungry", "overeaten", "tired", "overwhelmed", "sad"]
- "mood_label": short 2-3 word status badge with 1 emoji (e.g. "Fired Up ⚡", "Side-Eyeing Chores 👀", "Cozy & Fed 😊")
- "thought": 1 punchy sentence (max 140 chars) reacting naturally to his current combination of fitness, food, and tasks.
- "nudges": array of 2 to 3 specific, actionable nudges, each with:
  - "text": concise 1-sentence nudge referencing a real item/metric (max 130 chars)
  - "action_label": short 2-3 word button text
  - "action_url": MUST be one of {sorted(VALID_ACTION_URLS)}
- "pet_lines": array of 3 short, funny/sweet 1-sentence replies when Aaron clicks "Pet / High-Five" (reference something real about his day in at least 1 of them).
"""
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return fallback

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
            url = str(n.get("action_url") or "/tasks/").strip()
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
        logger.debug(f"Companion AI brain fallback used: {e}")
        return fallback


def get_companion_state(force_refresh=False):
    """Return complete companion mood, AI thought, stats, nudges, and settings."""
    now = datetime.now(EST)
    today_str = now.date().isoformat()
    settings = load_companion_settings()

    fitness = _load_fitness_state(today_str)
    nutrition = _load_today_nutrition(today_str, settings["calorie_target"])
    task_data = _load_tasks_state()
    base_mood = _determine_mood(fitness, nutrition, task_data)
    brain = _generate_ai_brain(settings, base_mood, fitness, nutrition, task_data, force_refresh=force_refresh)

    return {
        "settings": settings,
        "mood": brain["mood"],
        "mood_label": brain["mood_label"],
        "thought": brain["thought"],
        "ai_powered": brain.get("ai_powered", False),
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
        "nudges": brain["nudges"],
        "pet_lines": brain["pet_lines"],
    }
