import glob
import json
import os
import re
from datetime import date, timedelta

_SAFE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_TOOL_CALLS_PER_TURN = 3
MAX_TOOL_RESULT_CHARS = 3200

ALLOWED_HEALTH_METRICS = (
    "weight",
    "sleep",
    "hrv",
    "steps",
    "resting_hr",
    "stress",
    "calories_burned",
    "hydration",
    "intensity_minutes",
)

TOOL_CATALOG_PROMPT = """Available read-only historical lookup tools (ONLY call these if Aaron asks about past dates, multi-week/month history, personal bests, older workouts, past meals, chore completion history, or past Daily Dispatch editions that are NOT already answered by today's live snapshot or 7-day trends):
1. query_workouts(args: {start_date?: "YYYY-MM-DD", end_date?: "YYYY-MM-DD", sport?: "all"|"cycling"|"running"|"strength"|"walking", keyword?: string, limit?: int})
2. query_personal_bests(args: {period?: "all"|"lifetime"|"year"|"month", sport?: "all"|"run"|"bike"})
3. query_health_history(args: {metric: "weight"|"sleep"|"hrv"|"steps"|"resting_hr"|"stress"|"calories_burned"|"hydration"|"intensity_minutes", start_date?: "YYYY-MM-DD", end_date?: "YYYY-MM-DD"})
4. query_nutrition_history(args: {start_date?: "YYYY-MM-DD", end_date?: "YYYY-MM-DD", food_keyword?: string})
5. query_task_history(args: {keyword?: string, section?: "all"|"habits"|"house"|"work", start_date?: "YYYY-MM-DD", end_date?: "YYYY-MM-DD"})
6. query_newspaper_archive(args: {date_str?: "YYYY-MM-DD", keyword?: string, limit?: int})"""


def _read_json_safe(path, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _parse_safe_date(val, default_date):
    if not isinstance(val, str):
        return default_date
    clean = val.strip()
    if not _SAFE_DATE_RE.match(clean):
        return default_date
    try:
        return date.fromisoformat(clean)
    except ValueError:
        return default_date


def _clamp_date_range(start_str, end_str, today, default_days=30, max_days=730):
    end_d = _parse_safe_date(end_str, today)
    if end_d > today:
        end_d = today
    default_start = end_d - timedelta(days=max(0, default_days - 1))
    start_d = _parse_safe_date(start_str, default_start)
    if start_d > end_d:
        start_d, end_d = end_d, start_d
    if (end_d - start_d).days > max_days:
        start_d = end_d - timedelta(days=max_days)
    return start_d, end_d


def _iter_year_months(start_date, end_date):
    months = []
    cur = start_date.replace(day=1)
    end_first = end_date.replace(day=1)
    while cur <= end_first:
        months.append(cur.strftime("%Y-%m"))
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)
    return months


def _is_cycling(act):
    at = act.get("activityType")
    tk = str(at.get("typeKey", "") if isinstance(at, dict) else (at or "")).lower()
    an = str(act.get("activityName", "")).lower()
    return any(k in tk for k in ("cycl", "biking", "bike", "ride", "virtual_ride", "gravel", "mountain")) or any(
        k in an for k in ("zwift", "ride", "cycling", "bike", "peloton", "trainerroad", "gravel")
    )


def _is_running(act):
    at = act.get("activityType")
    tk = str(at.get("typeKey", "") if isinstance(at, dict) else (at or "")).lower()
    an = str(act.get("activityName", "")).lower()
    return "run" in tk or "treadmill" in tk or "trail_run" in tk or "run" in an


def _format_mmss(sec):
    if sec is None or sec <= 0:
        return None
    sec_i = int(round(sec))
    mins, rem = divmod(sec_i, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


def _load_activities_in_range(garmin_dir, start_date, end_date):
    excluded_raw = _read_json_safe(os.path.join(garmin_dir, "excluded_activities.json"), [])
    excluded_ids = {str(x) for x in excluded_raw} if isinstance(excluded_raw, list) else set()
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    acts = []
    seen_ids = set()
    for ym in _iter_year_months(start_date, end_date):
        fpath = os.path.join(garmin_dir, "activities", f"{ym}.json")
        month_data = _read_json_safe(fpath, {})
        if not isinstance(month_data, dict):
            continue
        for day_key, day_list in month_data.items():
            if not isinstance(day_list, list):
                continue
            for act in day_list:
                if not isinstance(act, dict):
                    continue
                aid = str(act.get("activityId") or "")
                if aid and aid in excluded_ids:
                    continue
                d_str = str(act.get("startTimeLocal") or day_key or "")[:10]
                if not _SAFE_DATE_RE.match(d_str):
                    continue
                if d_str < start_str or d_str > end_str:
                    continue
                if aid and aid in seen_ids:
                    continue
                if aid:
                    seen_ids.add(aid)
                acts.append((d_str, act))
    acts.sort(key=lambda pair: str(pair[1].get("startTimeLocal") or pair[0]), reverse=True)
    return acts


def query_workouts(args, dirs, today):
    garmin_dir = dirs["garmin_dir"]
    start_d, end_d = _clamp_date_range(args.get("start_date"), args.get("end_date"), today, default_days=30, max_days=730)
    sport = str(args.get("sport") or "all").strip().lower()
    keyword = str(args.get("keyword") or "").strip().lower()
    try:
        limit = max(1, min(12, int(args.get("limit", 10) or 10)))
    except (TypeError, ValueError):
        limit = 10

    raw_acts = _load_activities_in_range(garmin_dir, start_d, end_d)
    matched = []
    for d_str, act in raw_acts:
        at = act.get("activityType")
        tk = str(at.get("typeKey", "") if isinstance(at, dict) else (at or "")).lower()
        name = str(act.get("activityName") or "Workout")
        if sport and sport != "all":
            if sport in ("cycling", "bike", "ride") and not _is_cycling(act):
                continue
            elif sport in ("running", "run") and not _is_running(act):
                continue
            elif sport not in ("cycling", "bike", "ride", "running", "run") and sport not in tk and sport not in name.lower():
                continue
        if keyword and keyword not in name.lower() and keyword not in tk:
            continue
        matched.append((d_str, act))

    total_dist_m = 0.0
    total_dur_s = 0.0
    total_elev_m = 0.0
    total_kcal = 0.0
    hr_vals = []
    longest = None
    monthly = {}

    sample = []
    for d_str, act in matched:
        dist_m = float(act.get("distance") or 0)
        dur_s = float(act.get("duration") or 0)
        elev_m = float(act.get("elevationGain") or 0)
        kcal = float(act.get("calories") or 0)
        hr = act.get("averageHR")
        dist_mi = round(dist_m * 0.000621371, 2)
        dur_min = round(dur_s / 60.0, 1)

        total_dist_m += dist_m
        total_dur_s += dur_s
        total_elev_m += elev_m
        total_kcal += kcal
        if hr:
            try:
                hr_vals.append(float(hr))
            except (TypeError, ValueError):
                pass

        if longest is None or dist_mi > longest["distance_mi"] or (dist_mi == longest["distance_mi"] and dur_min > longest["duration_min"]):
            longest = {
                "date": d_str,
                "name": str(act.get("activityName") or "Workout"),
                "distance_mi": dist_mi,
                "duration_min": dur_min,
            }

        ym = d_str[:7]
        mb = monthly.setdefault(ym, {"count": 0, "distance_mi": 0.0, "duration_hours": 0.0})
        mb["count"] += 1
        mb["distance_mi"] = round(mb["distance_mi"] + dist_mi, 1)
        mb["duration_hours"] = round(mb["duration_hours"] + dur_s / 3600.0, 1)

        if len(sample) < limit:
            at = act.get("activityType")
            tk = str(at.get("typeKey", "") if isinstance(at, dict) else (at or "workout"))
            item = {
                "date": d_str,
                "name": str(act.get("activityName") or "Workout"),
                "type": tk.replace("_", " "),
                "distance_mi": dist_mi,
                "duration_min": dur_min,
                "calories": round(kcal),
            }
            if act.get("averagePower"):
                item["avg_watts"] = round(float(act["averagePower"]))
            if hr:
                item["avg_hr"] = round(float(hr))
            sample.append(item)

    res = {
        "range": f"{start_d.isoformat()} to {end_d.isoformat()}",
        "sport_filter": sport,
        "total_workouts": len(matched),
        "total_distance_mi": round(total_dist_m * 0.000621371, 1),
        "total_duration_hours": round(total_dur_s / 3600.0, 1),
        "total_elevation_ft": round(total_elev_m * 3.28084),
        "total_calories": round(total_kcal),
        "avg_hr": round(sum(hr_vals) / len(hr_vals)) if hr_vals else None,
        "longest_workout": longest,
        "sample_workouts": sample,
    }
    if (end_d - start_d).days > 45 and monthly:
        res["monthly_rollup"] = dict(sorted(monthly.items(), reverse=True)[:12])
    return res


def query_personal_bests(args, dirs, today):
    garmin_dir = dirs["garmin_dir"]
    period = str(args.get("period") or "lifetime").strip().lower()
    if period == "all":
        period = "lifetime"
    if period not in ("lifetime", "year", "month"):
        period = "lifetime"
    sport = str(args.get("sport") or "all").strip().lower()

    excluded_raw = _read_json_safe(os.path.join(garmin_dir, "excluded_activities.json"), [])
    excluded_ids = {str(x) for x in excluded_raw} if isinstance(excluded_raw, list) else set()
    pts = _read_json_safe(os.path.join(garmin_dir, "personal_bests_details.json"), {})
    if not isinstance(pts, dict):
        pts = {}

    year_prefix = today.strftime("%Y")
    month_prefix = today.strftime("%Y-%m")

    run_bests = {
        "fastest_1mi": None,
        "fastest_5k": None,
        "fastest_5mi": None,
        "longest_run": {"distance_mi": 0.0, "date": None, "name": None},
    }
    bike_bests = {
        "power_curve_watts": {},
        "longest_ride": {"distance_mi": 0.0, "date": None, "name": None},
        "highest_climb": {"elevation_ft": 0, "date": None, "name": None},
        "max_speed": {"mph": 0.0, "date": None, "name": None},
    }

    for fpath in sorted(glob.glob(os.path.join(garmin_dir, "activities", "*.json"))):
        month_data = _read_json_safe(fpath, {})
        if not isinstance(month_data, dict):
            continue
        for day_key, day_list in month_data.items():
            if not isinstance(day_list, list):
                continue
            for act in day_list:
                if not isinstance(act, dict):
                    continue
                aid = str(act.get("activityId") or "")
                d_str = str(act.get("startTimeLocal") or day_key or "")[:10]
                if not aid or not d_str or aid in excluded_ids:
                    continue
                if period == "year" and not d_str.startswith(year_prefix):
                    continue
                if period == "month" and not d_str.startswith(month_prefix):
                    continue

                is_run = _is_running(act)
                is_bike = _is_cycling(act)
                name = str(act.get("activityName") or "Activity")
                dist_mi = round(float(act.get("distance") or 0) * 0.000621371, 2)
                elev_ft = round(float(act.get("elevationGain") or 0) * 3.28084)
                max_mph = round(float(act.get("maxSpeed") or 0) * 2.23694, 1)
                pb_rec = pts.get(aid) or {}

                if is_run:
                    if dist_mi > run_bests["longest_run"]["distance_mi"]:
                        run_bests["longest_run"] = {"distance_mi": dist_mi, "date": d_str, "name": name}
                    pace_map = pb_rec.get("pace") or {}
                    for dist_key, target_key in (("1mi", "fastest_1mi"), ("5k", "fastest_5k"), ("5mi", "fastest_5mi")):
                        val_obj = pace_map.get(dist_key)
                        sec = val_obj.get("value") if isinstance(val_obj, dict) else val_obj
                        if sec and sec > 0:
                            cur = run_bests[target_key]
                            if cur is None or sec < cur["seconds"]:
                                run_bests[target_key] = {
                                    "time": _format_mmss(sec),
                                    "seconds": round(float(sec)),
                                    "date": d_str,
                                    "name": name,
                                }

                if is_bike:
                    if dist_mi > bike_bests["longest_ride"]["distance_mi"]:
                        bike_bests["longest_ride"] = {"distance_mi": dist_mi, "date": d_str, "name": name}
                    if elev_ft > bike_bests["highest_climb"]["elevation_ft"]:
                        bike_bests["highest_climb"] = {"elevation_ft": elev_ft, "date": d_str, "name": name}
                    if max_mph > bike_bests["max_speed"]["mph"]:
                        bike_bests["max_speed"] = {"mph": max_mph, "date": d_str, "name": name}
                    pow_map = pb_rec.get("power") or {}
                    for w_sec in ("5", "30", "60", "120", "300", "600", "1200", "1800", "3600"):
                        val_obj = pow_map.get(w_sec)
                        watts = val_obj.get("value") if isinstance(val_obj, dict) else val_obj
                        if watts and watts > 0:
                            label = f"{w_sec}s" if int(w_sec) < 60 else f"{int(w_sec) // 60}m"
                            cur = bike_bests["power_curve_watts"].get(label)
                            if cur is None or watts > cur["watts"]:
                                bike_bests["power_curve_watts"][label] = {
                                    "watts": round(float(watts)),
                                    "date": d_str,
                                    "name": name,
                                }

    out = {"period": period}
    if sport in ("all", "run", "running"):
        out["run"] = run_bests
    if sport in ("all", "bike", "cycling"):
        out["bike"] = bike_bests
    return out


def query_health_history(args, dirs, today):
    garmin_dir = dirs["garmin_dir"]
    metric = str(args.get("metric") or "weight").strip().lower()
    if metric not in ALLOWED_HEALTH_METRICS:
        return {"error": f"Unsupported metric '{metric}'. Allowed: {', '.join(ALLOWED_HEALTH_METRICS)}"}

    start_d, end_d = _clamp_date_range(args.get("start_date"), args.get("end_date"), today, default_days=30, max_days=730)

    folder_map = {
        "weight": "weight",
        "sleep": "sleep",
        "hrv": "hrv",
        "steps": "steps",
        "resting_hr": "stats",
        "stress": "stats",
        "calories_burned": "stats",
        "hydration": "hydration",
        "intensity_minutes": "intensity_minutes",
    }
    folder = folder_map[metric]

    points = []
    extra_goal_hits = 0
    for ym in _iter_year_months(start_d, end_d):
        fpath = os.path.join(garmin_dir, folder, f"{ym}.json")
        month_data = _read_json_safe(fpath, {})
        if not isinstance(month_data, dict):
            continue
        for d_str in sorted(month_data.keys()):
            d_obj = _parse_safe_date(d_str, None)
            if d_obj is None:
                continue
            if d_obj < start_d or d_obj > end_d:
                continue
            rec = month_data.get(d_str)
            if not isinstance(rec, dict):
                continue

            val = None
            if metric == "weight" and rec.get("weight"):
                grams = float(rec["weight"])
                if grams > 0:
                    val = round((grams / 1000.0) * 2.20462, 1)
            elif metric == "sleep":
                sec = float(rec.get("sleepTimeSeconds") or 0)
                if sec > 0:
                    val = round(sec / 3600.0, 2)
            elif metric == "hrv":
                hv = rec.get("lastNightAvg") or rec.get("weeklyAvg")
                if hv:
                    val = round(float(hv), 1)
            elif metric == "steps":
                st = int(float(rec.get("totalSteps") or rec.get("steps") or 0))
                if st > 0:
                    val = st
                    goal = int(float(rec.get("stepGoal") or rec.get("steps_goal") or 10000)) or 10000
                    if st >= goal:
                        extra_goal_hits += 1
            elif metric == "resting_hr" and rec.get("resting_hr"):
                val = round(float(rec["resting_hr"]), 1)
            elif metric == "stress" and rec.get("stress_avg"):
                val = round(float(rec["stress_avg"]), 1)
            elif metric == "calories_burned" and rec.get("total"):
                val = round(float(rec["total"]))
            elif metric == "hydration" and rec.get("intake"):
                ml = float(rec["intake"])
                if ml > 0:
                    val = round(ml / 29.5735, 1)
            elif metric == "intensity_minutes":
                im = rec.get("weeklyTotal")
                if im is None and (rec.get("moderate") is not None or rec.get("vigorous") is not None):
                    im = float(rec.get("moderate") or 0) + float(rec.get("vigorous") or 0) * 2
                if im is not None:
                    val = round(float(im))

            if val is not None:
                points.append({"date": d_str, "value": val})

    points.sort(key=lambda x: x["date"])
    unit_map = {
        "weight": "lbs",
        "sleep": "hours",
        "hrv": "ms",
        "steps": "steps",
        "resting_hr": "bpm",
        "stress": "score",
        "calories_burned": "kcal",
        "hydration": "oz",
        "intensity_minutes": "min",
    }

    if not points:
        return {
            "metric": metric,
            "unit": unit_map[metric],
            "range": f"{start_d.isoformat()} to {end_d.isoformat()}",
            "days_with_data": 0,
        }

    vals = [p["value"] for p in points]
    min_pt = min(points, key=lambda p: p["value"])
    max_pt = max(points, key=lambda p: p["value"])
    res = {
        "metric": metric,
        "unit": unit_map[metric],
        "range": f"{start_d.isoformat()} to {end_d.isoformat()}",
        "days_with_data": len(points),
        "average": round(sum(vals) / len(vals), 2),
        "min": min_pt,
        "max": max_pt,
        "first": points[0],
        "latest": points[-1],
        "net_change": round(points[-1]["value"] - points[0]["value"], 2),
    }
    if metric == "steps":
        res["step_goal_days_hit"] = extra_goal_hits

    if len(points) <= 21:
        res["daily_points"] = points
    else:
        buckets = {}
        use_month = len(points) > 90
        for p in points:
            if use_month:
                bkey = p["date"][:7]
            else:
                d_obj = date.fromisoformat(p["date"])
                week_start = d_obj - timedelta(days=d_obj.weekday())
                bkey = f"week_of_{week_start.isoformat()}"
            buckets.setdefault(bkey, []).append(p["value"])
        res["trend_buckets"] = [
            {"period": k, "avg": round(sum(v) / len(v), 2), "days": len(v)}
            for k, v in sorted(buckets.items())[-12:]
        ]
        res["recent_7_points"] = points[-7:]
    return res


def query_nutrition_history(args, dirs, today):
    food_file = dirs["food_logs_file"]
    start_d, end_d = _clamp_date_range(args.get("start_date"), args.get("end_date"), today, default_days=14, max_days=365)
    keyword = str(args.get("food_keyword") or "").strip().lower()

    logs = _read_json_safe(food_file, [])
    if not isinstance(logs, list):
        logs = []

    start_str = start_d.isoformat()
    end_str = end_d.isoformat()

    if keyword:
        matches = []
        total_kcal = 0.0
        for entry in logs:
            if not isinstance(entry, dict):
                continue
            d_str = str(entry.get("date") or "")[:10]
            name = str(entry.get("name") or "")
            if not _SAFE_DATE_RE.match(d_str) or d_str < start_str or d_str > end_str:
                continue
            if keyword not in name.lower():
                continue
            kcal = float(entry.get("calories") or 0)
            pro = float(entry.get("protein_g") or entry.get("protein") or 0)
            total_kcal += kcal
            matches.append({"date": d_str, "name": name, "calories": round(kcal), "protein_g": round(pro)})
        matches.sort(key=lambda x: x["date"], reverse=True)
        return {
            "range": f"{start_str} to {end_str}",
            "food_keyword": keyword,
            "total_occurrences": len(matches),
            "last_eaten_date": matches[0]["date"] if matches else None,
            "total_calories": round(total_kcal),
            "matches": matches[:12],
        }

    by_day = {}
    for entry in logs:
        if not isinstance(entry, dict):
            continue
        d_str = str(entry.get("date") or "")[:10]
        if not _SAFE_DATE_RE.match(d_str) or d_str < start_str or d_str > end_str:
            continue
        day = by_day.setdefault(d_str, {"date": d_str, "calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "meals": 0, "items": []})
        day["calories"] += float(entry.get("calories") or 0)
        day["protein_g"] += float(entry.get("protein_g") or entry.get("protein") or 0)
        day["carbs_g"] += float(entry.get("carbs_g") or entry.get("carbs") or 0)
        day["fat_g"] += float(entry.get("fat_g") or entry.get("fat") or 0)
        day["meals"] += 1
        if entry.get("name"):
            day["items"].append(f"{entry['name']} ({round(float(entry.get('calories') or 0))} kcal)")

    days_list = []
    for d_str in sorted(by_day.keys()):
        d = by_day[d_str]
        if d["calories"] <= 0 and d["meals"] == 0:
            continue
        row = {
            "date": d_str,
            "calories": round(d["calories"]),
            "protein_g": round(d["protein_g"]),
            "carbs_g": round(d["carbs_g"]),
            "fat_g": round(d["fat_g"]),
            "meals": d["meals"],
        }
        if (end_d - start_d).days <= 3:
            row["items"] = d["items"][:10]
        days_list.append(row)

    if not days_list:
        return {"range": f"{start_str} to {end_str}", "logged_days": 0}

    avg_kcal = round(sum(d["calories"] for d in days_list) / len(days_list))
    avg_pro = round(sum(d["protein_g"] for d in days_list) / len(days_list))
    hi = max(days_list, key=lambda d: d["calories"])
    lo = min(days_list, key=lambda d: d["calories"])
    res = {
        "range": f"{start_str} to {end_str}",
        "logged_days": len(days_list),
        "avg_daily_calories": avg_kcal,
        "avg_daily_protein_g": avg_pro,
        "highest_calorie_day": {"date": hi["date"], "calories": hi["calories"]},
        "lowest_calorie_day": {"date": lo["date"], "calories": lo["calories"]},
    }
    if len(days_list) <= 14:
        res["days"] = days_list
    else:
        res["recent_7_days"] = days_list[-7:]
    return res


def query_task_history(args, dirs, today):
    tasks_dir = dirs["tasks_dir"]
    tasks = _read_json_safe(os.path.join(tasks_dir, "tasks.json"), [])
    completions = _read_json_safe(os.path.join(tasks_dir, "completions.json"), {})
    if not isinstance(tasks, list):
        tasks = []
    if not isinstance(completions, dict):
        completions = {}

    keyword = str(args.get("keyword") or "").strip().lower()
    section = str(args.get("section") or "all").strip().lower()
    start_d, end_d = _clamp_date_range(args.get("start_date"), args.get("end_date"), today, default_days=14, max_days=365)

    matching_tasks = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        sec = str(t.get("section") or "").lower()
        if section != "all" and sec != section:
            continue
        title = str(t.get("title") or "")
        if keyword and keyword not in title.lower():
            continue
        tid = str(t.get("id") or "")
        comp_dates = []
        if tid:
            for d_str in sorted(completions.keys(), reverse=True):
                rec = completions.get(d_str)
                if isinstance(rec, dict) and (rec.get("counts") or {}).get(tid, 0) > 0:
                    comp_dates.append(d_str)
                if len(comp_dates) >= 8:
                    break
        matching_tasks.append({
            "title": title,
            "section": sec,
            "status": t.get("status"),
            "last_completed_date": t.get("last_completed_date") or (comp_dates[0] if comp_dates else None),
            "due_date": t.get("due_date"),
            "streak": int(t.get("streak") or 0),
            "best_streak": int(t.get("best_streak") or 0),
            "total_completions": int(t.get("total_completions") or 0),
            "recent_completion_dates": comp_dates,
        })

    matching_tasks.sort(key=lambda x: (x["last_completed_date"] or "", x["total_completions"]), reverse=True)

    start_str = start_d.isoformat()
    end_str = end_d.isoformat()
    day_points = []
    total_items = 0
    for d_str in sorted(completions.keys()):
        if not _SAFE_DATE_RE.match(d_str) or d_str < start_str or d_str > end_str:
            continue
        rec = completions.get(d_str)
        if not isinstance(rec, dict):
            continue
        pts = int(rec.get("points") or 0)
        cnt = int(rec.get("completed_count") or len(rec.get("counts") or {}) or 0)
        total_items += cnt
        day_points.append({"date": d_str, "points": pts, "completed_count": cnt})

    best_day = max(day_points, key=lambda d: d["points"]) if day_points else None
    res = {
        "range": f"{start_str} to {end_str}",
        "section_filter": section,
        "days_logged": len(day_points),
        "total_points": sum(d["points"] for d in day_points),
        "avg_daily_points": round(sum(d["points"] for d in day_points) / len(day_points)) if day_points else 0,
        "total_completed_items": total_items,
        "best_day": best_day,
    }
    if keyword or section != "all":
        res["matching_tasks_count"] = len(matching_tasks)
        res["matching_tasks"] = matching_tasks[:10]
    else:
        res["recent_days"] = day_points[-7:]
    return res


def query_newspaper_archive(args, dirs, today):
    ed_dir = os.path.join(dirs["newspaper_dir"], "editions")
    raw_date = str(args.get("date_str") or "").strip()
    keyword = str(args.get("keyword") or "").strip().lower()
    try:
        limit = max(1, min(7, int(args.get("limit", 5) or 5)))
    except (TypeError, ValueError):
        limit = 5

    def _summarize_edition(ed):
        lead = ed.get("lead_story") or {}
        dives = [d.get("title") for d in (ed.get("deep_dives") or []) if isinstance(d, dict) and d.get("title")]
        briefing = [str(b)[:120] for b in (ed.get("morning_briefing") or [])[:4]]
        return {
            "date": ed.get("date"),
            "lead_headline": lead.get("headline") or lead.get("title"),
            "lead_summary": str(lead.get("summary") or "")[:180],
            "morning_briefing": briefing,
            "deep_dives": dives[:4],
            "weather": ed.get("weather"),
        }

    if raw_date:
        if not _SAFE_DATE_RE.match(raw_date):
            return {"error": "Invalid date_str format; expected YYYY-MM-DD"}
        fpath = os.path.join(ed_dir, f"{raw_date}.json")
        ed = _read_json_safe(fpath, None)
        if not isinstance(ed, dict):
            return {"date": raw_date, "found": False}
        return {"found": True, "edition": _summarize_edition(ed)}

    if not os.path.isdir(ed_dir):
        return {"editions": []}

    files = sorted([f for f in os.listdir(ed_dir) if _SAFE_DATE_RE.match(f[:-5]) and f.endswith(".json")], reverse=True)[:60]
    found = []
    for fname in files:
        ed = _read_json_safe(os.path.join(ed_dir, fname), None)
        if not isinstance(ed, dict):
            continue
        if keyword:
            blob = json.dumps({
                "lead": ed.get("lead_story"),
                "brief": ed.get("morning_briefing"),
                "dives": ed.get("deep_dives"),
            }, ensure_ascii=False).lower()
            if keyword not in blob:
                continue
        found.append(_summarize_edition(ed))
        if len(found) >= limit:
            break
    return {"keyword": keyword or None, "editions_found": len(found), "editions": found}


WHITELISTED_TOOLS = {
    "query_workouts": ("Workouts", query_workouts),
    "query_personal_bests": ("Personal Bests", query_personal_bests),
    "query_health_history": ("Health History", query_health_history),
    "query_nutrition_history": ("Nutrition Logs", query_nutrition_history),
    "query_task_history": ("Task History", query_task_history),
    "query_newspaper_archive": ("Dispatch Archive", query_newspaper_archive),
}


def execute_history_tool_calls(tool_calls, dirs, today):
    """Safely execute up to 3 whitelisted read-only historical lookup calls."""
    if not isinstance(tool_calls, list):
        return [], []

    results = []
    looked_up = []
    for call in tool_calls:
        if len(results) >= MAX_TOOL_CALLS_PER_TURN:
            break
        if not isinstance(call, dict):
            continue
        name = str(call.get("tool") or "").strip()
        if name not in WHITELISTED_TOOLS:
            continue
        label, fn = WHITELISTED_TOOLS[name]
        raw_args = call.get("args")
        args = raw_args if isinstance(raw_args, dict) else {}
        try:
            res = fn(args, dirs, today)
        except Exception as exc:
            res = {"error": f"Lookup failed: {exc}"}

        serialized = json.dumps(res, ensure_ascii=False)
        if len(serialized) > MAX_TOOL_RESULT_CHARS:
            serialized = serialized[: MAX_TOOL_RESULT_CHARS - 20] + "...(truncated)"
        results.append({"tool": name, "args": args, "result": serialized})
        if label not in looked_up:
            looked_up.append(label)

    return results, looked_up
