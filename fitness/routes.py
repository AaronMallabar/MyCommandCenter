from datetime import date, datetime, timedelta, timezone
import glob
import json
import logging
import os
import re
import threading
import time
import traceback

from flask import jsonify, render_template, request, session
from google import genai

from core import (
    EST,
    generate_gemini_content,
    get_today,
    load_json,
    load_settings,
    login_required,
    n,
    save_json,
    save_settings,
)
from . import companion, fitness_bp
from . import garmin_client as gc
from .garmin_client import (
    AI_CACHE_EXPIRY,
    GarminPersistence,
    get_calorie_data,
    get_sync_manager,
    get_user_height,
    get_user_profile_data,
    group_activities_into_sessions,
    is_cycling_activity,
    is_running_activity,
    parse_activity_date,
    save_ai_insights_cache,
    save_ai_memory,
)

logger = logging.getLogger(__name__)

# Nutrition Storage
FOOD_LOGS_FILE = "food_logs.json"
CUSTOM_FOODS_FILE = "custom_foods.json"
food_logs_lock = threading.Lock()


@fitness_bp.route('/api/companion', methods=['GET'])
@login_required
def get_companion_api():
    """Return Suite Companion mood, fitness/nutrition/task bars, and AI nudges."""
    try:
        from fitness import companion
        refresh = request.args.get('refresh', '').lower() in ('1', 'true', 'yes')
        return jsonify(companion.get_companion_state(force_refresh=refresh))
    except Exception as e:
        logger.error(f"Error building companion state: {e}")
        return jsonify({'error': str(e)}), 500

@fitness_bp.route('/api/companion/settings', methods=['PUT'])
@login_required
def update_companion_settings_api():
    """Update Suite Companion animal, name, personality, and preferences."""
    try:
        from fitness import companion
        payload = request.get_json(silent=True) or {}
        companion.save_companion_settings(payload)
        return jsonify(companion.get_companion_state())
    except Exception as e:
        logger.error(f"Error updating companion settings: {e}")
        return jsonify({'error': str(e)}), 500


@fitness_bp.route('/api/companion/chat', methods=['POST'])
@login_required
def chat_companion_api():
    """Interactive AI chat with the Suite Companion using full live suite context."""
    try:
        from fitness import companion
        payload = request.get_json(silent=True) or {}
        message = payload.get('message', '')
        history = payload.get('history') or []
        return jsonify(companion.chat_with_companion(message, history=history))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Error chatting with companion: {e}")
        return jsonify({'error': str(e)}), 500

_LIVE_MODELS_CACHE = {'timestamp': 0, 'models': None}

BASE_AVAILABLE_MODELS = [
    {'id': 'gemini-4-hydrogen', 'name': 'Gemini 4 Hydrogen (Recommended)', 'group': 'Recommended / Daily Drivers', 'description': 'Newest Gemini 4 high-efficiency model (free-tier supported) with auto-fallback'},
    {'id': 'gemini-3.6-flash', 'name': 'Gemini 3.6 Flash', 'group': 'Recommended / Daily Drivers', 'description': 'Fast Gemini 3.6 intelligence (free-tier supported) with auto-fallback'},
    {'id': 'gemini-3.5-flash', 'name': 'Gemini 3.5 Flash', 'group': 'Recommended / Daily Drivers', 'description': 'Next-gen fast intelligence and analysis with auto-fallback to 2.5 Flash'},
    {'id': 'gemini-3-flash-preview', 'name': 'Gemini 3 Flash Preview', 'group': 'Recommended / Daily Drivers', 'description': 'Gemini 3 Flash preview endpoint with auto-fallback'},
    {'id': 'gemini-2.5-flash', 'name': 'Gemini 2.5 Flash', 'group': 'Recommended / Daily Drivers', 'description': 'Reliable balanced performance and high daily free quota'},
    {'id': 'gemini-2.5-flash-lite', 'name': 'Gemini 2.5 Flash Lite', 'group': 'Recommended / Daily Drivers', 'description': 'Lowest cost & lightweight summaries (highest free-tier quota)'},
    {'id': 'gemini-3.7-flash', 'name': 'Gemini 3.7 Flash', 'group': 'Reasoning & Pro', 'description': 'Advanced reasoning (limited daily quota on free tier)'},
    {'id': 'gemini-2.5-pro', 'name': 'Gemini 2.5 Pro', 'group': 'Reasoning & Pro', 'description': 'Deep reasoning for comprehensive training plans'},
    {'id': 'gemma-3-27b-it', 'name': 'Gemma 3 27B', 'group': 'Reasoning & Pro', 'description': 'High quota, great open-model performance'},
]



def compute_ai_metrics_signature(mgr, today_str=None):
    """Build a deterministic fingerprint of today's cached Garmin metrics so AI captions invalidate when metrics change."""
    if not today_str:
        today_str = get_today().isoformat()
    stats = mgr.get_metric_for_date('stats', today_str) or {}
    sleep = mgr.get_metric_for_date('sleep', today_str) or {}
    hrv = mgr.get_metric_for_date('hrv', today_str) or {}
    hyd = mgr.get_metric_for_date('hydration', today_str) or {}
    im = mgr.get_metric_for_date('intensity_minutes', today_str) or {}
    weight = mgr.get_metric_for_date('weight', today_str) or {}
    acts = mgr.get_metric_for_date('activities', today_str) or []
    act_ids = sorted([str(a.get('activityId')) for a in acts if isinstance(a, dict) and a.get('activityId')])
    payload = {
        'date': today_str,
        'steps': n(stats.get('steps', 0)),
        'active_kcal': n(stats.get('active', 0)),
        'total_kcal': n(stats.get('total', 0)),
        'rhr': n(stats.get('resting_hr', 0)),
        'stress': n(stats.get('stress_avg', 0)),
        'sleep_sec': n(sleep.get('sleepTimeSeconds', 0)),
        'hyd_ml': round(n(hyd.get('intake', 0))),
        'hrv_avg': hrv.get('lastNightAvg') or hrv.get('weeklyAvg') or 0,
        'im_total': n(im.get('total', 0)),
        'weight': n(weight.get('weight', 0)),
        'act_ids': act_ids,
    }
    return json.dumps(payload, sort_keys=True)


@fitness_bp.route('/api/ai_insights')
@login_required
def get_ai_insights():
    
    force_refresh = request.args.get('force_refresh', 'false').lower() == 'true'
    
    # Check cache first (unless force refresh requested or underlying Garmin metrics updated)
    now = time.time()
    if not force_refresh and gc.ai_insights_cache['data'] and gc.ai_insights_cache['timestamp']:
        if now - gc.ai_insights_cache['timestamp'] < AI_CACHE_EXPIRY:
            mgr = get_sync_manager()
            current_sig = compute_ai_metrics_signature(mgr)
            cached_sig = gc.ai_insights_cache['data'].get('metrics_signature')
            if cached_sig and cached_sig == current_sig:
                cache_age_min = round((now - gc.ai_insights_cache['timestamp']) / 60)
                logger.info(f"AI Insights: Returning cached response ({cache_age_min}min old)")
                result = gc.ai_insights_cache['data'].copy()
                result['cached_at'] = gc.ai_insights_cache['timestamp']
                result['cache_age_seconds'] = now - gc.ai_insights_cache['timestamp']
                return jsonify(result)
            else:
                logger.info("AI Insights: Underlying Garmin metrics changed since cache; regenerating.")
    
    if force_refresh:
        logger.info("AI Insights: Force refresh requested by user")

    try:
        result = generate_insights_logic()
        if result and 'error' in result:
            return jsonify(result), 503
        if result:
            # Update cache and PERSIST
            now = time.time()
            gc.ai_insights_cache = {
                'data': result,
                'timestamp': now
            }
            GarminPersistence.save_singleton("ai_insights", gc.ai_insights_cache)
            
            result['cached_at'] = now
            result['cache_age_seconds'] = 0
            return jsonify(result)
        return jsonify({'error': 'Failed to generate insights'}), 500
    except Exception as e:
        logger.error(f"Error serving AI insights: {e}")
        return jsonify({'error': str(e)}), 500

def generate_insights_logic():
    
    try:
        mgr = get_sync_manager()
        today = get_today()
        
        # --- DATA PAYLOAD HELPER FUNCTIONS ---
        def get_sleep_score(s_data):
            if not isinstance(s_data, dict): return 0
            return n(s_data.get('sleepScore') or s_data.get('score') or s_data.get('sleepScores', {}).get('overall', {}).get('value'))

        def ml_to_oz(ml):
            """Convert milliliters to fluid ounces."""
            return round(ml * 0.033814, 1) if ml else 0

        def g_to_lbs(grams):
            """Convert grams to pounds."""
            return round(grams * 0.00220462, 1) if grams else None

        def safe_avg(vals):
            """Average a list, ignoring None and zero."""
            clean = [v for v in vals if v is not None and v > 0]
            return round(sum(clean) / len(clean), 1) if clean else None

        def sum_nutrient(entries, key):
            """Sum a nutrient key across a list of food log entries."""
            return round(sum(e.get(key, 0) or 0 for e in entries), 1)


        def fetch_full_act(a):
            try:
                aid = a.get('activityId')
                if not aid or not mgr.client: return a
                
                # Fetch summary via client with rate limiting
                mgr._throttle_api()
                full = mgr.client.get_activity(aid)
                
                if full: 
                    a.update(full)
                    s_dto = full.get('summaryDTO', {})
                    if s_dto: a.update(s_dto)
                
                # Only fetch detailed track metrics if power is missing and it's a cycling activity
                if is_cycling_activity(a) and not a.get('extracted_avg_p') and not a.get('avgPower'):
                    try:
                        mgr._throttle_api()
                        details = mgr.client.get_activity_details(aid)
                        if details:
                            descriptors = details.get('metricDescriptors', [])
                            metrics_list = details.get('activityDetailMetrics', [])
                            key_map = {d['key']: d['metricsIndex'] for d in descriptors}
                            p_key = 'directPower'
                            if p_key in key_map:
                                idx = key_map[p_key]
                                powers = [n(m.get('metrics')[idx]) for m in metrics_list if m.get('metrics') and idx < len(m.get('metrics')) and m.get('metrics')[idx] is not None]
                                if powers:
                                    a['extracted_avg_p'] = round(sum(powers) / len(powers))
                                    a['extracted_max_p'] = max(powers)
                    except Exception: pass
                
                # Fetch exercise sets for strength training
                if a.get('activityType', {}).get('typeKey', '').lower() == 'strength_training':
                    try:
                        mgr._throttle_api()
                        ex_data = mgr.client.get_activity_exercise_sets(aid)
                        if ex_data and 'exerciseSets' in ex_data:
                            a['exercise_sets'] = ex_data['exerciseSets']
                    except Exception: pass
                            
            except Exception as e:
                logger.warning(f"Failed to enrich activity {a.get('activityId')}: {e}")
            return a
        # --- END DATA PAYLOAD HELPER FUNCTIONS ---

        today_str = today.isoformat()
        yesterday_str = (today - timedelta(days=1)).isoformat()

        # ── 1. TODAY'S HEALTH SNAPSHOT (from Garmin cache via SyncManager) ─────
        stats        = mgr.get_metric_for_date('stats',    today_str) or {}
        sleep_raw    = mgr.get_metric_for_date('sleep',    today_str) or {}
        hrv          = mgr.get_metric_for_date('hrv',      today_str) or {}
        hydration    = mgr.get_metric_for_date('hydration', today_str) or {}
        weight_raw   = mgr.get_metric_for_date('weight',   today_str) or {}
        im_raw       = mgr.get_metric_for_date('intensity_minutes', today_str) or {}

        steps_today  = n(stats.get('steps', 0))
        steps_goal   = n(stats.get('steps_goal', 10000)) or 10000
        stress_today = n(stats.get('stress_avg', 0))

        sleep_score_today   = get_sleep_score(sleep_raw)
        sleep_seconds_today = n(sleep_raw.get('sleepTimeSeconds', 0))

        # If today's sleep is zero, use yesterday's (Garmin often only has last night's data)
        if sleep_seconds_today == 0:
            y_sleep = mgr.get_metric_for_date('sleep', yesterday_str) or {}
            if n(y_sleep.get('sleepTimeSeconds', 0)) > 0:
                sleep_raw           = y_sleep
                sleep_score_today   = get_sleep_score(sleep_raw)
                sleep_seconds_today = n(sleep_raw.get('sleepTimeSeconds', 0))
                logger.info("AI Insights: Using yesterday's sleep data as today's is zero.")

        sleep_hours_today = round(sleep_seconds_today / 3600, 1)

        # Hydration — stored as {intake: ml, goal: ml} in cache
        hydration_intake_oz = ml_to_oz(n(hydration.get('intake', 0)))
        hydration_goal_oz   = ml_to_oz(n(hydration.get('goal', 2839))) or 96.0
        hydration_pct_today = round(hydration_intake_oz / hydration_goal_oz * 100) if hydration_goal_oz else 0

        # Weight — stored in grams in cache
        weight_lbs_today = g_to_lbs(weight_raw.get('weight'))

        # HRV
        hrv_avg_today     = hrv.get('lastNightAvg')
        hrv_status_today  = hrv.get('status', 'Unknown')
        hrv_baseline      = hrv.get('baseline', {})
        hrv_baseline_str  = (f"{hrv_baseline.get('balancedLow')}–{hrv_baseline.get('balancedUpper')} ms"
                             if hrv_baseline.get('balancedLow') else 'N/A')

        # Intensity minutes
        im_moderate = n(im_raw.get('moderate', 0))
        im_vigorous = n(im_raw.get('vigorous', 0))
        im_total    = n(im_raw.get('total', 0)) or (im_moderate + 2 * im_vigorous)
        im_weekly_total = n(im_raw.get('weeklyTotal')) or (n(im_raw.get('startDayMinutes', 0)) + im_total)
        im_goal     = n(im_raw.get('goal', 150)) or 150

        # ── 2. FOOD LOGS — loaded from local JSON file (not Garmin API) ──────────
        # Format: [{"date": "YYYY-MM-DD", name, calories, protein, carbs, ...}, ...]
        raw_food_logs = load_json(FOOD_LOGS_FILE, []) if os.path.exists(FOOD_LOGS_FILE) else []
        food_logs = {}
        for entry in isinstance(raw_food_logs, list) and raw_food_logs or []:
            if isinstance(entry, dict) and entry.get('date'):
                food_logs.setdefault(entry['date'], []).append(entry)

        today_log_entries = food_logs.get(today_str, [])
        today_nutrition = None
        if today_log_entries:
            today_nutrition = {
                'calories_in':    sum_nutrient(today_log_entries, 'calories'),
                'protein_g':      sum_nutrient(today_log_entries, 'protein'),
                'carbs_g':        sum_nutrient(today_log_entries, 'carbs'),
                'fat_g':          sum_nutrient(today_log_entries, 'fat'),
                'cholesterol_mg': sum_nutrient(today_log_entries, 'cholesterol'),
                'caffeine_mg':    sum_nutrient(today_log_entries, 'caffeine'),
            }

        # Yesterday's nutrition (for yesterday_summary)
        yesterday_log = food_logs.get(yesterday_str, [])
        yesterday_nutrition = None
        if yesterday_log:
            yesterday_nutrition = {
                'calories_in': sum_nutrient(yesterday_log, 'calories'),
                'protein_g':   sum_nutrient(yesterday_log, 'protein'),
            }

        # ── 3. HISTORICAL DATA — last 30 days for trend analysis ──────────────────
        hist_start_30 = today - timedelta(days=30)
        hist_end_30   = today - timedelta(days=1)

        hist_stats     = mgr.get_range('stats',     hist_start_30, hist_end_30)
        hist_sleep     = mgr.get_range('sleep',     hist_start_30, hist_end_30)
        hist_hrv       = mgr.get_range('hrv',       hist_start_30, hist_end_30)
        hist_hydration = mgr.get_range('hydration', hist_start_30, hist_end_30)
        hist_weight    = mgr.get_range('weight',    hist_start_30, hist_end_30)

        stats_map     = {s['date']: s for s in hist_stats    if 'date' in s}
        sleep_map     = {s['date']: s for s in hist_sleep    if 'date' in s}
        hrv_map       = {s['date']: s for s in hist_hrv      if 'date' in s}
        hydration_map = {s['date']: s for s in hist_hydration if 'date' in s}
        weight_map    = {s['date']: s for s in hist_weight   if 'date' in s}

        # Build the 7-day day-by-day history table (for the AI to spot trends)
        history_list_7d = []
        for i in range(1, 8):
            d_str = (today - timedelta(days=i)).isoformat()
            s  = stats_map.get(d_str, {})
            sl = sleep_map.get(d_str, {})
            h  = hrv_map.get(d_str, {})
            hy = hydration_map.get(d_str, {})
            wt = weight_map.get(d_str, {})
            im = mgr.get_metric_for_date('intensity_minutes', d_str) or {}
            
            # Nutrition for this specific day from local logs
            entries = food_logs.get(d_str, [])
            day_nutr = {
                'calories_in':    sum_nutrient(entries, 'calories'),
                'protein_g':      sum_nutrient(entries, 'protein'),
                'carbs_g':        sum_nutrient(entries, 'carbs'),
                'fat_g':          sum_nutrient(entries, 'fat'),
                'cholesterol_mg': sum_nutrient(entries, 'cholesterol'),
                'caffeine_mg':    sum_nutrient(entries, 'caffeine'),
            }

            hy_goal   = ml_to_oz(n(hy.get('goal', 2839))) or 96.0
            hy_intake = ml_to_oz(n(hy.get('intake', 0)))
            history_list_7d.append({
                'date':               d_str,
                'steps':              n(s.get('steps', 0)),
                'steps_goal':         n(s.get('steps_goal', 10000)) or 10000,
                'calories_out':       n(s.get('total', 0)),
                'stress':             n(s.get('stress_avg', 0)),
                'sleep_score':        get_sleep_score(sl),
                'sleep_hours':        round(n(sl.get('sleepTimeSeconds', 0)) / 3600, 1),
                'hrv_status':         h.get('status', 'Unknown'),
                'hrv_avg':            h.get('lastNightAvg'),
                'resting_hr':         n(s.get('resting_hr', 0)) or None,
                'hydration_oz':       hy_intake,
                'hydration_goal_oz':  hy_goal,
                'hydration_pct':      round(hy_intake / hy_goal * 100) if hy_goal else 0,
                'weight_lbs':         g_to_lbs(wt.get('weight')),
                'intensity_minutes':  n(im.get('total', 0)),
                'nutrition':          day_nutr
            })

        # Compute nutrition 7-day average (only days that have food log entries)
        nutrition_cal_7d = []
        nutrition_prot_7d = []
        for i in range(1, 8):
            entries = food_logs.get((today - timedelta(days=i)).isoformat(), [])
            if entries:
                nutrition_cal_7d.append(sum_nutrient(entries, 'calories'))
                nutrition_prot_7d.append(sum_nutrient(entries, 'protein'))

        avg_nutrition_7d = None
        if nutrition_cal_7d:
            avg_nutrition_7d = {
                'avg_calories_in': safe_avg(nutrition_cal_7d),
                'avg_protein_g':   safe_avg(nutrition_prot_7d),
                'days_logged':     len(nutrition_cal_7d),
            }

        # Compact 30-day averages for trend context
        thirty_day_averages = {
            'avg_steps':          safe_avg([n(s.get('steps', 0)) for s in hist_stats]),
            'avg_sleep_score':    safe_avg([get_sleep_score(s) for s in hist_sleep]),
            'avg_sleep_hours':    safe_avg([round(n(s.get('sleepTimeSeconds', 0)) / 3600, 1) for s in hist_sleep]),
            'avg_stress':         safe_avg([n(s.get('stress_avg', 0)) for s in hist_stats]),
            'avg_resting_hr':     safe_avg([n(s.get('resting_hr', 0)) for s in hist_stats]),
            'avg_hydration_pct':  safe_avg([
                round(ml_to_oz(n(h.get('intake', 0))) / (ml_to_oz(n(h.get('goal', 2839))) or 96) * 100)
                for h in hist_hydration if h.get('goal')
            ]),
            # Weight: last 10 non-null readings (most recent first)
            'weight_readings_lbs': [
                {'date': d, 'lbs': g_to_lbs(weight_map[d].get('weight'))}
                for d in sorted(weight_map.keys(), reverse=True)
                if weight_map[d].get('weight')
            ][:10],
            # HRV: last 14 status strings (most recent first)
            'hrv_statuses_14d': [
                hrv_map[d].get('status', 'Unknown')
                for d in sorted(hrv_map.keys(), reverse=True)
                if hrv_map[d].get('status') and hrv_map[d].get('status') != 'Unknown'
            ][:14],
        }

        # 3. Fetch activities via Sync Manager
        ytd_start = datetime(today.year, 1, 1).date()
        baseline_start = today - timedelta(days=30)
        fetch_start = min(ytd_start, baseline_start)
        
        logger.info(f"AI Insights: Fetching activities since {fetch_start} via Sync Manager")
        acts_hist = mgr.get_range('activities', fetch_start, today)
        
        # Calculate Baselines (30d) and YTD Records
        baselines = {
            'run_avg_pace_min_per_mi': 0, 'run_max_dist_mi': 0, 'run_count': 0,
            'cycle_avg_speed_mph': 0, 'cycle_max_dist_mi': 0, 'cycle_count': 0, 'cycle_avg_power_w': 0,
            'avg_activity_duration_min': 0,
            'ytd_run_max_dist_mi': 0,
            'ytd_cycle_max_dist_mi': 0,
            'ytd_cycle_max_power_w': 0
        }
        
        run_paces_min_per_mi = []
        cycle_speeds_mph = []
        cycle_powers = []
        durations = []
        
        for a in acts_hist:
            act_date = parse_activity_date(a)
            if not act_date:
                continue
            
            d_mi = n(a.get('distance', 0)) * 0.000621371
            dur_m = n(a.get('duration', 0)) / 60
            
            # YTD Records Tracking
            if act_date >= ytd_start:
                if is_running_activity(a):
                    baselines['ytd_run_max_dist_mi'] = max(baselines['ytd_run_max_dist_mi'], d_mi)
                elif is_cycling_activity(a):
                    baselines['ytd_cycle_max_dist_mi'] = max(baselines['ytd_cycle_max_dist_mi'], d_mi)
                    summary = a.get('summaryDTO', {})
                    p = a.get('averagePower') or a.get('avgPower') or summary.get('averagePower') or summary.get('avgPower')
                    baselines['ytd_cycle_max_power_w'] = max(baselines['ytd_cycle_max_power_w'], n(p))

            # 30-Day Rolling Baseline
            if d_mi > 0 and dur_m > 0 and act_date >= baseline_start:
                durations.append(dur_m)
                if is_running_activity(a):
                    baselines['run_count'] += 1
                    run_paces_min_per_mi.append(dur_m / d_mi)
                    baselines['run_max_dist_mi'] = max(baselines['run_max_dist_mi'], d_mi)
                elif is_cycling_activity(a):
                    baselines['cycle_count'] += 1
                    baselines['cycle_max_dist_mi'] = max(baselines['cycle_max_dist_mi'], d_mi)
                    cycle_speeds_mph.append(d_mi / (dur_m / 60))
                    summary = a.get('summaryDTO', {})
                    p = a.get('averagePower') or a.get('avgPower') or summary.get('averagePower') or summary.get('avgPower')
                    if n(p) > 0: cycle_powers.append(p)
        
        if run_paces_min_per_mi: baselines['run_avg_pace_min_per_mi'] = sum(run_paces_min_per_mi) / len(run_paces_min_per_mi)
        if cycle_speeds_mph: baselines['cycle_avg_speed_mph'] = sum(cycle_speeds_mph) / len(cycle_speeds_mph)
        if cycle_powers: baselines['cycle_avg_power_w'] = sum(cycle_powers) / len(cycle_powers)
        if durations: baselines['avg_activity_duration_min'] = sum(durations) / len(durations)

        # ── 4. RECENT SESSIONS FOR DETAILED ANALYSIS ─────────────────────────────
        # acts_hist is chronological (oldest-to-newest). We take the last 15 (most recent).
        acts_raw = acts_hist[-15:] if acts_hist else []
        
        # Enrichment: Fetch full activity objects for the most recent activities (limited concurrency)
        if acts_raw:
            with ThreadPoolExecutor(max_workers=2) as executor:
                acts_raw = list(executor.map(fetch_full_act, acts_raw))

        # Sort newest first so the AI sees today's workout at the top of the list
        acts_raw.sort(key=lambda x: x.get('startTimeLocal', ''), reverse=True)
        
        sessions = group_activities_into_sessions(acts_raw)
        
        # Summarize sessions for 'Today' (used to prioritize in Daily Summary)
        today_session_ids = []
        for s in sessions:
            if s[0].get('startTimeLocal', '').startswith(today_str):
                today_session_ids.append("|".join([str(a.get('activityId')) for a in s]))
        
        # 2. Memory-Based Context Reduction
        training_history_for_ai = []
        for s in sessions:
            session_id = "|".join([str(a.get('activityId')) for a in s])
            
            # Check if we already have a detailed summary for this session in memory
            if session_id in gc.ai_memory['activity_summaries']:
                # Only send the summary we already generated, not the raw metrics
                training_history_for_ai.append({
                    "session_id": session_id,
                    "cached_insight": gc.ai_memory['activity_summaries'][session_id]
                })
            else:
                # New session
                is_cycling_session = any(is_cycling_activity(a) for a in s)
                stages = []
                for a in s:
                    d_mi = n(a.get('distance', 0)) * 0.000621371
                    dur_m = n(a.get('duration', 0)) / 60
                    
                    # Robust local check for this stage
                    this_is_run = is_running_activity(a)
                    this_is_cycle = is_cycling_activity(a)
                    
                    stage_data = {
                        "activity_id": a.get('activityId'),
                        "name": a.get('activityName'),
                        "distance_mi": round(d_mi, 2),
                        "duration_min": round(dur_m),
                        "date": str(parse_activity_date(a) or a.get('startTimeLocal', '')[:10]),
                        "avg_hr": a.get('averageHR'),
                        "avg_cadence": a.get('averageBikeCadence') or a.get('averageRunCadence') or a.get('averageCadence'),
                        "elevation_gain_ft": round(n(a.get('elevationGain')) * 3.28084) if a.get('elevationGain') else 0
                    }
                    
                    # Provide explicit pace strings to guide the AI
                    if d_mi > 0 and dur_m > 0:
                        if this_is_run:
                            pace_dec = dur_m / d_mi
                            m = int(pace_dec)
                            s_rem = int((pace_dec - m) * 60)
                            stage_data["pace_min_per_mi"] = f"{m}:{s_rem:02d}"
                        elif this_is_cycle:
                            stage_data["speed_mph"] = round(d_mi / (dur_m / 60), 1)
                            # Priority Check: Extracted / Calculated > Summary > Stats
                            avg_p = a.get('extracted_avg_p') or a.get('averagePower') or a.get('avgPower')
                            max_p = a.get('extracted_max_p') or a.get('maxPower') or a.get('max_power')
                            norm_p = a.get('normalizedPower') or a.get('normPower')
                            
                            if n(avg_p) > 0: stage_data["avg_power_w"] = n(avg_p)
                            if n(max_p) > 0: stage_data["max_power_w"] = n(max_p)
                            if n(norm_p) > 0: stage_data["normalized_power_w"] = n(norm_p)
                            
                            stage_data["is_virtual"] = "virtual" in a.get('activityType', {}).get('typeKey', '').lower() or "zwift" in a.get('activityName', '').lower()
                            
                    # Strength Data Processing
                    if a.get('activityType', {}).get('typeKey', '').lower() == 'strength_training':
                        stage_data["type"] = "STRENGTH"
                        ex_sets = a.get('exercise_sets', [])
                        if ex_sets:
                            active_sets = []
                            for ex_set in ex_sets:
                                if ex_set.get('setType') == 'ACTIVE':
                                    ex_list = [ex.get('name') or ex.get('category', 'Exercise') for ex in ex_set.get('exercises', [])]
                                    # Clean exercise names
                                    ex_list = [e.replace('_', ' ').title() for e in ex_list if e]
                                    active_sets.append({
                                        "exercises": list(set(ex_list)), # Unique set for AI
                                        "reps": ex_set.get('repetitionCount'),
                                        "weight_lbs": round(n(ex_set.get('weight')) * 0.00220462, 1) if ex_set.get('weight') else 0
                                    })
                            stage_data["strength_active_sets"] = active_sets

                    stages.append(stage_data)

                # Prepare refined training history for AI
                session_summary = {
                    "session_id": session_id,
                    "name": s[0].get('activityName', 'Cycling Session'),
                    "is_multi_stage": len(s) > 1,
                    "stages": stages,
                    "period": "CURRENT_YEAR" if s[0].get('startTimeLocal', '').startswith(str(today.year)) else "PREVIOUS_YEAR"
                }

                # CRITICAL: Pull power metrics to the top-level of the session so the AI can't miss them
                if is_cycling_session:
                    all_stage_powers = [stg.get('avg_power_w') for stg in stages if stg.get('avg_power_w')]
                    if all_stage_powers:
                        session_summary["session_avg_power_w"] = round(sum(all_stage_powers) / len(all_stage_powers))
                    
                    # LOGGING AUDIT: This verifies what is actually being sent to the AI
                    # logger.info(f"AI PAYLOAD AUDIT: Session {session_id} - Power: {session_summary.get('session_avg_power_w')}W")

                training_history_for_ai.append(session_summary)

        # ── 5. ASSEMBLE ENRICHED DATA PAYLOAD FOR GEMINI ─────────────────────────
        now_est = datetime.now(EST)
        current_time_str = now_est.strftime("%I:%M %p")
        day_of_week = now_est.strftime("%A")
        current_hour = now_est.hour
        
        if current_hour < 11:
            day_phase = "Morning (Day starting; steps, active calories, and hydration are early in accumulation)"
        elif current_hour < 17:
            day_phase = "Midday / Afternoon (Mid-day progression; check on fuel, pacing, and remaining targets)"
        elif current_hour < 21:
            day_phase = "Evening (Day winding down; post-workout recovery and primary nutrition evaluation)"
        else:
            day_phase = "Late Night (Day concluding; review final totals and sleep/recovery prep)"

        # Workout status for today and yesterday
        today_acts = [a for a in acts_raw if a.get('startTimeLocal', '').startswith(today_str)]
        today_has_completed_workout = len(today_acts) > 0
        yesterday_acts = [a for a in acts_raw if a.get('startTimeLocal', '').startswith(yesterday_str)]
        yesterday_has_workout = len(yesterday_acts) > 0

        # Most recent workout before or on today
        last_workout = None
        for a in acts_raw:
            ad = parse_activity_date(a)
            if ad and ad <= today:
                try:
                    days_ago = (today - ad).days
                    timing_lbl = "Today" if days_ago == 0 else ("Yesterday" if days_ago == 1 else f"{days_ago} days ago ({ad.strftime('%A, %b %d')})")
                    last_workout = {
                        "name": a.get('activityName', 'Workout'),
                        "date": ad.isoformat(),
                        "days_ago": days_ago,
                        "timing_label": timing_lbl,
                        "distance_mi": round(n(a.get('distance', 0)) * 0.000621371, 1),
                        "duration_min": round(n(a.get('duration', 0)) / 60)
                    }
                    break
                except Exception:
                    pass

        # Week-to-date (Monday to today)
        start_of_week = today - timedelta(days=today.weekday())
        wtd_activities = mgr.get_range('activities', start_of_week, today)
        wtd_run_mi = sum(n(a.get('distance', 0)) * 0.000621371 for a in wtd_activities if is_running_activity(a))
        wtd_cycle_mi = sum(n(a.get('distance', 0)) * 0.000621371 for a in wtd_activities if is_cycling_activity(a))

        context = {
            # Time & Day Context
            "time_context": {
                "date": today_str,
                "day_of_week": day_of_week,
                "current_time_est": current_time_str,
                "day_phase": day_phase,
                "workout_completed_today": today_has_completed_workout,
                "workouts_today_count": len(today_acts)
            },

            # Exact Timing & Workout Schedule Context
            "timing_and_workout_schedule": {
                "today_date": today_str,
                "today_day_of_week": day_of_week,
                "today_workout_completed": today_has_completed_workout,
                "yesterday_date": yesterday_str,
                "yesterday_day_of_week": (today - timedelta(days=1)).strftime("%A"),
                "yesterday_had_workout": yesterday_has_workout,
                "yesterday_workout_details": ", ".join([f"{a.get('activityName')} ({round(n(a.get('distance',0))*0.000621371, 1)} mi)" for a in yesterday_acts]) if yesterday_has_workout else "REST DAY (No workout logged yesterday)",
                "most_recent_workout": last_workout
            },

            # Week-to-Date Volume
            "week_to_date_progress": {
                "week_start": start_of_week.isoformat(),
                "running_miles": round(wtd_run_mi, 1),
                "cycling_miles": round(wtd_cycle_mi, 1),
                "intensity_minutes_logged": im_weekly_total,
                "intensity_minutes_goal": im_goal,
                "intensity_minutes_pct": round(im_weekly_total / im_goal * 100) if im_goal else 0
            },

            # ── TODAY'S SNAPSHOT ─────────────────────────────────────────────
            "today_steps": {
                "value": steps_today,
                "goal": steps_goal,
                "pct_of_goal": round(steps_today / steps_goal * 100) if steps_goal else 0,
            },
            "today_sleep": {
                "score": sleep_score_today,
                "hours": sleep_hours_today,
            },
            "today_hrv": {
                "last_night_avg_ms": hrv_avg_today,
                "status": hrv_status_today,         # BALANCED / UNBALANCED / LOW
                "baseline_balanced_range": hrv_baseline_str,
            },
            "today_hydration": {
                "intake_oz": hydration_intake_oz,
                "goal_oz": hydration_goal_oz,
                "pct_of_goal": hydration_pct_today,
            },
            "today_stress": stress_today,           # 0-100 scale (0-25=low, 26-50=moderate, 51+=high)
            "today_weight_lbs": weight_lbs_today,   # None if not logged today
            "today_heart_rate": {
                "resting_bpm": n(stats.get('resting_hr', 0)) or None,
                "max_bpm": n(stats.get('max_hr', 0)) or None,
            },
            "today_calories_burned": {
                "total": n(stats.get('total', 0)) or None,
                "active": n(stats.get('active', 0)) or None,
                "resting": n(stats.get('resting', 0)) or None,
            },
            "today_intensity_minutes": {
                "moderate_min": im_moderate,
                "vigorous_min": im_vigorous,
                "total_weighted": im_total,
                "weekly_goal": im_goal,
            },

            # ── TODAY'S NUTRITION (None if nothing logged today) ──────────────
            "today_nutrition": today_nutrition,

            # ── GOALS ─────────────────────────────────────────────────────────
            "goals": {
                "daily_steps": steps_goal,
                "daily_hydration_oz": hydration_goal_oz,
                "weekly_intensity_minutes": im_goal,
            },

            # ── LAST 7 DAYS — day-by-day for trend/outlier detection ──────────
            "seven_day_history": history_list_7d,

            # ── LAST 30 DAYS — compact averages + weight/HRV timelines ────────
            "thirty_day_averages": thirty_day_averages,

            # ── NUTRITION HISTORY — 7-day avg (None if no food logs) ──────────
            "nutrition_7day_avg": avg_nutrition_7d,

            # ── ACTIVITIES — baselines and training session details ───────────
            "today_session_ids": today_session_ids, # IDs of sessions performed today
            "activity_baselines_30d": baselines,
            "training_history": training_history_for_ai,
        }

        logger.info(
            f"AI PAYLOAD SUMMARY | Time: {current_time_str} ({day_phase}) "
            f"| Steps: {steps_today}/{steps_goal} "
            f"| Sleep: {sleep_hours_today}h score={sleep_score_today} "
            f"| HRV: {hrv_avg_today} ({hrv_status_today}) "
            f"| Hydration: {hydration_intake_oz}/{hydration_goal_oz}oz ({hydration_pct_today}%) "
            f"| Weight: {weight_lbs_today}lbs "
            f"| Stress: {stress_today} "
            f"| Today nutrition: {today_nutrition} "
            f"| Sessions: {len(sessions)}"
        )

        # ── 6. GEMINI CALL WITH STRUCTURED SYSTEM INSTRUCTION & RETRY ───────────
        ai_client  = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
        settings   = load_settings()
        model_name = settings.get('ai_model', 'gemini-3.5-flash')

        last_timing_hint = last_workout['timing_label'] if last_workout else 'earlier this week'
        system_instruction = (
            "You are Athlete Intelligence, an elite sports science coach and performance analyst.\n"
            "Analyze the athlete's biometric, training, and nutrition data with high precision, brevity, and actionable clarity.\n\n"
            "CORE COACHING DIRECTIVES:\n"
            "1. Brevity & Punchiness: Do NOT write long essays. Deliver punchy, 1-sentence takeaways with data.\n"
            "2. Daily Readiness Score (0-100): Calculate a realistic composite score balancing Sleep Score, HRV status (Balanced/Low), Resting HR, and recent fatigue.\n"
            "3. Micro-Insights (Glance Blurbs): Provide exactly ONE crisp, data-backed sentence for each health category in 'glance_insights'.\n"
            f"4. Exact Timing & Date Accuracy: Today is {today_str} ({day_of_week}). Yesterday was {yesterday_str}. Strictly verify workout dates before using relative terms. If yesterday ({yesterday_str}) had no logged workout, do NOT claim the athlete worked out yesterday. State that yesterday was a rest day, and refer to previous workouts by their actual timing (e.g. '{last_timing_hint}').\n"
            "5. Time Awareness: Check time_context (time of day and day_phase). Do not scold morning metrics as missed daily goals.\n"
            "6. Specific Units: Weight in lbs, hydration in oz, running pace in min/mi, cycling power in watts, cycling speed in mph.\n"
            "7. Baseline Comparisons: Compare current metrics directly to 30-day baselines and personal bests."
        )

        # ═══════════════════════════════════════════════════════════════════════
        # 7. THE PROMPT
        # ═══════════════════════════════════════════════════════════════════════
        prompt = f"""
Review the athlete's biometric and training context below and generate the structured JSON performance briefing.
Strict timing requirement: Today is {today_str} ({day_of_week}). Yesterday was {yesterday_str}.

DATA:
{json.dumps(context)}

JSON SCHEMA REQUIREMENT:
{{
  "readiness_score": 88,
  "readiness_category": "Optimal",
  "headline": "1 punchy sentence summarizing overall recovery and the day's training window.",
  "recommended_workout": "Concise specific target for today (e.g. 45-min Zone 2 ride or 4-mi tempo run).",
  "glance_insights": {{
    "sleep": "1 sentence takeaway on sleep duration, deep sleep, and score.",
    "hrv": "1 sentence takeaway on HRV baseline status and autonomic balance.",
    "steps": "1 sentence takeaway on step pacing and active movement.",
    "heart_rate": "1 sentence takeaway on resting heart rate vs baseline.",
    "stress": "1 sentence takeaway on average stress and recovery state.",
    "intensity": "1 sentence takeaway on week-to-date intensity minutes vs goal.",
    "weight": "1 sentence takeaway on weight trend/stability.",
    "hydration": "1 sentence takeaway on hydration status and fluid pacing.",
    "nutrition": "1 sentence fueling/macronutrient tip for today's training."
  }},
  "daily_summary": "<ul><li><strong>📊 Readiness:</strong> ...</li><li><strong>🚴 Training:</strong> ...</li><li><strong>💡 Action:</strong> ...</li></ul>",
  "top_highlights": [
    "Emoji + specific callout referencing 30-day baselines."
  ],
  "yesterday_summary": "1 sentence recap of yesterday ({yesterday_str}). If no workout was logged, clearly state yesterday was a rest/recovery day and summarize recovery metrics.",
  "suggestions": ["One concrete tip.", "Another tip."],
  "activity_insights": [{{
    "session_id": "...",
    "name": "...",
    "highlight": "**BOLD headline**",
    "was": "Strava-style coaching observation comparing to 30-day baseline.",
    "worked_on": "e.g. Aerobic Endurance",
    "better_next": "One recovery/execution suggestion."
  }}]
}}
"""
        # ═══════════════════════════════════════════════════════════════════════

        ai_config = {
            'system_instruction': system_instruction,
            'response_mime_type': 'application/json',
            'temperature': 0.4
        }
        response = generate_gemini_content(ai_client, model_name, prompt, config=ai_config)
        raw_text = response.text
        
        # Robust JSON extraction
        try:
            import re
            json_match = re.search(r'\{.*\}', raw_text, re.DOTALL)
            if json_match:
                clean_text = json_match.group(0)
            else:
                clean_text = raw_text.replace('```json', '').replace('```', '').strip()
            
            ai_data = json.loads(clean_text)
        except Exception as e:
            logger.error(f"Failed to parse AI response: {e}")
            logger.error(f"RAW TEXT: {raw_text}")
            raise e

        # Update Memory with new insights
        for insight in ai_data.get('activity_insights', []):
            sid = insight.get('session_id')
            if sid:
                gc.ai_memory['activity_summaries'][sid] = insight
        
        # Fallback Check for session insights
        for s in sessions:
            sid = "|".join([str(a.get('activityId')) for a in s])
            if sid not in gc.ai_memory['activity_summaries']:
                gc.ai_memory['activity_summaries'][sid] = {
                    "session_id": sid,
                    "name": s[0].get('activityName', 'Activity'),
                    "highlight": "**Solid Consistency!**",
                    "was": "This activity is part of your regular training rhythm. Good effort maintaining momentum.",
                    "worked_on": "Consistency",
                    "better_next": "Keep stacking these sessions to build your aerobic base."
                }

        save_ai_memory(gc.ai_memory)

        # Build final response with unrolled activity IDs
        final_activity_insights = []
        for s in sessions:
            sid = "|".join([str(a.get('activityId')) for a in s])
            insight = gc.ai_memory['activity_summaries'].get(sid)
            if insight:
                for a in s:
                    unrolled = insight.copy()
                    unrolled['activity_id'] = str(a.get('activityId'))
                    final_activity_insights.append(unrolled)

        result = {
            'readiness_score':   ai_data.get('readiness_score') or (85 if sleep_score_today >= 80 else 70),
            'readiness_category': ai_data.get('readiness_category') or 'Balanced',
            'headline':          ai_data.get('headline') or 'Recovery and training load are balanced for today.',
            'recommended_workout': ai_data.get('recommended_workout') or 'Moderate zone 2 training or rest day.',
            'glance_insights':   ai_data.get('glance_insights', {}),
            'daily_summary':     ai_data.get('daily_summary'),
            'top_highlights':    ai_data.get('top_highlights', []),
            'yesterday_summary': ai_data.get('yesterday_summary'),
            'suggestions':       " ".join(ai_data.get('suggestions', [])) if isinstance(ai_data.get('suggestions'), list) else (ai_data.get('suggestions') or ''),
            'activity_insights': final_activity_insights,
            'is_ai':             True,
            'model_name':        model_name,
            'metrics_signature': compute_ai_metrics_signature(mgr, today_str)
        }
        
        now = time.time()
        gc.ai_insights_cache['data'] = result
        gc.ai_insights_cache['timestamp'] = now
        save_ai_insights_cache(result, now)
        return result

    except Exception as e:
        import traceback; traceback.print_exc()
        logger.error(f"Logic generation failed: {e}")
        error_msg = str(e)
        if "Quota exceeded" in error_msg or "429" in error_msg:
            error_msg = "Gemini API Quota Exceeded. Please wait a minute before retrying."
        elif "503" in error_msg or "504" in error_msg:
            error_msg = "Gemini API is temporarily overloaded or timed out. Please retry in a few seconds."
            
        return {
            'error':            error_msg,
            'details':          str(e),
            'daily_summary':    "Analysis Interrupted.",
            'top_highlights':   [],
            'yesterday_summary': None,
            'is_ai':            False
        }


@fitness_bp.route('/api/nutrition/logs', methods=['GET'])
@login_required
def get_food_logs():
    all_logs = request.args.get('all') == 'true'
    logs = load_json(FOOD_LOGS_FILE, [])
    
    if all_logs:
        return jsonify(logs)
        
    date_str = request.args.get('date', get_today().isoformat())
    day_logs = [log for log in logs if log['date'] == date_str]
    return jsonify(day_logs)

def parse_time_str(time_str):
    """Parse various time formats (e.g., '8:30 AM', '1:15pm', '14:30', '7pm') into 'HH:MM' 24h format."""
    try:
        if not time_str or not isinstance(time_str, str):
            return datetime.now(EST).strftime('%H:%M')
        time_str = time_str.strip()
        if not time_str:
            return datetime.now(EST).strftime('%H:%M')
        
        # Check 24h format e.g. "14:30" or "08:15"
        m24 = re.match(r'^([0-1]?[0-9]|2[0-3]):([0-5][0-9])$', time_str)
        if m24:
            return f"{int(m24.group(1)):02d}:{m24.group(2)}"
            
        # Check 12h format e.g. "8:30 AM", "1:15pm", "12:00pm"
        m12 = re.match(r'^([0-1]?[0-9])(?::([0-5][0-9]))?\s*([ap]\.?m\.?)$', time_str, re.IGNORECASE)
        if m12:
            h = int(m12.group(1))
            m = m12.group(2) if m12.group(2) else "00"
            mer = m12.group(3).lower().replace('.', '')
            if h == 12:
                h = 0 if mer.startswith('a') else 12
            elif mer.startswith('p'):
                h += 12
            return f"{h:02d}:{m}"
            
        # Check simple e.g. "8am", "7pm"
        m_simple = re.match(r'^([0-1]?[0-9])\s*([ap]\.?m\.?)$', time_str, re.IGNORECASE)
        if m_simple:
            h = int(m_simple.group(1))
            mer = m_simple.group(2).lower().replace('.', '')
            if h == 12:
                h = 0 if mer.startswith('a') else 12
            elif mer.startswith('p'):
                h += 12
            return f"{h:02d}:00"

        return time_str
    except Exception as e:
        logger.warning(f"Error parsing time string '{time_str}': {e}")
        return datetime.now(EST).strftime('%H:%M')

def extract_time_and_clean_text(text):
    """
    Extract time from text like '2 eggs at 8:30 AM' or 'pizza at 1:15pm'.
    Returns (cleaned_text, extracted_time_or_None).
    """
    try:
        if not text or not isinstance(text, str):
            return text, None

        pattern = r'(?:(?:\bat|@)\s*)?\b((?:1[0-2]|0?[1-9]):[0-5][0-9]\s*(?:[ap]\.?m\.?)|(?:2[0-3]|[01]?[0-9]):[0-5][0-9]|(?:1[0-2]|0?[1-9])\s*[ap]\.?m\.?)\b'
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            raw_time_found = match.group(1)
            parsed_time = parse_time_str(raw_time_found)
            full_match = match.group(0)
            cleaned_text = re.sub(re.escape(full_match), '', text, flags=re.IGNORECASE).strip()
            cleaned_text = re.sub(r'^\s*,\s*|\s*,\s*$', '', cleaned_text).strip()
            if not cleaned_text:
                cleaned_text = text
            return cleaned_text, parsed_time
        return text, None
    except Exception as e:
        logger.warning(f"Error extracting time from text '{text}': {e}")
        return text, None

def authenticate_food_api():
    """
    Validate dashboard key passed either as:
      1. Query param: ?key=Aaron!123 (or ?api_key=..., ?token=...)
      2. Header: X-API-Key: Aaron!123 or Authorization: Bearer Aaron!123
    Also supports existing authenticated session if requested from web UI.
    """
    api_key = request.args.get('key') or request.args.get('api_key') or request.args.get('token')
    if not api_key:
        api_key = request.headers.get('X-API-Key')
    if not api_key:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            api_key = auth_header.split(' ', 1)[1].strip()
        elif auth_header.startswith('bearer '):
            api_key = auth_header.split(' ', 1)[1].strip()
        elif auth_header:
            api_key = auth_header.strip()

    valid_keys = set()
    if APP_PASSWORD:
        valid_keys.add(APP_PASSWORD)
    flask_secret = os.getenv('FLASK_SECRET_KEY')
    if flask_secret:
        valid_keys.add(flask_secret)

    if api_key:
        return api_key in valid_keys

    if session.get('logged_in'):
        return True

    return False


@fitness_bp.route('/api/food/log', methods=['POST'])
@fitness_bp.route('/api/food', methods=['POST'])
def api_food_log():
    if not authenticate_food_api():
        return jsonify({
            "error": "Unauthorized",
            "message": "Authentication required. Provide dashboard key via ?key=..., X-API-Key header, or Authorization: Bearer <key>."
        }), 401

    data = request.get_json(silent=True) or {}
    now_est = datetime.now(EST)

    # Date handling: optional; defaults to current local date in America/New_York
    # Guard against UTC midnight rollover!
    raw_date = data.get('date')
    if raw_date and isinstance(raw_date, str) and re.match(r'^\d{4}-\d{2}-\d{2}$', raw_date.strip()):
        date_str = raw_date.strip()
    else:
        date_str = now_est.strftime('%Y-%m-%d')

    # Time handling: optional string; defaults to current local time in America/New_York
    raw_time = data.get('time')
    if raw_time and isinstance(raw_time, str) and raw_time.strip():
        time_display = raw_time.strip()
    else:
        time_display = now_est.strftime('%I:%M %p').lstrip('0')
    time_24 = parse_time_str(time_display)

    # Category handling: 'Breakfast' | 'Lunch' | 'Dinner' | 'Snack'
    raw_category = data.get('category')
    valid_categories = {'Breakfast': 'Breakfast', 'Lunch': 'Lunch', 'Dinner': 'Dinner', 'Snack': 'Snack'}
    if raw_category and isinstance(raw_category, str) and raw_category.strip():
        normalized_cat = raw_category.strip().capitalize()
        category = valid_categories.get(normalized_cat, raw_category.strip())
    else:
        hour = now_est.hour
        if hour < 11:
            category = 'Breakfast'
        elif hour < 15:
            category = 'Lunch'
        elif hour < 21:
            category = 'Dinner'
        else:
            category = 'Snack'

    # Items handling
    raw_items = data.get('items')
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        if any(k in data for k in ['kcal', 'calories', 'protein', 'protein_g', 'carbs', 'carbs_g', 'fat', 'fat_g']):
            raw_items = [{
                'name': data.get('name') or f"{category} Item",
                'ingredients': data.get('ingredients', ''),
                'qty': data.get('qty', 1),
                'unit': data.get('unit', 'serving'),
                'kcal': data.get('kcal', data.get('calories', 0)),
                'protein': data.get('protein', data.get('protein_g', 0)),
                'carbs': data.get('carbs', data.get('carbs_g', 0)),
                'fat': data.get('fat', data.get('fat_g', 0)),
                'sugar': data.get('sugar', data.get('sugar_g', 0)),
                'cholesterol': data.get('cholesterol', data.get('cholesterol_mg', 0)),
                'caffeine': data.get('caffeine', data.get('caffeine_mg', 0))
            }]
        else:
            raw_items = []

    def _parse_num(val, default=0.0):
        if val is None:
            return default
        try:
            return float(val)
        except (ValueError, TypeError):
            return default

    def _clean_num(val):
        if isinstance(val, (int, float)):
            return int(val) if val == int(val) else round(val, 2)
        return val

    saved_items = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        it_name = str(item.get('name') or f"Item {idx + 1}").strip()
        it_ingredients = str(item.get('ingredients') or '').strip()
        it_unit = str(item.get('unit') or 'serving').strip()
        it_qty = _parse_num(item.get('qty', 1), 1.0)

        it_kcal = _parse_num(item.get('kcal', item.get('calories', 0)))
        it_pro = _parse_num(item.get('protein', item.get('protein_g', 0)))
        it_carb = _parse_num(item.get('carbs', item.get('carbs_g', 0)))
        it_fat = _parse_num(item.get('fat', item.get('fat_g', 0)))
        it_sug = _parse_num(item.get('sugar', item.get('sugar_g', 0)))
        it_chol = _parse_num(item.get('cholesterol', item.get('cholesterol_mg', 0)))
        it_caf = _parse_num(item.get('caffeine', item.get('caffeine_mg', 0)))

        # Auto-calculate calories if 0 and macros specified
        if it_kcal == 0 and (it_pro > 0 or it_carb > 0 or it_fat > 0):
            it_kcal = round(it_pro * 4.0 + it_carb * 4.0 + it_fat * 9.0)

        saved_items.append({
            'name': it_name,
            'ingredients': it_ingredients,
            'qty': _clean_num(it_qty),
            'unit': it_unit,
            'kcal': int(round(it_kcal)),
            'calories': int(round(it_kcal)),
            'protein': _clean_num(round(it_pro, 1)),
            'protein_g': _clean_num(round(it_pro, 1)),
            'carbs': _clean_num(round(it_carb, 1)),
            'carbs_g': _clean_num(round(it_carb, 1)),
            'fat': _clean_num(round(it_fat, 1)),
            'fat_g': _clean_num(round(it_fat, 1)),
            'sugar': _clean_num(round(it_sug, 1)),
            'sugar_g': _clean_num(round(it_sug, 1)),
            'cholesterol': _clean_num(round(it_chol, 1)),
            'cholesterol_mg': _clean_num(round(it_chol, 1)),
            'caffeine': _clean_num(round(it_caf, 1)),
            'caffeine_mg': _clean_num(round(it_caf, 1))
        })

    # Auto-calculate entry totals
    entry_total_kcal = int(round(sum(it['kcal'] for it in saved_items)))
    entry_total_pro = _clean_num(round(sum(it['protein'] for it in saved_items), 1))
    entry_total_carb = _clean_num(round(sum(it['carbs'] for it in saved_items), 1))
    entry_total_fat = _clean_num(round(sum(it['fat'] for it in saved_items), 1))
    entry_total_sug = _clean_num(round(sum(it['sugar'] for it in saved_items), 1))
    entry_total_chol = _clean_num(round(sum(it['cholesterol'] for it in saved_items), 1))
    entry_total_caf = _clean_num(round(sum(it['caffeine'] for it in saved_items), 1))

    # Entry name
    raw_name = data.get('name')
    if raw_name and isinstance(raw_name, str) and raw_name.strip():
        entry_name = raw_name.strip()
    elif saved_items:
        entry_name = saved_items[0]['name']
    else:
        entry_name = f"{category} Entry"

    entry_id = int(time.time() * 1000)

    with food_logs_lock:
        logs = load_json(FOOD_LOGS_FILE, [])
        if not isinstance(logs, list):
            logs = []

        while any(l.get('id') == entry_id for l in logs):
            entry_id += 1

        new_log = {
            'id': entry_id,
            'date': date_str,
            'time': time_24,
            'display_time': time_display,
            'name': entry_name,
            'category': category,
            'calories': entry_total_kcal,
            'kcal': entry_total_kcal,
            'protein': entry_total_pro,
            'protein_g': entry_total_pro,
            'carbs': entry_total_carb,
            'carbs_g': entry_total_carb,
            'fat': entry_total_fat,
            'fat_g': entry_total_fat,
            'sugar': entry_total_sug,
            'sugar_g': entry_total_sug,
            'cholesterol': entry_total_chol,
            'cholesterol_mg': entry_total_chol,
            'caffeine': entry_total_caf,
            'caffeine_mg': entry_total_caf,
            'ingredients': saved_items,
            'items': saved_items
        }
        logs.append(new_log)
        save_json(FOOD_LOGS_FILE, logs)

        # Compute updated daily totals for date_str
        day_entries = [l for l in logs if l.get('date') == date_str]

        def _sum_macro(entries, *keys):
            tot = 0.0
            for e in entries:
                for k in keys:
                    if k in e and e[k] is not None:
                        try:
                            tot += float(e[k])
                            break
                        except (ValueError, TypeError):
                            continue
            return tot

        daily_totals = {
            "consumptionKcal": int(round(_sum_macro(day_entries, 'calories', 'kcal', 'totalKcal'))),
            "protein": _clean_num(round(_sum_macro(day_entries, 'protein', 'protein_g'), 1)),
            "carbs": _clean_num(round(_sum_macro(day_entries, 'carbs', 'carbs_g'), 1)),
            "fat": _clean_num(round(_sum_macro(day_entries, 'fat', 'fat_g'), 1)),
            "sugar": _clean_num(round(_sum_macro(day_entries, 'sugar', 'sugar_g'), 1)),
            "cholesterol": _clean_num(round(_sum_macro(day_entries, 'cholesterol', 'cholesterol_mg'), 1)),
            "caffeine": _clean_num(round(_sum_macro(day_entries, 'caffeine', 'caffeine_mg'), 1))
        }

    return jsonify({
        "success": True,
        "message": "Meal logged successfully",
        "entry": {
            "id": str(entry_id),
            "date": date_str,
            "category": category,
            "name": entry_name,
            "totalKcal": entry_total_kcal,
            "itemsCount": len(saved_items)
        },
        "dailyTotals": daily_totals
    }), 201


@fitness_bp.route('/api/food/<entry_id>', methods=['DELETE'])
@fitness_bp.route('/api/food/log/<entry_id>', methods=['DELETE'])
@fitness_bp.route('/api/food', methods=['DELETE'])
@fitness_bp.route('/api/food/log', methods=['DELETE'])
def api_food_delete(entry_id=None):
    if not authenticate_food_api():
        return jsonify({
            "error": "Unauthorized",
            "message": "Authentication required. Provide dashboard key via ?key=..., X-API-Key header, or Authorization: Bearer <key>."
        }), 401

    if not entry_id:
        entry_id = request.args.get('id')
        if not entry_id:
            req_data = request.get_json(silent=True) or {}
            entry_id = req_data.get('id')

    if not entry_id:
        return jsonify({
            "error": "Bad Request",
            "message": "Missing entry id to delete."
        }), 400

    target_id_str = str(entry_id).strip()

    with food_logs_lock:
        logs = load_json(FOOD_LOGS_FILE, [])
        if not isinstance(logs, list):
            logs = []

        target_log = None
        for l in logs:
            if str(l.get('id')) == target_id_str:
                target_log = l
                break

        if not target_log:
            return jsonify({
                "error": "Not Found",
                "message": f"Food entry with id '{entry_id}' not found."
            }), 404

        target_date = target_log.get('date') or datetime.now(EST).strftime('%Y-%m-%d')
        logs = [l for l in logs if str(l.get('id')) != target_id_str]
        save_json(FOOD_LOGS_FILE, logs)

        day_entries = [l for l in logs if l.get('date') == target_date]

        def _sum_macro(entries, *keys):
            tot = 0.0
            for e in entries:
                for k in keys:
                    if k in e and e[k] is not None:
                        try:
                            tot += float(e[k])
                            break
                        except (ValueError, TypeError):
                            continue
            return tot

        def _clean_num(val):
            if val is None:
                return 0
            return int(val) if isinstance(val, (int, float)) and val.is_integer() else round(float(val), 2)

        daily_totals = {
            "consumptionKcal": int(round(_sum_macro(day_entries, 'calories', 'kcal', 'totalKcal'))),
            "protein": _clean_num(round(_sum_macro(day_entries, 'protein', 'protein_g'), 1)),
            "carbs": _clean_num(round(_sum_macro(day_entries, 'carbs', 'carbs_g'), 1)),
            "fat": _clean_num(round(_sum_macro(day_entries, 'fat', 'fat_g'), 1)),
            "sugar": _clean_num(round(_sum_macro(day_entries, 'sugar', 'sugar_g'), 1)),
            "cholesterol": _clean_num(round(_sum_macro(day_entries, 'cholesterol', 'cholesterol_mg'), 1)),
            "caffeine": _clean_num(round(_sum_macro(day_entries, 'caffeine', 'caffeine_mg'), 1))
        }

    return jsonify({
        "success": True,
        "message": "Meal deleted successfully",
        "deletedId": target_id_str,
        "date": target_date,
        "dailyTotals": daily_totals
    }), 200


@fitness_bp.route('/api/nutrition/log', methods=['POST'])
@login_required
def log_food():
    data = request.json or {}
    raw_name = data.get('name', '')
    if not raw_name:
        return jsonify({'error': 'Food name required'}), 400
    
    # Try extracting time from name if present, e.g. "Scrambled eggs at 8:30 AM"
    cleaned_name, extracted_time_from_name = extract_time_and_clean_text(raw_name)
    if extracted_time_from_name and not data.get('time'):
        time_str = extracted_time_from_name
        raw_name = cleaned_name
    elif data.get('time'):
        time_str = parse_time_str(data.get('time'))
    else:
        time_str = datetime.now(EST).strftime('%H:%M')

    date_str = data.get('date', get_today().isoformat())
    logged_entries = []

    # 1. If explicit nutrition fields are passed directly in request body (e.g. manual log / recipe editor), use them directly!
    if 'calories' in data or 'ingredients' in data or 'protein_g' in data:
        log_entry = {
            'id': int(time.time() * 1000),
            'date': date_str,
            'time': time_str,
            'name': raw_name,
            'calories': int(data.get('calories', 0)),
            'cholesterol_mg': int(data.get('cholesterol_mg', 0)),
            'protein_g': int(data.get('protein_g', 0)),
            'carbs_g': int(data.get('carbs_g', 0)),
            'sugar_g': int(data.get('sugar_g', 0)),
            'fat_g': int(data.get('fat_g', 0)),
            'caffeine_mg': int(data.get('caffeine_mg', 0)),
            'category': data.get('category', 'Meal'),
            'ingredients': data.get('ingredients', []),
            'ai_note': data.get('ai_note', '')
        }
        logged_entries.append(log_entry)
    else:
        # 2. Otherwise support lookup from custom_foods or fallback to AI estimation
        items_to_log = [i.strip() for i in raw_name.split(',')]
        custom_foods = load_json(CUSTOM_FOODS_FILE, {})
        
        ai_items = []
        for name in items_to_log:
            if name in custom_foods:
                nutrition = custom_foods[name]
                log_entry = {
                    'id': int(time.time() * 1000) + len(logged_entries),
                    'date': date_str,
                    'time': time_str,
                    'name': name,
                    **nutrition
                }
                logged_entries.append(log_entry)
            else:
                ai_items.append(name)
                
        if ai_items:
            try:
                ai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
                settings = load_settings()
                model_name = settings.get('ai_model', 'gemini-3.5-flash')
                
                prompt = f"""
                Analyze these food items: {", ".join(ai_items)}
                My Goals: Weight loss, low cholesterol.
                Return ONLY a JSON array of objects, one for each item, with:
                name (string), calories (int), cholesterol_mg (int), protein_g (int), carbs_g (int), sugar_g (int), fat_g (int), caffeine_mg (int), ai_note (str).
                """
                
                response = generate_gemini_content(ai_client, model_name, contents=prompt)
                clean_text = response.text.replace('```json', '').replace('```', '').strip()
                estimates = json.loads(clean_text)
                
                for est in estimates:
                    log_entry = {
                        'id': int(time.time() * 1000) + len(logged_entries),
                        'date': date_str,
                        'time': time_str,
                        **est
                    }
                    logged_entries.append(log_entry)
            except Exception as e:
                logger.error(f"Bulk AI estimation failed: {e}")
                for name in ai_items:
                    logged_entries.append({
                        'id': int(time.time() * 1000) + len(logged_entries),
                        'date': date_str, 'time': time_str, 'name': name,
                        'calories': 0, 'cholesterol_mg': 0, 'protein_g': 0, 'carbs_g': 0, 'sugar_g': 0, 'fat_g': 0, 'caffeine_mg': 0, 'ai_note': 'Manual Entry Needed'
                    })

    dry_run = request.args.get('dry_run') == 'true'
    if not dry_run:
        logs = load_json(FOOD_LOGS_FILE, [])
        logs.extend(logged_entries)
        save_json(FOOD_LOGS_FILE, logs)
    
    return jsonify(logged_entries)

def calculate_nutrition_streak(logs):
    """Calculate the current consecutive day streak of 'Full Logging' (B/L/D)."""
    if not logs:
        return 0, {'breakfast': False, 'lunch': False, 'dinner': False}

    today = get_today()
    
    def check_day_complete(date_str):
        day_logs = [l for l in logs if l.get('date') == date_str and l.get('calories', 0) > 0]
        b = any(4 <= int(l.get('time', '00:00').split(':')[0]) < 11 for l in day_logs)
        l_en = any(11 <= int(l.get('time', '00:00').split(':')[0]) < 16 for l in day_logs)
        d = any(16 <= int(l.get('time', '00:00').split(':')[0]) <= 23 for l in day_logs)
        return b, l_en, d

    # Today's Progress
    b_t, l_t, d_t = check_day_complete(today.isoformat())
    today_complete = b_t and l_t and d_t
    today_progress = {'breakfast': b_t, 'lunch': l_t, 'dinner': d_t}

    streak = 0
    # Start checking from Yesterday backwards
    check_date = today - timedelta(days=1)
    
    # If Today is complete, streak starts at 1
    if today_complete:
        streak = 1
    
    while True:
        b, l, d = check_day_complete(check_date.isoformat())
        if b and l and d:
            streak += 1
            check_date -= timedelta(days=1)
        else:
            break
            
    return streak, today_progress

@fitness_bp.route('/api/nutrition/streak')
@login_required
def get_nutrition_streak_api():
    logs = load_json(FOOD_LOGS_FILE, [])
    streak, progress = calculate_nutrition_streak(logs)
    return jsonify({
        'streak': streak,
        'today_progress': progress,
        'streak_in_danger': not (progress['breakfast'] and progress['lunch'] and progress['dinner'])
    })

def _canonical_food_chip_key(name):
    """Normalize near-duplicate food chip names (e.g., black coffee variants) into one key."""
    s = str(name or '').strip().lower()
    if not s:
        return ''
    s = re.sub(r'\([^)]*\)', ' ', s)
    s = re.sub(r'^\d+(?:\.\d+)?\s*(?:fl\s*oz|oz|ml|g|cup|cups)\b\s*', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    if re.fullmatch(r'(?:morning\s+)?(?:black\s+|plain\s+)?coffee(?:\s+black)?', s):
        return 'coffee:black'
    return s


@fitness_bp.route('/api/nutrition/proactive_suggestions')
@login_required
def get_proactive_suggestions():
    """Analyze history and current state to provide frictionless logging options."""
    logs = load_json(FOOD_LOGS_FILE, [])
    custom = load_json(CUSTOM_FOODS_FILE, {})
    
    streak, progress = calculate_nutrition_streak(logs)
    
    # 1. Frequent Items (Top 8, deduplicating near-duplicate names/variants)
    from collections import Counter, defaultdict
    raw_counts = Counter(l.get('name').strip() for l in logs if l.get('name') and l.get('name').strip())
    grouped = defaultdict(Counter)
    for raw_name, cnt in raw_counts.items():
        key = _canonical_food_chip_key(raw_name) or raw_name.lower()
        grouped[key][raw_name] += cnt
    ranked_groups = sorted(
        grouped.values(),
        key=lambda c: sum(c.values()),
        reverse=True,
    )
    frequent = [bucket.most_common(1)[0][0] for bucket in ranked_groups[:8]]
    
    # 2. Yesterday's Meals
    yesterday_str = (get_today() - timedelta(days=1)).isoformat()
    yesterday_meals = [l for l in logs if l.get('date') == yesterday_str]
    
    # 3. Nudges disabled per user preference
    nudges = []

    return jsonify({
        'frequent': frequent,
        'yesterday': yesterday_meals,
        'nudges': nudges,
        'streak': streak,
        'today_progress': progress
    })

@fitness_bp.route('/api/nutrition/copy_yesterday_meal', methods=['POST'])
@login_required
def copy_yesterday_meal():
    """Copy a specific log entry from yesterday to today at the current time."""
    log_id = request.json.get('id')
    logs = load_json(FOOD_LOGS_FILE, [])
    
    source_entry = next((l for l in logs if l.get('id') == log_id), None)
    if not source_entry:
        return jsonify({'error': 'Source log not found'}), 404
        
    new_entry = source_entry.copy()
    new_entry['id'] = int(time.time() * 1000)
    new_entry['date'] = get_today().isoformat()
    new_entry['time'] = datetime.now(EST).strftime('%H:%M')
    
    logs.append(new_entry)
    save_json(FOOD_LOGS_FILE, logs)
    return jsonify({'status': 'success', 'entry': new_entry})

@fitness_bp.route('/api/nutrition/delete', methods=['POST'])
@login_required
def delete_food_log():
    log_id = (request.json or {}).get('id')
    with food_logs_lock:
        logs = load_json(FOOD_LOGS_FILE, [])
        new_logs = [l for l in logs if str(l.get('id')) != str(log_id)]
        save_json(FOOD_LOGS_FILE, new_logs)
    return jsonify({'status': 'success'})

@fitness_bp.route('/api/nutrition/custom_foods', methods=['GET', 'POST'])
@login_required
def handle_custom_foods():
    if request.method == 'GET':
        return jsonify(load_json(CUSTOM_FOODS_FILE, {}))
    
    data = request.json
    name = data.get('name')
    if not name:
        return jsonify({'error': 'Food name required'}), 400
    
    custom_foods = load_json(CUSTOM_FOODS_FILE, {})
    custom_foods[name] = {
        'calories': data.get('calories', 0),
        'cholesterol_mg': data.get('cholesterol_mg', 0),
        'protein_g': data.get('protein_g', 0),
        'carbs_g': data.get('carbs_g', 0),
        'sugar_g': data.get('sugar_g', 0),
        'fat_g': data.get('fat_g', 0),
        'caffeine_mg': data.get('caffeine_mg', 0),
        'category': data.get('category', 'Meal'),
        'ingredients': data.get('ingredients', [])
    }
    save_json(CUSTOM_FOODS_FILE, custom_foods)
    return jsonify({'status': 'success'})

@fitness_bp.route('/api/nutrition/chat', methods=['POST'])
@login_required
def nutrition_chat():
    try:
        data = request.json
        text = data.get('text', '')
        image_b64 = data.get('image')
        current_items = data.get('current_items', [])
        
        ai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
        settings = load_settings()
        model_name = settings.get('ai_model', 'gemini-3.5-flash')
        
        # Provide context on recent meals for 'treat frequency' tips
        logs = load_json(FOOD_LOGS_FILE, [])
        recent_meals = [l.get('name') for l in logs[-15:]] # last 15 items
        
        # Pre-extract time from text if present
        _, text_extracted_time = extract_time_and_clean_text(text)
        
        prompt = f"""
        Analyze this food log request for Aaron.
        Goal: Weight loss and low cholesterol.
        
        If current_items is provided, use the INPUT to refine those items (update quantities, brands, etc).
        
        Return a JSON object:
        1. "reply": A friendly response (brief).
        2. "confidence_score": 0-100 (accuracy of calorie estimation).
        3. "health_tip": A supportive tip based on goals and recent history. 
           (e.g. "Add a side salad", "You've had a few treats lately, maybe skip the soda").
        4. "clarifying_questions": 1-2 specific questions to increase confidence.
        5. "meal_name": Title of the meal.
        6. "items": Updated list of {{"name", "qty", "unit", "calories", "cholesterol_mg", "protein_g", "carbs_g", "sugar_g", "fat_g", "caffeine_mg"}}.
        7. "extracted_time": If a specific time of day is mentioned in the INPUT (e.g. "at 8:30 AM", "1:15pm", "8:30", "7pm"), return it formatted as "HH:MM" 24-hr time (e.g. "08:30" or "13:15"). Otherwise return null.
        
        Context:
        INPUT: "{text}"
        CURRENT_ITEMS: {json.dumps(current_items)}
        RECENT_MEALS: {", ".join(recent_meals)}
        
        Return ONLY valid JSON.
        """
        
        contents = [prompt]
        if image_b64:
            import base64
            header, encoded = image_b64.split(",", 1)
            img_data = base64.b64decode(encoded)
            contents.append(genai.Part.from_bytes(data=img_data, mime_type="image/jpeg"))

        response = generate_gemini_content(ai_client, model_name, contents=contents)
        clean_text = response.text.replace('```json', '').replace('```', '').strip()
        result = json.loads(clean_text)
        
        # Fallback to regex extracted time if AI did not return extracted_time
        if text_extracted_time and not result.get('extracted_time'):
            result['extracted_time'] = text_extracted_time
            
        return jsonify(result)
    except Exception as e:
        logger.error(f"Nutrition chat failed: {e}")
        return jsonify({'error': str(e)}), 500

@fitness_bp.route('/api/nutrition/delete_library_item', methods=['POST'])
@login_required
def delete_library_item():
    name = request.json.get('name')
    custom_foods = load_json(CUSTOM_FOODS_FILE, {})
    if name in custom_foods:
        del custom_foods[name]
        save_json(CUSTOM_FOODS_FILE, custom_foods)
    return jsonify({'status': 'success'})

@fitness_bp.route('/api/nutrition/estimate_ingredients', methods=['POST'])
@login_required
def estimate_ingredients():
    data = request.json
    ingredients = data.get('ingredients', [])
    
    if not ingredients:
        return jsonify({'error': 'Ingredients required'}), 400
        
    try:
        ai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
        settings = load_settings()
        model_name = settings.get('ai_model', 'gemini-3.5-flash')
        
        ing_list_str = "\n".join([f"- {i['qty']} {i['unit']} of {i['name']}" for i in ingredients])
        
        prompt = f"""
        Estimate nutritional values for these ingredients collectively and individually:
        {ing_list_str}
        
        Return ONLY a JSON array where each object corresponds to an ingredient and has:
        calories (int), cholesterol_mg (int), protein_g (int), carbs_g (int), sugar_g (int), fat_g (int), caffeine_mg (int).
        """
        
        response = generate_gemini_content(ai_client, model_name, contents=prompt)
        clean_text = response.text.replace('```json', '').replace('```', '').strip()
        result = json.loads(clean_text)
        return jsonify(result)
    except Exception as e:
        logger.error(f"Bulk ingredient estimation failed: {e}")
        return jsonify({'error': str(e)}), 500

@fitness_bp.route('/api/nutrition/export_library')
@login_required
def export_library_csv():
    import csv
    import io
    from flask import make_response
    
    library = load_json(CUSTOM_FOODS_FILE, {})
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['Name', 'Category', 'Calories', 'Cholesterol (mg)', 'Protein (g)', 'Carbs (g)', 'Sugar (g)', 'Fat (g)', 'Caffeine (mg)', 'Ingredients'])
    
    for name, data in library.items():
        ings = data.get('ingredients') or []
        ing_list = "; ".join([f"{i.get('qty','0')} {i.get('unit','pcs')} {i.get('name','Item')}" for i in ings])
        cw.writerow([
            name,
            data.get('category'),
            data.get('calories'),
            data.get('cholesterol_mg'),
            data.get('protein_g'),
            data.get('carbs_g'),
            data.get('sugar_g'),
            data.get('fat_g'),
            data.get('caffeine_mg'),
            ing_list
        ])
    
    output = make_response(si.getvalue())
    output.headers["Content-Disposition"] = "attachment; filename=food_library.csv"
    output.headers["Content-Type"] = "text/csv"
    return output


@fitness_bp.route('/api/nutrition/export')
@login_required
def export_logs_csv():
    import csv
    import io
    from flask import make_response
    
    logs = load_json(FOOD_LOGS_FILE, [])
    si = io.StringIO()
    cw = csv.writer(si)
    # Header matching the user's request for "exact same format" for re-import
    cw.writerow(['Date', 'Time', 'Name', 'Calories', 'Cholesterol (mg)', 'Protein (g)', 'Carbs (g)', 'Sugar (g)', 'Fat (g)', 'Caffeine (mg)', 'Category', 'Ingredients', 'AI Note'])
    
    for log in logs:
        # Flatten ingredients if present
        ing_data = log.get('ingredients', [])
        ing_str = "; ".join([f"{i.get('qty','')} {i.get('unit','')} {i.get('name','')}" for i in ing_data]) if ing_data else ""
        
        cw.writerow([
            log.get('date', ''),
            log.get('time', ''),
            log.get('name', ''),
            log.get('calories', 0),
            log.get('cholesterol_mg', 0),
            log.get('protein_g', 0),
            log.get('carbs_g', 0),
            log.get('sugar_g', 0),
            log.get('fat_g', 0),
            log.get('caffeine_mg', 0),
            log.get('category', ''),
            ing_str,
            log.get('ai_note', '')
        ])
    
    output = make_response(si.getvalue())
    output.headers["Content-Disposition"] = f"attachment; filename=food_logs_{get_today()}.csv"
    output.headers["Content-Type"] = "text/csv"
    return output

@fitness_bp.route('/api/nutrition/import', methods=['POST'])
@login_required
def import_logs_csv():
    import csv
    import io
    
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
        
    try:
        stream = io.StringIO(file.stream.read().decode("UTF8"), newline=None)
        csv_input = csv.reader(stream)
        
        header = next(csv_input, None)
        # We expect a header but won't strictly validate every column name to allow for slight variations if user edits manually
        # Expected: Date, Time, Name, Calories, Cholesterol (mg), Protein (g), Carbs (g), Fat (g), Category, Ingredients, AI Note
        
        new_logs = []
        current_logs = load_json(FOOD_LOGS_FILE, [])
        existing_ids = {l['id'] for l in current_logs} # Although we generate new IDs, we could check for duplicates based on content?
        # For now, just append. User said "pick up where I left off", implies filling gaps or restoring.
        
        base_id = int(time.time() * 1000)
        
        for i, row in enumerate(csv_input):
            if not row: continue
            
            # Basic parsing based on index
            # 0: Date, 1: Time, 2: Name ...
            try:
                date_val = row[0]
                time_val = row[1]
                name_val = row[2]
                calories = int(row[3]) if len(row) > 3 else 0
                chol = int(row[4]) if len(row) > 4 else 0
                pro = int(row[5]) if len(row) > 5 else 0
                carb = int(row[6]) if len(row) > 6 else 0
                sugar = int(row[7]) if len(row) > 7 else 0
                fat = int(row[8]) if len(row) > 8 else 0
                caf = int(row[9]) if len(row) > 9 else 0
                category = row[10] if len(row) > 10 else "Meal"
                ing_str = row[11] if len(row) > 11 else ""
                ai_note = row[12] if len(row) > 12 else ""
                
                new_logs.append({
                    'id': base_id + i,
                    'date': date_val,
                    'time': time_val,
                    'name': name_val,
                    'calories': calories,
                    'cholesterol_mg': chol,
                    'protein_g': pro,
                    'carbs_g': carb,
                    'sugar_g': sugar,
                    'fat_g': fat,
                    'caffeine_mg': caf,
                    'category': category,
                    'ai_note': ai_note
                })
            except Exception as e:
                logger.warning(f"Error parsing CSV row {i}: {e}")
                continue
                
        current_logs.extend(new_logs)
        save_json(FOOD_LOGS_FILE, current_logs)
        
        return jsonify({'status': 'success', 'count': len(new_logs)})
        
    except Exception as e:
        logger.error(f"Import failed: {e}")
        return jsonify({'error': str(e)}), 500

    

@fitness_bp.route('/api/nutrition/analysis')
@login_required
def get_nutrition_analysis():
    date_str = request.args.get('date', get_today().isoformat())
    
    # Get intakes
    logs = load_json(FOOD_LOGS_FILE, [])
    day_logs = [log for log in logs if log['date'] == date_str]
    total_in = sum(l.get('calories', 0) for l in day_logs)
    total_chol = sum(l.get('cholesterol_mg', 0) for l in day_logs)

    # Convert date_str to a date object to find the range
    target_date = datetime.fromisoformat(date_str).date()
    seven_days_ago = target_date - timedelta(days=7)

    history_summary = []
    for i in range(7):
        d = (seven_days_ago + timedelta(days=i)).isoformat()
        daily_sum = sum(l.get('calories', 0) for l in logs if l['date'] == d)
        history_summary.append(f"{d}: {daily_sum} kcal")
    
    history_str = ", ".join(history_summary)
    
    # Get outtakes from Garmin with detailed breakdown and fallbacks
    client = get_garmin_client()
    cal_data = get_calorie_data(client, date_str)
    
    total_out = cal_data['total']
    active_out = cal_data['active']
    resting_out = cal_data['resting']
    
    # Check for no_ai flag
    if request.args.get('no_ai') == 'true':
        return jsonify({
            'analysis': "Detailed analysis available on request.",
            'metabolic': {
                'total': total_out,
                'resting': resting_out,
                'active': active_out
            }
        })
    
    try:
        ai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
        settings = load_settings()
        model_name = settings.get('ai_model', 'gemini-3.5-flash')
        
        food_list = ", ".join([l['name'] for l in day_logs]) or "No food logged yet."

        # 1. Define the current status based on time
        now_est = datetime.now(EST)
        current_hour = now_est.hour
        time_str = now_est.strftime("%I:%M %p")

        # 2. Logic to handle the "Meal Expectation"
        # Assume 3 main meals: breakfast, lunch, dinner
        if current_hour < 12:
            meals_remaining = "at least 2 main meals (lunch and dinner)"
            time_context = "early morning"
        elif current_hour < 18:
            meals_remaining = "at least 1 major meal (dinner)"
            time_context = "mid-afternoon"
        else:
            meals_remaining = "potentially a late snack or the day is concluding"
            time_context = "evening"
        
        prompt = f"""
        You are 'Athlete Intelligence', a supportive but strict sports coach. Analyze my nutrition for {date_str} with a "Performance Fueling" perspective.
        My Goals: Weight loss, low cholesterol.
        
        Metabolic Data:
        - Total Energy Out: {total_out} kcal (Resting: {resting_out}, Active: {active_out})
        - Total Energy In: {total_in} kcal
        - Total Cholesterol: {total_chol} mg
        - Logged Foods: {food_list}

        7-Day Calorie History (for trend analysis): {history_str}
        
        - Address me directly as 'you'. 
        - I still have {meals_remaining} expected for the rest of the day since it is {time_str}.
        - DO NOT praise a 'significant deficit' as an achievement if the day is not over; frame it as 'Available Fuel Capacity'.
        - Focus on Performance Fueling: directly tie my active calories to my food intake (e.g., "You burned 1,200 calories riding today; ensure your next meal has heavy carbs to replenish glycogen"). Be strict if I am eating junk while trying to fuel performance.

        Return plain text (no markdown blocks or JSON formatting). We will inject it directly as HTML.
        Please structure your response as:
        2-3 sentences analyzing energy balance and cholesterol. Explicitly point out if yesterday affected today. <br><br><strong>Action Plan:</strong> 1-2 sharp, strict sentences of advice for my next meal or rest of day.
        """
        
        response = generate_gemini_content(ai_client, model_name, contents=prompt)
        return jsonify({
            'analysis': response.text,
            'metabolic': {
                'total': total_out,
                'resting': resting_out,
                'active': active_out
            }
        })
    except Exception as e:
        logger.error(f"Nutrition analysis failed: {e}")
        return jsonify({
            'analysis': "Athlete Intelligence is currently refining your metabolic insights.",
            'metabolic': {
                'total': total_out,
                'resting': resting_out,
                'active': active_out
            }
        })

@fitness_bp.route('/api/nutrition/export')
@login_required
def export_food_csv():
    import csv
    import io
    from flask import make_response
    
    logs = load_json(FOOD_LOGS_FILE, [])
    # Sort by date and time
    logs.sort(key=lambda x: (x['date'], x['time']))
    
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['Date', 'Time', 'Food', 'Calories', 'Cholesterol (mg)', 'Protein (g)', 'Carbs (g)', 'Fat (g)'])
    
    for l in logs:
        cw.writerow([
            l.get('date'),
            l.get('time'),
            l.get('name'),
            l.get('calories'),
            l.get('cholesterol_mg'),
            l.get('protein_g'),
            l.get('carbs_g'),
            l.get('fat_g')
        ])
    
    output = make_response(si.getvalue())
    output.headers["Content-Disposition"] = "attachment; filename=food_logs.csv"
    output.headers["Content-Type"] = "text/csv"
    return output

