import calendar
import copy
import json
import logging
import os
import re
import time
import urllib.request
import uuid
from datetime import date, datetime, timedelta

from . import storage

logger = logging.getLogger(__name__)

VALID_SECTIONS = ("habits", "house", "work")
VALID_TIME_OF_DAY = ("morning", "anytime", "evening")
VALID_SCHEDULES = (
    "one_off",
    "daily",
    "weekdays",
    "weekly_target",
    "fixed_interval",
    "monthly",
    "yearly",
    "after_completion",
)
VALID_UNITS = ("days", "weeks", "months")
VALID_MISS_BEHAVIORS = ("reset_streak", "rollover")
VALID_STATUSES = ("active", "backlog", "completed", "archived")

WMO_WEATHER_CODES = {
    0: ("Clear Sky", "☀️"),
    1: ("Mainly Clear", "🌤️"),
    2: ("Partly Cloudy", "⛅"),
    3: ("Overcast", "☁️"),
    45: ("Fog", "🌫️"),
    48: ("Freezing Fog", "🌫️"),
    51: ("Light Drizzle", "🌦️"),
    53: ("Drizzle", "🌦️"),
    55: ("Dense Drizzle", "🌧️"),
    61: ("Light Rain", "🌦️"),
    63: ("Rain", "🌧️"),
    65: ("Heavy Rain", "🌧️"),
    71: ("Light Snow", "🌨️"),
    73: ("Snow", "❄️"),
    75: ("Heavy Snow", "❄️"),
    80: ("Rain Showers", "🌦️"),
    81: ("Showers", "🌧️"),
    82: ("Heavy Showers", "⛈️"),
    95: ("Thunderstorm", "⛈️"),
    96: ("Thunderstorm + Hail", "⛈️"),
    99: ("Severe Storm", "⛈️"),
}

from core import FOOD_LOGS_FILE, GARMIN_DATA_DIR, NEWSPAPER_DATA_DIR

_WEATHER_CACHE = {"ts": 0.0, "data": None}
WEATHER_CACHE_TTL_SEC = 1800
ACTIVITIES_DIR = os.path.join(GARMIN_DATA_DIR, "activities")
HYDRATION_DIR = os.path.join(GARMIN_DATA_DIR, "hydration")
STEPS_DIR = os.path.join(GARMIN_DATA_DIR, "steps")
STATS_DIR = os.path.join(GARMIN_DATA_DIR, "stats")


def parse_iso_date(val):
    """Parse YYYY-MM-DD string or date object to date, or None."""
    if not val:
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    try:
        return date.fromisoformat(str(val).strip()[:10])
    except Exception:
        return None


def add_interval(base_date, value, unit):
    """Add days, weeks, or calendar months safely (clamping day to month end)."""
    value = max(1, int(value or 1))
    unit = unit if unit in VALID_UNITS else "days"
    if unit == "days":
        return base_date + timedelta(days=value)
    if unit == "weeks":
        return base_date + timedelta(weeks=value)
    # months
    total_months = (base_date.month - 1) + value
    year = base_date.year + (total_months // 12)
    month = (total_months % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    day = min(base_date.day, max_day)
    return date(year, month, day)


def upcoming_weekend_dates(today=None):
    """Return (saturday_date, sunday_date) for the current or upcoming weekend."""
    today = today or storage.get_today_date()
    wd = today.weekday()  # Mon=0 .. Sat=5, Sun=6
    if wd == 5:
        return today, today + timedelta(days=1)
    if wd == 6:
        return today - timedelta(days=1), today
    days_to_sat = 5 - wd
    sat = today + timedelta(days=days_to_sat)
    return sat, sat + timedelta(days=1)


def next_weekend_dates(today=None):
    """Return (saturday_date, sunday_date) for the weekend after this one."""
    sat, sun = upcoming_weekend_dates(today)
    if (today or storage.get_today_date()).weekday() in (5, 6):
        return sat + timedelta(days=7), sun + timedelta(days=7)
    return sat + timedelta(days=7), sun + timedelta(days=7)


def default_points_for_task(section, priority=3, estimated_minutes=None, interval_value=1, interval_unit="days", schedule_type="one_off"):
    """Compute sensible default points scaled by effort, priority, and recurrence."""
    mins = int(estimated_minutes) if estimated_minutes else 0
    if section == "habits":
        if schedule_type == "weekly_target":
            return 25
        if mins and mins <= 5:
            return 5
        return 10
    if section == "house":
        days_approx = int(interval_value or 1)
        if interval_unit == "weeks":
            days_approx *= 7
        elif interval_unit == "months":
            days_approx *= 30
        base = 25 if days_approx >= 14 else 20
        if mins >= 120:
            base += 35
        elif mins >= 60:
            base += 20
        elif mins >= 30:
            base += 10
        return base
    # work
    prio_base = {1: 40, 2: 30, 3: 20, 4: 10}.get(int(priority or 3), 20)
    time_bonus = 0
    if mins >= 480:
        time_bonus = 50
    elif mins >= 240:
        time_bonus = 35
    elif mins >= 60:
        time_bonus = 20
    elif mins >= 30:
        time_bonus = 10
    return prio_base + time_bonus


def _normalize_subtasks(raw_subtasks):
    result = []
    if not isinstance(raw_subtasks, list):
        return result
    for item in raw_subtasks:
        if isinstance(item, str):
            title = item.strip()
            if title:
                result.append({"id": uuid.uuid4().hex[:8], "title": title, "done": False})
        elif isinstance(item, dict):
            title = str(item.get("title") or "").strip()
            if title:
                result.append({
                    "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                    "title": title,
                    "done": bool(item.get("done", False)),
                })
    return result


def normalize_task(raw, existing=None):
    """Validate and normalize a task dict, preserving stats/history from existing if updating."""
    now_iso = storage.get_now_iso()
    today_str = storage.get_today_str()
    base = copy.deepcopy(existing) if existing else {}

    section = str(raw.get("section", base.get("section", "habits"))).lower()
    if section not in VALID_SECTIONS:
        section = "habits"

    schedule_type = str(
        raw.get("schedule_type", base.get("schedule_type", "daily" if section == "habits" else "one_off"))
    ).lower()
    if schedule_type not in VALID_SCHEDULES:
        schedule_type = "daily" if section == "habits" else "one_off"

    try:
        priority = max(1, min(4, int(raw.get("priority", base.get("priority", 3)))))
    except (TypeError, ValueError):
        priority = 3

    est_raw = raw.get("estimated_minutes", base.get("estimated_minutes"))
    estimated_minutes = None
    if est_raw not in (None, "", "null"):
        try:
            estimated_minutes = max(1, min(28800, int(round(float(est_raw)))))
        except (TypeError, ValueError):
            estimated_minutes = None

    est_unit_raw = str(raw.get("estimated_unit") or base.get("estimated_unit") or "").lower()
    if est_unit_raw in ("minutes", "hours", "days"):
        estimated_unit = est_unit_raw
    elif estimated_minutes is not None:
        if estimated_minutes >= 480 and estimated_minutes % 240 == 0:
            estimated_unit = "days"
        elif estimated_minutes >= 60:
            estimated_unit = "hours"
        else:
            estimated_unit = "minutes"
    else:
        estimated_unit = "hours"

    try:
        times_per_day = max(1, min(20, int(raw.get("times_per_day", base.get("times_per_day", 1)))))
    except (TypeError, ValueError):
        times_per_day = 1

    try:
        interval_value = max(1, min(365, int(raw.get("interval_value", base.get("interval_value", 1)))))
    except (TypeError, ValueError):
        interval_value = 1

    interval_unit = str(raw.get("interval_unit", base.get("interval_unit", "days"))).lower()
    if interval_unit not in VALID_UNITS:
        interval_unit = "days"

    weekdays_raw = raw.get("weekdays", base.get("weekdays", []))
    weekdays = sorted({int(w) for w in weekdays_raw if str(w).isdigit() and 0 <= int(w) <= 6}) if isinstance(weekdays_raw, list) else []

    try:
        month_day = max(1, min(31, int(raw.get("month_day", base.get("month_day", 1)))))
    except (TypeError, ValueError):
        month_day = 1

    try:
        yearly_month = max(1, min(12, int(raw.get("yearly_month", base.get("yearly_month", 1)))))
    except (TypeError, ValueError):
        yearly_month = 1

    try:
        yearly_day = max(1, min(31, int(raw.get("yearly_day", base.get("yearly_day", 1)))))
    except (TypeError, ValueError):
        yearly_day = 1

    default_miss = "reset_streak" if section == "habits" else "rollover"
    miss_behavior = str(raw.get("miss_behavior", base.get("miss_behavior", default_miss))).lower()
    if miss_behavior not in VALID_MISS_BEHAVIORS:
        miss_behavior = default_miss

    time_of_day = str(raw.get("time_of_day", base.get("time_of_day", "anytime"))).lower()
    if time_of_day not in VALID_TIME_OF_DAY:
        time_of_day = "anytime"

    default_weekend_pref = section == "house"
    weekend_preferred = bool(raw.get("weekend_preferred", base.get("weekend_preferred", default_weekend_pref)))
    outdoor = bool(raw.get("outdoor", base.get("outdoor", False)))

    pts_raw = raw.get("points", base.get("points"))
    if pts_raw in (None, "", "null", 0):
        points = default_points_for_task(section, priority, estimated_minutes, interval_value, interval_unit, schedule_type)
    else:
        try:
            points = max(1, min(500, int(pts_raw)))
        except (TypeError, ValueError):
            points = default_points_for_task(section, priority, estimated_minutes, interval_value, interval_unit, schedule_type)

    due_raw = raw.get("due_date", base.get("due_date"))
    due_parsed = parse_iso_date(due_raw)
    due_date = due_parsed.isoformat() if due_parsed else None

    # Auto-seed due_date for recurring non-daily/non-weekdays tasks if omitted on creation
    if not existing and due_date is None and schedule_type in ("after_completion", "fixed_interval", "monthly", "yearly"):
        if schedule_type == "monthly":
            today_d = storage.get_today_date()
            max_d = calendar.monthrange(today_d.year, today_d.month)[1]
            cand = date(today_d.year, today_d.month, min(month_day, max_d))
            if cand < today_d:
                cand = add_interval(date(today_d.year, today_d.month, 1), 1, "months")
                max_d2 = calendar.monthrange(cand.year, cand.month)[1]
                cand = date(cand.year, cand.month, min(month_day, max_d2))
            due_date = cand.isoformat()
        elif schedule_type == "yearly":
            today_d = storage.get_today_date()
            max_d = calendar.monthrange(today_d.year, yearly_month)[1]
            cand = date(today_d.year, yearly_month, min(yearly_day, max_d))
            if cand < today_d:
                max_d2 = calendar.monthrange(today_d.year + 1, yearly_month)[1]
                cand = date(today_d.year + 1, yearly_month, min(yearly_day, max_d2))
            due_date = cand.isoformat()
        else:
            due_date = today_str

    planned_raw = raw.get("planned_day", base.get("planned_day"))
    planned_parsed = parse_iso_date(planned_raw)
    planned_day = planned_parsed.isoformat() if planned_parsed else None

    status = str(raw.get("status", base.get("status", "active"))).lower()
    if status not in VALID_STATUSES:
        status = "active"

    subtasks_raw = raw.get("subtasks", base.get("subtasks", []))
    subtasks = _normalize_subtasks(subtasks_raw)

    project_id = raw.get("project_id", base.get("project_id"))
    if project_id is not None:
        project_id = str(project_id).strip() or None
    if section != "work":
        project_id = None

    title = str(raw.get("title", base.get("title", ""))).strip()
    if not title:
        raise ValueError("Task title is required")

    try:
        weekly_target = max(1, min(14, int(raw.get("weekly_target", base.get("weekly_target", 1)))))
    except (TypeError, ValueError):
        weekly_target = 1

    try:
        sort_order = int(raw.get("sort_order", base.get("sort_order", 1000)))
    except (TypeError, ValueError):
        sort_order = 1000

    return {
        "id": str(base.get("id") or f"t_{uuid.uuid4().hex[:10]}"),
        "title": title,
        "notes": str(raw.get("notes", base.get("notes", "")) or "").strip(),
        "section": section,
        "project_id": project_id,
        "priority": priority,
        "sort_order": sort_order,
        "estimated_minutes": estimated_minutes,
        "estimated_unit": estimated_unit,
        "points": points,
        "time_of_day": time_of_day,
        "schedule_type": schedule_type,
        "times_per_day": times_per_day if schedule_type in ("daily", "weekdays") else 1,
        "weekly_target": weekly_target,
        "interval_value": interval_value,
        "interval_unit": interval_unit,
        "weekdays": weekdays,
        "month_day": month_day,
        "yearly_month": yearly_month,
        "yearly_day": yearly_day,
        "miss_behavior": miss_behavior,
        "weekend_preferred": weekend_preferred,
        "outdoor": outdoor,
        "due_date": due_date,
        "planned_day": planned_day,
        "status": status,
        "subtasks": subtasks,
        "last_completed_date": base.get("last_completed_date"),
        "streak": int(base.get("streak", 0)),
        "best_streak": int(base.get("best_streak", 0)),
        "total_completions": int(base.get("total_completions", 0)),
        "created_at": base.get("created_at") or now_iso,
        "updated_at": now_iso,
    }


def compute_next_due_date(task, from_date):
    """Calculate the next due_date after completion or skipping a cycle."""
    stype = task.get("schedule_type", "one_off")
    if stype in ("after_completion", "fixed_interval"):
        base = from_date
        if stype == "fixed_interval":
            cur_due = parse_iso_date(task.get("due_date"))
            if cur_due:
                base = cur_due
        nxt = add_interval(base, task.get("interval_value", 1), task.get("interval_unit", "days"))
        while stype == "fixed_interval" and nxt <= from_date:
            nxt = add_interval(nxt, task.get("interval_value", 1), task.get("interval_unit", "days"))
        return nxt.isoformat()

    if stype == "monthly":
        day_target = int(task.get("month_day", 1) or 1)
        nxt_month = add_interval(date(from_date.year, from_date.month, 1), 1, "months")
        max_d = calendar.monthrange(nxt_month.year, nxt_month.month)[1]
        return date(nxt_month.year, nxt_month.month, min(day_target, max_d)).isoformat()

    if stype == "yearly":
        m = int(task.get("yearly_month", 1) or 1)
        d = int(task.get("yearly_day", 1) or 1)
        next_year = from_date.year + 1
        max_d = calendar.monthrange(next_year, m)[1]
        return date(next_year, m, min(d, max_d)).isoformat()

    if stype == "weekdays":
        wds = task.get("weekdays") or [0, 1, 2, 3, 4]
        for offset in range(1, 8):
            cand = from_date + timedelta(days=offset)
            if cand.weekday() in wds:
                return cand.isoformat()

    if stype == "daily":
        return (from_date + timedelta(days=1)).isoformat()

    return None


def _is_scheduled_for_date(task, target_date):
    """Determine if a task is scheduled specifically for target_date."""
    stype = task.get("schedule_type", "one_off")
    if stype == "daily":
        return True
    if stype == "weekly_target":
        return True
    if stype == "weekdays":
        wds = task.get("weekdays") or []
        return target_date.weekday() in wds
    due_d = parse_iso_date(task.get("due_date"))
    if due_d and due_d <= target_date:
        return True
    return False


def format_schedule_label(task):
    """Human-readable schedule summary badge."""
    stype = task.get("schedule_type", "one_off")
    if stype == "one_off":
        return "One-off"
    if stype == "daily":
        tpd = int(task.get("times_per_day", 1) or 1)
        return f"{tpd}× / day" if tpd > 1 else "Daily"
    if stype == "weekdays":
        names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        wds = task.get("weekdays") or []
        if wds == [0, 1, 2, 3, 4]:
            base = "Weekdays"
        elif wds == [5, 6]:
            base = "Weekends"
        else:
            base = ", ".join(names[i] for i in wds if 0 <= i < 7) or "Custom days"
        tpd = int(task.get("times_per_day", 1) or 1)
        return f"{tpd}× ({base})" if tpd > 1 else base
    if stype == "after_completion":
        v = int(task.get("interval_value", 1) or 1)
        u = task.get("interval_unit", "days")
        u_lbl = u[:-1] if v == 1 else u
        return f"Every {v} {u_lbl} (after done)"
    if stype == "fixed_interval":
        v = int(task.get("interval_value", 1) or 1)
        u = task.get("interval_unit", "days")
        u_lbl = u[:-1] if v == 1 else u
        return f"Every {v} {u_lbl}"
    if stype == "monthly":
        return f"Monthly (day {task.get('month_day', 1)})"
    if stype == "yearly":
        m_name = calendar.month_abbr[int(task.get("yearly_month", 1) or 1)]
        return f"Yearly ({m_name} {task.get('yearly_day', 1)})"
    if stype == "weekly_target":
        wt = int(task.get("weekly_target", 1) or 1)
        return f"Min {wt}× / week (+bonus)"
    return "One-off"


def compute_chore_urgency(task, today=None):
    """Return 6-zone heat-spectrum urgency scale ('fresh' .. 'emergency') for recurring house chores."""
    if task.get("section") != "house" or task.get("status") != "active":
        return None
    stype = task.get("schedule_type", "one_off")
    if stype not in ("after_completion", "fixed_interval", "monthly", "yearly"):
        return None

    today = today or storage.get_today_date()
    val = max(1, int(task.get("interval_value", 1) or 1))
    unit = task.get("interval_unit", "days")
    if stype == "monthly":
        interval_days = 30
    elif stype == "yearly":
        interval_days = 365
    elif unit == "weeks":
        interval_days = val * 7
    elif unit == "months":
        interval_days = val * 30
    else:
        interval_days = val

    last_d = parse_iso_date(task.get("last_completed_date"))
    due_d = parse_iso_date(task.get("due_date"))
    if last_d:
        elapsed_days = (today - last_d).days
    elif due_d:
        elapsed_days = interval_days + (today - due_d).days
    else:
        elapsed_days = interval_days

    elapsed_days = max(0, elapsed_days)
    ratio = elapsed_days / max(1, interval_days)

    if ratio < 0.45:
        zone, label, level = "fresh", "Fresh", 1
    elif ratio < 0.75:
        zone, label, level = "good", "No Rush", 2
    elif ratio < 0.95:
        zone, label, level = "could", "Upcoming", 3
    elif ratio < 1.20:
        zone, label, level = "should", "Action Needed", 4
    elif ratio < 1.60:
        zone, label, level = "needs", "Critical", 5
    else:
        zone, label, level = "emergency", "Code Red", 6

    return {
        "zone": zone,
        "label": label,
        "level": level,
        "pct": min(100, max(6, round((ratio / 1.6) * 100))),
        "elapsed_days": elapsed_days,
        "interval_days": interval_days,
    }


def _weekly_counts_for_week(completions, today):
    """Count total completions per task_id from Monday of today's week through today."""
    week_start = today - timedelta(days=today.weekday())
    totals = {}
    if not isinstance(completions, dict):
        return totals
    for offset in range((today - week_start).days + 1):
        d_str = (week_start + timedelta(days=offset)).isoformat()
        rec = completions.get(d_str, {})
        if not isinstance(rec, dict):
            continue
        counts = rec.get("counts", {})
        if isinstance(counts, dict):
            for tid, cnt in counts.items():
                totals[tid] = totals.get(tid, 0) + max(0, int(cnt or 0))
    return totals


def hydrate_tasks(tasks, completions, settings, today=None, sync_progress=None):
    """Enrich tasks with today's status, overdue state, urgency zone, weekly progress, and Today-tab visibility."""
    today = today or storage.get_today_date()
    today_str = today.isoformat()
    today_is_weekend = today.weekday() in (5, 6)
    today_rec = completions.get(today_str, {}) if isinstance(completions, dict) else {}
    today_counts = today_rec.get("counts", {}) if isinstance(today_rec, dict) else {}
    today_dismissed = today_rec.get("dismissed", {}) if isinstance(today_rec, dict) else {}
    today_auto_synced = today_rec.get("auto_synced", {}) if isinstance(today_rec, dict) else {}
    week_counts_map = _weekly_counts_for_week(completions, today)
    sync_progress_map = sync_progress if isinstance(sync_progress, dict) else {}

    hydrated = []
    for raw in tasks:
        t = copy.deepcopy(raw)
        tid = t["id"]
        stype = t.get("schedule_type", "one_off")
        tpd = max(1, int(t.get("times_per_day", 1) or 1))
        raw_count = max(0, int(today_counts.get(tid, 0) or 0))
        count_today = raw_count if stype == "weekly_target" else min(tpd, raw_count)
        completed_today = (count_today >= 1) if stype == "weekly_target" else (count_today >= tpd)
        dismissed_today = tid in today_dismissed

        week_target = max(1, int(t.get("weekly_target", 1) or 1))
        week_count = week_counts_map.get(tid, 0)
        week_met = week_count >= week_target
        bonus_count = max(0, week_count - week_target)

        due_d = parse_iso_date(t.get("due_date"))
        planned_d = parse_iso_date(t.get("planned_day"))
        effective_d = planned_d or due_d

        is_scheduled = _is_scheduled_for_date(t, today)
        days_until_due = (effective_d - today).days if effective_d else None
        is_overdue = bool(
            t.get("status") == "active"
            and not completed_today
            and not dismissed_today
            and t.get("miss_behavior") == "rollover"
            and effective_d is not None
            and effective_d < today
        )
        days_overdue = (today - effective_d).days if is_overdue and effective_d else 0
        is_due_today = bool(
            t.get("status") == "active"
            and not completed_today
            and not dismissed_today
            and ((effective_d == today) or (t["section"] == "habits" and is_scheduled))
        )

        # Determine if task belongs in Today view
        show_in_today = False
        if t.get("status") == "archived":
            show_in_today = False
        elif completed_today or dismissed_today:
            show_in_today = True
        elif t.get("status") == "active":
            if stype == "weekly_target":
                show_in_today = (not week_met)
            elif t["section"] == "habits":
                show_in_today = is_scheduled
            elif t["section"] == "house":
                if stype in ("daily", "weekdays") and is_scheduled:
                    show_in_today = True
                elif planned_d == today:
                    show_in_today = True
                elif effective_d is not None and effective_d <= today:
                    if today_is_weekend or not t.get("weekend_preferred", True) or settings.get("show_weekday_house_chores"):
                        show_in_today = True
            elif t["section"] == "work":
                if planned_d == today or (due_d is not None and due_d <= today):
                    show_in_today = True

        subtasks = t.get("subtasks") or []
        sub_done = sum(1 for s in subtasks if s.get("done"))

        t["today_count"] = count_today
        t["completed_today"] = completed_today
        t["dismissed_today"] = dismissed_today
        t["is_scheduled_today"] = is_scheduled
        t["is_due_today"] = is_due_today
        t["is_overdue"] = is_overdue
        t["days_overdue"] = days_overdue
        t["days_until_due"] = days_until_due
        t["effective_date"] = effective_d.isoformat() if effective_d else None
        t["subtasks_done"] = sub_done
        t["subtasks_total"] = len(subtasks)
        t["show_in_today"] = show_in_today
        t["schedule_label"] = format_schedule_label(t)
        t["weekly_target"] = week_target
        t["week_count"] = week_count
        t["week_met"] = week_met
        t["bonus_count"] = bonus_count
        sp = sync_progress_map.get(tid)
        t["auto_synced"] = today_auto_synced.get(tid)
        t["auto_sync_label"] = sp.get("label") if sp else None
        t["auto_sync_source"] = sp.get("source") if sp else None
        t["urgency"] = compute_chore_urgency(t, today)
        hydrated.append(t)

    return hydrated


def _points_for_count(total_points, times_per_day, count):
    if count <= 0:
        return 0
    if count >= times_per_day:
        return int(total_points)
    return int(round((total_points * count) / times_per_day))


def compute_global_streak(completions, today=None):
    """Compute consecutive days (ending today or yesterday) with >= 1 completed item."""
    today = today or storage.get_today_date()
    completed_days = set()
    for d_str, rec in (completions or {}).items():
        if not isinstance(rec, dict):
            continue
        if int(rec.get("completed_count", 0) or 0) > 0 or int(rec.get("points", 0) or 0) > 0:
            d = parse_iso_date(d_str)
            if d:
                completed_days.add(d)

    if not completed_days:
        return 0, 0

    # Active streak
    active = 0
    cursor = today if today in completed_days else (today - timedelta(days=1))
    while cursor in completed_days:
        active += 1
        cursor -= timedelta(days=1)

    # Best streak
    sorted_days = sorted(completed_days)
    best = 1
    run = 1
    for i in range(1, len(sorted_days)):
        if (sorted_days[i] - sorted_days[i - 1]).days == 1:
            run += 1
            if run > best:
                best = run
        else:
            run = 1

    return active, best


def build_today_summary(hydrated_tasks, completions, settings, today=None):
    """Build compact summary metrics for hero card and Home card."""
    today = today or storage.get_today_date()
    today_str = today.isoformat()
    today_rec = completions.get(today_str, {}) if isinstance(completions, dict) else {}

    today_items = [t for t in hydrated_tasks if t.get("show_in_today") and not t.get("dismissed_today")]
    dismissed_count = sum(1 for t in hydrated_tasks if t.get("dismissed_today"))
    done_today = sum(1 for t in today_items if t.get("completed_today"))
    due_today = len(today_items)

    today_minutes_left = sum(
        int(t.get("estimated_minutes") or 0)
        for t in today_items
        if not t.get("completed_today")
    )
    work_minutes_left = sum(
        int(t.get("estimated_minutes") or 0)
        for t in hydrated_tasks
        if t.get("section") == "work"
        and t.get("status") == "active"
        and not t.get("completed_today")
        and not t.get("dismissed_today")
        and (t.get("show_in_today") or t.get("planned_day"))
    )
    overdue_count = sum(1 for t in hydrated_tasks if t.get("is_overdue"))
    points_today = int(today_rec.get("points", 0) or 0)
    daily_goal = int(settings.get("daily_points_goal", 100) or 100)
    active_streak, best_streak = compute_global_streak(completions, today)

    tasks_by_id = {t.get("id"): t for t in hydrated_tasks}

    def _section_points_for_rec(rec_obj):
        sec_pts = {"habits": 0, "house": 0, "work": 0}
        if not isinstance(rec_obj, dict):
            return sec_pts
        for tid, cnt in (rec_obj.get("counts") or {}).items():
            c_val = int(cnt or 0)
            if c_val <= 0:
                continue
            t_obj = tasks_by_id.get(tid)
            if not t_obj:
                continue
            sec = t_obj.get("section", "habits")
            if sec not in sec_pts:
                continue
            pts_total = int(t_obj.get("points", 10) or 10)
            if t_obj.get("schedule_type") == "weekly_target":
                sec_pts[sec] += c_val * pts_total
            else:
                tpd = max(1, int(t_obj.get("times_per_day", 1) or 1))
                sec_pts[sec] += _points_for_count(pts_total, tpd, c_val)
        return sec_pts

    today_sec_pts = _section_points_for_rec(today_rec)
    week_start = today - timedelta(days=today.weekday())
    week_sec_pts = {"habits": 0, "house": 0, "work": 0}
    cur_d = week_start
    while cur_d <= today:
        d_rec = completions.get(cur_d.isoformat()) if isinstance(completions, dict) else None
        if d_rec:
            day_pts = _section_points_for_rec(d_rec)
            for k in week_sec_pts:
                week_sec_pts[k] += day_pts[k]
        cur_d += timedelta(days=1)

    habits_goal = int(settings.get("habits_daily_goal", 50) or 50)
    life_goal = int(settings.get("life_weekly_goal", 100) or 100)
    work_goal = int(settings.get("work_weekly_goal", 250) or 250)
    section_goals = {
        "habits": {
            "points": today_sec_pts["habits"],
            "goal": habits_goal,
            "pct": min(100, round((today_sec_pts["habits"] / habits_goal) * 100)) if habits_goal else 0,
            "period": "today",
        },
        "house": {
            "points": week_sec_pts["house"],
            "goal": life_goal,
            "pct": min(100, round((week_sec_pts["house"] / life_goal) * 100)) if life_goal else 0,
            "period": "week",
        },
        "work": {
            "points": week_sec_pts["work"],
            "goal": work_goal,
            "pct": min(100, round((week_sec_pts["work"] / work_goal) * 100)) if work_goal else 0,
            "period": "week",
        },
    }

    return {
        "date": today_str,
        "done_today": done_today,
        "due_today": due_today,
        "dismissed_today": dismissed_count,
        "completion_pct": round((done_today / due_today) * 100) if due_today else 0,
        "points_today": points_today,
        "daily_goal": daily_goal,
        "points_pct": min(100, round((points_today / daily_goal) * 100)) if daily_goal else 0,
        "section_goals": section_goals,
        "streak": active_streak,
        "best_streak": best_streak,
        "overdue_count": overdue_count,
        "today_minutes_left": today_minutes_left,
        "work_minutes_left": work_minutes_left,
    }


def _target_week_monday(today):
    """Return the Monday ISO date for the week being planned (next Monday on Fridays)."""
    wd = today.weekday()
    if wd == 4:
        return (today + timedelta(days=3)).isoformat()
    return (today - timedelta(days=wd)).isoformat()


def get_planner_prompts(today=None, settings=None, tasks=None):
    """Return contextual planner banners and 'Plan' vs 'Review / Edit Plan' labels."""
    today = today or storage.get_today_date()
    settings = settings if settings is not None else storage.load_settings()
    tasks = tasks if tasks is not None else storage.load_tasks()

    wd = today.weekday()  # Mon=0 .. Sun=6
    sat, sun = upcoming_weekend_dates(today)
    sat_str, sun_str = sat.isoformat(), sun.isoformat()
    is_friday = wd == 4

    has_weekend_plan = (settings.get("last_weekend_plan_for") == sat_str) or any(
        t.get("section") == "house"
        and t.get("status") == "active"
        and t.get("planned_day") in (sat_str, sun_str)
        for t in tasks
    )
    target_monday = _target_week_monday(today)
    has_week_plan = settings.get("last_week_plan_for") == target_monday

    if is_friday:
        week_label = "Edit Next Week (Work)" if has_week_plan else "Plan Next Week (Work)"
    else:
        week_label = "Edit Work Week Plan" if has_week_plan else "Plan Work Week"

    weekend_label = "Review / Edit Weekend Plan" if has_weekend_plan else "Plan My Weekend"

    return {
        "show_weekend_prompt": wd in (3, 4),  # Thursday or Friday
        "show_week_prompt": wd in (4, 0),     # Friday or Monday
        "show_review_prompt": wd in (4, 6),   # Friday or Sunday
        "is_friday": is_friday,
        "has_weekend_plan": has_weekend_plan,
        "has_week_plan": has_week_plan,
        "weekend_planner_label": weekend_label,
        "week_planner_label": week_label,
        "weekend_sat": sat_str,
        "weekend_sun": sun_str,
        "weekday": wd,
    }


def _count_meals_today(today_str):
    """Count distinct daily meal slots (breakfast/lunch/dinner with calories > 0) and total food entries today."""
    if not FOOD_LOGS_FILE or not os.path.exists(FOOD_LOGS_FILE):
        return 0, 0
    try:
        with open(FOOD_LOGS_FILE, "r", encoding="utf-8") as f:
            logs = json.load(f)
        if not isinstance(logs, list):
            return 0, 0
        slots = set()
        fallback_unslotted = 0
        total_entries = 0
        for e in logs:
            if not isinstance(e, dict) or e.get("date") != today_str:
                continue
            total_entries += 1
            if float(e.get("calories") or 0) <= 0:
                continue
            t_str = str(e.get("time") or "").strip()
            hour = None
            if ":" in t_str:
                try:
                    hour = int(t_str.split(":", 1)[0])
                except (ValueError, TypeError):
                    hour = None
            if hour is not None and 4 <= hour < 11:
                slots.add("breakfast")
            elif hour is not None and 11 <= hour < 16:
                slots.add("lunch")
            elif hour is not None and 16 <= hour <= 23:
                slots.add("dinner")
            else:
                fallback_unslotted += 1
        meal_slots = min(3, len(slots) + fallback_unslotted)
        return meal_slots, total_entries
    except Exception:
        return 0, 0


def _read_garmin_month_day(cache_dir, today):
    """Read a single date record from a monthly garmin_cache/<metric>/<YYYY-MM>.json file."""
    if not cache_dir or not os.path.isdir(cache_dir):
        return {}
    fpath = os.path.join(cache_dir, f"{today.strftime('%Y-%m')}.json")
    if not os.path.exists(fpath):
        return {}
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            month_data = json.load(f)
        if isinstance(month_data, dict):
            rec = month_data.get(today.isoformat())
            return rec if isinstance(rec, dict) else {}
    except Exception:
        pass
    return {}


def _get_hydration_oz_today(today):
    """Return today's Garmin hydration intake in fluid ounces (0.0 if unavailable)."""
    rec = _read_garmin_month_day(HYDRATION_DIR, today)
    try:
        intake_ml = float(rec.get("intake") or 0)
    except (ValueError, TypeError):
        intake_ml = 0.0
    if intake_ml <= 0:
        return 0.0
    return round(intake_ml / 29.5735, 1)


def _get_steps_today(today):
    """Return today's Garmin step count from steps/ and stats/ monthly caches."""
    steps_rec = _read_garmin_month_day(STEPS_DIR, today)
    stats_rec = _read_garmin_month_day(STATS_DIR, today)
    best = 0
    for rec in (steps_rec, stats_rec):
        for key in ("totalSteps", "steps"):
            try:
                val = int(float(rec.get(key) or 0))
                if val > best:
                    best = val
            except (ValueError, TypeError):
                continue
    return best


def _get_garmin_week_workout_details(today):
    """Return (run_distances_mi, ride_distances_mi) for distinct workouts from Monday through today."""
    week_start = today - timedelta(days=today.weekday())
    week_start_str = week_start.isoformat()
    today_str = today.isoformat()
    runs = {}
    rides = {}

    if not ACTIVITIES_DIR or not os.path.isdir(ACTIVITIES_DIR):
        return [], []

    try:
        from fitness.garmin_client import is_cycling_activity, is_running_activity
    except Exception:
        is_cycling_activity = None
        is_running_activity = None

    month_keys = {today.strftime("%Y-%m"), week_start.strftime("%Y-%m")}
    for mk in month_keys:
        fpath = os.path.join(ACTIVITIES_DIR, f"{mk}.json")
        if not os.path.exists(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue
            for day_key, acts in data.items():
                d_str = str(day_key)[:10]
                if not (week_start_str <= d_str <= today_str) or not isinstance(acts, list):
                    continue
                for act in acts:
                    if not isinstance(act, dict):
                        continue
                    aid = str(act.get("activityId") or act.get("startTimeLocal") or f"{d_str}_{act.get('activityName', '')}")
                    dist_m = float(act.get("distance") or 0.0)
                    dist_mi = dist_m / 1609.34
                    at = act.get("activityType") or act.get("activityTypeDTO")
                    tk = str(at.get("typeKey", "") if isinstance(at, dict) else (at or "")).lower()
                    if any(k in tk for k in ("cycling", "cycl", "bike", "biking", "virtual_ride", "indoor_cycling")):
                        rides[aid] = max(rides.get(aid, 0.0), dist_mi)
                    elif any(k in tk for k in ("running", "run", "treadmill", "trail_running")):
                        runs[aid] = max(runs.get(aid, 0.0), dist_mi)
                    elif is_cycling_activity and is_cycling_activity(act):
                        rides[aid] = max(rides.get(aid, 0.0), dist_mi)
                    elif is_running_activity and is_running_activity(act):
                        runs[aid] = max(runs.get(aid, 0.0), dist_mi)
                    else:
                        an = str(act.get("activityName", "")).lower()
                        if any(k in an for k in ("ride", "cycling", "bike", "zwift", "peloton", "trainerroad")):
                            rides[aid] = max(rides.get(aid, 0.0), dist_mi)
                        elif re.search(r"\b(run|running|jog|treadmill)\b", an):
                            runs[aid] = max(runs.get(aid, 0.0), dist_mi)
        except Exception:
            continue

    return list(runs.values()), list(rides.values())


def _count_garmin_week_workouts(today):
    """Count distinct running and cycling activities from Monday through today using local garmin_cache."""
    run_dists, ride_dists = _get_garmin_week_workout_details(today)
    return len(run_dists), len(ride_dists)


def _detect_fitness_link(task):
    """Classify an active habit into one of the 4 Fitness-linked trackers, or return None."""
    if task.get("status") != "active":
        return None
    low = (task.get("title") or "").lower()
    stype = task.get("schedule_type", "one_off")
    section = task.get("section", "habits")

    iv = int(task.get("interval_value", 1) or 1)
    iu = str(task.get("interval_unit", "days") or "days").lower()
    is_weekly_interval = stype in ("fixed_interval", "after_completion") and (
        (iu.startswith("week") and iv == 1) or (iu.startswith("day") and iv == 7)
    )

    is_weekly_ctx = (
        stype in ("weekly_target", "weekly")
        or is_weekly_interval
        or any(k in low for k in ("weekly", "a week", "per week", "/wk", "/week", "per wk", "this week"))
        or bool(re.search(r"\b(wk|week)\b", low))
    )
    has_run = any(k in low for k in ("run", "jog", "5k", "10k", "treadmill", "marathon"))
    has_bike = any(k in low for k in ("bike", "ride", "cycl", "zwift"))

    # Allow weekly run/bike goals even if placed outside 'habits', but keep daily trackers in 'habits'
    if section != "habits" and not (is_weekly_ctx and (has_run or has_bike)):
        return None

    if is_weekly_ctx and (has_run or has_bike):
        min_miles = 0.0
        mm = re.search(r'(\d+(?:\.\d+)?)\s*(?:mi|mile|miles)\b', low)
        if mm:
            min_miles = float(mm.group(1))
        elif re.search(r'\b10k\b', low):
            min_miles = 6.2
        elif re.search(r'\b5k\b', low):
            min_miles = 3.1
        elif re.search(r'\bhalf\s*marathon\b', low):
            min_miles = 13.1
        elif re.search(r'\bmarathon\b', low):
            min_miles = 26.2

        if has_run and has_bike:
            return "run_and_bike", {"min_miles": min_miles}
        if has_run:
            return "run", {"min_miles": min_miles}
        return "bike", {"min_miles": min_miles}

    if section != "habits":
        return None

    if any(k in low for k in ("log food", "food log", "log meal", "3 meal", "meals", "track food", "track meal")):
        return "meals", {"require_three": ("3" in low or "all meal" in low or "meals" in low)}

    if any(k in low for k in ("water", "hydrat", "96oz", "96 oz")) or ("drink" in low and "oz" in low):
        m = re.search(r'(\d+(?:\.\d+)?)\s*oz', low)
        target_oz = float(m.group(1)) if m else 96.0
        return "water", {"target_oz": max(1.0, target_oz)}

    if "step" in low:
        target_steps = 10000
        km = re.search(r'(\d+(?:\.\d+)?)\s*k\b', low)
        if km:
            target_steps = max(100, int(round(float(km.group(1)) * 1000)))
        else:
            sm = re.search(r'(\d[\d,]{2,})', low)
            if sm:
                try:
                    target_steps = max(100, int(sm.group(1).replace(",", "")))
                except ValueError:
                    target_steps = 10000
        return "steps", {"target_steps": target_steps}

    return None


def _ensure_today_completion_record(completions, today_str):
    rec = completions.setdefault(today_str, {
        "counts": {},
        "points": 0,
        "completed_count": 0,
        "completed_sections": {},
        "undo_meta": {},
        "dismissed": {},
        "auto_synced": {},
        "manual_override": {},
    })
    rec.setdefault("counts", {})
    rec.setdefault("completed_sections", {})
    rec.setdefault("dismissed", {})
    rec.setdefault("auto_synced", {})
    rec.setdefault("manual_override", {})
    return rec


def _resolve_target_date(target_date=None):
    """Parse an optional YYYY-MM-DD/date target_date, ensuring it is not in the future or >90d old."""
    real_today = storage.get_today_date()
    if target_date is None or target_date == "":
        return real_today
    parsed = parse_iso_date(target_date)
    if not parsed:
        raise ValueError("Invalid date format (expected YYYY-MM-DD)")
    if parsed > real_today:
        raise ValueError("Cannot log or view completions for a future date")
    if (real_today - parsed).days > 90:
        raise ValueError("Cannot edit history older than 90 days")
    return parsed


def _apply_auto_daily_progress(t, completions, today, target_c, source_tag):
    """Apply daily auto-sync increment with streak & point accounting. Returns True if mutated."""
    today_str = today.isoformat()
    rec = _ensure_today_completion_record(completions, today_str)
    tid = t["id"]
    tpd = max(1, int(t.get("times_per_day", 1) or 1))
    pts_total = int(t.get("points", 10) or 10)
    counts = rec["counts"]
    old_c = max(0, min(tpd, int(counts.get(tid, 0) or 0)))
    clamped = max(0, min(tpd, int(target_c)))
    if clamped <= old_c:
        return False

    pts_delta = _points_for_count(pts_total, tpd, clamped) - _points_for_count(pts_total, tpd, old_c)
    counts[tid] = clamped
    rec["points"] = int(rec.get("points", 0) or 0) + pts_delta
    rec["auto_synced"][tid] = source_tag
    if old_c < tpd <= clamped:
        prev_done = parse_iso_date(t.get("last_completed_date"))
        if prev_done == today:
            new_streak = max(1, int(t.get("streak", 0) or 0))
        elif prev_done and prev_done > today:
            new_streak = int(t.get("streak", 0) or 0) + 1
        elif prev_done and (today - prev_done).days <= 2:
            new_streak = int(t.get("streak", 0) or 0) + 1
        else:
            new_streak = 1
        t["streak"] = new_streak
        t["best_streak"] = max(int(t.get("best_streak", 0) or 0), new_streak)
        t["total_completions"] = int(t.get("total_completions", 0) or 0) + 1
        if not prev_done or today > prev_done:
            t["last_completed_date"] = today_str
            t["planned_day"] = None
            stype = t.get("schedule_type", "one_off")
            if stype in ("after_completion", "fixed_interval", "monthly", "yearly"):
                t["due_date"] = compute_next_due_date(t, today)
        rec["completed_sections"][tid] = t.get("section") or "habits"
        rec["completed_count"] = len(rec["completed_sections"])
    t["updated_at"] = storage.get_now_iso()
    return True


def _apply_auto_weekly_progress(t, completions, today, garmin_cnt, cur_week_cnt, source_tag):
    """Apply weekly auto-sync increment with bonus support & streak accounting. Returns True if mutated."""
    if garmin_cnt <= cur_week_cnt:
        return False
    today_str = today.isoformat()
    rec = _ensure_today_completion_record(completions, today_str)
    tid = t["id"]
    pts_total = int(t.get("points", 10) or 10)
    counts = rec["counts"]
    add_cnt = garmin_cnt - cur_week_cnt
    old_c = max(0, int(counts.get(tid, 0) or 0))
    new_c = min(10, old_c + add_cnt)
    actual_add = new_c - old_c
    if actual_add <= 0:
        return False

    counts[tid] = new_c
    rec["points"] = int(rec.get("points", 0) or 0) + (actual_add * pts_total)
    rec["auto_synced"][tid] = source_tag
    if old_c == 0:
        new_streak = max(1, int(t.get("streak", 0) or 0) + 1)
        t["streak"] = new_streak
        t["best_streak"] = max(int(t.get("best_streak", 0) or 0), new_streak)
        rec["completed_sections"][tid] = t.get("section") or "habits"
        rec["completed_count"] = len(rec["completed_sections"])
    t["total_completions"] = int(t.get("total_completions", 0) or 0) + actual_add
    t["last_completed_date"] = today_str
    t["updated_at"] = storage.get_now_iso()
    return True


def sync_external_habit_progress(tasks, completions, today):
    """Auto-sync the 4 Fitness-linked habits (meals, water, steps, weekly run/bike) and return live progress metadata."""
    today_str = today.isoformat()
    meal_slots, total_food = _count_meals_today(today_str)
    water_oz = _get_hydration_oz_today(today)
    steps_today = _get_steps_today(today)
    run_dists, ride_dists = _get_garmin_week_workout_details(today)
    runs_week = len(run_dists)
    rides_week = len(ride_dists)
    week_start = today - timedelta(days=today.weekday())

    today_rec = completions.get(today_str, {}) if isinstance(completions, dict) else {}
    dismissed_map = today_rec.get("dismissed", {}) if isinstance(today_rec, dict) else {}
    manual_override = today_rec.get("manual_override", {}) if isinstance(today_rec, dict) else {}
    week_counts_map = _weekly_counts_for_week(completions, today)

    sync_progress = {}
    changed = False

    for t in tasks:
        detected = _detect_fitness_link(t)
        if not detected:
            continue
        tid = t.get("id")
        kind, meta = detected
        tpd = max(1, int(t.get("times_per_day", 1) or 1))
        stype = t.get("schedule_type", "one_off")
        can_mutate = (tid not in dismissed_map and tid not in manual_override)

        if kind == "meals":
            target_c = min(tpd, meal_slots) if tpd >= 2 else (1 if (meal_slots >= 3 if meta.get("require_three") else (meal_slots >= 1 or total_food >= 1)) else 0)
            sync_progress[tid] = {
                "source": "nutrition",
                "label": f"{meal_slots}/3 meals",
                "met": (meal_slots >= 3) if (tpd >= 2 or meta.get("require_three")) else (meal_slots >= 1 or total_food >= 1),
            }
            if can_mutate and target_c > 0:
                changed = _apply_auto_daily_progress(t, completions, today, target_c, "nutrition") or changed

        elif kind == "water":
            target_oz = meta.get("target_oz", 96.0)
            oz_met = (water_oz + 0.5) >= target_oz
            if tpd == 1:
                target_c = 1 if oz_met else 0
            else:
                step_oz = target_oz / tpd
                target_c = tpd if oz_met else min(tpd - 1, int((water_oz + 0.5) / step_oz))
            sync_progress[tid] = {
                "source": "garmin",
                "label": f"{int(round(water_oz))}/{int(round(target_oz))} oz",
                "met": oz_met,
            }
            if can_mutate and target_c > 0:
                changed = _apply_auto_daily_progress(t, completions, today, target_c, "garmin") or changed

        elif kind == "steps":
            target_steps = meta.get("target_steps", 10000)
            steps_met = steps_today >= target_steps
            if tpd == 1:
                target_c = 1 if steps_met else 0
            else:
                target_c = tpd if steps_met else min(tpd - 1, int(steps_today / (target_steps / tpd)))
            sync_progress[tid] = {
                "source": "garmin",
                "label": f"{steps_today:,}/{target_steps:,} steps",
                "met": steps_met,
            }
            if can_mutate and target_c > 0:
                changed = _apply_auto_daily_progress(t, completions, today, target_c, "garmin") or changed

        elif kind == "run":
            w_target = max(1, int(t.get("weekly_target", 1) or 1))
            min_miles = float(meta.get("min_miles", 0.0) or 0.0)
            qualifying_runs = [d for d in run_dists if d >= max(0.0, min_miles - 0.02)] if min_miles > 0 else run_dists
            qual_cnt = len(qualifying_runs)
            if min_miles > 0:
                best_mi = max(run_dists) if run_dists else 0.0
                lbl = f"{qual_cnt} run ({max(qualifying_runs):.1f} mi)/wk" if qual_cnt > 0 else (f"0/{w_target} ≥{min_miles:g}mi (best {best_mi:.1f}mi)" if best_mi > 0 else f"0/{w_target} ≥{min_miles:g}mi/wk")
            else:
                lbl = f"{qual_cnt} run{'s' if qual_cnt != 1 else ''}/wk"
            sync_progress[tid] = {
                "source": "garmin",
                "label": lbl,
                "met": qual_cnt >= w_target,
            }
            if can_mutate:
                if stype in ("weekly_target", "weekly") and qual_cnt > 0:
                    changed = _apply_auto_weekly_progress(t, completions, today, qual_cnt, week_counts_map.get(tid, 0), "garmin") or changed
                elif stype in ("fixed_interval", "after_completion") and qual_cnt >= w_target:
                    last_done = parse_iso_date(t.get("last_completed_date"))
                    already_done_this_week = (week_counts_map.get(tid, 0) > 0) or (last_done is not None and last_done >= week_start)
                    if not already_done_this_week:
                        changed = _apply_auto_daily_progress(t, completions, today, tpd, "garmin") or changed
                elif stype not in ("weekly_target", "weekly", "fixed_interval", "after_completion") and qual_cnt >= w_target:
                    changed = _apply_auto_daily_progress(t, completions, today, tpd, "garmin") or changed

        elif kind == "bike":
            w_target = max(1, int(t.get("weekly_target", 1) or 1))
            sync_progress[tid] = {
                "source": "garmin",
                "label": f"{rides_week} ride{'s' if rides_week != 1 else ''}/wk",
                "met": rides_week >= w_target,
            }
            if can_mutate:
                if stype in ("weekly_target", "weekly") and rides_week > 0:
                    changed = _apply_auto_weekly_progress(t, completions, today, rides_week, week_counts_map.get(tid, 0), "garmin") or changed
                elif stype not in ("weekly_target", "weekly") and rides_week >= w_target:
                    changed = _apply_auto_daily_progress(t, completions, today, tpd, "garmin") or changed

        elif kind == "run_and_bike":
            both_met = runs_week >= 1 and rides_week >= 1
            sync_progress[tid] = {
                "source": "garmin",
                "label": f"{runs_week} run · {rides_week} ride",
                "met": both_met,
            }
            if can_mutate:
                if stype == "weekly_target":
                    w_target = max(1, int(t.get("weekly_target", 1) or 1))
                    target_w = (min(1, runs_week) + min(1, rides_week)) if w_target >= 2 else (1 if both_met else 0)
                    if target_w > 0:
                        changed = _apply_auto_weekly_progress(t, completions, today, target_w, week_counts_map.get(tid, 0), "garmin") or changed
                else:
                    target_c = (min(1, runs_week) + min(1, rides_week)) if tpd >= 2 else (1 if both_met else 0)
                    if target_c > 0:
                        changed = _apply_auto_daily_progress(t, completions, today, target_c, "garmin") or changed

    if changed:
        storage.save_tasks(tasks)
        storage.save_completions(completions)
    return sync_progress


def get_cached_weather_cue(today=None):
    """Return lightweight cached weather cue (no network calls) for outdoor house chores."""
    today = today or storage.get_today_date()
    sat, _ = upcoming_weekend_dates(today)
    sat_str = sat.isoformat()

    cue = {"saturday": None, "sunday": None, "today": None}
    if _WEATHER_CACHE["data"] and _WEATHER_CACHE["data"].get("sat_date") == sat_str:
        w = _WEATHER_CACHE["data"]
        cue["saturday"] = w.get("saturday")
        cue["sunday"] = w.get("sunday")

    ed_path = os.path.join(NEWSPAPER_DATA_DIR, "editions", f"{today.isoformat()}.json")
    if os.path.exists(ed_path):
        try:
            with open(ed_path, "r", encoding="utf-8") as f:
                ed = json.load(f)
            if isinstance(ed, dict) and isinstance(ed.get("weather"), dict):
                cue["today"] = ed["weather"]
        except Exception:
            pass
    return cue


def get_full_state(target_date=None):
    """Return full Task Manager state payload for the UI, optionally for a past date."""
    real_today = storage.get_today_date()
    view_date = _resolve_target_date(target_date)
    tasks = storage.load_tasks()
    projects = storage.load_projects()
    completions = storage.load_completions()
    settings = storage.load_settings()

    sync_progress = sync_external_habit_progress(tasks, completions, view_date)

    hydrated = hydrate_tasks(tasks, completions, settings, view_date, sync_progress=sync_progress)
    summary = build_today_summary(hydrated, completions, settings, view_date)
    # Keep global streak anchored to real today so backfilling yesterday updates today's streak live
    if view_date < real_today:
        active_streak, best_streak = compute_global_streak(completions, real_today)
        summary["streak"] = active_streak
        summary["best_streak"] = best_streak
    prompts = get_planner_prompts(real_today, settings=settings, tasks=tasks)

    return {
        "today": real_today.isoformat(),
        "active_date": view_date.isoformat(),
        "is_past_date": view_date < real_today,
        "tasks": hydrated,
        "projects": projects,
        "settings": settings,
        "today_summary": summary,
        "planner_prompts": prompts,
        "weather_cue": get_cached_weather_cue(real_today),
    }


def get_tasks_home_summary():
    """Lightweight summary for /api/home_summary."""
    today = storage.get_today_date()
    tasks = storage.load_tasks()
    completions = storage.load_completions()
    settings = storage.load_settings()
    sync_progress = sync_external_habit_progress(tasks, completions, today)
    hydrated = hydrate_tasks(tasks, completions, settings, today, sync_progress=sync_progress)
    summary = build_today_summary(hydrated, completions, settings, today)
    summary["total_tasks"] = sum(1 for t in tasks if t.get("status") in ("active", "backlog"))
    return summary


def create_task(payload):
    tasks = storage.load_tasks()
    data = dict(payload or {})
    if "sort_order" not in data or data["sort_order"] is None:
        max_order = max((int(t.get("sort_order", 0) or 0) for t in tasks), default=0)
        data["sort_order"] = max_order + 10
    task = normalize_task(data)
    tasks.append(task)
    storage.save_tasks(tasks)
    return task


def reorder_tasks(ordered_ids, status_overrides=None, project_overrides=None, time_of_day_overrides=None):
    """Persist new drag-and-drop sort_order and optional status, project, or time-of-day transitions."""
    if ordered_ids is None:
        ordered_ids = []
    if not isinstance(ordered_ids, list):
        raise ValueError("ordered_ids must be a list")
    overrides = status_overrides if isinstance(status_overrides, dict) else {}
    proj_overrides = project_overrides if isinstance(project_overrides, dict) else {}
    tod_overrides = time_of_day_overrides if isinstance(time_of_day_overrides, dict) else {}

    tasks = storage.load_tasks()
    valid_project_ids = {p.get("id") for p in storage.load_projects()}
    by_id = {t.get("id"): t for t in tasks}
    now_iso = storage.get_now_iso()
    updated_ids = set()

    for idx, tid in enumerate(ordered_ids):
        t = by_id.get(tid)
        if not t:
            continue
        t["sort_order"] = (idx + 1) * 10
        updated_ids.add(tid)

    all_override_ids = set(overrides.keys()) | set(proj_overrides.keys()) | set(tod_overrides.keys())
    for tid in all_override_ids:
        t = by_id.get(tid)
        if not t:
            continue
        if tid in overrides and overrides[tid] in ("active", "backlog"):
            new_st = overrides[tid]
            t["status"] = new_st
            if new_st == "backlog":
                t["planned_day"] = None
            updated_ids.add(tid)
        if tid in proj_overrides:
            new_pid = proj_overrides[tid]
            if new_pid in valid_project_ids:
                t["project_id"] = new_pid
                updated_ids.add(tid)
            elif new_pid in (None, ""):
                t["project_id"] = None
                updated_ids.add(tid)
        if tid in tod_overrides and tod_overrides[tid] in VALID_TIME_OF_DAY:
            t["time_of_day"] = tod_overrides[tid]
            updated_ids.add(tid)

    for tid in updated_ids:
        by_id[tid]["updated_at"] = now_iso

    storage.save_tasks(tasks)
    return len(updated_ids)


def get_week_review_data():
    """Aggregate Monday-through-today accomplishments and unfinished active work for Week Review."""
    today = storage.get_today_date()
    week_start = today - timedelta(days=today.weekday())
    week_start_str = week_start.isoformat()
    today_str = today.isoformat()

    tasks = storage.load_tasks()
    completions = storage.load_completions()
    settings = storage.load_settings()
    hydrated = hydrate_tasks(tasks, completions, settings, today)

    points_week = 0
    total_completed = 0
    completed_by_section = {"work": 0, "house": 0, "habits": 0}
    completed_task_ids = set()

    for offset in range((today - week_start).days + 1):
        d_str = (week_start + timedelta(days=offset)).isoformat()
        rec = completions.get(d_str, {}) if isinstance(completions, dict) else {}
        points_week += int(rec.get("points", 0) or 0)
        sec_map = rec.get("completed_sections", {}) if isinstance(rec, dict) else {}
        for tid, sec in sec_map.items():
            completed_task_ids.add(tid)
            if sec in completed_by_section:
                completed_by_section[sec] += 1
                total_completed += 1

    completed_tasks = []
    for t in hydrated:
        last_d = t.get("last_completed_date") or ""
        if (last_d and week_start_str <= last_d <= today_str) or (t["id"] in completed_task_ids):
            completed_tasks.append({
                "id": t["id"],
                "title": t["title"],
                "section": t["section"],
                "points": t.get("points", 10),
                "estimated_minutes": t.get("estimated_minutes"),
                "estimated_unit": t.get("estimated_unit"),
                "last_completed_date": last_d or today_str,
            })

    completed_tasks.sort(key=lambda x: (x["last_completed_date"], x["section"]), reverse=True)
    work_minutes_done = sum(
        int(item.get("estimated_minutes") or 0)
        for item in completed_tasks
        if item["section"] == "work"
    )

    unfinished_work = [
        t for t in hydrated
        if t.get("section") == "work" and t.get("status") == "active" and not t.get("completed_today")
    ]
    unfinished_work.sort(key=lambda t: (int(t.get("sort_order", 1000) or 1000), int(t.get("priority", 3) or 3)))

    active_streak, _ = compute_global_streak(completions, today)

    return {
        "week_start": week_start_str,
        "week_end": today_str,
        "points_week": points_week,
        "total_completed": total_completed,
        "completed_by_section": completed_by_section,
        "work_minutes_done": work_minutes_done,
        "streak": active_streak,
        "completed_tasks": completed_tasks,
        "unfinished_work": unfinished_work,
    }


def update_task(task_id, payload):
    tasks = storage.load_tasks()
    for idx, existing in enumerate(tasks):
        if existing.get("id") == task_id:
            updated = normalize_task(payload, existing=existing)
            tasks[idx] = updated
            storage.save_tasks(tasks)
            return updated
    return None


def delete_task(task_id):
    tasks = storage.load_tasks()
    new_tasks = [t for t in tasks if t.get("id") != task_id]
    if len(new_tasks) == len(tasks):
        return False
    storage.save_tasks(new_tasks)
    return True


def toggle_subtask(task_id, subtask_id):
    tasks = storage.load_tasks()
    for t in tasks:
        if t.get("id") == task_id:
            for sub in t.get("subtasks") or []:
                if sub.get("id") == subtask_id:
                    sub["done"] = not bool(sub.get("done"))
                    t["updated_at"] = storage.get_now_iso()
                    storage.save_tasks(tasks)
                    return t
    return None


def toggle_completion(task_id, delta=1, target_date=None):
    """Increment/decrement completion count for a task on target_date (default today), updating points, streaks, and next due."""
    real_today = storage.get_today_date()
    today = _resolve_target_date(target_date)
    today_str = today.isoformat()
    is_past = today < real_today
    tasks = storage.load_tasks()
    completions = storage.load_completions()
    settings = storage.load_settings()

    target_idx = next((i for i, t in enumerate(tasks) if t.get("id") == task_id), None)
    if target_idx is None:
        return None

    # Pre-check Today summary before mutation for celebration detection
    pre_hydrated = hydrate_tasks(tasks, completions, settings, today)
    pre_summary = build_today_summary(pre_hydrated, completions, settings, today)

    task = tasks[target_idx]
    stype = task.get("schedule_type", "one_off")
    tpd = max(1, int(task.get("times_per_day", 1) or 1))
    pts_total = int(task.get("points", 10) or 10)

    rec = completions.setdefault(today_str, {
        "counts": {},
        "points": 0,
        "completed_count": 0,
        "completed_sections": {},
        "undo_meta": {},
        "dismissed": {},
    })
    counts = rec.setdefault("counts", {})
    sections_map = rec.setdefault("completed_sections", {})
    undo_meta = rec.setdefault("undo_meta", {})
    dismissed_map = rec.setdefault("dismissed", {})
    manual_override = rec.setdefault("manual_override", {})

    if int(delta) > 0:
        dismissed_map.pop(task_id, None)
        manual_override.pop(task_id, None)
    elif int(delta) < 0:
        manual_override[task_id] = True

    if stype == "weekly_target":
        old_count = max(0, int(counts.get(task_id, 0) or 0))
        new_count = max(0, min(10, old_count + int(delta)))
        if new_count == old_count:
            return {
                "task": task,
                "celebrate": None,
                "points_delta": 0,
                "state": get_full_state(target_date=today),
            }
        pts_delta = (new_count - old_count) * pts_total
        rec["points"] = max(0, int(rec.get("points", 0) or 0) + pts_delta)
        if new_count > 0:
            counts[task_id] = new_count
        else:
            counts.pop(task_id, None)

        if old_count == 0 and new_count >= 1:
            undo_meta[task_id] = {
                "due_date": task.get("due_date"),
                "planned_day": task.get("planned_day"),
                "status": task.get("status"),
                "last_completed_date": task.get("last_completed_date"),
                "streak": task.get("streak", 0),
                "best_streak": task.get("best_streak", 0),
                "total_completions": task.get("total_completions", 0),
            }
            new_streak = max(1, int(task.get("streak", 0) or 0) + 1)
            task["streak"] = new_streak
            task["best_streak"] = max(int(task.get("best_streak", 0) or 0), new_streak)
            existing_lcd = parse_iso_date(task.get("last_completed_date"))
            if not existing_lcd or today > existing_lcd:
                task["last_completed_date"] = today_str
            sections_map[task_id] = task.get("section", "habits")
            rec["completed_count"] = len(sections_map)

        if new_count > old_count:
            task["total_completions"] = int(task.get("total_completions", 0) or 0) + (new_count - old_count)
            existing_lcd = parse_iso_date(task.get("last_completed_date"))
            if not existing_lcd or today > existing_lcd:
                task["last_completed_date"] = today_str
        elif new_count < old_count:
            if new_count == 0:
                snap = undo_meta.pop(task_id, None)
                if snap:
                    task["last_completed_date"] = snap.get("last_completed_date")
                    task["streak"] = int(snap.get("streak", 0) or 0)
                    task["best_streak"] = int(snap.get("best_streak", 0) or 0)
                    task["total_completions"] = int(snap.get("total_completions", 0) or 0)
                else:
                    task["total_completions"] = max(0, int(task.get("total_completions", 0) or 0) - 1)
                sections_map.pop(task_id, None)
                rec["completed_count"] = len(sections_map)
            else:
                task["total_completions"] = max(0, int(task.get("total_completions", 0) or 0) - (old_count - new_count))
        task["updated_at"] = storage.get_now_iso()
    else:
        old_count = max(0, min(tpd, int(counts.get(task_id, 0) or 0)))
        new_count = max(0, min(tpd, old_count + int(delta)))

        if new_count == old_count:
            return {
                "task": task,
                "celebrate": None,
                "points_delta": 0,
                "state": get_full_state(target_date=today),
            }

        old_pts = _points_for_count(pts_total, tpd, old_count)
        new_pts = _points_for_count(pts_total, tpd, new_count)
        pts_delta = new_pts - old_pts
        rec["points"] = max(0, int(rec.get("points", 0) or 0) + pts_delta)

        if new_count > 0:
            counts[task_id] = new_count
        else:
            counts.pop(task_id, None)

        was_done = old_count >= tpd
        now_done = new_count >= tpd

        if not was_done and now_done:
            # Save undo snapshot before advancing dates/streaks
            undo_meta[task_id] = {
                "due_date": task.get("due_date"),
                "planned_day": task.get("planned_day"),
                "status": task.get("status"),
                "last_completed_date": task.get("last_completed_date"),
                "streak": task.get("streak", 0),
                "best_streak": task.get("best_streak", 0),
                "total_completions": task.get("total_completions", 0),
            }

            prev_done = parse_iso_date(task.get("last_completed_date"))
            if prev_done == today:
                new_streak = max(1, int(task.get("streak", 0) or 0))
            elif prev_done and prev_done > today:
                new_streak = int(task.get("streak", 0) or 0) + 1
            elif prev_done and (today - prev_done).days <= 2 and stype == "daily":
                new_streak = int(task.get("streak", 0) or 0) + 1
            elif prev_done and stype in ("weekdays", "after_completion", "fixed_interval", "monthly", "yearly"):
                new_streak = int(task.get("streak", 0) or 0) + 1
            else:
                new_streak = 1

            task["streak"] = new_streak
            task["best_streak"] = max(int(task.get("best_streak", 0) or 0), new_streak)
            task["total_completions"] = int(task.get("total_completions", 0) or 0) + 1
            if not prev_done or today > prev_done:
                task["last_completed_date"] = today_str
                task["planned_day"] = None

            if stype == "one_off":
                task["status"] = "completed"
            elif stype in ("after_completion", "fixed_interval", "monthly", "yearly"):
                if not prev_done or today >= prev_done:
                    task["due_date"] = compute_next_due_date(task, today)

            task["updated_at"] = storage.get_now_iso()
            sections_map[task_id] = task.get("section", "habits")
            rec["completed_count"] = len(sections_map)

        elif was_done and not now_done:
            # Undo full completion
            snap = undo_meta.pop(task_id, None)
            if snap:
                task["due_date"] = snap.get("due_date")
                task["planned_day"] = snap.get("planned_day")
                task["status"] = snap.get("status", "active")
                task["last_completed_date"] = snap.get("last_completed_date")
                task["streak"] = int(snap.get("streak", 0) or 0)
                task["best_streak"] = int(snap.get("best_streak", 0) or 0)
                task["total_completions"] = int(snap.get("total_completions", 0) or 0)
            else:
                if stype == "one_off" and task.get("status") == "completed":
                    task["status"] = "active"
                task["total_completions"] = max(0, int(task.get("total_completions", 0) or 0) - 1)
                task["streak"] = max(0, int(task.get("streak", 0) or 0) - 1)
            task["updated_at"] = storage.get_now_iso()
            sections_map.pop(task_id, None)
            rec["completed_count"] = len(sections_map)

    storage.save_tasks(tasks)
    storage.save_completions(completions)

    full_state = get_full_state(target_date=today)
    post_summary = full_state["today_summary"]

    celebrate = None
    if delta > 0 and not is_past:
        hit_all_today = (
            post_summary["due_today"] > 0
            and post_summary["done_today"] >= post_summary["due_today"]
            and pre_summary["done_today"] < pre_summary["due_today"]
        )
        hit_points_goal = (
            post_summary["points_today"] >= post_summary["daily_goal"]
            and pre_summary["points_today"] < pre_summary["daily_goal"]
        )
        if hit_all_today:
            celebrate = "all_today"
        elif hit_points_goal:
            celebrate = "daily_goal"

    return {
        "task": task,
        "celebrate": celebrate,
        "points_delta": pts_delta,
        "state": full_state,
    }


def dismiss_task_today(task_id, undo=False, target_date=None):
    """Mark a task 'Not Today' (failed/skipped for target_date) or undo dismissal."""
    real_today = storage.get_today_date()
    today = _resolve_target_date(target_date)
    today_str = today.isoformat()
    tasks = storage.load_tasks()
    completions = storage.load_completions()

    task = next((t for t in tasks if t.get("id") == task_id), None)
    if not task:
        return None

    rec = completions.setdefault(today_str, {
        "counts": {},
        "points": 0,
        "completed_count": 0,
        "completed_sections": {},
        "undo_meta": {},
        "dismissed": {},
    })
    dismissed_map = rec.setdefault("dismissed", {})

    if undo:
        info = dismissed_map.pop(task_id, None)
        if info and task.get("miss_behavior") == "reset_streak":
            task["streak"] = int(info.get("prev_streak", task.get("streak", 0)) or 0)
    else:
        if task_id not in dismissed_map:
            dismissed_map[task_id] = {
                "reason": "not_today",
                "prev_streak": int(task.get("streak", 0) or 0),
            }
            existing_lcd = parse_iso_date(task.get("last_completed_date"))
            if task.get("miss_behavior") == "reset_streak" and (today == real_today or not existing_lcd or existing_lcd <= today):
                task["streak"] = 0

    task["updated_at"] = storage.get_now_iso()
    storage.save_tasks(tasks)
    storage.save_completions(completions)
    return {"task": task, "state": get_full_state(target_date=today)}


def push_task(task_id, target):
    """Push/reschedule a task deadline or move to backlog/this_week/skip_cycle."""
    today = storage.get_today_date()
    sat, sun = upcoming_weekend_dates(today)
    next_sat, _ = next_weekend_dates(today)

    tasks = storage.load_tasks()
    for t in tasks:
        if t.get("id") != task_id:
            continue

        if target == "tomorrow":
            d = (today + timedelta(days=1)).isoformat()
            t["due_date"] = d
            t["planned_day"] = d
            if t.get("status") == "backlog":
                t["status"] = "active"
        elif target == "this_saturday":
            d = sat.isoformat()
            t["due_date"] = d
            t["planned_day"] = d
            if t.get("status") == "backlog":
                t["status"] = "active"
        elif target == "this_sunday":
            d = sun.isoformat()
            t["due_date"] = d
            t["planned_day"] = d
            if t.get("status") == "backlog":
                t["status"] = "active"
        elif target == "next_weekend":
            d = next_sat.isoformat()
            t["due_date"] = d
            t["planned_day"] = d
            if t.get("status") == "backlog":
                t["status"] = "active"
        elif target == "+7d":
            d = (today + timedelta(days=7)).isoformat()
            t["due_date"] = d
            t["planned_day"] = None
            if t.get("status") == "backlog":
                t["status"] = "active"
        elif target == "backlog":
            t["status"] = "backlog"
            t["planned_day"] = None
        elif target == "this_week":
            t["status"] = "active"
        elif target == "skip_cycle":
            nxt = compute_next_due_date(t, today)
            if nxt:
                t["due_date"] = nxt
            t["planned_day"] = None
        else:
            parsed = parse_iso_date(target)
            if not parsed:
                raise ValueError(f"Invalid push target: {target}")
            t["due_date"] = parsed.isoformat()
            t["planned_day"] = parsed.isoformat()
            if t.get("status") == "backlog":
                t["status"] = "active"

        t["updated_at"] = storage.get_now_iso()
        storage.save_tasks(tasks)
        return t
    return None


def create_project(payload):
    name = str((payload or {}).get("name") or "").strip()
    if not name:
        raise ValueError("Project name is required")
    color = str((payload or {}).get("color") or "#38bdf8").strip()
    projects = storage.load_projects()
    proj = {
        "id": f"p_{uuid.uuid4().hex[:8]}",
        "name": name,
        "color": color,
        "created_at": storage.get_now_iso(),
    }
    projects.append(proj)
    storage.save_projects(projects)
    return proj


def update_project(project_id, payload):
    projects = storage.load_projects()
    for p in projects:
        if p.get("id") == project_id:
            if "name" in payload and str(payload["name"]).strip():
                p["name"] = str(payload["name"]).strip()
            if "color" in payload and str(payload["color"]).strip():
                p["color"] = str(payload["color"]).strip()
            storage.save_projects(projects)
            return p
    return None


def delete_project(project_id):
    projects = storage.load_projects()
    new_projects = [p for p in projects if p.get("id") != project_id]
    if len(new_projects) == len(projects):
        return False
    storage.save_projects(new_projects)
    tasks = storage.load_tasks()
    changed = False
    for t in tasks:
        if t.get("project_id") == project_id:
            t["project_id"] = None
            changed = True
    if changed:
        storage.save_tasks(tasks)
    return True


def compute_stats():
    """Compute Mon-Sun aligned 12-week heatmap, streaks, 30d rate, 14-day bars, and section breakdowns."""
    today = storage.get_today_date()
    tasks = storage.load_tasks()
    completions = storage.load_completions()
    settings = storage.load_settings()
    goal = int(settings.get("daily_points_goal", 100) or 100)

    heatmap = []
    start_day = today - timedelta(days=today.weekday() + 77)  # Monday 11 weeks ago -> 12 full Mon-Sun weeks
    for i in range(84):
        d = start_day + timedelta(days=i)
        d_str = d.isoformat()
        is_future = d > today
        rec = completions.get(d_str, {}) if (isinstance(completions, dict) and not is_future) else {}
        pts = int(rec.get("points", 0) or 0)
        cnt = int(rec.get("completed_count", 0) or 0)
        if is_future or (pts <= 0 and cnt <= 0):
            level = 0
        elif pts < goal * 0.35:
            level = 1
        elif pts < goal * 0.7:
            level = 2
        elif pts < goal:
            level = 3
        else:
            level = 4
        heatmap.append({
            "date": d_str,
            "month": d.strftime("%b"),
            "day": d.day,
            "weekday": d.weekday(),
            "points": pts,
            "completed_count": cnt,
            "level": level,
            "is_future": is_future,
        })

    past_cells = [c for c in heatmap if not c["is_future"]]
    bars_14d = past_cells[-14:]
    last_30 = past_cells[-30:]
    points_7d = sum(item["points"] for item in past_cells[-7:])
    points_30d = sum(item["points"] for item in last_30)
    active_days_30d = sum(1 for item in last_30 if item["points"] > 0 or item["completed_count"] > 0)
    completion_rate_30d = round((active_days_30d / max(1, len(last_30))) * 100)

    sec_7d = {"habits": 0, "house": 0, "work": 0}
    sec_30d = {"habits": 0, "house": 0, "work": 0}
    for i in range(30):
        d_str = (today - timedelta(days=i)).isoformat()
        rec = completions.get(d_str, {}) if isinstance(completions, dict) else {}
        sec_map = rec.get("completed_sections", {}) if isinstance(rec, dict) else {}
        for _, sec in sec_map.items():
            if sec in sec_30d:
                sec_30d[sec] += 1
                if i < 7:
                    sec_7d[sec] += 1

    active_streak, best_streak = compute_global_streak(completions, today)
    habit_streaks = sorted(
        [
            {
                "id": t["id"],
                "title": t["title"],
                "streak": int(t.get("streak", 0) or 0),
                "best_streak": int(t.get("best_streak", 0) or 0),
                "total_completions": int(t.get("total_completions", 0) or 0),
            }
            for t in tasks
            if t.get("section") == "habits" and t.get("status") == "active"
        ],
        key=lambda x: (x["streak"], x["best_streak"]),
        reverse=True,
    )

    return {
        "goal": goal,
        "active_streak": active_streak,
        "best_streak": best_streak,
        "points_7d": points_7d,
        "points_30d": points_30d,
        "active_days_30d": active_days_30d,
        "completion_rate_30d": completion_rate_30d,
        "heatmap": heatmap,
        "bars_14d": bars_14d,
        "section_7d": sec_7d,
        "section_30d": sec_30d,
        "habit_streaks": habit_streaks[:8],
    }


def _resolve_location_coords():
    """Reuse location coordinates from newspaper editorial settings or Garmin snapshot."""
    lat = None
    lon = None
    location_name = ""
    editorial_path = os.path.join(NEWSPAPER_DATA_DIR, "editorial_settings.json")
    try:
        if os.path.exists(editorial_path):
            with open(editorial_path, "r", encoding="utf-8") as f:
                ed = json.load(f)
            if isinstance(ed, dict):
                lat = ed.get("weather_lat")
                lon = ed.get("weather_lon")
                location_name = ed.get("local_location") or ""
    except Exception:
        pass

    if lat is None or lon is None:
        try:
            from newspaper import engine as np_engine
            snap = np_engine._load_latest_garmin_snapshot()
            if isinstance(snap, dict):
                lat = snap.get("lat")
                lon = snap.get("lon")
        except Exception:
            pass

    return lat, lon, location_name


def fetch_weekend_weather():
    """Fetch Saturday & Sunday weather forecast via Open-Meteo (cached 30 min)."""
    now_ts = time.time()
    today = storage.get_today_date()
    sat, sun = upcoming_weekend_dates(today)
    sat_str = sat.isoformat()
    sun_str = sun.isoformat()

    if _WEATHER_CACHE["data"] and (now_ts - _WEATHER_CACHE["ts"]) < WEATHER_CACHE_TTL_SEC:
        cached = _WEATHER_CACHE["data"]
        if cached.get("sat_date") == sat_str:
            return cached

    lat, lon, loc_name = _resolve_location_coords()
    if lat is None or lon is None:
        return {
            "available": False,
            "reason": "Set your location in Daily Dispatch Editorial Desk (or sync a Garmin GPS activity) to see weekend weather.",
            "sat_date": sat_str,
            "sun_date": sun_str,
            "location": loc_name,
            "saturday": None,
            "sunday": None,
        }

    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max"
        "&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=America%2FNew_York&forecast_days=7"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MyCommandCenter-Tasks/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        daily = raw.get("daily") or {}
        dates = daily.get("time") or []
        codes = daily.get("weather_code") or []
        highs = daily.get("temperature_2m_max") or []
        lows = daily.get("temperature_2m_min") or []
        precips = daily.get("precipitation_probability_max") or []
        winds = daily.get("wind_speed_10m_max") or []

        def _extract(target_str):
            if target_str not in dates:
                return None
            idx = dates.index(target_str)
            code = int(codes[idx]) if idx < len(codes) and codes[idx] is not None else 0
            cond, icon = WMO_WEATHER_CODES.get(code, ("Clear", "🌤️"))
            precip = int(precips[idx]) if idx < len(precips) and precips[idx] is not None else 0
            return {
                "date": target_str,
                "condition": cond,
                "icon": icon,
                "high_f": round(highs[idx]) if idx < len(highs) and highs[idx] is not None else None,
                "low_f": round(lows[idx]) if idx < len(lows) and lows[idx] is not None else None,
                "precip_pct": precip,
                "wind_mph": round(winds[idx]) if idx < len(winds) and winds[idx] is not None else None,
                "outdoor_friendly": precip < 40 and code not in (63, 65, 73, 75, 81, 82, 95, 96, 99),
            }

        payload = {
            "available": True,
            "sat_date": sat_str,
            "sun_date": sun_str,
            "location": loc_name or f"{round(float(lat), 2)}, {round(float(lon), 2)}",
            "saturday": _extract(sat_str),
            "sunday": _extract(sun_str),
        }
        _WEATHER_CACHE["ts"] = now_ts
        _WEATHER_CACHE["data"] = payload
        return payload
    except Exception as e:
        logger.warning(f"Weekend weather fetch failed: {e}")
        return {
            "available": False,
            "reason": "Weather service temporarily unreachable.",
            "sat_date": sat_str,
            "sun_date": sun_str,
            "location": loc_name,
            "saturday": None,
            "sunday": None,
        }


def get_weekend_planner_data():
    """Return weather + candidate house/personal tasks for the Weekend Planner modal."""
    today = storage.get_today_date()
    sat, sun = upcoming_weekend_dates(today)
    sat_str, sun_str = sat.isoformat(), sun.isoformat()
    cutoff = sun + timedelta(days=5)

    tasks = storage.load_tasks()
    completions = storage.load_completions()
    settings = storage.load_settings()
    hydrated = hydrate_tasks(tasks, completions, settings, today)

    candidates = []
    for t in hydrated:
        if t.get("status") != "active" or t.get("completed_today"):
            continue
        if t.get("section") == "house":
            due_d = parse_iso_date(t.get("due_date"))
            plan_d = parse_iso_date(t.get("planned_day"))
            if plan_d in (sat, sun) or due_d is None or due_d <= cutoff:
                candidates.append(t)

    candidates.sort(key=lambda x: (
        0 if x.get("is_overdue") else 1,
        x.get("priority", 3),
        x.get("effective_date") or "9999-99-99",
    ))

    return {
        "sat_date": sat_str,
        "sun_date": sun_str,
        "sat_hours": settings.get("weekend_sat_hours", 8.0),
        "sun_hours": settings.get("weekend_sun_hours", 4.0),
        "weather": fetch_weekend_weather(),
        "candidates": candidates,
    }


def apply_weekend_plan(assignments, sat_hours=None, sun_hours=None):
    """Apply {task_id: 'sat'|'sun'|'next_weekend'|'unplanned'} assignments and remember plan."""
    today = storage.get_today_date()
    sat, sun = upcoming_weekend_dates(today)
    next_sat, _ = next_weekend_dates(today)
    sat_str, sun_str, next_sat_str = sat.isoformat(), sun.isoformat(), next_sat.isoformat()

    tasks = storage.load_tasks()
    updated = 0
    for t in tasks:
        tid = t.get("id")
        if tid not in assignments:
            continue
        choice = assignments[tid]
        if choice == "sat":
            t["planned_day"] = sat_str
            if t.get("due_date") and t["due_date"] < sat_str:
                t["due_date"] = sat_str
        elif choice == "sun":
            t["planned_day"] = sun_str
            if t.get("due_date") and t["due_date"] < sun_str:
                t["due_date"] = sun_str
        elif choice == "next_weekend":
            t["planned_day"] = None
            t["due_date"] = next_sat_str
        elif choice == "unplanned":
            t["planned_day"] = None
        t["updated_at"] = storage.get_now_iso()
        updated += 1

    storage.save_tasks(tasks)
    settings_upd = {"last_weekend_plan_for": sat_str}
    if sat_hours is not None:
        settings_upd["weekend_sat_hours"] = sat_hours
    if sun_hours is not None:
        settings_upd["weekend_sun_hours"] = sun_hours
    storage.save_settings(settings_upd)
    return updated


def apply_week_plan(items):
    """Apply [{id, status: 'active'|'backlog', priority?: 1..4, planned_day?: YYYY-MM-DD|None}] and remember plan."""
    today = storage.get_today_date()
    tasks = storage.load_tasks()
    by_id = {t["id"]: t for t in tasks}
    updated = 0
    for item in items or []:
        tid = item.get("id")
        t = by_id.get(tid)
        if not t:
            continue
        if item.get("status") in ("active", "backlog"):
            t["status"] = item["status"]
        if "priority" in item and item["priority"] is not None:
            try:
                t["priority"] = max(1, min(4, int(item["priority"])))
            except (TypeError, ValueError):
                pass
        if "planned_day" in item:
            pd = parse_iso_date(item["planned_day"])
            t["planned_day"] = pd.isoformat() if pd else None
        if t.get("status") == "backlog":
            t["planned_day"] = None
        t["updated_at"] = storage.get_now_iso()
        updated += 1

    storage.save_tasks(tasks)
    storage.save_settings({"last_week_plan_for": _target_week_monday(today)})
    return updated


def _heuristic_suggest_task(title, section_hint="", notes=""):
    """Deterministic fallback when Gemini is unavailable."""
    low = f"{title} {notes}".lower()
    section = section_hint if section_hint in VALID_SECTIONS else "work"
    if any(k in low for k in ("brush", "floss", "vitamins", "meds", "stretch", "water", "read ", "journal", "workout", "sleep", "meditate")):
        section = "habits"
    elif any(k in low for k in ("toilet", "bathroom", "clean", "vacuum", "mop", "laundry", "trash", "mow", "yard", "gutter", "filter", "decorat", "grocer", "dishes", "fridge", "sheets", "car wash")):
        section = "house"

    schedule_type = "one_off"
    times_per_day = 1
    interval_value = 1
    interval_unit = "days"
    estimated_minutes = 20
    priority = 3
    miss_behavior = "reset_streak" if section == "habits" else "rollover"
    weekend_preferred = section == "house"
    outdoor = any(k in low for k in ("yard", "mow", "lawn", "gutter", "garden", "patio", "car", "outdoor", "deck", "leaves"))
    subtasks = []
    rationale = "Smart local suggestion based on task keywords."

    if "brush" in low or "teeth" in low:
        section = "habits"
        schedule_type = "daily"
        times_per_day = 2
        estimated_minutes = 3
        rationale = "Twice daily keeps morning and evening oral care tracked cleanly in one row."
    elif section == "habits":
        schedule_type = "daily"
        estimated_minutes = 15
        rationale = "Daily habit schedule with streak reset if missed."
    elif "toilet" in low or "bathroom" in low:
        schedule_type = "after_completion"
        interval_value = 30 if "toilet" in low else 14
        interval_unit = "days"
        estimated_minutes = 25
        subtasks = ["Spray & scrub bowl", "Wipe seat, tank & base", "Mop around toilet"]
        rationale = "Repeats after completion so the cycle resets from the day you actually clean it."
    elif "filter" in low or "hvac" in low:
        schedule_type = "after_completion"
        interval_value = 3
        interval_unit = "months"
        estimated_minutes = 10
        rationale = "HVAC/water filters typically need swapping every ~90 days."
    elif "sheet" in low or "bedding" in low:
        schedule_type = "after_completion"
        interval_value = 14
        interval_unit = "days"
        estimated_minutes = 15
        rationale = "Every 2 weeks from completion keeps bedding fresh without strict weekday pressure."
    elif "laundry" in low or "vacuum" in low or "mop" in low:
        schedule_type = "after_completion"
        interval_value = 7
        interval_unit = "days"
        estimated_minutes = 35
        rationale = "Weekly after completion fits naturally into weekend chore planning."
    elif "mow" in low or "yard" in low or "lawn" in low:
        schedule_type = "after_completion"
        interval_value = 10
        interval_unit = "days"
        estimated_minutes = 45
        outdoor = True
        rationale = "Outdoor chore suggested every ~10 days after completion, weather-aware."
    elif any(k in low for k in ("christmas", "decorat", "install", "fix", "call ", "buy ", "submit", "tax")):
        schedule_type = "one_off"
        estimated_minutes = 45
        rationale = "Looks like a one-time task rather than a recurring schedule."
    elif section == "work":
        schedule_type = "one_off"
        estimated_minutes = 45
        priority = 2 if any(k in low for k in ("urgent", "asap", "deadline", "bug", "client", "deploy", "review")) else 3
        subtasks = ["Outline scope & key deliverables", "Execute main work", "Final check & wrap-up"]
        rationale = "Structured as a prioritized work item with starter subtasks and a 45m estimate."

    return {
        "section": section,
        "schedule_type": schedule_type,
        "times_per_day": times_per_day,
        "interval_value": interval_value,
        "interval_unit": interval_unit,
        "weekdays": [],
        "estimated_minutes": estimated_minutes,
        "priority": priority,
        "points": default_points_for_task(section, priority, estimated_minutes, interval_value, interval_unit),
        "miss_behavior": miss_behavior,
        "weekend_preferred": weekend_preferred,
        "outdoor": outdoor,
        "subtasks": subtasks,
        "rationale": rationale,
        "ai_powered": False,
    }


def ai_suggest_task(title, section_hint="", notes=""):
    """Use Gemini (with heuristic fallback) to suggest recurrence, estimate, and subtasks."""
    title = str(title or "").strip()
    if not title:
        raise ValueError("Title is required for AI suggestions")

    fallback = _heuristic_suggest_task(title, section_hint, notes)
    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        prompt = f"""You are a practical personal productivity assistant (zero fluff, realistic frequencies).
Analyze this task and suggest the best configuration.

Task title: {title}
Section hint (optional): {section_hint or 'none'}
Notes (optional): {notes or 'none'}

Return a single JSON object with these exact keys:
- "section": one of "habits", "house", "work"
- "schedule_type": one of "one_off", "daily", "weekdays", "after_completion", "fixed_interval", "monthly", "yearly"
  (Note: for chores like cleaning toilets, sheets, vacuuming, yard work, prefer "after_completion" so the timer resets from when it was actually done.)
- "times_per_day": integer >= 1 (e.g., 2 for brushing teeth, otherwise 1)
- "interval_value": integer >= 1 (for after_completion or fixed_interval)
- "interval_unit": one of "days", "weeks", "months"
- "weekdays": array of integers 0..6 (0=Mon..6=Sun), only if schedule_type is "weekdays"
- "estimated_minutes": integer (realistic estimate in minutes)
- "priority": integer 1..4 (1=Urgent, 2=High, 3=Normal, 4=Low)
- "miss_behavior": "reset_streak" (for daily/habit things) or "rollover" (for chores/work that get pushed)
- "weekend_preferred": boolean (true for most house chores)
- "outdoor": boolean (true if weather matters, e.g. mowing, washing car, outdoor decorations)
- "subtasks": array of 0 to 5 concise action strings (especially helpful for work projects or multi-step chores; empty array for simple habits)
- "rationale": 1 concise sentence explaining your suggested cadence & estimate.
"""
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return fallback

        sec = ai_res.get("section", fallback["section"])
        if sec not in VALID_SECTIONS:
            sec = fallback["section"]
        stype = ai_res.get("schedule_type", fallback["schedule_type"])
        if stype not in VALID_SCHEDULES:
            stype = fallback["schedule_type"]
        tpd = max(1, min(10, int(ai_res.get("times_per_day", 1) or 1)))
        ival = max(1, min(365, int(ai_res.get("interval_value", 1) or 1)))
        iunit = ai_res.get("interval_unit", "days")
        if iunit not in VALID_UNITS:
            iunit = "days"
        est = max(2, min(9600, int(ai_res.get("estimated_minutes", fallback["estimated_minutes"]) or 20)))
        if est >= 480 and est % 240 == 0:
            est_unit = "days"
        elif est >= 60:
            est_unit = "hours"
        else:
            est_unit = "minutes"
        prio = max(1, min(4, int(ai_res.get("priority", 3) or 3)))
        miss = ai_res.get("miss_behavior", "reset_streak" if sec == "habits" else "rollover")
        if miss not in VALID_MISS_BEHAVIORS:
            miss = "reset_streak" if sec == "habits" else "rollover"
        subs = [str(s).strip() for s in (ai_res.get("subtasks") or []) if str(s).strip()][:5]
        wds = [int(w) for w in (ai_res.get("weekdays") or []) if str(w).isdigit() and 0 <= int(w) <= 6]

        return {
            "section": sec,
            "schedule_type": stype,
            "times_per_day": tpd,
            "interval_value": ival,
            "interval_unit": iunit,
            "weekdays": sorted(set(wds)),
            "estimated_minutes": est,
            "estimated_unit": est_unit,
            "priority": prio,
            "points": default_points_for_task(sec, prio, est, ival, iunit),
            "miss_behavior": miss,
            "weekend_preferred": bool(ai_res.get("weekend_preferred", sec == "house")),
            "outdoor": bool(ai_res.get("outdoor", False)),
            "subtasks": subs,
            "rationale": str(ai_res.get("rationale") or fallback["rationale"]).strip(),
            "ai_powered": True,
        }
    except Exception as e:
        logger.debug(f"AI task suggest fallback used: {e}")
        return fallback


def ai_suggest_weekend_plan():
    """Suggest Saturday / Sunday / Next Weekend chore allocation considering weather and time caps."""
    data = get_weekend_planner_data()
    candidates = data["candidates"]
    weather = data["weather"]
    sat_cap_min = int(float(data["sat_hours"]) * 60)
    sun_cap_min = int(float(data["sun_hours"]) * 60)

    # Heuristic fallback respecting weather & caps
    def _fallback():
        sat_ids, sun_ids, next_ids = [], [], []
        sat_used, sun_used = 0, 0
        sat_ok = (weather.get("saturday") or {}).get("outdoor_friendly", True)
        sun_ok = (weather.get("sunday") or {}).get("outdoor_friendly", True)
        for c in candidates:
            mins = int(c.get("estimated_minutes") or 30)
            is_out = bool(c.get("outdoor"))
            if is_out:
                if sat_ok and sat_used + mins <= sat_cap_min:
                    sat_ids.append(c["id"])
                    sat_used += mins
                elif sun_ok and sun_used + mins <= sun_cap_min:
                    sun_ids.append(c["id"])
                    sun_used += mins
                else:
                    next_ids.append(c["id"])
            else:
                if sat_used + mins <= sat_cap_min:
                    sat_ids.append(c["id"])
                    sat_used += mins
                elif sun_used + mins <= sun_cap_min:
                    sun_ids.append(c["id"])
                    sun_used += mins
                else:
                    next_ids.append(c["id"])
        return {
            "saturday": sat_ids,
            "sunday": sun_ids,
            "next_weekend": next_ids,
            "summary": "Balanced overdue & priority chores within your Saturday/Sunday hour limits.",
            "ai_powered": False,
        }

    if not candidates:
        return {"saturday": [], "sunday": [], "next_weekend": [], "summary": "No house chores due right now.", "ai_powered": False}

    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        compact = [
            {
                "id": c["id"],
                "title": c["title"],
                "minutes": int(c.get("estimated_minutes") or 30),
                "priority": c.get("priority", 3),
                "days_overdue": c.get("days_overdue", 0),
                "outdoor": bool(c.get("outdoor")),
            }
            for c in candidates[:30]
        ]
        prompt = f"""Plan this weekend's house chores realistically.
Saturday budget: {sat_cap_min} minutes. Weather: {json.dumps(weather.get('saturday'))}
Sunday budget: {sun_cap_min} minutes. Weather: {json.dumps(weather.get('sunday'))}

Tasks:
{json.dumps(compact)}

Rules:
- Put outdoor tasks on the drier/nicer weekend day if possible; if both days look rainy/stormy, push outdoor tasks to next_weekend.
- Respect the Saturday and Sunday minute budgets and prioritize overdue/high-priority tasks.
- Every task ID from the list should appear in exactly one of "saturday", "sunday", or "next_weekend".

Return JSON:
{{"saturday": [ids], "sunday": [ids], "next_weekend": [ids], "summary": "1-2 sentence rationale"}}"""
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return _fallback()
        valid_ids = {c["id"] for c in candidates}
        seen = set()
        out = {"saturday": [], "sunday": [], "next_weekend": []}
        for key in ("saturday", "sunday", "next_weekend"):
            for tid in ai_res.get(key) or []:
                if tid in valid_ids and tid not in seen:
                    out[key].append(tid)
                    seen.add(tid)
        for c in candidates:
            if c["id"] not in seen:
                out["next_weekend"].append(c["id"])
        out["summary"] = str(ai_res.get("summary") or "AI weekend plan ready.").strip()
        out["ai_powered"] = True
        return out
    except Exception as e:
        logger.debug(f"AI weekend plan fallback used: {e}")
        return _fallback()


def ai_suggest_week_plan():
    """Suggest which work tasks stay in This Week vs Backlog based on priorities and weekly capacity."""
    tasks = storage.load_tasks()
    settings = storage.load_settings()
    cap_min = int(float(settings.get("work_week_hours", 25.0)) * 60)
    work_tasks = [t for t in tasks if t.get("section") == "work" and t.get("status") in ("active", "backlog")]

    def _fallback():
        ordered = sorted(
            work_tasks,
            key=lambda t: (t.get("priority", 3), t.get("due_date") or "9999-99-99", int(t.get("estimated_minutes") or 30)),
        )
        this_week, backlog = [], []
        used = 0
        for t in ordered:
            mins = int(t.get("estimated_minutes") or 30)
            if used + mins <= cap_min or t.get("priority", 3) == 1:
                this_week.append(t["id"])
                used += mins
            else:
                backlog.append(t["id"])
        return {
            "this_week": this_week,
            "backlog": backlog,
            "summary": f"Fit {len(this_week)} highest-priority tasks into your {settings.get('work_week_hours', 25)}h week budget.",
            "ai_powered": False,
        }

    if not work_tasks:
        return {"this_week": [], "backlog": [], "summary": "No work tasks to triage yet.", "ai_powered": False}

    try:
        from newspaper import engine as np_engine
        model_pref = np_engine._get_preferred_ai_model()
        compact = [
            {
                "id": t["id"],
                "title": t["title"],
                "priority": t.get("priority", 3),
                "minutes": int(t.get("estimated_minutes") or 30),
                "due_date": t.get("due_date"),
                "current_status": t.get("status"),
            }
            for t in work_tasks[:40]
        ]
        prompt = f"""Triage work tasks for this week. Weekly capacity: {cap_min} minutes.
Tasks: {json.dumps(compact)}

Pick the highest-leverage tasks to keep in "this_week" without overloading the weekly budget, and move lower-priority/overflow tasks to "backlog".
Return JSON:
{{"this_week": [ids], "backlog": [ids], "summary": "1-2 sentence rationale"}}"""
        ai_res, _ = np_engine._call_gemini_json(prompt, model_name=model_pref)
        if not isinstance(ai_res, dict):
            return _fallback()
        valid_ids = {t["id"] for t in work_tasks}
        seen = set()
        tw, bl = [], []
        for tid in ai_res.get("this_week") or []:
            if tid in valid_ids and tid not in seen:
                tw.append(tid)
                seen.add(tid)
        for tid in ai_res.get("backlog") or []:
            if tid in valid_ids and tid not in seen:
                bl.append(tid)
                seen.add(tid)
        for t in work_tasks:
            if t["id"] not in seen:
                bl.append(t["id"])
        return {
            "this_week": tw,
            "backlog": bl,
            "summary": str(ai_res.get("summary") or "AI weekly triage ready.").strip(),
            "ai_powered": True,
        }
    except Exception as e:
        logger.debug(f"AI week plan fallback used: {e}")
        return _fallback()


def seed_starter_tasks():
    """Populate clean sample tasks and a sample work project if empty (or on user request)."""
    today = storage.get_today_date()
    today_str = today.isoformat()
    sat, _ = upcoming_weekend_dates(today)

    projects = storage.load_projects()
    existing_proj_names = {p.get("name", "").lower() for p in projects}
    q4_proj_id = None
    for p in projects:
        if p.get("name", "").lower() == "core priorities":
            q4_proj_id = p["id"]
    if not q4_proj_id:
        proj = create_project({"name": "Core Priorities", "color": "#38bdf8"})
        q4_proj_id = proj["id"]

    existing_titles = {t.get("title", "").lower() for t in storage.load_tasks()}
    samples = [
        {
            "title": "Brush teeth",
            "section": "habits",
            "schedule_type": "daily",
            "times_per_day": 2,
            "time_of_day": "morning",
            "estimated_minutes": 3,
            "points": 10,
            "miss_behavior": "reset_streak",
        },
        {
            "title": "Morning stretch & mobility",
            "section": "habits",
            "schedule_type": "daily",
            "times_per_day": 1,
            "time_of_day": "morning",
            "estimated_minutes": 10,
            "points": 10,
            "miss_behavior": "reset_streak",
        },
        {
            "title": "Clean toilets",
            "section": "house",
            "schedule_type": "after_completion",
            "interval_value": 30,
            "interval_unit": "days",
            "estimated_minutes": 20,
            "weekend_preferred": True,
            "due_date": sat.isoformat(),
            "subtasks": ["Spray & scrub bowls", "Wipe seats and bases", "Quick floor wipe"],
        },
        {
            "title": "Yard & outdoor tidy",
            "section": "house",
            "schedule_type": "after_completion",
            "interval_value": 14,
            "interval_unit": "days",
            "estimated_minutes": 45,
            "weekend_preferred": True,
            "outdoor": True,
            "due_date": sat.isoformat(),
        },
        {
            "title": "Put up Christmas decorations",
            "section": "house",
            "schedule_type": "one_off",
            "estimated_minutes": 90,
            "weekend_preferred": True,
            "outdoor": True,
            "due_date": sat.isoformat(),
            "subtasks": ["Pull bins from storage", "String exterior lights", "Set up indoor tree"],
        },
        {
            "title": "Finalize weekly project status update",
            "section": "work",
            "project_id": q4_proj_id,
            "schedule_type": "one_off",
            "priority": 1,
            "estimated_minutes": 45,
            "due_date": today_str,
            "planned_day": today_str,
            "subtasks": ["Collect blockers & metrics", "Draft executive bullets", "Send update to team"],
        },
        {
            "title": "Review backlog & archive stale tickets",
            "section": "work",
            "project_id": q4_proj_id,
            "schedule_type": "one_off",
            "priority": 3,
            "estimated_minutes": 30,
            "status": "backlog",
        },
    ]

    added = 0
    for s in samples:
        if s["title"].lower() not in existing_titles:
            create_task(s)
            added += 1
    return added
