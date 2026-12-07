import os
import subprocess
import logging
import re
from google import genai
import json
import traceback
import urllib.request
import glob
from flask import Flask, render_template, jsonify, request, session, redirect, url_for
from functools import wraps
from garminconnect import Garmin
from datetime import date, timedelta, datetime, timezone
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
import threading
import time
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
import pickle
from fitness.pb_parser import pb_parse_activity_details

load_dotenv()

# Helper for null-to-zero conversions

from core import (
    EST, get_today, n, SETTINGS_FILE, DEFAULT_SETTINGS,
    load_json, save_json, load_settings, save_settings,
    generate_gemini_content, login_required,
)
import fitness.garmin_client as gc
from fitness.routes import FOOD_LOGS_FILE
from fitness.garmin_client import (
    EXCLUDED_ACTS_FILE, is_cycling_activity, is_running_activity, is_virtual_ride, parse_activity_date,
    get_garmin_client, garmin_request, get_user_profile_data, get_user_height, get_user_max_hr, get_calorie_data,
    CACHE_FILE, polyline_lock, PolylineCache, cleanup_stale_activity_caches,
    GarminPersistence, GarminSyncManager, get_sync_manager,
    AI_MEMORY_FILE, load_ai_memory, save_ai_memory, poly_cache, group_activities_into_sessions,
    fetch_lock, AI_CACHE_EXPIRY, save_ai_insights_cache,
    HEATMAP_CACHE_EXPIRY, HEATMAP_CACHE_EXPIRY_SYNCING, ACT_HEATMAP_CACHE_EXPIRY,
    server_warmup, poly_fail_counts, background_polyline_fetcher,
)
def get_git_command():
    """Find the git command, checking common paths as fallback when PATH is minimal."""
    try:
        subprocess.run(['git', '--version'], check=True, capture_output=True)
        return 'git'
    except (subprocess.CalledProcessError, FileNotFoundError):
        fallback_paths = []
        if os.name == 'nt':
            fallback_paths = [
                r"C:\Program Files\Git\cmd\git.exe",
                r"C:\Program Files\Git\bin\git.exe",
                r"C:\Users\User\AppData\Local\Programs\Git\cmd\git.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Git.MinGit_Microsoft.Winget.Source_8wekyb3d8bbwe\cmd\git.exe"),
            ]
        else:
            # Linux/macOS: services often run with minimal PATH that excludes /usr/bin
            fallback_paths = [
                "/usr/bin/git",
                "/usr/local/bin/git",
                "/bin/git"
            ]
        for path in fallback_paths:
            if os.path.exists(path):
                try:
                    subprocess.run([path, '--version'], check=True, capture_output=True)
                    return path
                except (subprocess.CalledProcessError, FileNotFoundError):
                    continue
    return None

def get_bash_command():
    """Find the bash command, checking common paths as fallback when PATH is minimal."""
    try:
        subprocess.run(['bash', '--version'], check=True, capture_output=True)
        return 'bash'
    except (subprocess.CalledProcessError, FileNotFoundError):
        fallback_paths = [
            "/bin/bash",
            "/usr/bin/bash",
            "/usr/local/bin/bash"
        ]
        for path in fallback_paths:
            if os.path.exists(path):
                return path
    return None

def get_app_version():
    """Calculate app version from the v2* release tag series."""
    try:
        git_cmd = get_git_command()
        if not git_cmd:
            return "v2.0.0"
        repo_dir = os.path.dirname(os.path.abspath(__file__))
        desc = subprocess.check_output(
            [git_cmd, 'describe', '--tags', '--match', 'v2*'],
            cwd=repo_dir,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if re.match(r'^v2\.\d+(?:\.\d+)?$', desc):
            return desc
        match = re.match(r'^(v2\.\d+)\.(\d+)-(\d+)-g[0-9a-f]+$', desc)
        if match:
            patch = int(match.group(2)) + int(match.group(3))
            return f"{match.group(1)}.{patch}"
        return "v2.0.0"
    except Exception:
        return "v2.0.0"

# Application global version
APP_VERSION = get_app_version()

# Gemini configuration is now handled per-client instance

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "super-secret-dev-key")
APP_PASSWORD = os.getenv("APP_PASSWORD", "admin") # Default for dev, set in Render
logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)

@app.context_processor
def inject_app_version():
    return dict(app_version=APP_VERSION)

# Nutrition Storage

# Caching

# Strength Muscle Mapping
# Each entry: { 'primary': [muscles], 'secondary': [muscles] }
STRENGTH_MUSCLE_MAPPING = {
    'ABS': {'primary': ['Abs'], 'secondary': []},
    'CRUNCH': {'primary': ['Abs'], 'secondary': []},
    'PLANK': {'primary': ['Abs'], 'secondary': []},
    'DEADBUG': {'primary': ['Abs', 'Hip Flexors', 'Shoulders'], 'secondary': []},
    'V_UP': {'primary': ['Abs'], 'secondary': []},
    'BENT_V_UP': {'primary': ['Abs'], 'secondary': []},
    'SUPERMAN': {'primary': ['Lower Back'], 'secondary': []},
    'LEG_RAISE': {'primary': ['Abs', 'Hip Flexors'], 'secondary': []},
    'SQUAT': {'primary': ['Quads', 'Glutes'], 'secondary': []},
    'LUNGE': {'primary': ['Quads', 'Glutes'], 'secondary': []},
    'LEG_PRESS': {'primary': ['Quads'], 'secondary': []},
    'LEG_EXTENSION': {'primary': ['Quads'], 'secondary': []},
    'LEG_CURL': {'primary': ['Hamstrings'], 'secondary': []},
    'DEADLIFT': {'primary': ['Hamstrings', 'Lower Back', 'Glutes'], 'secondary': []},
    'BENCH_PRESS': {'primary': ['Chest'], 'secondary': []},
    'CHEST_FLY': {'primary': ['Chest'], 'secondary': []},
    'PUSH_UP': {'primary': ['Chest', 'Triceps'], 'secondary': []},
    'SHOULDER_PRESS': {'primary': ['Shoulders'], 'secondary': []},
    'LATERAL_RAISE': {'primary': ['Shoulders'], 'secondary': []},
    'FRONT_RAISE': {'primary': ['Shoulders'], 'secondary': []},
    'LAT_PULLDOWN': {'primary': ['Lats', 'Back'], 'secondary': []},
    'ROW': {'primary': ['Back', 'Lats'], 'secondary': []},
    'PULL_UP': {'primary': ['Lats', 'Back'], 'secondary': []},
    'BICEP_CURL': {'primary': ['Biceps'], 'secondary': []},
    'TRICEP_EXTENSION': {'primary': ['Triceps'], 'secondary': []},
    'DIP': {'primary': ['Triceps', 'Chest'], 'secondary': []},
    'CALF_RAISE': {'primary': ['Calves'], 'secondary': []},
    'SHRUG': {'primary': ['Traps'], 'secondary': []},
    'HYPEREXTENSION': {'primary': ['Lower Back'], 'secondary': []},
    'CORE': {'primary': ['Core', 'Abs'], 'secondary': []},
    'BACK': {'primary': ['Back', 'Lats'], 'secondary': []},
    'BICEP': {'primary': ['Biceps'], 'secondary': []},
    'TRICEP': {'primary': ['Triceps'], 'secondary': []},
    'NECK': {'primary': ['Neck'], 'secondary': []},
}

MUSCLE_MAPPING_FILE = 'muscle_mapping.json'

def load_muscle_mapping():
    if os.path.exists(MUSCLE_MAPPING_FILE):
        return load_json(MUSCLE_MAPPING_FILE, STRENGTH_MUSCLE_MAPPING)
    return STRENGTH_MUSCLE_MAPPING.copy()

def save_muscle_mapping(mapping):
    save_json(MUSCLE_MAPPING_FILE, mapping)

# --- ROUTES ---

@app.route('/api/warmup', methods=['GET'])
def trigger_warmup():
    """Endpoint for the login page to trigger a refresh/warmup of data."""
    # We start it in a new thread so it doesn't block the login page load
    threading.Thread(target=server_warmup, daemon=True).start()
    return jsonify({'status': 'warmup_started'})

# Shared logic for AI insights is defined further down the file.

# Start warmup thread if not in debug reload
if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or not app.debug:
    threading.Thread(target=server_warmup, daemon=True).start()

@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        if username == "AaronM" and password == APP_PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('index'))
        else:
            error = 'Invalid Username or Password'
    return render_template('login.html', error=error)

@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    return redirect(url_for('login'))

@app.route('/')
@login_required
def index():
    return render_template('home.html')

@app.route('/fitness')
@login_required
def fitness_dashboard():
    return render_template('index.html')

@app.route('/api/home_summary', methods=['GET'])
@login_required
def get_home_summary():
    """Return lightweight cached suite overview for the Home landing page."""
    try:
        from newspaper import engine as np_engine, storage as np_storage

        settings = load_settings()
        settings['app_version'] = APP_VERSION

        try:
            garmin_snapshot = np_engine._load_latest_garmin_snapshot()
        except Exception as ge:
            logger.debug(f"Home summary Garmin snapshot failed: {ge}")
            garmin_snapshot = {}

        today_str = np_storage.get_today_str()
        ed = np_storage.get_edition(today_str)
        clips = np_storage.get_clips()
        editions = np_storage.list_archived_editions()
        lead_story = (ed or {}).get('lead_story') or {}

        newspaper_summary = {
            'has_today': bool(ed),
            'date': (ed or {}).get('date') or today_str,
            'date_display': (ed or {}).get('date_display') or '',
            'issue_number': (ed or {}).get('issue_number') or '',
            'lead_headline': lead_story.get('headline') or '',
            'weather': (ed or {}).get('weather') or {},
            'clips_count': len(clips),
            'editions_count': len(editions),
        }

        try:
            from tasks import engine as tasks_engine
            tasks_summary = tasks_engine.get_tasks_home_summary()
        except Exception as te:
            logger.debug(f"Home summary tasks failed: {te}")
            tasks_summary = {}

        return jsonify({
            'app_version': APP_VERSION,
            'settings': settings,
            'fitness': garmin_snapshot,
            'newspaper': newspaper_summary,
            'tasks': tasks_summary,
        })
    except Exception as e:
        logger.error(f"Error building home summary: {e}")
        return jsonify({'error': str(e)}), 500

def _normalize_model_label(label):
    cleaned = re.sub(r'\s*\((recommended|live api|preview|latest)\)\s*', ' ', str(label or ''), flags=re.IGNORECASE)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().lower()
    return cleaned


def _classify_live_model_group(model_id, display_name):
    text = f"{model_id} {display_name}".lower()
    if any(tok in text for tok in ('pro', 'think', 'reason', '27b', '3.7')):
        return 'Reasoning & Pro'
    if 'flash' in text and 'image' not in text and 'live' not in text and 'banana' not in text:
        return 'Recommended / Daily Drivers'
    return 'Live / Specialized'


def _discover_live_gemini_models(base_models):
    """Merge live generative Gemini/Gemma models from the API key into base_models (1h TTL cache)."""
    api_key = os.getenv('GEMINI_API_KEY')
    if not api_key:
        return [dict(item) for item in base_models]

    now_ts = time.time()
    cached = _LIVE_MODELS_CACHE.get('models')
    if cached is not None and (now_ts - _LIVE_MODELS_CACHE.get('timestamp', 0)) < 3600:
        return [dict(item) for item in cached]

    merged = [dict(item) for item in base_models]
    seen_ids = {item['id'].lower() for item in merged}
    seen_names = {_normalize_model_label(item.get('name')) for item in merged}

    try:
        client = genai.Client(api_key=api_key)
        excluded_tokens = (
            'embedding', 'imagen', 'veo', 'tts', 'native-audio',
            'audio', 'aqa', 'robotics', 'computer-use', 'lyria', 'bisheng',
        )
        for m in client.models.list():
            raw_name = getattr(m, 'name', '') or ''
            model_id = raw_name.split('/')[-1].strip()
            lower_id = model_id.lower()
            if not model_id or lower_id in seen_ids:
                continue
            if not (lower_id.startswith('gemini-') or lower_id.startswith('gemma-')):
                continue
            if any(tok in lower_id for tok in excluded_tokens):
                continue
            actions = getattr(m, 'supported_actions', None) or getattr(m, 'supported_generation_methods', None)
            if actions and 'generateContent' not in actions:
                continue
            display_name = (getattr(m, 'display_name', '') or model_id).strip()
            norm_name = _normalize_model_label(display_name)
            if not norm_name or norm_name in seen_names:
                continue
            desc = (getattr(m, 'description', '') or 'Live model discovered from your Gemini API key').strip()
            if len(desc) > 120:
                desc = desc[:117] + '...'
            merged.append({
                'id': model_id,
                'name': f"{display_name} (Live API)" if display_name != model_id else model_id,
                'group': _classify_live_model_group(model_id, display_name),
                'description': desc,
            })
            seen_ids.add(lower_id)
            seen_names.add(norm_name)
    except Exception as e:
        logger.debug(f"Live Gemini model discovery skipped/failed: {e}")

    _LIVE_MODELS_CACHE['timestamp'] = now_ts
    _LIVE_MODELS_CACHE['models'] = [dict(item) for item in merged]
    return merged


@app.route('/api/settings', methods=['GET'])
@login_required
def get_settings():
    """Get current settings."""
    try:
        settings = load_settings()
        # Add app version
        settings['app_version'] = APP_VERSION
        # Add available models list (base list + live API key discovery)
        settings['available_models'] = _discover_live_gemini_models(BASE_AVAILABLE_MODELS)
        return jsonify(settings)
    except Exception as e:
        logger.error(f"Error getting settings: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/settings', methods=['POST'])
@login_required
def update_settings():
    """Update settings."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
        
        current_settings = load_settings()
        
        # Update only allowed fields
        if 'ai_model' in data:
            current_settings['ai_model'] = data['ai_model']
            logger.info(f"AI model updated to: {data['ai_model']}")
            
            # Clear AI insights cache when model changes (memory + disk)
            gc.ai_insights_cache = {'timestamp': 0, 'data': None}
            save_ai_insights_cache(None, 0)
            
        if 'pb_start_year' in data:
            try:
                yr = int(data['pb_start_year'])
                current_settings['pb_start_year'] = yr
                logger.info(f"PB Sync start year updated to: {yr}")
            except: pass
        if 'athlete_ftp' in data:
            try:
                ftp_val = float(data['athlete_ftp'])
                if ftp_val > 0:
                    current_settings['athlete_ftp'] = round(ftp_val)
                    logger.info(f"Athlete FTP updated to: {current_settings['athlete_ftp']}")
            except: pass
        
        if save_settings(current_settings):
            return jsonify({'success': True, 'settings': current_settings})
        else:
            return jsonify({'error': 'Failed to save settings'}), 500
            
    except Exception as e:
        logger.error(f"Error updating settings: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/settings/muscle_mapping', methods=['GET', 'POST'])
@login_required
def settings_muscle_mapping():
    """Get or update strength exercise muscle mapping."""
    if request.method == 'POST':
        try:
            data = request.get_json()
            if not isinstance(data, dict):
                return jsonify({'error': 'Invalid format, expected dictionary'}), 400
            save_muscle_mapping(data)
            return jsonify({'success': True, 'message': 'Muscle mapping saved successfully'})
        except Exception as e:
            logger.error(f"Failed to save muscle mapping: {e}")
            return jsonify({'error': str(e)}), 500
    else:
        return jsonify(load_muscle_mapping())

@app.route('/api/cache/refresh', methods=['POST'])
@login_required
def refresh_cache():
    """Manually refresh cache for a date range."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
            
        start_str = data.get('start_date')
        end_str = data.get('end_date')
        scope = data.get('scope', 'all')
        if scope == 'activities':
            metrics = ['activities']
        elif scope == 'weight':
            metrics = ['weight']
        else:
            metrics = data.get('metrics') or ['stats', 'activities', 'steps', 'sleep', 'weight', 'hr', 'hrv', 'stress', 'intensity_minutes', 'hydration']
        
        if not start_str or not end_str:
            return jsonify({'error': 'Missing start_date or end_date'}), 400
            
        start_date = datetime.strptime(start_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_str, '%Y-%m-%d').date()
        
        if start_date > end_date:
            return jsonify({'error': 'start_date must be before end_date'}), 400
            
        is_activities_only = (metrics == ['activities'])
        is_weight_only = (metrics == ['weight'])
        # Limit range for per-day health metrics to avoid timing out or hitting rate limits
        if not is_activities_only and not is_weight_only and (end_date - start_date).days > 31:
            return jsonify({'error': 'All Daily Metrics is limited to 31 days at once. Select "Activities & Heatmap Routes" or "Weight History" to refresh longer historical ranges.'}), 400

        mgr = get_sync_manager()

        if is_weight_only:
            # Batch-sync weight in 1-year chunks
            curr_start = start_date
            while curr_start <= end_date:
                curr_end = min(end_date, curr_start + timedelta(days=364))
                logger.info(f"Manual weight refresh: {curr_start} to {curr_end}")
                mgr._sync_weight_range(curr_start, curr_end)
                curr_start = curr_end + timedelta(days=1)

            gc.activity_heatmap_cache = {'data': None, 'timestamp': 0}
            gc.ai_insights_cache = {'data': None, 'timestamp': 0}

            return jsonify({
                'success': True,
                'message': f'Synced weight data from {start_str} to {end_str}.'
            })

        if is_activities_only:
            # Batch-sync activities in 1-year chunks so multi-year ranges never time out
            curr_start = start_date
            while curr_start <= end_date:
                curr_end = min(end_date, curr_start + timedelta(days=364))
                logger.info(f"Manual activities refresh: {curr_start} to {curr_end}")
                mgr._sync_activities_range(curr_start, curr_end)
                curr_start = curr_end + timedelta(days=1)

            acts = mgr.get_range('activities', start_date, end_date, allow_live_sync=False)
            poly_cache.reload_if_changed()
            missing_poly = []
            seen = set()
            for act in acts:
                if isinstance(act, dict):
                    aid = act.get('activityId')
                    if aid is not None and aid not in seen:
                        seen.add(aid)
                        if not poly_cache.has(aid):
                            missing_poly.append(aid)

            gc.activity_heatmap_cache = {'data': None, 'timestamp': 0}
            gc.heatmap_cache = {'data': None, 'timestamp': 0, 'range': None}
            gc.ai_insights_cache = {'data': None, 'timestamp': 0}

            if missing_poly and mgr.client:
                with fetch_lock:
                    gc.fetch_generation += 1
                    gc.active_fetch_range = 'manual_refresh'
                    gc.is_fetching = True
                    current_gen = gc.fetch_generation
                    t = threading.Thread(target=background_polyline_fetcher, args=(mgr.client, missing_poly, current_gen))
                    t.daemon = True
                    t.start()

            # Clear activity detail caches and weather cache so fresh weather & metrics apply immediately
            try:
                weather_file = os.path.join("data", 'weather_cache.json')
                if os.path.exists(weather_file):
                    os.remove(weather_file)
                detail_dir = os.path.join(GarminPersistence.BASE_DIR, 'activity_details')
                if os.path.exists(detail_dir):
                    for df in glob.glob(os.path.join(detail_dir, '*.json')):
                        try: os.remove(df)
                        except Exception: pass
            except Exception as cle:
                logger.warning(f"Could not clear activity details during refresh: {cle}")

            route_msg = f" Syncing {len(missing_poly)} GPS routes in background." if missing_poly else " All GPS routes cached."
            return jsonify({
                'success': True,
                'message': f'Synced {len(seen)} activities from {start_str} to {end_str}.{route_msg}'
            })

        for metric in metrics:
            logger.info(f"Manual refresh: {metric} from {start_date} to {end_date}")
            mgr.get_range(metric, start_date, end_date, force_refresh=True)
            
        # Invalidate memory-based summaries that might be affected
        gc.activity_heatmap_cache = {'data': None, 'timestamp': 0}
        gc.heatmap_cache = {'data': None, 'timestamp': 0, 'range': None}
        gc.ai_insights_cache = {'data': None, 'timestamp': 0}

        return jsonify({'success': True, 'message': f'Successfully refreshed {len(metrics)} metrics from {start_str} to {end_str}.'})
    except Exception as e:
        logger.error(f"Error refreshing cache: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/check_update', methods=['GET'])
@login_required
def check_update():
    """Check for updates from GitHub."""
    try:
        git_cmd = get_git_command()
        if not git_cmd:
            return jsonify({'error': 'Git is not detected. Please install Git and restart the application.'}), 400

        # Fetch current state and tags from remote
        subprocess.run([git_cmd, 'fetch', '--all', '--tags'], check=True, capture_output=True, text=True)
        
        # Get head of local and remote (always prefer origin/main)
        local_res = subprocess.run([git_cmd, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True)
        try:
            remote_res = subprocess.run([git_cmd, 'rev-parse', 'origin/main'], check=True, capture_output=True, text=True)
            remote_sha = remote_res.stdout.strip()
        except subprocess.CalledProcessError:
            remote_res = subprocess.run([git_cmd, 'rev-parse', '@{u}'], check=True, capture_output=True, text=True)
            remote_sha = remote_res.stdout.strip()
        
        local_sha = local_res.stdout.strip()
        
        return jsonify({
            'update_available': local_sha != remote_sha,
            'local_sha': local_sha[:7],
            'remote_sha': remote_sha[:7]
        })
    except Exception as e:
        logger.error(f"Error checking for updates: {e}")
        return jsonify({'error': f"Git error: {str(e)}"}), 500

@app.route('/api/perform_update', methods=['POST'])
@login_required
def perform_update():
    """Trigger the update script."""
    try:
        if os.name == 'nt':
            # Windows: Look for a .ps1 or .bat script (to be created)
            script_path = os.path.join(os.path.dirname(__file__), 'Scripts', 'updateApp.ps1')
            if not os.path.exists(script_path):
                return jsonify({'error': 'Windows update script (updateApp.ps1) not found'}), 404
            subprocess.Popen(['powershell', '-ExecutionPolicy', 'Bypass', '-File', script_path], start_new_session=True)
        else:
            # Linux/Mac
            bash_cmd = get_bash_command()
            if not bash_cmd:
                return jsonify({'error': 'bash not found. Please install bash and restart the application.'}), 400
            
            script_path = os.path.join(os.path.dirname(__file__), 'Scripts', 'updateApp.sh')
            if not os.path.exists(script_path):
                return jsonify({'error': 'Update script not found'}), 404
            
            # Ensure the script is executable
            try:
                os.chmod(script_path, 0o755)
            except:
                pass

            subprocess.Popen([bash_cmd, script_path], start_new_session=True)
        
        return jsonify({'success': True, 'message': 'Update started'})
    except Exception as e:
        logger.error(f"Error performing update: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/update_log', methods=['GET'])
@login_required
def get_update_log():
    """Retrieve output of the last update attempt."""
    log_file = os.path.join("data", "update.log")
    if os.path.exists(log_file):
        try:
            with open(log_file, 'r', encoding='utf-8', errors='ignore') as f:
                lines = f.readlines()
                return jsonify({'log': "".join(lines[-100:])})
        except Exception as e:
            return jsonify({'error': str(e)}), 500
    return jsonify({'log': 'No update log found yet.'})

@app.route('/api/stats')
@login_required
def get_stats():
    try:
        mgr = get_sync_manager()
        today = get_today()
        today_str = today.isoformat()
        logger.info(f"Dashboard Update: Fetching data for {today_str}")
        
        # 1. Fetch Metrics via Persistent Sync Manager
        cal_data = mgr.get_metric_for_date('stats', today_str) or {}
        sleep_data = mgr.get_metric_for_date('sleep', today_str) or {}
        hrv_data = mgr.get_metric_for_date('hrv', today_str) or {}
        hr_data_today = mgr.get_metric_for_date('hr', today_str) or {}
        
        # If today has no stats yet in cache, fallback to the most recent cached day so UI isn't empty
        if not cal_data.get('steps') and not cal_data.get('total') and not cal_data.get('resting_hr'):
            prev_d, prev_cal = GarminPersistence.get_latest_cached_day('stats')
            if prev_cal:
                cal_data = prev_cal
                sleep_data = mgr.get_metric_for_date('sleep', prev_d) or sleep_data
                hrv_data = mgr.get_metric_for_date('hrv', prev_d) or hrv_data

        if not hr_data_today.get('heartRateValues') and not hr_data_today.get('restingHeartRate'):
            prev_hr_d, prev_hr = GarminPersistence.get_latest_cached_day('hr')
            if prev_hr:
                hr_data_today = prev_hr

        rhr_val = cal_data.get('resting_hr') or hr_data_today.get('restingHeartRate') or hr_data_today.get('sleepingRestingHeartRate') or 0
        max_hr_val = cal_data.get('max_hr') or hr_data_today.get('maxHeartRate') or 0
        
        # 2. Recent activities (using last 7 days range for cache reliability)
        start_date = today - timedelta(days=7)
        acts_raw = mgr.get_range('activities', start_date, today)
        sessions = group_activities_into_sessions(acts_raw)
        
        # Flatten sessions for UI
        ui_activities = []
        for s in sessions:
            if len(s) == 1:
                ui_activities.append(s[0])
            else:
                total_dist = sum(n(a.get('distance', 0)) for a in s)
                total_dur = sum(n(a.get('duration', 0)) for a in s)
                total_cals = sum(n(a.get('calories') or a.get('summaryDTO', {}).get('calories')) for a in s)
                primary = max(s, key=lambda x: n(x.get('distance', 0))) if s else s[0]
                
                grouped = primary.copy()
                grouped['distance'] = total_dist
                grouped['duration'] = total_dur
                grouped['calories'] = total_cals
                grouped['activityName'] = f"Grouped Session: {len(s)} Stages"
                grouped['is_grouped'] = True
                grouped['grouped_ids'] = [str(a.get('activityId')) for a in s]
                grouped['grouped_activities'] = s
                ui_activities.append(grouped)

        # 3. Weight - Fetch from Sync Manager (it handles looking back for data)
        # We try today, but if empty, mgr uses the specific lookup logic
        weight_doc = mgr.get_metric_for_date('weight', today_str) or {}
        weight_grams = weight_doc.get('weight', 0)
        
        # If today's weight is missing, let's look back 5 days specifically via manager
        if not weight_grams:
            for i in range(1, 6):
                prev_date = (today - timedelta(days=i)).isoformat()
                prev_weight = mgr.get_metric_for_date('weight', prev_date) or {}
                if prev_weight.get('weight'):
                    weight_grams = prev_weight['weight']
                    break

        height_cm = get_user_height(mgr)
        bmi = None
        if weight_grams and height_cm:
            height_m = height_cm / 100.0
            kg = weight_grams / 1000.0
            bmi = round(kg / (height_m * height_m), 1)

        response_data = {
            'offline_mode': mgr.client is None,
            'steps': cal_data.get('steps', 0),
            'steps_goal': cal_data.get('steps_goal', 10000),
            'resting_hr': rhr_val,
            'max_hr': max_hr_val,
            'stress_avg': cal_data.get('stress_avg', 0),
            'sleep_seconds': n(sleep_data.get('sleepTimeSeconds')),
            'sleep_score': n(
                sleep_data.get('sleepScore') or 
                sleep_data.get('score') or 
                sleep_data.get('sleepScores', {}).get('overall', {}).get('value')
            ),
            'hrv': hrv_data,
            'activities': ui_activities[:10], # Cap to 10 for UI
            'weight_grams': weight_grams,
            'bmi': bmi,
            'user_height_cm': height_cm,
            'calories': {
                'total': cal_data.get('total', 0),
                'active': cal_data.get('active', 0),
                'resting': cal_data.get('resting', 0)
            }
        }
        return jsonify(response_data)
        
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 500
    except Exception as e:
        logger.error(f"Error fetching data: {e}")
        return jsonify({'error': 'Failed to fetch data from Garmin. Check server logs.'}), 500

@app.route('/api/goals')
@login_required
def get_user_goals():
    try:
        client = get_garmin_client()
        if not client: return jsonify([])
        active_goals = client.get_goals("active")
        future_goals = client.get_goals("future")
        # Combine lists
        all_goals = active_goals + future_goals
        return jsonify(all_goals)
    except Exception as e:
        logger.error(f"Error fetching goals: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/goals_config')
@login_required
def get_goals_config():
    try:
        return jsonify({
            'monthly': {
                'running': float(os.getenv('MONTHLY_RUNNING_GOAL', 20)),
                'cycling': float(os.getenv('MONTHLY_CYCLING_GOAL', 200))
            },
            'yearly': {
                'running': float(os.getenv('YEARLY_RUNNING_GOAL', 365)),
                'cycling': float(os.getenv('YEARLY_CYCLING_GOAL', 5000))
            }
        })
    except Exception as e:
        logger.error(f"Error fetching goals config: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/longterm_stats')
@login_required
def get_longterm_stats():
    try:
        mgr = get_sync_manager()
        today = get_today()
        
        # Calculate start dates
        start_of_month = today.replace(day=1)
        start_of_year = today.replace(month=1, day=1)
        
        # Fetch all activities from the cache for the entire year
        all_activities = mgr.get_range('activities', start_of_year, today)
        
        def calculate_mileage(activities, start_date):
            running = 0
            cycling = 0
            for a in activities:
                # Filter by date
                act_date = parse_activity_date(a)
                if not act_date or act_date < start_date:
                    continue
                
                dist_mi = n(a.get('distance', 0)) * 0.000621371
                if is_running_activity(a):
                    running += dist_mi
                elif is_cycling_activity(a):
                    cycling += dist_mi
            return running, cycling

        month_run, month_cycle = calculate_mileage(all_activities, start_of_month)
        year_run, year_cycle = calculate_mileage(all_activities, start_of_year)
        
        return jsonify({
            'month': {
                'running': month_run,
                'cycling': month_cycle
            },
            'year': {
                'running': year_run,
                'cycling': year_cycle
            }
        })
    except Exception as e:
        logger.error(f"Error fetching longterm stats: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/ytd_mileage_comparison')
@login_required
def get_ytd_mileage_comparison():
    try:
        mgr = get_sync_manager()
        today = get_today()
        current_day_of_year = today.timetuple().tm_yday
        
        # Build daily cumulative data for each year
        cycling_daily_data = {}
        running_daily_data = {}
        
        # Years to compare (Current + Previous)
        target_years = [2024, 2025, 2026]
        
        for year in target_years:
            # Target date range: Jan 1 to same day-of-year as today OR Dec 31 if year is past
            start_date = date(year, 1, 1)
            end_of_year = date(year, 12, 31)
            
            # For current year, only fetch up to today
            if year == today.year:
                end_fetch = today
            elif year > today.year:
                # Placeholder for future years if applicable
                cycling_daily_data[str(year)] = [0] * current_day_of_year
                running_daily_data[str(year)] = [0] * current_day_of_year
                continue
            else:
                # Past year - we actually only need the cumulative up to current_day_of_year for comparison
                end_fetch = date(year, 12, 31)

            try:
                logger.info(f"YTD Comparison: Processing year {year} via Sync Manager...")
                # Get activities for the whole year (cached monthly)
                activities = mgr.get_range('activities', start_date, end_fetch)
                
                day_map_cycle = {}
                day_map_run = {}
                
                for act in activities:
                    d = parse_activity_date(act)
                    if not d or d.year != year:
                        continue
                    try:
                        d_num = d.timetuple().tm_yday
                        dist_meters = n(act.get('distance', 0))
                        
                        # Cycling
                        if is_cycling_activity(act):
                            day_map_cycle[d_num] = day_map_cycle.get(d_num, 0) + dist_meters
                        # Running
                        elif is_running_activity(act):
                            day_map_run[d_num] = day_map_run.get(d_num, 0) + dist_meters
                    except: continue

                # Build cumulative arrays up to current_day_of_year
                cycle_cumulative = []
                run_cumulative = []
                cum_c_m = 0
                cum_r_m = 0
                
                M_TO_MI = 0.000621371
                
                for d in range(1, current_day_of_year + 1):
                    cum_c_m += day_map_cycle.get(d, 0)
                    cum_r_m += day_map_run.get(d, 0)
                    cycle_cumulative.append(round(cum_c_m * M_TO_MI, 1))
                    run_cumulative.append(round(cum_r_m * M_TO_MI, 1))
                
                cycling_daily_data[str(year)] = cycle_cumulative
                running_daily_data[str(year)] = run_cumulative

            except Exception as e:
                logger.error(f"Error processing YTD for {year}: {e}")
                cycling_daily_data[str(year)] = [0] * current_day_of_year
                running_daily_data[str(year)] = [0] * current_day_of_year

        # Get goals from config
        cycle_goal = float(os.getenv('YEARLY_CYCLING_GOAL', 5000))
        run_goal = float(os.getenv('YEARLY_RUNNING_GOAL', 365))
        
        cycle_goal_increment = cycle_goal / 365
        run_goal_increment = run_goal / 365
        
        cycle_goal_line = [round(cycle_goal_increment * (i + 1), 1) for i in range(current_day_of_year)]
        run_goal_line = [round(run_goal_increment * (i + 1), 1) for i in range(current_day_of_year)]
        
        day_labels = [f"Day {i+1}" for i in range(current_day_of_year)]
        
        return jsonify({
            'labels': day_labels,
            'cycling': {
                'years': cycling_daily_data,
                'goal_line': cycle_goal_line,
                'yearly_goal': cycle_goal
            },
            'running': {
                'years': running_daily_data,
                'goal_line': run_goal_line,
                'yearly_goal': run_goal
            }
        })
    except Exception as e:
        logger.error(f"Error fetching YTD mileage comparison: {e}")
        return jsonify({'error': str(e)}), 500

def compare_analytics_core(period_a, period_b, sport, metric):
    def load_period_acts(period_str):
        acts = []
        if len(period_str) == 7: # YYYY-MM
            p = os.path.join('garmin_cache', 'activities', f"{period_str}.json")
            if os.path.exists(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    if isinstance(d, dict):
                        for day, day_acts in d.items():
                            if isinstance(day_acts, list):
                                for a in day_acts:
                                    if isinstance(a, dict):
                                        a['_date'] = day
                                        acts.append(a)
                    elif isinstance(d, list):
                        for a in d:
                            if isinstance(a, dict):
                                acts.append(a)
                except Exception as ex:
                    logger.warning(f"Error reading {p}: {ex}")
        elif len(period_str) == 4: # YYYY
            for p in glob.glob(os.path.join('garmin_cache', 'activities', f"{period_str}-*.json")):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    if isinstance(d, dict):
                        for day, day_acts in d.items():
                            if isinstance(day_acts, list):
                                for a in day_acts:
                                    if isinstance(a, dict):
                                        a['_date'] = day
                                        acts.append(a)
                    elif isinstance(d, list):
                        for a in d:
                            if isinstance(a, dict):
                                acts.append(a)
                except Exception as ex:
                    logger.warning(f"Error reading {p}: {ex}")
        return acts

    def filter_sport(acts, sp):
        if not sp or sp == 'all':
            return acts
        res = []
        for a in acts:
            if sp == 'cycling' and is_cycling_activity(a):
                res.append(a)
            elif sp == 'running' and is_running_activity(a):
                res.append(a)
            elif sp == 'walking':
                tkey = (a.get('activityType') or {}).get('typeKey', '') if isinstance(a.get('activityType'), dict) else str(a.get('activityType') or '')
                an = str(a.get('activityName') or '').lower()
                if any(w in tkey.lower() for w in ['walk', 'hike']) or any(w in an for w in ['walk', 'hike']):
                    res.append(a)
            elif sp == 'swimming':
                tkey = (a.get('activityType') or {}).get('typeKey', '') if isinstance(a.get('activityType'), dict) else str(a.get('activityType') or '')
                an = str(a.get('activityName') or '').lower()
                if 'swim' in tkey.lower() or 'swim' in an:
                    res.append(a)
        return res

    def extract_val(a, m):
        if m == 'distance':
            return round((a.get('distance') or 0) / 1609.34, 2)
        elif m == 'speed':
            s = a.get('averageSpeed')
            return round(s * 2.23694, 1) if s and s > 0 else 0.0
        elif m == 'duration':
            d = a.get('duration') or a.get('movingDuration') or a.get('elapsedDuration') or 0
            return round(d / 3600.0, 2)
        elif m == 'elevation':
            e = a.get('elevationGain') or 0
            return round(e * 3.28084, 0)
        elif m == 'power':
            p = a.get('avgPower') or a.get('normPower')
            return round(p) if p and p > 0 else 0
        elif m == 'hr':
            hr = a.get('averageHR')
            return round(hr) if hr and hr > 0 else 0
        elif m == 'calories':
            return round(a.get('calories') or 0)
        elif m == 'count':
            return 1
        return 0

    is_month = len(period_a) == 7 and len(period_b) == 7
    acts_a = filter_sport(load_period_acts(period_a), sport)
    acts_b = filter_sport(load_period_acts(period_b), sport)

    if is_month:
        try:
            dt_a = datetime.strptime(period_a, '%Y-%m')
            label_a = dt_a.strftime('%B %Y')
        except Exception:
            label_a = period_a
        try:
            dt_b = datetime.strptime(period_b, '%Y-%m')
            label_b = dt_b.strftime('%B %Y')
        except Exception:
            label_b = period_b
        num_intervals = 31
        labels = [f"Day {i}" for i in range(1, 32)]
    else:
        label_a = f"{period_a} Full Year"
        label_b = f"{period_b} Full Year"
        num_intervals = 12
        labels = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

    bars_a = [0.0] * num_intervals
    bars_b = [0.0] * num_intervals
    counts_a = [0] * num_intervals
    counts_b = [0] * num_intervals

    scatter_a = []
    scatter_b = []

    def populate(act_list, bars, counts, sc):
        for a in act_list:
            d_str = a.get('_date') or (a.get('startTimeLocal') or '')[:10] or (a.get('startTimeGMT') or '')[:10]
            if not d_str:
                continue
            try:
                dt = datetime.strptime(d_str, '%Y-%m-%d')
                idx = (dt.day - 1) if is_month else (dt.month - 1)
            except Exception:
                continue

            if 0 <= idx < num_intervals:
                v = extract_val(a, metric)
                dist_mi = extract_val(a, 'distance')
                spd_mph = extract_val(a, 'speed')

                bars[idx] += v
                counts[idx] += 1

                sc.append({
                    'id': a.get('activityId'),
                    'name': a.get('activityName') or 'Activity',
                    'date': d_str,
                    'x': dt.day if is_month else dt.month,
                    'y': v,
                    'dist': dist_mi,
                    'spd': spd_mph,
                    'dur': round((a.get('duration') or a.get('movingDuration') or 0) / 60.0)
                })

    populate(acts_a, bars_a, counts_a, scatter_a)
    populate(acts_b, bars_b, counts_b, scatter_b)

    if metric in ['speed', 'hr', 'power']:
        bars_a = [round(b / c, 1) if c > 0 else 0.0 for b, c in zip(bars_a, counts_a)]
        bars_b = [round(b / c, 1) if c > 0 else 0.0 for b, c in zip(bars_b, counts_b)]
    else:
        bars_a = [round(b, 2) for b in bars_a]
        bars_b = [round(b, 2) for b in bars_b]

    cum_a = []
    cum_b = []
    ta, tb = 0.0, 0.0
    for ba, bb in zip(bars_a, bars_b):
        ta += ba
        tb += bb
        cum_a.append(round(ta, 2))
        cum_b.append(round(tb, 2))

    vals_a = [extract_val(a, metric) for a in acts_a]
    vals_b = [extract_val(a, metric) for a in acts_b]

    unit_map = {
        'distance': 'mi',
        'speed': 'mph',
        'count': 'acts',
        'duration': 'hrs',
        'elevation': 'ft',
        'power': 'W',
        'hr': 'bpm',
        'calories': 'kcal'
    }
    unit = unit_map.get(metric, '')

    if metric in ['speed', 'hr']:
        sa = round(sum(vals_a) / len(vals_a), 1) if vals_a else 0.0
        sb = round(sum(vals_b) / len(vals_b), 1) if vals_b else 0.0
    elif metric == 'power':
        sa = round(sum(vals_a) / len(vals_a)) if vals_a else 0
        sb = round(sum(vals_b) / len(vals_b)) if vals_b else 0
    elif metric in ['elevation', 'calories', 'count']:
        sa = round(sum(vals_a))
        sb = round(sum(vals_b))
    else:
        sa = round(sum(vals_a), 1)
        sb = round(sum(vals_b), 1)

    delta = round(sa - sb, 1)
    delta_pct = round(((delta / sb) * 100), 1) if sb > 0 else 0.0

    return {
        'period_a': {'key': period_a, 'label': label_a, 'summary': sa, 'acts_count': len(acts_a)},
        'period_b': {'key': period_b, 'label': label_b, 'summary': sb, 'acts_count': len(acts_b)},
        'metric': metric,
        'unit': unit,
        'delta': delta,
        'delta_pct': delta_pct,
        'labels': labels,
        'bars_a': bars_a,
        'bars_b': bars_b,
        'cum_a': cum_a,
        'cum_b': cum_b,
        'scatter_a': scatter_a,
        'scatter_b': scatter_b
    }

@app.route('/api/analytics/compare')
@login_required
def api_analytics_compare():
    try:
        preset = request.args.get('preset', 'this_vs_last_month')
        period_a = request.args.get('period_a', '').strip()
        period_b = request.args.get('period_b', '').strip()
        sport = request.args.get('sport', 'cycling').strip().lower()
        metric = request.args.get('metric', 'distance').strip().lower()

        # Discover all available monthly activity cache files (capped at current local month in America/New_York)
        current_month_str = get_today().strftime('%Y-%m')
        cache_pattern = os.path.join('garmin_cache', 'activities', '*.json')
        files = glob.glob(cache_pattern)
        available_months = []
        for f in files:
            bn = os.path.basename(f)
            if bn.endswith('.json') and len(bn) == 12 and bn[:4].isdigit() and bn[5:7].isdigit():
                m_key = bn[:-5]
                if m_key <= current_month_str:
                    available_months.append(m_key)
        available_months.sort(reverse=True)

        available_years = sorted(list(set(m[:4] for m in available_months)), reverse=True)

        if not available_months:
            return jsonify({
                'available_months': [],
                'available_years': [],
                'data': {
                    'period_a': {'key': '', 'label': 'N/A', 'summary': 0, 'acts_count': 0},
                    'period_b': {'key': '', 'label': 'N/A', 'summary': 0, 'acts_count': 0},
                    'metric': metric,
                    'unit': '',
                    'delta': 0,
                    'delta_pct': 0,
                    'labels': [],
                    'bars_a': [],
                    'bars_b': [],
                    'cum_a': [],
                    'cum_b': [],
                    'scatter_a': [],
                    'scatter_b': []
                }
            })

        # Resolve period_a and period_b if not specified or preset is used
        if not period_a or not period_b:
            if preset == 'this_vs_last_year_month':
                period_a = available_months[0]
                target_prev = f"{int(period_a[:4]) - 1}{period_a[4:]}"
                if target_prev in available_months:
                    period_b = target_prev
                elif len(available_months) > 12:
                    period_b = available_months[12]
                else:
                    period_b = available_months[1] if len(available_months) > 1 else available_months[0]
            elif preset == 'this_vs_last_year':
                period_a = available_years[0]
                period_b = available_years[1] if len(available_years) > 1 else available_years[0]
            else: # this_vs_last_month
                period_a = available_months[0]
                period_b = available_months[1] if len(available_months) > 1 else available_months[0]

        data = compare_analytics_core(period_a, period_b, sport, metric)
        return jsonify({
            'available_months': available_months,
            'available_years': available_years,
            'data': data
        })
    except Exception as e:
        logger.error(f"Error in /api/analytics/compare: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500


@app.route('/api/analytics/explore')
@login_required
def api_analytics_explore():
    """Flexible multi-span, multi-bucket, multi-sport training data viewer."""
    try:
        today = get_today()
        today_str = today.isoformat()

        span = request.args.get('span', '3m').strip().lower()
        bucket = request.args.get('bucket', 'auto').strip().lower()
        sport = request.args.get('sport', 'cycling_vs_running').strip().lower()
        metric = request.args.get('metric', 'distance').strip().lower()
        overlay = request.args.get('overlay', 'none').strip().lower()
        accumulate = request.args.get('accumulate', 'false').strip().lower() == 'true'
        start_arg = request.args.get('start_date', '').strip()
        end_arg = request.args.get('end_date', '').strip()

        # Load all cached monthly activity files up to current month
        current_month_str = today.strftime('%Y-%m')
        files = sorted(glob.glob(os.path.join('garmin_cache', 'activities', '*.json')))
        all_acts = []
        seen_ids = set()
        for f in files:
            bn = os.path.basename(f)
            if not (bn.endswith('.json') and len(bn) == 12 and bn[:4].isdigit() and bn[5:7].isdigit()):
                continue
            if bn[:-5] > current_month_str:
                continue
            try:
                with open(f, 'r', encoding='utf-8') as fp:
                    d = json.load(fp)
                items = []
                if isinstance(d, dict):
                    for day_k, day_acts in d.items():
                        if isinstance(day_acts, list):
                            for a in day_acts:
                                if isinstance(a, dict):
                                    a_copy = dict(a)
                                    a_copy['_date'] = day_k
                                    items.append(a_copy)
                elif isinstance(d, list):
                    items = [dict(a) for a in d if isinstance(a, dict)]
                for a in items:
                    aid = a.get('activityId')
                    if aid and aid in seen_ids:
                        continue
                    if aid:
                        seen_ids.add(aid)
                    d_str = a.get('_date') or (a.get('startTimeLocal') or '')[:10] or (a.get('startTimeGMT') or '')[:10]
                    if not d_str or d_str > today_str:
                        continue
                    a['_date'] = d_str
                    all_acts.append(a)
            except Exception as ex:
                logger.warning(f"Explore read error {f}: {ex}")

        # Resolve date range [start_dt, end_dt]
        end_dt = today
        if span == 'custom' and end_arg:
            try:
                end_dt = min(today, date.fromisoformat(end_arg))
            except Exception:
                end_dt = today

        if span == '1w':
            start_dt = end_dt - timedelta(days=6)
        elif span == '1m':
            start_dt = end_dt - timedelta(days=29)
        elif span == '3m':
            start_dt = end_dt - timedelta(days=89)
        elif span == '6m':
            start_dt = end_dt - timedelta(days=179)
        elif span == '1y':
            start_dt = end_dt - timedelta(days=364)
        elif span == 'ytd':
            start_dt = date(end_dt.year, 1, 1)
        elif span == 'custom' and start_arg:
            try:
                start_dt = date.fromisoformat(start_arg)
            except Exception:
                start_dt = end_dt - timedelta(days=89)
        elif span == 'all':
            dates = [a['_date'] for a in all_acts if a.get('_date')]
            start_dt = date.fromisoformat(min(dates)) if dates else (end_dt - timedelta(days=364))
        else:
            start_dt = end_dt - timedelta(days=89)

        if start_dt > end_dt:
            start_dt = end_dt

        start_s = start_dt.isoformat()
        end_s = end_dt.isoformat()
        range_days = (end_dt - start_dt).days + 1

        if bucket == 'auto':
            if range_days <= 45:
                bucket = 'day'
            elif range_days <= 210:
                bucket = 'week'
            elif range_days <= 1100:
                bucket = 'month'
            else:
                bucket = 'year'

        def match_sport(a, sp):
            if sp == 'all':
                return True
            if sp == 'cycling':
                return is_cycling_activity(a)
            if sp == 'running':
                return is_running_activity(a)
            if sp == 'walking':
                tk = str((a.get('activityType') or {}).get('typeKey', '') if isinstance(a.get('activityType'), dict) else (a.get('activityType') or '')).lower()
                an = str(a.get('activityName') or '').lower()
                return any(w in tk for w in ('walk', 'hike')) or any(w in an for w in ('walk', 'hike'))
            if sp == 'swimming':
                tk = str((a.get('activityType') or {}).get('typeKey', '') if isinstance(a.get('activityType'), dict) else (a.get('activityType') or '')).lower()
                an = str(a.get('activityName') or '').lower()
                return 'swim' in tk or 'swim' in an
            return is_cycling_activity(a) or is_running_activity(a)

        in_range = [a for a in all_acts if start_s <= a['_date'] <= end_s]
        filtered = [a for a in in_range if match_sport(a, sport)]

        # Build ordered bucket keys & labels covering the entire span
        bucket_keys = []
        bucket_labels = {}
        cur = start_dt
        if bucket == 'day':
            while cur <= end_dt:
                k = cur.isoformat()
                bucket_keys.append(k)
                bucket_labels[k] = cur.strftime('%b %d').replace(' 0', ' ')
                cur += timedelta(days=1)
        elif bucket == 'week':
            cur_mon = start_dt - timedelta(days=start_dt.weekday())
            while cur_mon <= end_dt:
                k = cur_mon.isoformat()
                bucket_keys.append(k)
                bucket_labels[k] = 'Wk ' + cur_mon.strftime('%b %d').replace(' 0', ' ')
                cur_mon += timedelta(days=7)
        elif bucket == 'month':
            y, m = start_dt.year, start_dt.month
            while (y, m) <= (end_dt.year, end_dt.month):
                k = f"{y:04d}-{m:02d}"
                bucket_keys.append(k)
                bucket_labels[k] = date(y, m, 1).strftime('%b %y')
                m += 1
                if m > 12:
                    m = 1
                    y += 1
        else:  # year
            for y in range(start_dt.year, end_dt.year + 1):
                k = f"{y:04d}"
                bucket_keys.append(k)
                bucket_labels[k] = k

        def get_bucket_key(d_str):
            dt_obj = date.fromisoformat(d_str)
            if bucket == 'day':
                return d_str
            if bucket == 'week':
                return (dt_obj - timedelta(days=dt_obj.weekday())).isoformat()
            if bucket == 'month':
                return d_str[:7]
            return d_str[:4]

        def act_val(a, m_key):
            if m_key == 'distance':
                return (a.get('distance') or 0) / 1609.34
            if m_key == 'speed':
                s = a.get('averageSpeed') or 0
                return (s * 2.23694) if s > 0 else None
            if m_key == 'pace':
                dist_mi = (a.get('distance') or 0) / 1609.34
                dur_min = (a.get('duration') or a.get('movingDuration') or 0) / 60.0
                return (dur_min / dist_mi) if (dist_mi > 0.1 and dur_min > 0) else None
            if m_key == 'power':
                p = a.get('avgPower') or a.get('normPower') or 0
                return float(p) if p > 0 else None
            if m_key == 'duration':
                return (a.get('duration') or a.get('movingDuration') or a.get('elapsedDuration') or 0) / 3600.0
            if m_key == 'elevation':
                return (a.get('elevationGain') or 0) * 3.28084
            if m_key == 'hr':
                hr = a.get('averageHR') or 0
                return float(hr) if hr > 0 else None
            if m_key == 'calories':
                return float(a.get('calories') or 0)
            if m_key == 'count':
                return 1.0
            return 0.0

        ADDITIVE_METRICS = {'distance', 'duration', 'elevation', 'calories', 'count'}
        UNIT_MAP = {
            'distance': 'mi', 'speed': 'mph', 'pace': 'min/mi', 'power': 'W',
            'duration': 'hrs', 'elevation': 'ft', 'hr': 'bpm', 'calories': 'kcal', 'count': 'workouts'
        }

        def agg_series(acts_subset, m_key):
            buckets = {k: [] for k in bucket_keys}
            for a in acts_subset:
                bk = get_bucket_key(a['_date'])
                if bk in buckets:
                    v = act_val(a, m_key)
                    if v is not None:
                        buckets[bk].append(v)
            out = []
            running_sum = 0.0
            running_vals = []
            for k in bucket_keys:
                vals = buckets[k]
                if m_key in ADDITIVE_METRICS:
                    val = sum(vals)
                    if accumulate:
                        running_sum += val
                        out.append(round(running_sum, 2))
                    else:
                        out.append(round(val, 2))
                else:
                    if vals:
                        avg_v = sum(vals) / len(vals)
                        running_vals.extend(vals)
                        out.append(round((sum(running_vals) / len(running_vals)) if accumulate else avg_v, 1))
                    else:
                        out.append(round(sum(running_vals) / len(running_vals), 1) if (accumulate and running_vals) else None)
            return out

        cycling_acts = [a for a in filtered if is_cycling_activity(a)]
        running_acts = [a for a in filtered if is_running_activity(a)]

        if sport == 'cycling_vs_running':
            primary_series = agg_series(cycling_acts, metric)
            secondary_series = agg_series(running_acts, metric)
            primary_label = 'Cycling'
            secondary_label = 'Running'
        else:
            primary_series = agg_series(filtered, metric)
            secondary_series = None
            primary_label = sport.capitalize() if sport != 'all' else 'All Sports'
            secondary_label = None

        overlay_series = agg_series(filtered, overlay) if (overlay and overlay != 'none' and overlay != metric) else None

        # Summary KPIs across filtered activities
        total_miles = round(sum((a.get('distance') or 0) / 1609.34 for a in filtered), 1)
        cycling_miles = round(sum((a.get('distance') or 0) / 1609.34 for a in cycling_acts), 1)
        running_miles = round(sum((a.get('distance') or 0) / 1609.34 for a in running_acts), 1)
        total_hours = round(sum((a.get('duration') or a.get('movingDuration') or 0) / 3600.0 for a in filtered), 1)
        elevation_ft = round(sum((a.get('elevationGain') or 0) * 3.28084 for a in filtered))
        total_cals = round(sum((a.get('calories') or 0) for a in filtered))
        speeds = [(a.get('averageSpeed') or 0) * 2.23694 for a in filtered if (a.get('averageSpeed') or 0) > 0]
        powers = [a.get('avgPower') or a.get('normPower') for a in filtered if (a.get('avgPower') or a.get('normPower') or 0) > 0]
        hrs = [a.get('averageHR') for a in filtered if (a.get('averageHR') or 0) > 0]
        run_paces = [
            ((a.get('duration') or a.get('movingDuration') or 0) / 60.0) / ((a.get('distance') or 0) / 1609.34)
            for a in running_acts
            if (a.get('distance') or 0) > 160 and (a.get('duration') or a.get('movingDuration') or 0) > 0
        ]

        # Individual workouts for scatter/drilldown
        workouts = []
        for a in sorted(filtered, key=lambda x: x['_date']):
            v = act_val(a, metric)
            if v is None:
                continue
            workouts.append({
                'id': a.get('activityId'),
                'name': a.get('activityName') or 'Workout',
                'date': a['_date'],
                'sport': 'cycling' if is_cycling_activity(a) else ('running' if is_running_activity(a) else 'other'),
                'bucket_idx': bucket_keys.index(get_bucket_key(a['_date'])) if get_bucket_key(a['_date']) in bucket_keys else 0,
                'y': round(v, 2),
                'dist': round((a.get('distance') or 0) / 1609.34, 1),
                'spd': round((a.get('averageSpeed') or 0) * 2.23694, 1),
                'pwr': round(a.get('avgPower') or a.get('normPower') or 0),
                'dur': round((a.get('duration') or 0) / 60.0),
                'hr': round(a.get('averageHR') or 0)
            })

        return jsonify({
            'span': span,
            'bucket': bucket,
            'sport': sport,
            'metric': metric,
            'overlay': overlay,
            'accumulate': accumulate,
            'start_date': start_s,
            'end_date': end_s,
            'labels': [bucket_labels[k] for k in bucket_keys],
            'series': {
                'primary': primary_series,
                'primary_label': primary_label,
                'secondary': secondary_series,
                'secondary_label': secondary_label,
                'unit': UNIT_MAP.get(metric, ''),
                'overlay': overlay_series,
                'overlay_label': overlay.capitalize() if overlay_series else None,
                'overlay_unit': UNIT_MAP.get(overlay, '') if overlay_series else ''
            },
            'summary': {
                'total_miles': total_miles,
                'cycling_miles': cycling_miles,
                'running_miles': running_miles,
                'workouts': len(filtered),
                'cycling_workouts': len(cycling_acts),
                'running_workouts': len(running_acts),
                'total_hours': total_hours,
                'elevation_ft': elevation_ft,
                'calories': total_cals,
                'avg_speed_mph': round(sum(speeds) / len(speeds), 1) if speeds else None,
                'avg_power_w': round(sum(powers) / len(powers)) if powers else None,
                'avg_hr': round(sum(hrs) / len(hrs)) if hrs else None,
                'avg_pace_min_mi': round(sum(run_paces) / len(run_paces), 2) if run_paces else None,
                'span_label': f"{start_dt.strftime('%b %d, %Y')} – {end_dt.strftime('%b %d, %Y')}"
            },
            'workouts': workouts
        })
    except Exception as e:
        logger.error(f"Error in /api/analytics/explore: {e}", exc_info=True)
        return jsonify({'error': str(e)}), 500

def hour_to_time_str(h_val):
    if h_val is None:
        return '--'
    try:
        h = h_val if h_val < 24.0 else h_val - 24.0
        total_mins = int(round(h * 60))
        hours = (total_mins // 60) % 24
        mins = total_mins % 60
        period = 'AM' if hours < 12 else 'PM'
        disp_h = hours if hours <= 12 else hours - 12
        if disp_h == 0:
            disp_h = 12
        return f"{disp_h}:{mins:02d} {period}"
    except Exception:
        return '--'

def format_sleep_day(sleep_data, mgr=None, date_str=None):
    if not sleep_data or not isinstance(sleep_data, dict):
        return {}
    scores = sleep_data.get('sleepScores', {}) if isinstance(sleep_data.get('sleepScores'), dict) else {}
    overall_score = scores.get('overall', {}).get('value') if isinstance(scores, dict) else (sleep_data.get('sleepScore') or sleep_data.get('score'))
    
    # Bed & Wake times
    s_ts = sleep_data.get('sleepStartTimestampLocal')
    e_ts = sleep_data.get('sleepEndTimestampLocal')
    b_hour, w_hour = None, None
    b_str, w_str = '--', '--'
    if s_ts:
        try:
            s_dt = datetime.fromtimestamp(s_ts / 1000, timezone.utc)
            h = s_dt.hour + s_dt.minute / 60.0
            b_hour = round(h if h >= 12.0 else h + 24.0, 2)
            b_str = s_dt.strftime('%I:%M %p').lstrip('0')
        except Exception:
            pass
    if e_ts:
        try:
            e_dt = datetime.fromtimestamp(e_ts / 1000, timezone.utc)
            h = e_dt.hour + e_dt.minute / 60.0
            w_hour = round(h if h >= 12.0 else h + 24.0, 2)
            w_str = e_dt.strftime('%I:%M %p').lstrip('0')
        except Exception:
            pass
            
    # Sleep Levels / Stages Timeline
    gmt_ts = sleep_data.get('sleepStartTimestampGMT')
    offset_sec = (gmt_ts - s_ts) / 1000 if (gmt_ts and s_ts) else 0
    raw_levels = sleep_data.get('sleepLevels', [])
    
    if not raw_levels and mgr and mgr.client and date_str:
        try:
            res = mgr.client.get_sleep_data(date_str)
            if res and isinstance(res, dict):
                raw_levels = res.get('sleepLevels', [])
                if 'restlessMomentsCount' in res and 'restlessMomentsCount' not in sleep_data:
                    sleep_data['restlessMomentsCount'] = res['restlessMomentsCount']
                sleep_data['sleepLevels'] = raw_levels
                month_data = GarminPersistence.load_month('sleep', date_str)
                if date_str in month_data:
                    month_data[date_str]['sleepLevels'] = raw_levels
                    if 'restlessMomentsCount' in res:
                        month_data[date_str]['restlessMomentsCount'] = res['restlessMomentsCount']
                    GarminPersistence.save_month('sleep', date_str, month_data)
        except Exception as e:
            logger.debug(f"Could not fetch sleepLevels for {date_str}: {e}")

    levels = []
    for lvl in (raw_levels or []):
        try:
            s_str = lvl['startGMT'].rstrip('Z').split('.')[0]
            e_str = lvl['endGMT'].rstrip('Z').split('.')[0]
            s_gmt = datetime.fromisoformat(s_str)
            e_gmt = datetime.fromisoformat(e_str)
            s_loc = s_gmt - timedelta(seconds=offset_sec)
            e_loc = e_gmt - timedelta(seconds=offset_sec)
            levels.append({
                'startLocal': s_loc.strftime('%Y-%m-%dT%H:%M:%S'),
                'endLocal': e_loc.strftime('%Y-%m-%dT%H:%M:%S'),
                'startTime': s_loc.strftime('%I:%M %p').lstrip('0'),
                'endTime': e_loc.strftime('%I:%M %p').lstrip('0'),
                'startEpoch': s_loc.timestamp(),
                'endEpoch': e_loc.timestamp(),
                'duration': (e_gmt - s_gmt).total_seconds(),
                'activityLevel': int(lvl.get('activityLevel', 1))
            })
        except Exception as e:
            logger.debug(f"Failed parsing sleepLevel epoch: {e}")
            
    total_sec = sleep_data.get('sleepTimeSeconds') or 0
    deep_sec = sleep_data.get('deepSleepSeconds') or 0
    light_sec = sleep_data.get('lightSleepSeconds') or 0
    rem_sec = sleep_data.get('remSleepSeconds') or 0
    awake_sec = sleep_data.get('awakeSleepSeconds') or 0

    return {
        'date': sleep_data.get('calendarDate') or date_str,
        'score': overall_score,
        'total': total_sec,
        'deep': deep_sec,
        'light': light_sec,
        'rem': rem_sec,
        'awake': awake_sec,
        'bedTime': b_str,
        'wakeTime': w_str,
        'bedHour': b_hour,
        'wakeHour': w_hour,
        'sleepScores': scores,
        'feedback': sleep_data.get('sleepScoreFeedback'),
        'insight': sleep_data.get('sleepScoreInsight'),
        'personalizedInsight': sleep_data.get('sleepScorePersonalizedInsight'),
        'avgStress': sleep_data.get('avgSleepStress'),
        'awakeCount': sleep_data.get('awakeCount'),
        'restlessMoments': sleep_data.get('restlessMomentsCount'),
        'sleepLevels': levels
    }

@app.route('/api/dashboard_bootstrap')
@login_required
def get_dashboard_bootstrap():
    """Consolidated endpoint delivering entire dashboard initial state in one fast call."""
    try:
        mgr = get_sync_manager()
        today = get_today()
        today_str = today.isoformat()
        
        # Check background sync state and trigger if needed
        is_syncing = mgr.is_dashboard_syncing()
        if mgr.client is not None and not is_syncing:
            last_sync_info = GarminPersistence.get_last_sync_info()
            last_ts = last_sync_info.get('timestamp', 0)
            if time.time() - last_ts > 120:
                mgr.trigger_dashboard_sync()
                is_syncing = True

        # 1. Stats & Metrics
        cal_data = mgr.get_metric_for_date('stats', today_str) or {}
        sleep_data = mgr.get_metric_for_date('sleep', today_str) or {}
        hrv_data = mgr.get_metric_for_date('hrv', today_str) or {}
        hydration_data = mgr.get_metric_for_date('hydration', today_str) or {}
        hr_data_today = mgr.get_metric_for_date('hr', today_str) or {}
        
        # If today has no stats yet in cache, fallback to the most recent cached day for initial display
        if not cal_data.get('steps') and not cal_data.get('total') and not cal_data.get('resting_hr'):
            prev_d, prev_cal = GarminPersistence.get_latest_cached_day('stats')
            if prev_cal:
                cal_data = prev_cal
                sleep_data = mgr.get_metric_for_date('sleep', prev_d) or sleep_data
                hrv_data = mgr.get_metric_for_date('hrv', prev_d) or hrv_data
                hydration_data = mgr.get_metric_for_date('hydration', prev_d) or hydration_data

        # Independently fall back for sleep and HRV if today has no valid data yet
        if not sleep_data.get('sleepTimeSeconds'):
            _, prev_sleep = GarminPersistence.get_latest_cached_day('sleep')
            if prev_sleep and prev_sleep.get('sleepTimeSeconds'):
                sleep_data = prev_sleep
        if not hrv_data.get('weeklyAvg') and not hrv_data.get('lastNightAvg'):
            _, prev_hrv = GarminPersistence.get_latest_cached_day('hrv')
            if prev_hrv and (prev_hrv.get('weeklyAvg') or prev_hrv.get('lastNightAvg')):
                hrv_data = prev_hrv

        # If today has no HR yet in cache, fallback to most recent cached HR day for initial display
        if not hr_data_today.get('heartRateValues') and not hr_data_today.get('restingHeartRate'):
            prev_hr_d, prev_hr = GarminPersistence.get_latest_cached_day('hr')
            if prev_hr:
                hr_data_today = prev_hr

        rhr_val = cal_data.get('resting_hr') or hr_data_today.get('restingHeartRate') or hr_data_today.get('sleepingRestingHeartRate') or 0
        max_hr_val = cal_data.get('max_hr') or hr_data_today.get('maxHeartRate') or 0
        min_hr_val = cal_data.get('min_hr') or hr_data_today.get('minHeartRate') or 0
            
        start_date_7d = today - timedelta(days=7)
        start_date_30d = today - timedelta(days=30)
        
        acts_raw = mgr.get_range('activities', start_date_7d, today, allow_live_sync=False)
        sessions = group_activities_into_sessions(acts_raw)
        
        ui_activities = []
        for s in sessions:
            if len(s) == 1:
                ui_activities.append(s[0])
            else:
                total_dist = sum(n(a.get('distance', 0)) for a in s)
                total_dur = sum(n(a.get('duration', 0)) for a in s)
                total_cals = sum(n(a.get('calories') or a.get('summaryDTO', {}).get('calories')) for a in s)
                primary = max(s, key=lambda x: n(x.get('distance', 0))) if s else s[0]
                grouped = primary.copy()
                grouped['distance'] = total_dist
                grouped['duration'] = total_dur
                grouped['calories'] = total_cals
                grouped['activityName'] = f"Grouped Session: {len(s)} Stages"
                grouped['is_grouped'] = True
                grouped['grouped_ids'] = [str(a.get('activityId')) for a in s]
                grouped['grouped_activities'] = s
                ui_activities.append(grouped)

        weight_doc = mgr.get_metric_for_date('weight', today_str) or {}
        weight_grams = weight_doc.get('weight', 0)
        if not weight_grams:
            for i in range(1, 6):
                prev_date = (today - timedelta(days=i)).isoformat()
                prev_weight = mgr.get_metric_for_date('weight', prev_date) or {}
                if prev_weight.get('weight'):
                    weight_grams = prev_weight['weight']
                    break
        if not weight_grams:
            # Look back across past year for the most recent logged weight
            all_cached_weights = mgr.get_range('weight', today - timedelta(days=365), today, allow_live_sync=False)
            valid_w = [x for x in all_cached_weights if x.get('weight')]
            if valid_w:
                weight_grams = valid_w[-1]['weight']
                    
        hyd_intake_ml = hydration_data.get('intake', 0)
        hyd_goal_ml = hydration_data.get('goal', 2839.0) or 2839.0
        height_cm = get_user_height(mgr)
        bmi = None
        if weight_grams and height_cm:
            height_m = height_cm / 100.0
            kg = weight_grams / 1000.0
            bmi = round(kg / (height_m * height_m), 1)

        formatted_today_sleep = format_sleep_day(sleep_data, mgr, sleep_data.get('calendarDate') or today_str)

        stats_payload = {
            'offline_mode': mgr.client is None,
            'steps': cal_data.get('steps', 0),
            'steps_goal': cal_data.get('steps_goal', 10000),
            'resting_hr': rhr_val,
            'max_hr': max_hr_val,
            'stress_avg': cal_data.get('stress_avg', 0),
            'sleep_seconds': n(sleep_data.get('sleepTimeSeconds')),
            'sleep_score': n(formatted_today_sleep.get('score')),
            'sleep_start': formatted_today_sleep.get('bedTime', '--'),
            'sleep_end': formatted_today_sleep.get('wakeTime', '--'),
            'sleep_levels': formatted_today_sleep.get('sleepLevels', []),
            'hrv': hrv_data,
            'activities': ui_activities[:10],
            'weight_grams': weight_grams,
            'bmi': bmi,
            'user_height_cm': height_cm,
            'hydration_ml': hyd_intake_ml,
            'hydration_goal_ml': hyd_goal_ml,
            'hydration_oz': round(n(hyd_intake_ml) * 0.033814, 1),
            'hydration_goal_oz': round(n(hyd_goal_ml) * 0.033814, 1),
            'calories': {
                'total': cal_data.get('total', 0),
                'active': cal_data.get('active', 0),
                'resting': cal_data.get('resting', 0)
            }
        }
        
        # 2. Goals Config & Longterm Actuals
        start_of_month = today.replace(day=1)
        start_of_year = today.replace(month=1, day=1)
        all_activities_year = mgr.get_range('activities', start_of_year, today, allow_live_sync=False)
        
        def calc_mileage(acts, s_date):
            r, c = 0, 0
            for a in acts:
                ad = parse_activity_date(a)
                if not ad or ad < s_date: continue
                dist_mi = n(a.get('distance', 0)) * 0.000621371
                if is_running_activity(a): r += dist_mi
                elif is_cycling_activity(a): c += dist_mi
            return r, c
            
        m_run, m_cycle = calc_mileage(all_activities_year, start_of_month)
        y_run, y_cycle = calc_mileage(all_activities_year, start_of_year)
        
        goals_config_payload = {
            'monthly': {
                'running': float(os.getenv('MONTHLY_RUNNING_GOAL', 20)),
                'cycling': float(os.getenv('MONTHLY_CYCLING_GOAL', 200)),
                'running_actual': m_run,
                'cycling_actual': m_cycle
            },
            'yearly': {
                'running': float(os.getenv('YEARLY_RUNNING_GOAL', 365)),
                'cycling': float(os.getenv('YEARLY_CYCLING_GOAL', 5000)),
                'running_actual': y_run,
                'cycling_actual': y_cycle
            }
        }
        
        longterm_stats_payload = {
            'month': {'running': m_run, 'cycling': m_cycle},
            'year': {'running': y_run, 'cycling': y_cycle}
        }
        
        # 3. YTD comparison
        current_day_of_year = today.timetuple().tm_yday
        cycling_daily_data = {}
        running_daily_data = {}
        target_years = [2024, 2025, 2026]
        
        for yr in target_years:
            s_date = date(yr, 1, 1)
            if yr == today.year: e_fetch = today
            elif yr > today.year:
                cycling_daily_data[str(yr)] = [0] * current_day_of_year
                running_daily_data[str(yr)] = [0] * current_day_of_year
                continue
            else: e_fetch = date(yr, 12, 31)
            
            try:
                yr_acts = mgr.get_range('activities', s_date, e_fetch, allow_live_sync=False)
                d_map_c, d_map_r = {}, {}
                for act in yr_acts:
                    d = parse_activity_date(act)
                    if not d or d.year != yr: continue
                    try:
                        dn = d.timetuple().tm_yday
                        dist_m = n(act.get('distance', 0))
                        if is_cycling_activity(act): d_map_c[dn] = d_map_c.get(dn, 0) + dist_m
                        elif is_running_activity(act): d_map_r[dn] = d_map_r.get(dn, 0) + dist_m
                    except: continue
                c_cum, r_cum = [], []
                cm, rm = 0, 0
                for d_idx in range(1, current_day_of_year + 1):
                    cm += d_map_c.get(d_idx, 0)
                    rm += d_map_r.get(d_idx, 0)
                    c_cum.append(round(cm * 0.000621371, 1))
                    r_cum.append(round(rm * 0.000621371, 1))
                cycling_daily_data[str(yr)] = c_cum
                running_daily_data[str(yr)] = r_cum
            except Exception:
                cycling_daily_data[str(yr)] = [0] * current_day_of_year
                running_daily_data[str(yr)] = [0] * current_day_of_year
                
        c_goal = float(os.getenv('YEARLY_CYCLING_GOAL', 5000))
        r_goal = float(os.getenv('YEARLY_RUNNING_GOAL', 365))
        c_goal_line = [round((c_goal / 365) * (i + 1), 1) for i in range(current_day_of_year)]
        r_goal_line = [round((r_goal / 365) * (i + 1), 1) for i in range(current_day_of_year)]
        
        ytd_payload = {
            'labels': [f"Day {i+1}" for i in range(current_day_of_year)],
            'cycling': {'years': cycling_daily_data, 'goal_line': c_goal_line, 'yearly_goal': c_goal},
            'running': {'years': running_daily_data, 'goal_line': r_goal_line, 'yearly_goal': r_goal}
        }
        
        # 4. History data for immediate chart rendering
        # Steps (7d + streak)
        all_steps = mgr.get_range('steps', start_date_7d, today, allow_live_sync=False)
        all_steps.sort(key=lambda x: x['calendarDate'], reverse=True)
        streak_data = mgr.get_range('steps', today - timedelta(days=90), today, allow_live_sync=False)
        streak_data.sort(key=lambda x: x['calendarDate'], reverse=True)
        today_stats_steps = n(cal_data.get('steps', 0)) if cal_data else 0
        today_stats_goal = n(cal_data.get('steps_goal', 10000)) if cal_data else 10000
        streak = 0
        temp_exp = today
        seen_today_in_streak = False
        for day in streak_data:
            ds = day.get('calendarDate')
            if not ds: continue
            cd = date.fromisoformat(ds)
            if cd > today: continue
            if (temp_exp - cd).days > 1: break
            st = n(day.get('totalSteps'))
            gl = n(day.get('stepGoal') or day.get('steps_goal') or today_stats_goal or 10000)
            if ds == today_str:
                seen_today_in_streak = True
                st = max(st, today_stats_steps)
                if st >= gl: streak += 1
                temp_exp = cd; continue
            if st >= gl: streak += 1; temp_exp = cd
            else: break
        if not seen_today_in_streak and today_stats_steps >= (today_stats_goal or 10000):
            streak += 1
        steps_history = list(reversed([d for d in all_steps if d['calendarDate'] <= today_str][:7]))
        
        # HR (7d)
        stats_7d = mgr.get_range('stats', start_date_7d, today, allow_live_sync=False)
        hr_history = []
        for day in stats_7d:
            hr_history.append({
                'date': day.get('date'),
                'rhr': day.get('resting_hr', 0),
                'max': day.get('max_hr', 0),
                'min': day.get('min_hr', 0)
            })
        client = mgr.client
        max_hr = get_user_max_hr(client)
        zones = [round(max_hr * (0.5 + i*0.1)) for i in range(5)]
        
        # Stress (7d)
        stress_history = mgr.get_range('stress', start_date_7d, today, allow_live_sync=False)
        
        # Sleep (7d)
        sleep_raw = mgr.get_range('sleep', start_date_7d, today, allow_live_sync=False)
        sleep_history = []
        valid_bed_hours_bs = []
        valid_wake_hours_bs = []
        valid_durations_bs = []
        valid_scores_bs = []
        for day in sleep_raw:
            f_d = format_sleep_day(day)
            sleep_history.append(f_d)
            if f_d.get('bedHour'): valid_bed_hours_bs.append(f_d['bedHour'])
            if f_d.get('wakeHour'): valid_wake_hours_bs.append(f_d['wakeHour'])
            if f_d.get('total') and f_d['total'] > 0: valid_durations_bs.append(f_d['total'])
            if f_d.get('score') and f_d['score'] > 0: valid_scores_bs.append(f_d['score'])
            
        avg_b_bs = round(sum(valid_bed_hours_bs) / len(valid_bed_hours_bs), 2) if valid_bed_hours_bs else None
        avg_w_bs = round(sum(valid_wake_hours_bs) / len(valid_wake_hours_bs), 2) if valid_wake_hours_bs else None
        sleep_summary_bs = {
            'avgScore': round(sum(valid_scores_bs) / len(valid_scores_bs)) if valid_scores_bs else None,
            'avgTotal': round(sum(valid_durations_bs) / len(valid_durations_bs)) if valid_durations_bs else None,
            'avgBedHour': avg_b_bs,
            'avgWakeHour': avg_w_bs,
            'avgBedTime': hour_to_time_str(avg_b_bs),
            'avgWakeTime': hour_to_time_str(avg_w_bs)
        }
            
        # Weight (30d, fallback to 1y for summary if needed)
        weight_raw = mgr.get_range('weight', start_date_30d, today, allow_live_sync=False)
        weight_history = []
        for day in weight_raw:
            val = day.get('weight')
            if val:
                kg = val / 1000
                weight_history.append({
                    'date': day['date'],
                    'weight_kg': round(kg, 1),
                    'weight_lbs': round(kg * 2.20462, 1)
                })
        weight_summary = {}
        if weight_history:
            latest_w = weight_history[-1]
            weight_summary['latest_lbs'] = latest_w['weight_lbs']
            weight_summary['latest_kg'] = latest_w['weight_kg']
            weight_summary['date'] = latest_w['date']
            if len(weight_history) >= 2:
                weight_summary['delta_lbs'] = round(latest_w['weight_lbs'] - weight_history[-2]['weight_lbs'], 1)
            else:
                all_w_1y = [x for x in mgr.get_range('weight', today - timedelta(days=365), today, allow_live_sync=False) if x.get('weight')]
                if len(all_w_1y) >= 2:
                    prev_lbs = round((all_w_1y[-2]['weight'] / 1000) * 2.20462, 1)
                    weight_summary['delta_lbs'] = round(latest_w['weight_lbs'] - prev_lbs, 1)
        elif weight_grams:
            all_w_1y = [x for x in mgr.get_range('weight', today - timedelta(days=365), today, allow_live_sync=False) if x.get('weight')]
            if all_w_1y:
                latest_raw = all_w_1y[-1]
                kg = latest_raw['weight'] / 1000
                weight_summary['latest_lbs'] = round(kg * 2.20462, 1)
                weight_summary['latest_kg'] = round(kg, 1)
                weight_summary['date'] = latest_raw.get('date') or latest_raw.get('calendarDate')
                if len(all_w_1y) >= 2:
                    prev_lbs = round((all_w_1y[-2]['weight'] / 1000) * 2.20462, 1)
                    weight_summary['delta_lbs'] = round(weight_summary['latest_lbs'] - prev_lbs, 1)
            else:
                kg = weight_grams / 1000
                weight_summary['latest_lbs'] = round(kg * 2.20462, 1)
                weight_summary['latest_kg'] = round(kg, 1)
                
        # Hydration (7d)
        hydration_history = mgr.get_range('hydration', start_date_7d, today, allow_live_sync=False)
        
        # HRV (7d)
        hrv_history = mgr.get_range('hrv', start_date_7d, today, allow_live_sync=False)
        
        # Intensity Minutes (7d)
        im_history = mgr.get_range('intensity_minutes', start_date_7d, today, allow_live_sync=False)

        today_sleep_1d = {
            'range': '1d',
            'summary': formatted_today_sleep
        }
        today_hydration_1d = {
            'range': '1d',
            'summary': {
                'intake': hydration_data.get('intake', 0),
                'goal': hydration_data.get('goal', 2839.0) or 2839.0
            }
        }
        today_hrv_1d = {
            'range': '1d',
            'hrvSummary': hrv_data,
            'summary': hrv_data
        }
        today_hr_1d = {
            'range': '1d',
            'summary': {
                'rhr': rhr_val,
                'max': max_hr_val,
                'min': min_hr_val
            },
            'samples': hr_data_today.get('heartRateValues') or [],
            'zones': zones,
            'max_hr': max_hr
        }
        stress_data_today = mgr.get_metric_for_date('stress', today_str) or {}
        today_stress_1d = {
            'range': '1d',
            'summary': {
                'avg': cal_data.get('stress_avg') or stress_data_today.get('avg'),
                'max': stress_data_today.get('max')
            },
            'samples': stress_data_today.get('stressValuesArray') or []
        }
        im_data_today = mgr.get_metric_for_date('intensity_minutes', today_str) or {}
        today_im_1d = {
            'range': '1d',
            'summary': {
                'total': im_data_today.get('total', 0),
                'moderate': im_data_today.get('moderate', 0),
                'vigorous': im_data_today.get('vigorous', 0),
                'goal': im_data_today.get('goal', 150) or 150,
                'startDayMinutes': im_data_today.get('startDayMinutes', 0),
                'weeklyTotal': (im_data_today.get('startDayMinutes', 0) or 0) + (im_data_today.get('total', 0) or 0)
            },
            'samples': im_data_today.get('imValuesArray') or []
        }

        last_sync_info = GarminPersistence.get_last_sync_info()
        last_sync_info['is_syncing'] = is_syncing

        current_ai_sig = compute_ai_metrics_signature(mgr, today_str)
        cached_ai_data = gc.ai_insights_cache.get('data') if isinstance(gc.ai_insights_cache, dict) else None
        ai_is_fresh = bool(cached_ai_data and cached_ai_data.get('metrics_signature') == current_ai_sig)

        return jsonify({
            'last_sync': last_sync_info,
            'sync_in_progress': is_syncing,
            'stats': stats_payload,
            'goals_config': goals_config_payload,
            'longterm_stats': longterm_stats_payload,
            'ytd': ytd_payload,
            'ai_insights': cached_ai_data if ai_is_fresh else None,
            'ai_insights_stale': not ai_is_fresh,
            'today_1d': {
                'sleep': today_sleep_1d,
                'hydration': today_hydration_1d,
                'hrv': today_hrv_1d,
                'hr': today_hr_1d,
                'stress': today_stress_1d,
                'intensity_minutes': today_im_1d
            },
            'history': {
                'steps': {'history': steps_history, 'streak': streak, 'range': '1w'},
                'hr': {'history': hr_history, 'zones': zones, 'max_hr': max_hr, 'range': '1w'},
                'stress': {'history': stress_history, 'range': '1w'},
                'sleep': {'history': sleep_history, 'summary': sleep_summary_bs, 'range': '1w'},
                'weight': {'history': weight_history, 'summary': weight_summary, 'range': '1m'},
                'hydration': {'history': hydration_history, 'range': '1w'},
                'hrv': {'history': hrv_history, 'range': '1w'},
                'intensity_minutes': build_im_weekly_payload(mgr, today, today, allow_live_sync=False)
            }
        })
    except Exception as e:
        logger.error(f"Error in dashboard bootstrap: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/sync_status')
@login_required
def get_sync_status():
    """Returns background sync status and current last sync timestamp."""
    mgr = get_sync_manager()
    last_sync = GarminPersistence.get_last_sync_info()
    syncing = mgr.is_dashboard_syncing()
    last_sync['is_syncing'] = syncing
    return jsonify({
        'syncing': syncing,
        'last_sync': last_sync,
        'sync_count': GarminSyncManager._dashboard_sync_count
    })

@app.route('/api/trigger_sync', methods=['POST'])
@login_required
def trigger_manual_dashboard_sync():
    """Trigger an immediate background sync with Garmin Connect."""
    mgr = get_sync_manager()
    started = mgr.trigger_dashboard_sync(force=True)
    last_sync = GarminPersistence.get_last_sync_info()
    last_sync['is_syncing'] = mgr.is_dashboard_syncing()
    return jsonify({
        'started': started,
        'syncing': mgr.is_dashboard_syncing(),
        'last_sync': last_sync
    })

@app.route('/api/steps_history')
@login_required
def get_steps_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        actual_today = get_today()
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = actual_today
        
        history_days = 7
        if range_val == '1y': history_days = 365
        elif range_val == '1m': history_days = 31
        
        start_date = end_date - timedelta(days=history_days)
        all_data = mgr.get_range('steps', start_date, end_date)
        all_data.sort(key=lambda x: x['calendarDate'], reverse=True)
        
        # Streak calculation (using 90 days of cache/sync)
        streak_start = actual_today - timedelta(days=90)
        streak_data = mgr.get_range('steps', streak_start, actual_today)
        streak_data.sort(key=lambda x: x['calendarDate'], reverse=True)
        
        streak = 0
        temp_expected = actual_today
        today_str = actual_today.isoformat()
        today_stats = mgr.get_metric_for_date('stats', today_str) or {}
        today_stats_steps = n(today_stats.get('steps', 0))
        today_stats_goal = n(today_stats.get('steps_goal', 10000))
        seen_today = False
        for day in streak_data:
            d_str = day.get('calendarDate')
            if not d_str: continue
            curr_d = date.fromisoformat(d_str)
            if curr_d > actual_today: continue
            if (temp_expected - curr_d).days > 1: break
            steps = n(day.get('totalSteps'))
            goal = n(day.get('stepGoal') or day.get('steps_goal') or today_stats_goal or 10000)
            if d_str == today_str:
                seen_today = True
                steps = max(steps, today_stats_steps)
                if steps >= goal: streak += 1
                temp_expected = curr_d; continue
            if steps >= goal: streak += 1; temp_expected = curr_d
            else: break
        if not seen_today and today_stats_steps >= (today_stats_goal or 10000):
            streak += 1

        requested_days = 7
        if range_val == '1d': requested_days = 1
        elif range_val == '1m': requested_days = 30
        elif range_val == '1y': requested_days = 365
        
        # Filter history to ensure we don't return data past the end_date if Garmin returns it
        # and specifically for 1d view, ensure we are actually returning the requested day
        history = [d for d in all_data if d['calendarDate'] <= end_date.isoformat()]
        history = list(reversed(history[:requested_days]))
        
        # If we asked for 1d but history[0] isn't the right date, return an empty/zero placeholder
        if range_val == '1d' and history and history[0].get('calendarDate') != end_date.isoformat():
            logger.info(f"Steps: Requested {end_date.isoformat()}, but most recent is {history[0].get('calendarDate')}. Returning zero for today.")
            history = [{
                'calendarDate': end_date.isoformat(),
                'totalSteps': 0,
                'stepGoal': 10000
            }]

        return jsonify({
            'history': history,
            'streak': streak,
            'range': range_val
        })
    except Exception as e:
        logger.error(f"Error fetching steps history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/hr_history')
@login_required
def get_hr_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        client = mgr.client
        max_hr = get_user_max_hr(client)
        zones = [round(max_hr * (0.5 + i*0.1)) for i in range(5)]

        if range_val == '1d':
            hr_data = mgr.get_metric_for_date('hr', end_date.isoformat()) or {}
            # Fallback for detailed HR
            if not hr_data:
                hr_data = client.get_heart_rates(end_date.isoformat()) or {}
            
            # Additional fallback for summary from 'stats'
            day_stats = mgr.get_metric_for_date('stats', end_date.isoformat()) or {}
            
            summary = {
                'rhr': hr_data.get('restingHeartRate') or day_stats.get('resting_hr'),
                'max': hr_data.get('maxHeartRate') or day_stats.get('max_hr'),
                'min': hr_data.get('minHeartRate') or day_stats.get('min_hr')
            }
            
            return jsonify({
                'range': '1d',
                'summary': summary,
                'samples': hr_data.get('heartRateValues', []),
                'zones': zones,
                'max_hr': max_hr
            })
        else:
            days = 7
            if range_val == '1w': days = 7
            elif range_val == '1m': days = 31
            elif range_val == '1y': days = 365
            
            start_date = end_date - timedelta(days=days)
            # Use 'stats' for historical RHR/Max metrics
            stats_history = mgr.get_range('stats', start_date, end_date)
            
            history = []
            for day in stats_history:
                d_str = day.get('date')
                max_v = day.get('max_hr') or 0
                rhr_v = day.get('resting_hr') or 0
                
                # If stats are missing HR info, check cached 'hr' detail without making live API calls
                if not max_v or not rhr_v:
                    month_hr = GarminPersistence.load_month('hr', d_str)
                    hr_detail = month_hr.get(d_str, {})
                    if not max_v: max_v = hr_detail.get('maxHeartRate') or 0
                    if not rhr_v: rhr_v = hr_detail.get('sleepingRestingHeartRate') or hr_detail.get('restingHeartRate') or 0
                
                history.append({
                    'date': d_str,
                    'rhr': rhr_v,
                    'max': max_v,
                    'min': day.get('min_hr') or 0
                })
            
            return jsonify({
                'range': range_val,
                'history': history,
                'zones': zones,
                'max_hr': max_hr
            })
    except Exception as e:
        logger.error(f"Error in HR history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/stress_history')
@login_required
def get_stress_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        if range_val == '1d':
            stress_data = mgr.get_metric_for_date('stress', end_date.isoformat()) or {}
            if not stress_data and mgr.client:
                try:
                    stress_data = mgr.client.get_stress_data(end_date.isoformat()) or {}
                except Exception as ex:
                    logger.warning(f"Live get_stress_data failed: {ex}")
            
            day_stats = mgr.get_metric_for_date('stats', end_date.isoformat()) or {}
            avg_val = stress_data.get('avgStressLevel') or stress_data.get('avg') or day_stats.get('stress_avg')
            max_val = stress_data.get('maxStressLevel') or stress_data.get('max')
            return jsonify({
                'range': '1d',
                'summary': {
                    'avg': avg_val,
                    'max': max_val
                },
                'samples': stress_data.get('stressValuesArray', stress_data.get('samples', []))
            })
        else:
            days = 7
            if range_val == '1w': days = 7
            elif range_val == '1m': days = 31
            elif range_val == '1y': days = 365
            
            start_date = end_date - timedelta(days=days)
            history = mgr.get_range('stress', start_date, end_date)
            return jsonify({'range': range_val, 'history': history})
    except Exception as e:
        logger.error(f"Error in stress history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/sleep_history')
@login_required
def get_sleep_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        if range_val == '1d':
            sleep_data = mgr.get_metric_for_date('sleep', end_date.isoformat())
            summary = format_sleep_day(sleep_data, mgr, end_date.isoformat())
            return jsonify({
                'range': '1d',
                'summary': summary
            })
        else:
            days = 7
            if range_val == '1w': days = 7
            elif range_val == '1m': days = 31
            elif range_val == '1y': days = 365
            
            start_date = end_date - timedelta(days=days)
            history_raw = mgr.get_range('sleep', start_date, end_date)
            
            history = []
            valid_bed_hours = []
            valid_wake_hours = []
            valid_durations = []
            valid_scores = []
            
            for day in history_raw:
                f_day = format_sleep_day(day)
                history.append(f_day)
                if f_day.get('bedHour'): valid_bed_hours.append(f_day['bedHour'])
                if f_day.get('wakeHour'): valid_wake_hours.append(f_day['wakeHour'])
                if f_day.get('total') and f_day['total'] > 0: valid_durations.append(f_day['total'])
                if f_day.get('score') and f_day['score'] > 0: valid_scores.append(f_day['score'])
                
            avg_bed_hour = round(sum(valid_bed_hours) / len(valid_bed_hours), 2) if valid_bed_hours else None
            avg_wake_hour = round(sum(valid_wake_hours) / len(valid_wake_hours), 2) if valid_wake_hours else None
            avg_score = round(sum(valid_scores) / len(valid_scores)) if valid_scores else None
            avg_total = round(sum(valid_durations) / len(valid_durations)) if valid_durations else None
            
            summary = {
                'avgScore': avg_score,
                'avgTotal': avg_total,
                'avgBedHour': avg_bed_hour,
                'avgWakeHour': avg_wake_hour,
                'avgBedTime': hour_to_time_str(avg_bed_hour),
                'avgWakeTime': hour_to_time_str(avg_wake_hour)
            }
            
            return jsonify({'range': range_val, 'history': history, 'summary': summary})
    except Exception as e:
        logger.error(f"Error in sleep history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/calorie_history')
@login_required
def get_calorie_history():
    """Fetch calorie, nutrition, and weight history for the trends chart."""
    try:
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        mgr = get_sync_manager()
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()
        
        days = 7
        if range_val == '1d': days = 1
        elif range_val == '1w': days = 7
        elif range_val == '1m': days = 31
        elif range_val == '1y': days = 365
        
        start_date = end_date - timedelta(days=days - 1)
        dates_to_fetch = [start_date + timedelta(days=i) for i in range(days)]
        
        logs = load_json(FOOD_LOGS_FILE, [])
        stats_list = mgr.get_range('stats', start_date, end_date)
        weight_list = mgr.get_range('weight', start_date, end_date)
        
        stats_by_date = {s['date']: s for s in stats_list if 'date' in s}
        weight_by_date = {}
        for w in weight_list:
            d_str = w.get('date') or w.get('calendarDate')
            val = w.get('weight')
            if d_str and val:
                weight_by_date[d_str] = round((val / 1000) * 2.20462, 1)
        
        # Build daily nutrition sums
        def get_day_nutrition(d_str):
            day_logs = [l for l in logs if l['date'] == d_str]
            return {
                'consumed': sum(l.get('calories', 0) for l in day_logs),
                'cholesterol_mg': sum(l.get('cholesterol_mg', 0) for l in day_logs),
                'protein_g': sum(l.get('protein_g', 0) for l in day_logs),
                'carbs_g': sum(l.get('carbs_g', 0) for l in day_logs),
                'sugar_g': sum(l.get('sugar_g', 0) for l in day_logs),
                'fat_g': sum(l.get('fat_g', 0) for l in day_logs),
                'caffeine_mg': sum(l.get('caffeine_mg', 0) for l in day_logs),
            }
        
        history = []
        for d in dates_to_fetch:
            d_str = d.isoformat()
            cal_data = stats_by_date.get(d_str, {'total': 0, 'active': 0, 'resting': 0})
            nut = get_day_nutrition(d_str)
            total_burned = cal_data.get('total', 0)
            consumed = nut['consumed']
            history.append({
                'date': d_str,
                'active_calories': cal_data.get('active', 0),
                'resting_calories': cal_data.get('resting', 0),
                'total_calories': total_burned,
                'consumed': consumed,
                'net_energy': consumed - total_burned,
                'cholesterol_mg': nut['cholesterol_mg'],
                'protein_g': nut['protein_g'],
                'carbs_g': nut['carbs_g'],
                'sugar_g': nut['sugar_g'],
                'fat_g': nut['fat_g'],
                'caffeine_mg': nut['caffeine_mg'],
                'weight_lbs': weight_by_date.get(d_str)
            })
        
        return jsonify({'history': history, 'range': range_val})
    except Exception as e:
        logger.error(f"Error fetching calorie history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/weight_history')
@login_required
def get_weight_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1m')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()
        
        days = 31
        if range_val == '1w': days = 7
        elif range_val == '3m': days = 90
        elif range_val == '6m': days = 180
        elif range_val == '1y': days = 366
        elif range_val == '2y': days = 730
        elif range_val == '5y': days = 1825
        
        start_date = end_date - timedelta(days=days)
        history_raw = mgr.get_range('weight', start_date, end_date)
        
        # Format for chart (earliest to latest)
        history = []
        for day in history_raw:
            val = day.get('weight')
            if val:
                kg = val / 1000
                lbs = kg * 2.20462
                history.append({
                    'date': day['date'],
                    'weight_kg': round(kg, 1),
                    'weight_lbs': round(lbs, 1)
                })
        
        # Calculate summary stats
        summary = {}
        if history:
            latest = history[-1]
            summary['latest_lbs'] = latest['weight_lbs']
            summary['latest_kg'] = latest['weight_kg']
            summary['date'] = latest['date']
            
            latest_dt = date.fromisoformat(latest['date'])
            seven_days_ago = latest_dt - timedelta(days=7)
            recent_points = [d['weight_lbs'] for d in history if date.fromisoformat(d['date']) > seven_days_ago]
            if len(history) >= 2:
                old = history[-2]
                summary['delta_lbs'] = round(latest['weight_lbs'] - old['weight_lbs'], 1)
            else:
                all_w_1y = [x for x in mgr.get_range('weight', end_date - timedelta(days=365), end_date) if x.get('weight')]
                if len(all_w_1y) >= 2:
                    prev_lbs = round((all_w_1y[-2]['weight'] / 1000) * 2.20462, 1)
                    summary['delta_lbs'] = round(latest['weight_lbs'] - prev_lbs, 1)
        else:
            all_cached_weights = mgr.get_range('weight', end_date - timedelta(days=365), end_date)
            valid_w = [x for x in all_cached_weights if x.get('weight')]
            if valid_w:
                latest = valid_w[-1]
                kg = latest['weight'] / 1000
                lbs = kg * 2.20462
                summary['latest_lbs'] = round(lbs, 1)
                summary['latest_kg'] = round(kg, 1)
                summary['date'] = latest.get('date') or latest.get('calendarDate')
            
        height_cm = get_user_height(mgr)
        if summary.get('latest_kg') and height_cm:
            height_m = height_cm / 100.0
            summary['bmi'] = round(summary['latest_kg'] / (height_m * height_m), 1)

        return jsonify({'history': history, 'summary': summary})
    except Exception as e:
        logger.error(f"Error fetching weight history: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/hydration', methods=['GET', 'POST'])
@app.route('/api/hydration/log', methods=['POST'])
def handle_hydration():
    if request.method == 'POST':
        if not authenticate_food_api():
            return jsonify({
                "error": "Unauthorized",
                "message": "Authentication required. Provide dashboard key via ?key=..., X-API-Key header, or Authorization: Bearer <key>."
            }), 401

        data = request.get_json(silent=True) or {}
        now_est = datetime.now(EST)

        # Check ounces vs ml
        raw_oz = data.get('ounces') if data.get('ounces') is not None else data.get('oz')
        raw_ml = data.get('ml')

        if raw_oz is not None:
            try:
                added_ml = float(raw_oz) * 29.5735
            except (ValueError, TypeError):
                return jsonify({"error": "Bad Request", "message": "Invalid value for ounces."}), 400
        elif raw_ml is not None:
            try:
                added_ml = float(raw_ml)
            except (ValueError, TypeError):
                return jsonify({"error": "Bad Request", "message": "Invalid value for ml."}), 400
        else:
            return jsonify({"error": "Bad Request", "message": "Missing 'ounces' or 'ml' in request payload."}), 400

        # Date handling (default to America/New_York date)
        raw_date = data.get('date')
        if raw_date and isinstance(raw_date, str) and re.match(r'^\d{4}-\d{2}-\d{2}$', raw_date.strip()):
            date_str = raw_date.strip()
        else:
            date_str = now_est.strftime('%Y-%m-%d')

        mgr = get_sync_manager()
        month_data = GarminPersistence.load_month('hydration', date_str)
        curr_entry = month_data.get(date_str) or {}
        curr_intake = float(curr_entry.get('intake', 0) or 0)
        curr_goal = float(curr_entry.get('goal', 2839.0) or 2839.0)

        new_intake = round(curr_intake + added_ml, 1)
        month_data[date_str] = {
            'intake': new_intake,
            'goal': curr_goal,
            'timestamp': time.time()
        }
        GarminPersistence.save_month('hydration', date_str, month_data)
        if hasattr(mgr, 'sync_times'):
            mgr.sync_times[f"hydration_{date_str}"] = time.time()

        # Try to sync with Garmin Connect client if connected
        if mgr.client is not None:
            try:
                mgr.client.add_hydration_data(value_in_ml=round(added_ml, 1), cdate=date_str)
            except Exception as client_err:
                logger.warning(f"Could not push hydration to Garmin Connect directly: {client_err}")

        return jsonify({
            "success": True,
            "message": "Hydration logged successfully",
            "date": date_str,
            "added_oz": round(added_ml * 0.033814, 1),
            "added_ml": round(added_ml, 1),
            "intake_oz": round(new_intake * 0.033814, 1),
            "intake_ml": new_intake,
            "goal_oz": round(curr_goal * 0.033814, 1),
            "pct_of_goal": round(new_intake / curr_goal * 100) if curr_goal else 0
        }), 201

    # GET request
    if not (session.get('logged_in') or authenticate_food_api()):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        mgr = get_sync_manager()
        today = get_today().isoformat()
        data = mgr.get_metric_for_date('hydration', today) or {}
        return jsonify({
            'date': today,
            'intake': data.get('intake', 0),
            'goal': data.get('goal', 2839.0) or 2839.0
        })
    except Exception as e:
        logger.error(f"Error fetching hydration: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/hrv')
@login_required
def get_hrv():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1d')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        if range_val == '1d':
            data = mgr.get_metric_for_date('hrv', end_date.isoformat()) or {}
            return jsonify({
                'range': '1d',
                'hrvSummary': data
            })
        else:
            days = 7
            if range_val == '1w': days = 7
            elif range_val == '1m': days = 31
            elif range_val == '1y': days = 365
            
            start_date = end_date - timedelta(days=days)
            history = mgr.get_range('hrv', start_date, end_date)
            latest_summary = history[-1] if history else {}
            return jsonify({
                'range': range_val,
                'history': history,
                'summary': latest_summary,
                'hrvSummary': latest_summary
            })
            
    except Exception as e:
        logger.error(f"Error in HRV: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/hydration_history')
@login_required
def get_hydration_history():
    try:
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        if range_val == '1d':
            data = mgr.get_metric_for_date('hydration', end_date.isoformat()) or {}
            return jsonify({
                'range': '1d',
                'summary': {
                    'intake': data.get('intake', 0),
                    'goal': data.get('goal', 2839.0) or 2839.0
                }
            })
        else:
            days = 7
            if range_val == '1w': days = 7
            elif range_val == '1m': days = 31
            elif range_val == '1y': days = 365
            
            start_date = end_date - timedelta(days=days)
            history = mgr.get_range('hydration', start_date, end_date)
            return jsonify({
                'range': range_val,
                'history': history
            })
    except Exception as e:
        logger.error(f"Error in hydration history: {e}")
        return jsonify({'error': str(e)}), 500

def build_im_weekly_payload(mgr, end_date=None, today_dt=None, allow_live_sync=True):
    import math
    if end_date is None:
        end_date = get_today()
    if today_dt is None:
        today_dt = get_today()
    days_to_monday = end_date.weekday()
    current_monday = end_date - timedelta(days=days_to_monday)
    current_sunday = current_monday + timedelta(days=6)
    start_date = current_monday
    items = mgr.get_range('intensity_minutes', start_date, min(current_sunday, today_dt), allow_live_sync=allow_live_sync)
    item_map = { (it.get('calendarDate') or it.get('date')): it for it in items if (it.get('calendarDate') or it.get('date')) }

    goal = 420
    for it in items:
        if it.get('goal'):
            goal = it.get('goal')

    days = []
    cum_running = 0
    weekly_mod = 0
    weekly_vig = 0

    for i in range(7):
        day_dt = current_monday + timedelta(days=i)
        d_str = day_dt.isoformat()
        is_future = day_dt > today_dt
        it = item_map.get(d_str, {})
        if it.get('goal'):
            goal = it.get('goal')
        
        d_mod = it.get('moderate', 0)
        d_vig = it.get('vigorous', 0)
        d_tot = it.get('total') if 'total' in it else (d_mod + 2 * d_vig)

        if not is_future:
            weekly_mod += d_mod
            weekly_vig += d_vig
            if it.get('endDayMinutes') is not None:
                cum_running = it.get('endDayMinutes')
            else:
                cum_running += d_tot

        days.append({
            'date': d_str,
            'dayName': day_dt.strftime('%a'),
            'moderate': d_mod,
            'vigorous': d_vig,
            'total': d_tot,
            'cumulativeTotal': cum_running if not is_future else None,
            'isFuture': is_future
        })

    week_end_dt = min(current_sunday, today_dt)
    latest_item = item_map.get(week_end_dt.isoformat()) or (items[-1] if items else {})
    weekly_tot = latest_item.get('weeklyTotal', cum_running)
    if latest_item.get('weeklyModerate') is not None:
        weekly_mod = latest_item.get('weeklyModerate')
    if latest_item.get('weeklyVigorous') is not None:
        weekly_vig = latest_item.get('weeklyVigorous')

    needed_mod = max(0, goal - weekly_tot)
    needed_vig = int(math.ceil(needed_mod / 2.0))

    return {
        'range': '1w',
        'startDate': current_monday.isoformat(),
        'endDate': current_sunday.isoformat(),
        'goal': goal,
        'days': days,
        'summary': {
            'weeklyTotal': weekly_tot,
            'weeklyModerate': weekly_mod,
            'weeklyVigorous': weekly_vig,
            'goal': goal,
            'neededModerate': needed_mod,
            'neededVigorous': needed_vig,
            'isGoalMet': weekly_tot >= goal and weekly_tot > 0
        },
        'history': items
    }

@app.route('/api/intensity_minutes_history')
@login_required
def get_intensity_minutes_history():
    try:
        import math
        from datetime import time as dt_time
        mgr = get_sync_manager()
        range_val = request.args.get('range', '1w')
        end_date_str = request.args.get('end_date')
        
        if end_date_str:
            end_date = date.fromisoformat(end_date_str)
        else:
            end_date = get_today()

        today_dt = get_today()

        if range_val == '1d':
            im_data = mgr.get_metric_for_date('intensity_minutes', end_date.isoformat()) or {}
            if not im_data and mgr.client:
                try:
                    im_data = mgr.client.get_intensity_minutes_data(end_date.isoformat()) or {}
                except Exception as ex:
                    logger.warning(f"Live get_intensity_minutes_data failed: {ex}")
            
            mod_min = im_data.get('moderateMinutes') or im_data.get('moderate', 0)
            vig_min = im_data.get('vigorousMinutes') or im_data.get('vigorous', 0)
            tot_min = im_data.get('total') if 'total' in im_data else (mod_min + 2 * vig_min)
            weekly_total = im_data.get('weeklyTotal')
            if weekly_total is None:
                weekly_total = (im_data.get('startDayMinutes', 0) + tot_min)
            weekly_mod = im_data.get('weeklyModerate', mod_min)
            weekly_vig = im_data.get('weeklyVigorous', vig_min)
            goal = im_data.get('weekGoal') or im_data.get('goal', 420)
            raw_samples = im_data.get('imValuesArray', im_data.get('samples', [])) or []

            # Construct 24-hour cumulative timeline points
            valid_samples = sorted(
                [s for s in raw_samples if isinstance(s, (list, tuple)) and len(s) >= 2 and s[0] and s[1] is not None],
                key=lambda x: x[0]
            )

            timeline = []
            start_of_day_ms = int(datetime.combine(end_date, dt_time.min).timestamp() * 1000)
            timeline.append({'x': start_of_day_ms, 'y': 0})

            running_total = 0
            for s in valid_samples:
                # If s[1] is interval minutes, accumulate
                running_total += s[1]
                timeline.append({'x': s[0], 'y': running_total})

            # Clamp running_total to at least tot_min if mismatch
            if tot_min > running_total:
                running_total = tot_min

            if end_date == today_dt:
                now_ms = int(datetime.now().timestamp() * 1000)
                timeline.append({'x': now_ms, 'y': running_total})
            else:
                end_of_day_ms = int(datetime.combine(end_date, dt_time.max).timestamp() * 1000)
                timeline.append({'x': end_of_day_ms, 'y': running_total})

            return jsonify({
                'range': '1d',
                'summary': {
                    'date': end_date.isoformat(),
                    'total': tot_min,
                    'moderate': mod_min,
                    'vigorous': vig_min,
                    'weeklyTotal': weekly_total,
                    'weeklyModerate': weekly_mod,
                    'weeklyVigorous': weekly_vig,
                    'goal': goal,
                    'startDayMinutes': im_data.get('startDayMinutes', 0),
                    'endDayMinutes': im_data.get('endDayMinutes', weekly_total)
                },
                'timeline': timeline,
                'samples': raw_samples,
                'goal': goal
            })
        
        elif range_val in ['1w', '1m']:
            days_to_monday = end_date.weekday()
            current_monday = end_date - timedelta(days=days_to_monday)
            current_sunday = current_monday + timedelta(days=6)
            
            if range_val == '1w':
                return jsonify(build_im_weekly_payload(mgr, end_date, today_dt, allow_live_sync=True))

            else:  # 1m (4 Weeks)
                start_date = current_monday - timedelta(weeks=3)
                items = mgr.get_range('intensity_minutes', start_date, min(current_sunday, today_dt))
                item_map = { (it.get('calendarDate') or it.get('date')): it for it in items if (it.get('calendarDate') or it.get('date')) }

                goal = 420
                for it in items:
                    if it.get('goal'):
                        goal = it.get('goal')

                weeks = []
                all_days = []
                total_mod = 0
                total_vig = 0
                total_tot = 0
                active_days = 0

                for w in range(4):
                    w_monday = start_date + timedelta(weeks=w)
                    w_sunday = w_monday + timedelta(days=6)
                    w_days = []
                    w_cum = 0
                    w_mod = 0
                    w_vig = 0
                    w_goal = goal

                    for d in range(7):
                        day_dt = w_monday + timedelta(days=d)
                        d_str = day_dt.isoformat()
                        is_future = day_dt > today_dt
                        it = item_map.get(d_str, {})
                        if it.get('goal'):
                            w_goal = it.get('goal')
                            goal = w_goal

                        d_mod = it.get('moderate', 0)
                        d_vig = it.get('vigorous', 0)
                        d_tot = it.get('total') if 'total' in it else (d_mod + 2 * d_vig)

                        if not is_future:
                            active_days += 1
                            total_mod += d_mod
                            total_vig += d_vig
                            total_tot += d_tot
                            w_mod += d_mod
                            w_vig += d_vig
                            if it.get('endDayMinutes') is not None:
                                w_cum = it.get('endDayMinutes')
                            else:
                                w_cum += d_tot

                        day_entry = {
                            'date': d_str,
                            'dayName': day_dt.strftime('%a'),
                            'label': day_dt.strftime('%b %d'),
                            'moderate': d_mod,
                            'vigorous': d_vig,
                            'total': d_tot,
                            'cumulativeTotal': w_cum if not is_future else None,
                            'isFuture': is_future
                        }
                        w_days.append(day_entry)
                        all_days.append(day_entry)

                    weeks.append({
                        'weekIndex': w,
                        'startDate': w_monday.isoformat(),
                        'endDate': w_sunday.isoformat(),
                        'label': f"{w_monday.strftime('%b %d')} - {w_sunday.strftime('%b %d')}",
                        'goal': w_goal,
                        'days': w_days,
                        'total': w_cum,
                        'moderate': w_mod,
                        'vigorous': w_vig,
                        'isGoalMet': w_cum >= w_goal and w_cum > 0
                    })

                div_days = max(1, active_days)
                avg_daily_mod = round(total_mod / div_days)
                avg_daily_vig = round(total_vig / div_days)
                avg_daily_tot = round(total_tot / div_days)

                return jsonify({
                    'range': '1m',
                    'startDate': start_date.isoformat(),
                    'endDate': current_sunday.isoformat(),
                    'weeks': weeks,
                    'allDays': all_days,
                    'goal': goal,
                    'summary': {
                        'avgDailyModerate': avg_daily_mod,
                        'avgDailyVigorous': avg_daily_vig,
                        'avgDailyTotal': avg_daily_tot,
                        'totalModerate': total_mod,
                        'totalVigorous': total_vig,
                        'totalMinutes': total_tot,
                        'goal': goal
                    },
                    'history': items
                })

        else:  # 6m or 1y
            weeks = 26 if range_val == '6m' else 52
            start_date = end_date - timedelta(weeks=weeks)
            
            history = []
            if mgr.client:
                try:
                    wim_data = mgr.client.get_weekly_intensity_minutes(start_date.isoformat(), end_date.isoformat()) or []
                    for w in wim_data:
                        m_val = w.get('moderateValue', 0)
                        v_val = w.get('vigorousValue', 0)
                        t_val = m_val + 2 * v_val
                        g_val = w.get('weeklyGoal', 420)
                        history.append({
                            'date': w.get('calendarDate'),
                            'goal': g_val,
                            'moderate': m_val,
                            'vigorous': v_val,
                            'total': t_val,
                            'isGoalMet': t_val >= g_val and t_val > 0
                        })
                except Exception as ex:
                    logger.warning(f"Live get_weekly_intensity_minutes failed, falling back to cache: {ex}")

            if not history:
                daily_items = mgr.get_range('intensity_minutes', start_date, end_date)
                week_map = {}
                for d in daily_items:
                    d_str = d.get('calendarDate') or d.get('date')
                    if not d_str: continue
                    d_dt = date.fromisoformat(d_str)
                    mon = (d_dt - timedelta(days=d_dt.weekday())).isoformat()
                    if mon not in week_map:
                        week_map[mon] = {'date': mon, 'goal': d.get('goal', 420), 'moderate': 0, 'vigorous': 0, 'total': 0}
                    m_val = d.get('moderate', 0)
                    v_val = d.get('vigorous', 0)
                    t_val = d.get('total') if 'total' in d else (m_val + 2 * v_val)
                    week_map[mon]['moderate'] += m_val
                    week_map[mon]['vigorous'] += v_val
                    week_map[mon]['total'] += t_val
                for k, v in week_map.items():
                    v['isGoalMet'] = v['total'] >= v['goal'] and v['total'] > 0
                history = sorted(list(week_map.values()), key=lambda x: x['date'])
            
            latest_goal = history[-1]['goal'] if history else 420
            num_weeks = max(1, len(history))
            total_mod = sum(w.get('moderate', 0) for w in history)
            total_vig = sum(w.get('vigorous', 0) for w in history)
            total_tot = sum(w.get('total', 0) for w in history)

            return jsonify({
                'range': range_val,
                'history': history,
                'goal': latest_goal,
                'summary': {
                    'avgWeeklyModerate': round(total_mod / num_weeks),
                    'avgWeeklyVigorous': round(total_vig / num_weeks),
                    'avgWeeklyTotal': round(total_tot / num_weeks),
                    'goal': latest_goal
                }
            })

    except Exception as e:
        logger.error(f"Error fetching intensity minutes history: {e}")
        return jsonify({'error': str(e)}), 500


def degrees_to_compass(deg):
    if deg is None:
        return "N"
    val = int((float(deg) / 22.5) + 0.5)
    arr = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return arr[val % 16]

def format_duration_sec(sec):
    if not sec or sec <= 0:
        return "0:00"
    m = int(sec // 60)
    s = int(sec % 60)
    if m >= 60:
        h = m // 60
        m = m % 60
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"

def get_activity_weather(lat, lon, start_time_str, fallback_temp_c=None, duration_s=None):
    """
    Fetch weather and wind conditions for an activity using Open-Meteo API.
    Uses timezone=auto so hourly timestamps match the activity's local timezone (e.g. America/New_York)
    rather than default UTC. Samples the midpoint of the activity window for accurate representative conditions.
    Caches result to data/weather_cache.json for instant snappiness.
    """
    if not lat or not lon or not start_time_str:
        if fallback_temp_c is not None:
            temp_f = round(fallback_temp_c * 9/5 + 32)
            return {
                'temperature': temp_f,
                'wind_speed': None,
                'wind_direction': None,
                'display': f"{temp_f}°F • Indoor / Virtual"
            }
        return None

    cache_path = os.path.join("data", "weather_cache.json")
    weather_cache = load_json(cache_path, {})
    
    date_part = start_time_str[:10]
    time_part = "12:00:00"
    if 'T' in start_time_str:
        time_part = start_time_str.split('T')[1][:8]
    elif ' ' in start_time_str:
        time_part = start_time_str.split(' ')[1][:8]

    try:
        start_hour = int(time_part[:2])
        start_min = int(time_part[3:5]) if len(time_part) >= 5 else 0
        midpoint_offset_sec = (float(duration_s) / 2.0) if duration_s and float(duration_s) > 0 else 0
        total_sec = start_hour * 3600 + start_min * 60 + midpoint_offset_sec
        target_h = int(round(total_sec / 3600.0)) % 24
    except Exception:
        target_h = 12

    hour_part = f"{target_h:02d}"
    cache_key = f"{round(float(lat), 2)}_{round(float(lon), 2)}_{date_part}T{hour_part}_v3"
    if cache_key in weather_cache:
        cached_entry = weather_cache[cache_key]
        if isinstance(cached_entry, dict) and cached_entry.get('v') == 2:
            return cached_entry

    try:
        # Pass timezone=auto to get hourly weather indexed in the location's local time
        url = (
            f"https://archive-api.open-meteo.com/v1/archive?latitude={lat}&longitude={lon}"
            f"&start_date={date_part}&end_date={date_part}"
            f"&hourly=temperature_2m,wind_speed_10m,wind_direction_10m"
            f"&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=auto"
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'MyCommandCenter/1.0'})
        payload = None
        try:
            with urllib.request.urlopen(req, timeout=3.5) as response:
                payload = json.loads(response.read().decode())
        except Exception:
            # Fallback to forecast API for current / very recent activities
            url_fb = (
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                f"&start_date={date_part}&end_date={date_part}"
                f"&hourly=temperature_2m,wind_speed_10m,wind_direction_10m"
                f"&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=auto"
            )
            req_fb = urllib.request.Request(url_fb, headers={'User-Agent': 'MyCommandCenter/1.0'})
            with urllib.request.urlopen(req_fb, timeout=3.5) as response:
                payload = json.loads(response.read().decode())

        if not payload:
            raise ValueError("No weather payload returned")

        hourly = payload.get('hourly', {})
        times = hourly.get('time', [])
        temps = hourly.get('temperature_2m', [])
        winds = hourly.get('wind_speed_10m', [])
        wind_dirs = hourly.get('wind_direction_10m', [])

        target_str = f"{date_part}T{hour_part}:00"
        idx = 0
        if target_str in times:
            idx = times.index(target_str)
        elif times:
            try:
                idx = min(range(len(times)), key=lambda i: abs(int(times[i][11:13]) - target_h))
            except Exception:
                idx = 0

        temp_f = round(temps[idx]) if idx < len(temps) and temps[idx] is not None else None
        wind_spd = round(winds[idx]) if idx < len(winds) and winds[idx] is not None else None
        wind_deg = wind_dirs[idx] if idx < len(wind_dirs) and wind_dirs[idx] is not None else None
        wind_compass = degrees_to_compass(wind_deg) if wind_deg is not None else ""

        if temp_f is not None and wind_spd is not None and wind_compass:
            display_str = f"{temp_f}°F • Wind: {wind_compass} {wind_spd} mph"
        elif temp_f is not None:
            display_str = f"{temp_f}°F"
        else:
            display_str = "--"

        res = {
            'v': 2,
            'temperature': temp_f,
            'wind_speed': wind_spd,
            'wind_direction': wind_compass,
            'display': display_str
        }
        weather_cache[cache_key] = res
        save_json(cache_path, weather_cache)
        return res
    except Exception as e:
        logger.warning(f"Failed to fetch weather for {cache_key}: {e}")
        if fallback_temp_c is not None:
            temp_f = round(fallback_temp_c * 9/5 + 32)
            return {'temperature': temp_f, 'wind_speed': None, 'wind_direction': None, 'display': f"{temp_f}°F"}
        return None

def compute_power_and_hr_zones(activity_info, summary, charts, ftp):
    """
    Compute Power Zones (Z1-Z7) and Heart Rate Zones (Z1-Z5).
    Uses native Garmin fields first (powerTimeInZone_1..7, hrTimeInZone_1..5),
    with stream calculation fallback if needed.
    """
    pz_labels = [
        {"zone": 1, "name": "Active Recovery", "range": "< 55% FTP", "color": "#64748b"},
        {"zone": 2, "name": "Endurance", "range": "55-75% FTP", "color": "#38bdf8"},
        {"zone": 3, "name": "Tempo", "range": "76-90% FTP", "color": "#10b981"},
        {"zone": 4, "name": "Threshold", "range": "91-105% FTP", "color": "#f59e0b"},
        {"zone": 5, "name": "VO2 Max", "range": "106-120% FTP", "color": "#f97316"},
        {"zone": 6, "name": "Anaerobic Capacity", "range": "121-150% FTP", "color": "#ef4444"},
        {"zone": 7, "name": "Neuromuscular", "range": "> 150% FTP", "color": "#a855f7"},
    ]
    
    pz_seconds = [0.0] * 7
    has_native_pz = False
    for i in range(1, 8):
        k = f"powerTimeInZone_{i}"
        val = summary.get(k) or activity_info.get(k)
        if val is not None and float(val) > 0:
            has_native_pz = True
            pz_seconds[i-1] = float(val)

    if not has_native_pz and charts.get('power') and ftp:
        for p in charts['power']:
            if p is None or p < 0:
                continue
            ratio = p / ftp
            if ratio < 0.55:
                pz_seconds[0] += 1
            elif ratio <= 0.75:
                pz_seconds[1] += 1
            elif ratio <= 0.90:
                pz_seconds[2] += 1
            elif ratio <= 1.05:
                pz_seconds[3] += 1
            elif ratio <= 1.20:
                pz_seconds[4] += 1
            elif ratio <= 1.50:
                pz_seconds[5] += 1
            else:
                pz_seconds[6] += 1

    total_pz_s = sum(pz_seconds)
    power_zones = []
    for i, meta in enumerate(pz_labels):
        s = pz_seconds[i]
        pct = round((s / total_pz_s) * 100, 1) if total_pz_s > 0 else 0.0
        power_zones.append({
            "zone": meta["zone"],
            "name": meta["name"],
            "range": meta["range"],
            "color": meta["color"],
            "seconds": round(s, 1),
            "minutes": round(s / 60, 1),
            "percent": pct
        })

    hr_labels = [
        {"zone": 1, "name": "Warm Up", "range": "50-60% Max HR", "color": "#64748b"},
        {"zone": 2, "name": "Easy", "range": "60-70% Max HR", "color": "#38bdf8"},
        {"zone": 3, "name": "Aerobic", "range": "70-80% Max HR", "color": "#10b981"},
        {"zone": 4, "name": "Threshold", "range": "80-90% Max HR", "color": "#f59e0b"},
        {"zone": 5, "name": "Maximum", "range": "> 90% Max HR", "color": "#ef4444"},
    ]
    
    hr_seconds = [0.0] * 5
    has_native_hr = False
    for i in range(1, 6):
        k = f"hrTimeInZone_{i}"
        val = summary.get(k) or activity_info.get(k)
        if val is not None and float(val) > 0:
            has_native_hr = True
            hr_seconds[i-1] = float(val)

    max_hr = summary.get('maxHR') or summary.get('maxHeartRate') or activity_info.get('maxHR')
    if not has_native_hr and charts.get('heart_rate') and max_hr:
        for hr in charts['heart_rate']:
            if hr is None or hr <= 0:
                continue
            ratio = hr / max_hr
            if ratio < 0.60:
                hr_seconds[0] += 1
            elif ratio <= 0.70:
                hr_seconds[1] += 1
            elif ratio <= 0.80:
                hr_seconds[2] += 1
            elif ratio <= 0.90:
                hr_seconds[3] += 1
            else:
                hr_seconds[4] += 1

    total_hr_s = sum(hr_seconds)
    hr_zones = []
    for i, meta in enumerate(hr_labels):
        s = hr_seconds[i]
        pct = round((s / total_hr_s) * 100, 1) if total_hr_s > 0 else 0.0
        hr_zones.append({
            "zone": meta["zone"],
            "name": meta["name"],
            "range": meta["range"],
            "color": meta["color"],
            "seconds": round(s, 1),
            "minutes": round(s / 60, 1),
            "percent": pct
        })

    return power_zones, hr_zones

@app.route('/api/activity/<int:activity_id>')
@login_required
def get_activity_details(activity_id):
    try:
        logger.info(f"Fetching details for activity_id: {activity_id}")
        
        # Fast disk cache check for optimal snappiness
        detail_cache_dir = os.path.join(GarminPersistence.BASE_DIR, "activity_details")
        os.makedirs(detail_cache_dir, exist_ok=True)
        cache_file = os.path.join(detail_cache_dir, f"{activity_id}.json")
        if os.path.exists(cache_file):
            try:
                cached_data = load_json(cache_file, {})
                c_summary = cached_data.get('summary') or {}
                c_telem = cached_data.get('telemetry') or {}
                c_weather = c_telem.get('weather') or {}
                # Invalidate if weather was cached prior to timezone fix (v2)
                weather_valid = (c_weather.get('v') == 2)
                if (cached_data and not cached_data.get('error') 
                    and c_summary.get('distance') 
                    and c_telem.get('speed') 
                    and weather_valid 
                    and not request.args.get('refresh')):
                    resp = jsonify(cached_data)
                    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                    return resp
            except Exception as ce:
                logger.warning(f"Error reading activity cache: {ce}")

        client = get_garmin_client()
        details = client.get_activity_details(activity_id)
        if not details:
            logger.warning(f"No details found for activity {activity_id}")
            return jsonify({'error': "Activity details not available from Garmin"}), 404
            
        returned_id = details.get('activityId')
        logger.info(f"Garmin returned details for ID: {returned_id} (Requested: {activity_id})")
        
        # Extract metrics and descriptors
        descriptors = details.get('metricDescriptors', [])
        metrics_list = details.get('activityDetailMetrics', [])
        key_map = {d['key']: d['metricsIndex'] for d in descriptors}
        
        def get_val(row, key):
            idx = key_map.get(key)
            if idx is not None and idx < len(row):
                return row[idx]
            return None

        charts = {
            'heart_rate': [], 'speed': [], 'elevation': [],
            'cadence': [], 'power': [], 'timestamps': [], 'distance': []
        }
        
        # Look up activity_info from monthly cache first to eliminate unnecessary network request
        activity_info = None
        for ym_file in glob.glob(os.path.join(GarminPersistence.BASE_DIR, 'activities', '*.json')):
            try:
                month_dict = load_json(ym_file, {})
                for day, act_list in month_dict.items():
                    if isinstance(act_list, list):
                        for a in act_list:
                            if a.get('activityId') == activity_id:
                                activity_info = dict(a)
                                break
                    if activity_info: break
            except Exception:
                pass
            if activity_info: break

        if not activity_info:
            activity_info = client.get_activity(activity_id) or {}
        
        # PB Tracking
        try:
            settings = load_settings()
            start_str = activity_info.get('startTimeLocal', '')
            pts = load_json('garmin_cache/personal_bests_details.json', {})
            aid_str = str(activity_id)
            
            needs_calc = aid_str not in pts
            if not needs_calc:
                rec = pts[aid_str]
                p_items = rec.get('power', {})
                if rec.get('is_bike') and p_items:
                    first_val = next(iter(p_items.values()), None)
                    if first_val is not None and not isinstance(first_val, dict):
                        needs_calc = True
                if not needs_calc and rec.get('is_run'):
                    pa_items = rec.get('pace', {})
                    if pa_items:
                        first_val = next(iter(pa_items.values()), None)
                        if first_val is not None and not isinstance(first_val, dict):
                            needs_calc = True
            
            if needs_calc:
                is_run = is_running_activity(activity_info)
                is_bike = is_cycling_activity(activity_info)
                if is_run or is_bike:
                    pow_bests, pace_bests = pb_parse_activity_details(details)
                    pts[aid_str] = {
                        'power': pow_bests if is_bike else {},
                        'pace': pace_bests if is_run else {},
                        'timestamp': time.time(),
                        'date': start_str,
                        'is_run': is_run,
                        'is_bike': is_bike
                    }
                    save_json('garmin_cache/personal_bests_details.json', pts)
            
            if aid_str in pts:
                activity_info['activity_bests'] = pts[aid_str]
        except Exception as pb_e:
            logger.error(f"Error parsing PBs for {activity_id}: {pb_e}")

        # Build chart lists
        for m in metrics_list:
            row = m.get('metrics')
            if not row: continue
            
            ts = get_val(row, 'directTimestamp')
            if ts:
                charts['timestamps'].append(ts)
                charts['heart_rate'].append(get_val(row, 'directHeartRate'))
                charts['speed'].append(get_val(row, 'directSpeed'))
                charts['elevation'].append(get_val(row, 'directElevation'))
                charts['power'].append(get_val(row, 'directPower'))
                charts['distance'].append(get_val(row, 'sumDistance'))
                
                cad = get_val(row, 'directBikeCadence')
                if cad is None: cad = get_val(row, 'directRunCadence')
                if cad is None: cad = get_val(row, 'directDoubleCadence')
                if cad is None: cad = get_val(row, 'directFractionalCadence')
                charts['cadence'].append(cad)

        # Merge activity summary
        summary = dict(activity_info)
        info_summary = activity_info.get('summaryDTO')
        if isinstance(info_summary, dict): summary.update(info_summary)
        details_summary = details.get('summaryDTO')
        if isinstance(details_summary, dict): summary.update(details_summary)
        
        # Calculate missing summary fields from charts
        total_dist_m = summary.get('distance')
        if not total_dist_m and charts['distance']:
            for d in reversed(charts['distance']):
                if d is not None:
                    total_dist_m = d
                    break
        if total_dist_m is not None:
            summary['distance'] = total_dist_m
        
        total_dur_s = summary.get('duration') or summary.get('movingDuration')
        if not total_dur_s and len(charts['timestamps']) > 1:
            total_dur_s = (charts['timestamps'][-1] - charts['timestamps'][0]) / 1000
        if total_dur_s is not None:
            summary['duration'] = total_dur_s
            summary['movingDuration'] = summary.get('movingDuration') or total_dur_s

        avg_speed = summary.get('averageSpeed')
        if not avg_speed and total_dur_s and total_dur_s > 0:
            if total_dist_m is not None:
                avg_speed = total_dist_m / total_dur_s
            else:
                avg_speed = 0
        if avg_speed is not None:
            summary['averageSpeed'] = avg_speed

        max_speed = summary.get('maxSpeed')
        if not max_speed and charts['speed']:
            valid_speeds = [s for s in charts['speed'] if s is not None and s > 0]
            if valid_speeds:
                max_speed = max(valid_speeds)
        if max_speed is not None:
            summary['maxSpeed'] = max_speed

        avg_pace_str = "--"
        if avg_speed and avg_speed > 0.1:
            pace_seconds = 1609.34 / avg_speed
            avg_pace_str = f"{int(pace_seconds//60)}:{int(pace_seconds%60):02d}"

        is_cycling = is_cycling_activity(activity_info)
        type_info = (activity_info.get('activityType') or activity_info.get('activityTypeDTO') or {})
        type_key = type_info.get('typeKey', '').lower()

        # Telemetry & Training Load Enhancements
        settings = load_settings()
        ftp = float(settings.get('athlete_ftp') or summary.get('functionalThresholdPower') or activity_info.get('functionalThresholdPower') or 250.0)
        
        norm_power = summary.get('normalizedPower') or summary.get('normPower') or activity_info.get('normalizedPower') or activity_info.get('normPower')
        if norm_power:
            norm_power = round(float(norm_power))
        
        if_val = summary.get('intensityFactor') or activity_info.get('intensityFactor')
        if not if_val and norm_power and ftp > 0:
            if_val = round(norm_power / ftp, 2)
        elif if_val:
            if_val = round(float(if_val), 2)
            
        tss_val = summary.get('trainingStressScore') or activity_info.get('trainingStressScore')
        if not tss_val and norm_power and if_val and ftp > 0 and total_dur_s:
            tss_val = round(((total_dur_s * norm_power * if_val) / (ftp * 3600)) * 100, 1)
        elif tss_val:
            tss_val = round(float(tss_val), 1)

        total_work_kj = None
        if charts.get('power') and any(p for p in charts['power'] if p is not None and p > 0):
            valid_powers = [p for p in charts['power'] if p is not None and p >= 0]
            total_work_kj = round(sum(valid_powers) / 1000.0)
        elif summary.get('averagePower') and summary.get('movingDuration'):
            total_work_kj = round((summary['averagePower'] * summary['movingDuration']) / 1000.0)
        elif summary.get('totalWork'):
            tw = float(summary['totalWork'])
            total_work_kj = round(tw if tw > 100 else tw * 4.184)

        active_calories = round(summary.get('calories') or activity_info.get('calories') or 0)
        avg_hr = round(summary.get('averageHR') or activity_info.get('averageHR') or 0)
        max_hr = round(summary.get('maxHR') or summary.get('maxHeartRate') or activity_info.get('maxHR') or 0)
        avg_cad = round(summary.get('averageBikeCadence') or summary.get('averageCadence') or activity_info.get('averageBikingCadenceInRevPerMinute') or 0)
        max_cad = round(summary.get('maxBikeCadence') or summary.get('maxCadence') or activity_info.get('maxBikingCadenceInRevPerMinute') or 0)

        # Weather & Wind
        start_lat = summary.get('startLatitude') or activity_info.get('startLatitude')
        start_lon = summary.get('startLongitude') or activity_info.get('startLongitude')
        start_time_str = activity_info.get('startTimeLocal') or summary.get('startTimeLocal') or ""
        avg_temp_c = summary.get('averageTemperature') or activity_info.get('averageTemperature')
        weather_data = get_activity_weather(start_lat, start_lon, start_time_str, avg_temp_c, duration_s=total_dur_s)

        # Intensity & Zone Distribution
        power_zones, hr_zones = compute_power_and_hr_zones(activity_info, summary, charts, ftp)

        avg_speed_mph = round(avg_speed * 2.23694, 1) if avg_speed else None
        max_speed_mph = round(max_speed * 2.23694, 1) if max_speed else None
        speed_display = ""
        if avg_speed_mph and max_speed_mph:
            speed_display = f"Avg: {avg_speed_mph} | Max: {max_speed_mph} mph"
        elif avg_speed_mph:
            speed_display = f"{avg_speed_mph} mph"

        telemetry = {
            'speed': {
                'avg_mph': avg_speed_mph,
                'max_mph': max_speed_mph,
                'display': speed_display
            },
            'normalized_power': norm_power,
            'ftp': ftp,
            'intensity_factor': if_val,
            'training_stress_score': tss_val,
            'total_work_kj': total_work_kj,
            'active_calories': active_calories,
            'cardiac_ceiling': {
                'avg_hr': avg_hr,
                'max_hr': max_hr,
                'display': f"Avg: {avg_hr} bpm | Max: {max_hr} bpm" if avg_hr and max_hr else (f"{avg_hr} bpm" if avg_hr else "--")
            },
            'cadence': {
                'avg_rpm': avg_cad,
                'max_rpm': max_cad,
                'display': f"Avg: {avg_cad} rpm | Max: {max_cad} rpm" if avg_cad and max_cad else (f"{avg_cad} rpm" if avg_cad else "--")
            },
            'weather': weather_data,
            'power_zones': power_zones,
            'hr_zones': hr_zones
        }

        # Enhanced Splits Logic (5-mile for cycling, 1-mile for running)
        split_len = 5 if is_cycling else 1
        splits = []
        try:
            if 'sumDistance' in key_map:
                mile_in_m = 1609.34
                next_split_dist = split_len * mile_in_m
                last_dur = 0
                last_dist = 0
                start_ts = charts['timestamps'][0] if charts['timestamps'] else 0
                
                seg_pwr_sum, seg_pwr_cnt = 0, 0
                seg_hr_sum, seg_hr_cnt = 0, 0
                seg_cad_sum, seg_cad_cnt = 0, 0
                seg_elev_gain_m = 0.0
                last_elev = None

                for m in metrics_list:
                    row = m.get('metrics')
                    if not row: continue

                    pwr = get_val(row, 'directPower')
                    if pwr is not None and pwr >= 0:
                        seg_pwr_sum += pwr; seg_pwr_cnt += 1

                    hr = get_val(row, 'directHeartRate')
                    if hr is not None and hr > 0:
                        seg_hr_sum += hr; seg_hr_cnt += 1

                    cad = get_val(row, 'directBikeCadence')
                    if cad is None: cad = get_val(row, 'directDoubleCadence')
                    if cad is None: cad = get_val(row, 'directRunCadence')
                    if cad is None: cad = get_val(row, 'directFractionalCadence')
                    if cad is not None and cad >= 0:
                        seg_cad_sum += cad; seg_cad_cnt += 1

                    elev = get_val(row, 'directElevation')
                    if elev is not None:
                        if last_elev is not None and elev > last_elev:
                            seg_elev_gain_m += (elev - last_elev)
                        last_elev = elev

                    curr_dist = get_val(row, 'sumDistance')
                    if curr_dist and curr_dist >= next_split_dist:
                        curr_dur = get_val(row, 'sumDuration')
                        if curr_dur is None:
                            ts = get_val(row, 'directTimestamp')
                            curr_dur = (ts - start_ts) / 1000 if ts and start_ts else 0

                        split_dur = curr_dur - last_dur
                        actual_dist_m = curr_dist - last_dist
                        actual_dist_mi = actual_dist_m / mile_in_m

                        if split_dur > 0 and actual_dist_mi > 0:
                            speed_mph = actual_dist_mi / (split_dur / 3600.0)
                            if is_cycling:
                                pace_str = f"{speed_mph:.1f} mph"
                            else:
                                pace_val = split_dur / actual_dist_mi
                                pace_str = f"{int(pace_val//60)}:{int(pace_val%60):02d}"

                            avg_pwr = round(seg_pwr_sum / seg_pwr_cnt) if seg_pwr_cnt > 0 else None
                            avg_hr_split = round(seg_hr_sum / seg_hr_cnt) if seg_hr_cnt > 0 else None
                            avg_cad_split = round(seg_cad_sum / seg_cad_cnt) if seg_cad_cnt > 0 else None
                            elev_ft = round(seg_elev_gain_m * 3.28084)

                            m_num = round(next_split_dist / mile_in_m, 1) if (next_split_dist / mile_in_m) % 1 != 0 else int(next_split_dist / mile_in_m)
                            splits.append({
                                'mile': m_num,
                                'split_label': f"Mile {m_num}",
                                'duration': split_dur,
                                'time_str': format_duration_sec(split_dur),
                                'pace_str': pace_str,
                                'speed_mph': round(speed_mph, 1),
                                'speed_str': f"{speed_mph:.1f} mph" if is_cycling else pace_str,
                                'avg_power': avg_pwr,
                                'avg_power_str': f"{avg_pwr} W" if avg_pwr is not None else "--",
                                'elev_gain_ft': elev_ft,
                                'elev_gain_str': f"+{elev_ft} ft" if elev_ft > 0 else "0 ft",
                                'avg_hr': avg_hr_split,
                                'avg_hr_str': f"{avg_hr_split} bpm" if avg_hr_split is not None else "--",
                                'avg_cadence': avg_cad_split,
                                'avg_cadence_str': f"{avg_cad_split} rpm" if avg_cad_split is not None else "--"
                            })

                        last_dur = curr_dur
                        last_dist = curr_dist
                        seg_pwr_sum, seg_pwr_cnt = 0, 0
                        seg_hr_sum, seg_hr_cnt = 0, 0
                        seg_cad_sum, seg_cad_cnt = 0, 0
                        seg_elev_gain_m = 0.0
                        while next_split_dist <= curr_dist:
                            next_split_dist += split_len * mile_in_m

                # Final partial split
                if total_dist_m and total_dist_m > last_dist:
                    remain_m = total_dist_m - last_dist
                    remain_mi = remain_m / mile_in_m
                    if remain_mi > 0.05:
                        remain_dur = total_dur_s - last_dur
                        if remain_dur > 0:
                            speed_mph = remain_mi / (remain_dur / 3600.0)
                            if is_cycling:
                                pace_str = f"{speed_mph:.1f} mph"
                            else:
                                pace_pm = remain_dur / remain_mi
                                pace_str = f"{int(pace_pm//60)}:{int(pace_pm%60):02d}"

                            avg_pwr = round(seg_pwr_sum / seg_pwr_cnt) if seg_pwr_cnt > 0 else None
                            avg_hr_split = round(seg_hr_sum / seg_hr_cnt) if seg_hr_cnt > 0 else None
                            avg_cad_split = round(seg_cad_sum / seg_cad_cnt) if seg_cad_cnt > 0 else None
                            elev_ft = round(seg_elev_gain_m * 3.28084)

                            m_num = round(total_dist_m / mile_in_m, 1)
                            splits.append({
                                'mile': m_num,
                                'split_label': f"Mile {m_num}",
                                'duration': remain_dur,
                                'time_str': format_duration_sec(remain_dur),
                                'pace_str': pace_str,
                                'speed_mph': round(speed_mph, 1),
                                'speed_str': f"{speed_mph:.1f} mph" if is_cycling else pace_str,
                                'avg_power': avg_pwr,
                                'avg_power_str': f"{avg_pwr} W" if avg_pwr is not None else "--",
                                'elev_gain_ft': elev_ft,
                                'elev_gain_str': f"+{elev_ft} ft" if elev_ft > 0 else "0 ft",
                                'avg_hr': avg_hr_split,
                                'avg_hr_str': f"{avg_hr_split} bpm" if avg_hr_split is not None else "--",
                                'avg_cadence': avg_cad_split,
                                'avg_cadence_str': f"{avg_cad_split} rpm" if avg_cad_split is not None else "--"
                            })
        except Exception as split_err:
            logger.error(f"Error calculating splits: {split_err}")

        # Prepare polyline
        lat_col = [get_val(m.get('metrics', {}), 'directLatitude') for m in metrics_list]
        lon_col = [get_val(m.get('metrics', {}), 'directLongitude') for m in metrics_list]
        compact_poly = [[lat, lon] if lat is not None else None for lat, lon in zip(lat_col, lon_col)]

        # Fetch exercise sets for strength activities
        exercise_sets = None
        muscle_stats = {}
        if 'strength' in type_key:
            try:
                exercise_sets = client.get_activity_exercise_sets(activity_id)
                mappings = load_muscle_mapping()
                if exercise_sets and 'exerciseSets' in exercise_sets:
                    for s in exercise_sets['exerciseSets']:
                        is_active = s.get('setType') == 'ACTIVE'
                        reps = n(s.get('repetitionCount'))
                        dur = n(s.get('duration'))
                        s['targeted_muscles'] = []
                        if 'exercises' in s:
                            for ex in s['exercises']:
                                name = (ex.get('name') or '').upper()
                                cat = (ex.get('category') or '').upper()
                                if ex.get('name'):
                                    ex['name'] = ex['name'].replace('_', ' ').title()
                                if is_active:
                                    for key, meta in mappings.items():
                                        if key in name or key in cat:
                                            for pm in meta['primary']:
                                                if pm not in s['targeted_muscles']:
                                                    s['targeted_muscles'].append(pm)
                                                if pm not in muscle_stats:
                                                    muscle_stats[pm] = {'reps': 0, 'seconds': 0, 'priority': 'primary'}
                                                muscle_stats[pm]['reps'] += reps
                                                muscle_stats[pm]['seconds'] += dur
                                            break
            except Exception as ex_err:
                logger.warning(f"Failed to fetch exercise sets for {activity_id}: {ex_err}")

        response_payload = {
            'activityId': activity_id,
            'charts': charts,
            'summary': summary,
            'distance': summary.get('distance'),
            'duration': summary.get('duration'),
            'averageSpeed': summary.get('averageSpeed'),
            'maxSpeed': summary.get('maxSpeed'),
            'max_speed': max_speed,
            'bests': activity_info.get('activity_bests', {}),
            'splits': splits,
            'avg_pace_str': avg_pace_str,
            'avg_speed': avg_speed,
            'polyline': compact_poly,
            'exercise_sets': exercise_sets,
            'muscle_stats': muscle_stats,
            'is_cycling': is_cycling,
            'telemetry': telemetry
        }

        # Cache calculated results for instant subsequent loads
        try:
            save_json(cache_file, response_payload)
            # Also update month cache if available
            if start_time_str and len(start_time_str) >= 7:
                ym = start_time_str[:7]
                month_acts = GarminPersistence.load_month('activities', f"{ym}-01")
                day_key = start_time_str[:10]
                if day_key in month_acts and isinstance(month_acts[day_key], list):
                    for a in month_acts[day_key]:
                        if a.get('activityId') == activity_id:
                            a['calculated_splits'] = splits
                            if weather_data:
                                a['weather'] = weather_data
                            a['telemetry'] = telemetry
                            GarminPersistence.save_month('activities', f"{ym}-01", month_acts)
                            break
        except Exception as cache_save_err:
            logger.warning(f"Could not save activity detail cache: {cache_save_err}")

        resp = jsonify(response_payload)
        resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        return resp
    except Exception as e:
        logger.error(f"Error fetching activity details: {e}")
        logger.error(traceback.format_exc())
        return jsonify({'error': str(e)}), 500


@app.route('/api/add_weight', methods=['POST'])
@login_required
def add_weight():
    try:
        data = request.json
        weight = data.get('weight') # in kg
        
        if not weight:
            return jsonify({'error': 'Weight is required'}), 400
            
        client = get_garmin_client()
        
        # GarminConnect library requires timestamp as the first argument
        timestamp = datetime.now(EST).isoformat()
        
        client.add_body_composition(timestamp, float(weight))
        
        return jsonify({'status': 'success', 'message': 'Weight added successfully'})

    except Exception as e:
        logger.error(f"Error adding weight: {e}")
        return jsonify({'error': str(e)}), 500

# --- Nutrition & Calorie Tracking ---

@app.route('/api/activity_heatmap')
@login_required
def get_activity_heatmap():
    now = time.time()
    
    if gc.activity_heatmap_cache['data'] and gc.activity_heatmap_cache['timestamp']:
        if now - gc.activity_heatmap_cache['timestamp'] < ACT_HEATMAP_CACHE_EXPIRY:
            logger.info("Heatmap: Returning cached data.")
            return jsonify(gc.activity_heatmap_cache['data'])

    try:
        mgr = get_sync_manager()
        today = get_today()
        start_date = today - timedelta(days=366)
        
        activities = mgr.get_range('activities', start_date, today)
        
        heatmap = {}
        for activity in activities:
            if not activity: continue
            start_local = activity.get('startTimeLocal')
            if start_local and len(start_local) >= 10:
                # Robust date extraction: first 10 characters are YYYY-MM-DD
                date_str = start_local[:10]
                
                if date_str not in heatmap:
                    heatmap[date_str] = []
                
                # Extract distance and duration safely
                raw_dist = activity.get('distance')
                raw_dur = activity.get('duration')
                
                dist_mi = round(n(raw_dist) / 1609.34, 1)
                dur_m = round(n(raw_dur) / 60)
                
                # Add a succinct summary for the UI tooltip
                heatmap[date_str].append({
                    'name': activity.get('activityName', 'Activity'),
                    'type': activity.get('activityType', {}).get('typeKey', 'other'),
                    'dist': dist_mi,
                    'dur': dur_m
                })

        # Final Cache Commit
        gc.activity_heatmap_cache['data'] = heatmap
        gc.activity_heatmap_cache['timestamp'] = now
        return jsonify(heatmap)

    except Exception as e:
        logger.error(f"Error fetching activity heatmap: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/calendar_activities')
@login_required
def get_calendar_activities():
    try:
        mgr = get_sync_manager()
        start = request.args.get('start_date')
        end = request.args.get('end_date')
        
        if not start or not end:
            return jsonify({'error': 'Start and End dates required'}), 400
            
        start_dt = date.fromisoformat(start)
        end_dt = date.fromisoformat(end)
        activities = mgr.get_range('activities', start_dt, end_dt)
        return jsonify(activities)

    except Exception as e:
        logger.error(f"Error fetching calendar activities: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/heatmap_data')
@login_required
def get_heatmap_data():
    range_val = request.args.get('range', 'this_year')
    now = time.time()
    
    if gc.heatmap_cache['data'] and gc.heatmap_cache['range'] == range_val:
        # Use shorter cache when actively syncing routes
        cache_ttl = HEATMAP_CACHE_EXPIRY_SYNCING if (gc.heatmap_cache['data'] or {}).get('missing_count', 0) > 0 else HEATMAP_CACHE_EXPIRY
        if now - gc.heatmap_cache['timestamp'] < cache_ttl:
            return jsonify(gc.heatmap_cache['data'])

    try:
        mgr = get_sync_manager()
        client = mgr.client
        
        today = get_today()
        if range_val == 'this_year':
            start_date = date(today.year, 1, 1)
        elif range_val == 'this_month':
            start_date = date(today.year, today.month, 1)
        elif range_val == 'last_month':
            first_this_month = date(today.year, today.month, 1)
            end_date = first_this_month - timedelta(days=1)
            start_date = date(end_date.year, end_date.month, 1)
        elif range_val == 'last_year':
            start_date = date(today.year - 1, 1, 1)
            end_date = date(today.year - 1, 12, 31)
        elif range_val == 'all':
            start_date = date(2016, 1, 1)
        else:
            start_date = today - timedelta(days=90)
            
        # Standard flow covers until today unless overridden
        if range_val not in ['last_year', 'last_month']:
            end_date = today

        # 1. Fetch Activity List via Sync Manager (Local Cache Priority)
        activities = mgr.get_range('activities', start_date, end_date)
        poly_cache.reload_if_changed()

        # Check if any historical dates in [start_date, end_date] have never been synced to disk
        missing_act_ranges = []
        curr_d = start_date
        miss_start = None
        loaded_months = {}
        while curr_d <= end_date:
            d_str = curr_d.isoformat()
            ym = d_str[:7]
            if ym not in loaded_months:
                loaded_months[ym] = GarminPersistence.load_month('activities', d_str)
            if d_str not in loaded_months[ym]:
                if miss_start is None:
                    miss_start = curr_d
            else:
                if miss_start is not None:
                    missing_act_ranges.append((miss_start, curr_d - timedelta(days=1)))
                    miss_start = None
            curr_d += timedelta(days=1)
        if miss_start is not None:
            missing_act_ranges.append((miss_start, end_date))

        missing_chunks = sum(max(1, ((re - rs).days // 365) + 1) for rs, re in missing_act_ranges)
        
        # 2. Identify missing Cached Polylines
        missing_ids = []
        result_points = []
        type_counter = {}  # Debug: count activity types
        seen_aids = set()
        
        for act in activities:
            if not isinstance(act, dict):
                continue
            aid = act.get('activityId')
            if aid is None or aid in seen_aids:
                continue
            seen_aids.add(aid)
            type_key = (act.get('activityType') or {}).get('typeKey', 'unknown') or 'unknown'
            
            # Debug: track type distribution
            type_counter[type_key] = type_counter.get(type_key, 0) + 1
            
            if poly_cache.has(aid):
                # Retrieve from cache and sanitize coordinates
                poly = poly_cache.get(aid)
                if poly:
                    valid_poly = [
                        [round(float(pt[0]), 5), round(float(pt[1]), 5)]
                        for pt in poly
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2 and pt[0] is not None and pt[1] is not None
                    ]
                    if len(valid_poly) > 160:
                        step = max(1, len(valid_poly) // 150)
                        valid_poly = valid_poly[::step]
                    if len(valid_poly) > 1:
                        result_points.append({
                            'id': aid,
                            'type': type_key,
                            'name': act.get('activityName') or 'Activity',
                            'date': act.get('startTimeLocal') or '',
                            'distance': act.get('distance', 0),
                            'duration': act.get('duration', 0),
                            'poly': valid_poly
                        })
            elif act.get('hasPolyline') is False:
                # Activity summary explicitly says no GPS polyline (e.g. indoor/strength/treadmill)
                poly_cache.set(aid, [])
            else:
                missing_ids.append(aid)
        
        logger.info(f"Heatmap types: {type_counter}")

        # 3. Trigger Background Fill if needed (for missing polylines OR missing historical activity months)
        if missing_ids or missing_act_ranges:
            
            with fetch_lock:
                if range_val != gc.active_fetch_range:
                    gc.fetch_generation += 1
                    gc.active_fetch_range = range_val
                    gc.is_fetching = True
                    current_gen = gc.fetch_generation
                    
                    logger.info(f"New range '{range_val}': cancelling old, starting gen:{current_gen} for {len(missing_ids)} items and {len(missing_act_ranges)} historical ranges.")
                    thread = threading.Thread(target=background_polyline_fetcher, args=(client, missing_ids, current_gen, missing_act_ranges))
                    thread.daemon = True
                    thread.start()
                elif not gc.is_fetching:
                    gc.is_fetching = True
                    current_gen = gc.fetch_generation
                    logger.info(f"Range '{range_val}' active but no worker. Spawning gen:{current_gen} for {len(missing_ids)} items and {len(missing_act_ranges)} historical ranges.")
                    thread = threading.Thread(target=background_polyline_fetcher, args=(client, missing_ids, current_gen, missing_act_ranges))
                    thread.daemon = True
                    thread.start()
            
        result = {
            'count': len(result_points),
            'total_activities': len(seen_aids),
            'missing_count': len(missing_ids) + missing_chunks,
            'data': result_points
        }
        
        # Update Cache
        gc.heatmap_cache['data'] = result
        gc.heatmap_cache['timestamp'] = time.time()
        gc.heatmap_cache['range'] = range_val
        
        return jsonify(result)

    except Exception as e:
        logger.error(f"Error serving heatmap data: {e}")
        return jsonify({'error': str(e)}), 500



@app.route('/api/personal_bests')
@login_required
def api_personal_bests():
    try:
        import glob
        from collections import defaultdict
        
        excluded_ids = load_json(EXCLUDED_ACTS_FILE, [])
        pts = load_json('garmin_cache/personal_bests_details.json', {})
        files = glob.glob('garmin_cache/activities/*.json')
        activities = []
        for f in files:
            for act_list in load_json(f, {}).values():
                if isinstance(act_list, list): activities.extend(act_list)
            
        today_date = get_today()
        month_prefix = today_date.strftime('%Y-%m')
        year_prefix = today_date.strftime('%Y')

        # Proactively check for recent cycling/running activities (last 14 days) missing from pts
        # so fresh rides immediately display in power graphs and comparison tables
        recent_threshold = (today_date - timedelta(days=14)).isoformat()
        missing_recent = []
        for a in activities:
            aid = str(a.get('activityId', ''))
            start_str = a.get('startTimeLocal', '')
            if not aid or start_str < recent_threshold or aid in excluded_ids:
                continue
            if aid not in pts and (is_running_activity(a) or is_cycling_activity(a)):
                missing_recent.append(a)

        if missing_recent:
            try:
                client = get_garmin_client()
                if client:
                    for a in missing_recent:
                        aid = str(a.get('activityId'))
                        start_str = a.get('startTimeLocal', '')
                        is_run = is_running_activity(a)
                        is_bike = is_cycling_activity(a)
                        try:
                            details = client.get_activity_details(aid)
                            if details:
                                pow_bests, pace_bests = pb_parse_activity_details(details)
                                pts[aid] = {
                                    'power': pow_bests if is_bike else {},
                                    'pace': pace_bests if is_run else {},
                                    'timestamp': time.time(),
                                    'date': start_str,
                                    'is_run': is_run,
                                    'is_bike': is_bike
                                }
                                save_json('garmin_cache/personal_bests_details.json', pts)
                        except Exception as err:
                            logger.warning(f"Auto-fetch PB details failed for {aid}: {err}")
            except Exception as ex:
                logger.warning(f"Could not connect to Garmin for recent PB check: {ex}")

        def init_record():
            return {
                'run': {
                    'fastest_1mi': None, 'fastest_1mi_id': None, 'fastest_1mi_date': None, 'fastest_1mi_name': None,
                    'fastest_5k': None, 'fastest_5k_id': None, 'fastest_5k_date': None, 'fastest_5k_name': None,
                    'fastest_5mi': None, 'fastest_5mi_id': None, 'fastest_5mi_date': None, 'fastest_5mi_name': None,
                    'longest_run': 0, 'longest_run_id': None, 'longest_run_date': None, 'longest_run_name': None,
                },
                'bike': {
                    'power_curve': {str(w): {'val': 0, 'id': None, 'date': None, 'name': None} for w in [5, 30, 60, 120, 300, 600, 1200, 1800, 3600]},
                    'longest_ride': 0, 'longest_ride_id': None, 'longest_ride_date': None, 'longest_ride_name': None,
                    'max_speed': 0, 'max_speed_id': None, 'max_speed_date': None, 'max_speed_name': None,
                    'highest_climb': 0, 'highest_climb_id': None, 'highest_climb_date': None, 'highest_climb_name': None,
                }
            }
        
        include_virtual = request.args.get('include_virtual', 'true').lower() == 'true'
            
        res = {'lifetime': init_record(), 'year': init_record(), 'month': init_record()}
        
        def update_run_pace(period, key, val_obj, aid, d_str):
            curr = res[period]['run'][key]
            val = val_obj.get('value') if isinstance(val_obj, dict) else val_obj
            if val is not None and val > 0:
                if curr is None or val < curr:
                    res[period]['run'][key] = val
                    res[period]['run'][f"{key}_id"] = aid
                    res[period]['run'][f"{key}_date"] = d_str
                    res[period]['run'][f"{key}_name"] = r_name

        def update_run_max(period, key, val, aid, d_str):
            curr = res[period]['run'][key]
            if val and val > curr:
                res[period]['run'][key] = val
                res[period]['run'][f"{key}_id"] = aid
                res[period]['run'][f"{key}_date"] = d_str
                res[period]['run'][f"{key}_name"] = r_name
                
        def update_bike_max(period, key, val, aid, d_str):
            curr = res[period]['bike'][key]
            if val and val > curr:
                res[period]['bike'][key] = val
                res[period]['bike'][f"{key}_id"] = aid
                res[period]['bike'][f"{key}_date"] = d_str
                res[period]['bike'][f"{key}_name"] = r_name
                
        for a in activities:
            aid = str(a.get('activityId'))
            d_str = a.get('startTimeLocal', '')
            if not d_str or not aid or aid in excluded_ids: continue
            
            is_run = is_running_activity(a)
            is_bike = is_cycling_activity(a)
            if not is_run and not is_bike: continue
            
            # Virtual Filter
            if is_bike and not include_virtual and is_virtual_ride(a):
                continue
            
            r_name = a.get('activityName', 'Activity').replace("'", "\\'")
            
            periods = ['lifetime']
            if d_str.startswith(year_prefix): periods.append('year')
            if d_str.startswith(month_prefix): periods.append('month')
            
            dist_mi = n(a.get('distance', 0)) * 0.000621371
            max_spd_mph = n(a.get('maxSpeed', 0)) * 2.23694
            elev_ft = n(a.get('elevationGain', 0)) * 3.28084
            
            for p in periods:
                if is_run:
                    update_run_max(p, 'longest_run', dist_mi, aid, d_str)
                elif is_bike:
                    update_bike_max(p, 'longest_ride', dist_mi, aid, d_str)
                    update_bike_max(p, 'max_speed', max_spd_mph, aid, d_str)
                    update_bike_max(p, 'highest_climb', elev_ft, aid, d_str)
                    
            # Details PBs
            det = pts.get(aid)
            if det:
                for p in periods:
                    if is_run and det.get('pace'):
                        for key in ['1mi', '5k', '5mi']:
                            val_obj = det['pace'].get(key)
                            update_run_pace(p, f"fastest_{key}", val_obj, aid, d_str)
                    if is_bike and det.get('power'):
                        for k, val_obj in det['power'].items():
                            val = val_obj.get('value') if isinstance(val_obj, dict) else val_obj
                            curr = res[p]['bike']['power_curve'][k]['val']
                            if val and val > curr:
                                res[p]['bike']['power_curve'][k] = {
                                    'val': val, 
                                    'id': aid, 
                                    'date': d_str, 
                                    'name': r_name
                                }
                                
        return jsonify(res)
    except Exception as e:
        logger.error(f"Error fetching PBs: {e}")
        return jsonify({'error': str(e)}), 500
        
@app.route('/api/exclude_activity', methods=['POST'])
@login_required
def exclude_activity():
    try:
        data = request.json
        aid = str(data.get('activityId'))
        if not aid: return jsonify({'error': 'No activity ID provided'}), 400
        
        excluded = load_json(EXCLUDED_ACTS_FILE, [])
        if aid not in excluded:
            excluded.append(aid)
            save_json(EXCLUDED_ACTS_FILE, excluded)
            
        return jsonify({'status': 'success', 'excluded': aid})
    except Exception as e:
        logger.error(f"Error excluding activity {e}")
        return jsonify({'error': str(e)}), 500

pb_sync_active = False

@app.route('/api/trigger_pb_sync', methods=['POST'])
@login_required
def trigger_pb_sync():
    global pb_sync_active
    if pb_sync_active: return jsonify({'status': 'running'})
    
    def sync_worker():
        global pb_sync_active
        pb_sync_active = True
        try:
            client = get_garmin_client()
            pts = load_json('garmin_cache/personal_bests_details.json', {})
            import glob
            files = glob.glob('garmin_cache/activities/*.json')
            acts = []
            for f in files:
                for act_list in load_json(f, {}).values():
                    if isinstance(act_list, list): acts.extend(act_list)
            
            settings = load_settings()
            pb_year = str(settings.get('pb_start_year', 2025))
            pb_date_threshold = f"{pb_year}-01-01"
            
            # Sort newest activities first so recent rides/runs are processed first
            acts.sort(key=lambda x: x.get('startTimeLocal', ''), reverse=True)

            for a in acts:
                aid = str(a.get('activityId', ''))
                start_str = a.get('startTimeLocal', '')
                if not aid or start_str < pb_date_threshold: continue
                if aid in pts: continue
                is_run = is_running_activity(a)
                is_bike = is_cycling_activity(a)
                if not is_run and not is_bike: continue
                try:
                    logger.info(f"PB Sync: fetching {aid}")
                    details = client.get_activity_details(aid)
                    pow_bests, pace_bests = pb_parse_activity_details(details)
                    pts[aid] = {
                        'power': pow_bests if is_bike else {},
                        'pace': pace_bests if is_run else {},
                        'timestamp': time.time(),
                        'date': start_str,
                        'is_run': is_run,
                        'is_bike': is_bike
                    }
                    save_json('garmin_cache/personal_bests_details.json', pts)
                    time.sleep(1.5)
                except Exception as e:
                    logger.error(f"Failed PB sync for {aid}: {e}")
        finally:
            pb_sync_active = False

    import threading
    threading.Thread(target=sync_worker, daemon=True).start()
    return jsonify({'status': 'started'})

@app.route('/api/pb_sync_status')
@login_required
def pb_sync_status():
    global pb_sync_active
    return jsonify({'active': pb_sync_active})

from fitness import fitness_bp
app.register_blueprint(fitness_bp)

from newspaper import newspaper_bp
from newspaper import engine as newspaper_engine
app.register_blueprint(newspaper_bp)
if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or not app.debug:
    newspaper_engine.start_daily_press_scheduler()

from tasks import tasks_bp
app.register_blueprint(tasks_bp)

if __name__ == '__main__':

    app.run(debug=True, host='0.0.0.0', port=5000)
