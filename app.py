import logging
import os
import re
import subprocess
import threading
import time

from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from google import genai

load_dotenv()

from core import create_gemini_client, load_settings, login_required, save_settings
import fitness.garmin_client as gc
from fitness.garmin_client import save_ai_insights_cache, server_warmup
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
        client = create_gemini_client(api_key=api_key, timeout_ms=10000)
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

from fitness import fitness_bp
app.register_blueprint(fitness_bp)

from companion import companion_bp
app.register_blueprint(companion_bp)

from newspaper import newspaper_bp
from newspaper import engine as newspaper_engine
app.register_blueprint(newspaper_bp)
if os.environ.get('WERKZEUG_RUN_MAIN') == 'true' or not app.debug:
    newspaper_engine.start_daily_press_scheduler()

from tasks import tasks_bp
app.register_blueprint(tasks_bp)

if __name__ == '__main__':

    app.run(debug=True, host='0.0.0.0', port=5000)
