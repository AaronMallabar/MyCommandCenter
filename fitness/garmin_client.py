from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import glob
import json
import logging
import os
import pickle
import random
import threading
import time

from garminconnect import Garmin

from core import EST, GARMIN_DATA_DIR, get_today, load_json, load_settings, n, save_json

logger = logging.getLogger(__name__)

EXCLUDED_ACTS_FILE = os.path.join(GARMIN_DATA_DIR, 'excluded_activities.json')

def is_cycling_activity(act):
    """Reliably determine if an activity is cycling-related (road, virtual, mountain, gravel, indoor, etc.)."""
    if not act: return False
    if isinstance(act, dict):
        at = act.get('activityType')
        if isinstance(at, dict):
            tk = str(at.get('typeKey', '')).lower()
        else:
            tk = str(at or '').lower()
        an = str(act.get('activityName', '')).lower()
    else:
        tk = str(act).lower()
        an = ''
    cycling_keys = ['cycling', 'cycl', 'biking', 'bike', 'ride', 'virtual', 'indoor', 'road', 'gravel', 'mountain', 'velo']
    return any(k in tk for k in cycling_keys) or \
           any(k in an for k in ['zwift', 'ride', 'cycling', 'cycl', 'biking', 'bike', 'peloton', 'trainerroad', 'road biking', 'mountain biking', 'road cycling', 'gravel'])

def is_running_activity(act):
    """Reliably determine if an activity is running-related."""
    if not act: return False
    if isinstance(act, dict):
        at = act.get('activityType')
        if isinstance(at, dict):
            tk = str(at.get('typeKey', '')).lower()
        else:
            tk = str(at or '').lower()
        an = str(act.get('activityName', '')).lower()
    else:
        tk = str(act).lower()
        an = ''
    return any(k in tk for k in ['running', 'run', 'treadmill', 'trail_running']) or \
           any(k in an for k in ['running', 'run', 'treadmill'])

def is_virtual_ride(act):
    """Identify if a cycling activity is virtual (indoor)."""
    if not act or not isinstance(act, dict): return False
    at = act.get('activityType')
    tk = str(at.get('typeKey', '') if isinstance(at, dict) else (at or '')).lower()
    an = str(act.get('activityName', '')).lower()
    return any(k in tk for k in ['virtual', 'indoor']) or any(k in an for k in ['zwift', 'peloton', 'trainerroad'])

def parse_activity_date(act_or_str):
    """Safely extract a date object from an activity dict or timestamp string (handles T, space, ms)."""
    if not act_or_str:
        return None
    if isinstance(act_or_str, dict):
        s = act_or_str.get('startTimeLocal') or act_or_str.get('calendarDate') or act_or_str.get('date') or ''
    else:
        s = str(act_or_str)
    s = s.strip()
    if not s:
        return None
    date_part = s[:10]
    try:
        return date.fromisoformat(date_part)
    except Exception:
        pass
    try:
        return datetime.strptime(date_part, '%Y-%m-%d').date()
    except Exception:
        return None


garmin_client = None
sync_manager = None
stats_cache = {}
weight_cache = {'value': None, 'timestamp': 0}
user_profile_cache = {'data': None, 'timestamp': 0}
calorie_cache = {}
offline_mode_active = False

def get_garmin_client():
    global garmin_client, offline_mode_active
    if garmin_client:
        return garmin_client
        
    if offline_mode_active:
        return None
    
    email = os.getenv("GARMIN_EMAIL")
    password = os.getenv("GARMIN_PASSWORD")
    
    if not email or not password:
        raise ValueError("Garmin credentials not found in environment variables")
        
    try:
        # Define token directory in garmin_cache
        token_dir = os.path.join(GarminPersistence.BASE_DIR, "session")
        os.makedirs(token_dir, exist_ok=True)
        
        client = Garmin(email, password)
        try:
            logger.info(f"Attempting to login to Garmin Connect using tokens in {token_dir}")
            client.login(token_dir)
            logger.info("Successfully logged in to Garmin Connect")
        except Exception as te:
            logger.warning(f"Token login failed ({te}), purging stale tokens and logging in freshly with credentials...")
            for fn in os.listdir(token_dir):
                fp = os.path.join(token_dir, fn)
                try:
                    if os.path.isfile(fp): os.remove(fp)
                except Exception: pass
            client = Garmin(email, password)
            client.login(token_dir)
            logger.info("Successfully refreshed session and logged in to Garmin Connect")
            
        garmin_client = client
        offline_mode_active = False
        return client
    except Exception as e:
        logger.warning(f"Garmin login failed: {e}")
        # DO NOT RAISE EXCEPTION - Allow offline mode caching fallback
        offline_mode_active = True
        return None

def garmin_request(func, *args, **kwargs):
    """Wrapper to handle Garmin API calls with retries and session auto-saving."""
    global garmin_client
    max_retries = 3
    for attempt in range(max_retries):
        try:
            # JITTER: Random delay to prevent Rate Limits and IP Bans
            time.sleep(random.uniform(1.5, 3.5))
            
            res = func(*args, **kwargs)
            
            # Note: garminconnect v0.3+ automatically saves tokens after refresh to tokenstore_path.
            # No manual garth.dump() is needed.
            return res
        except Exception as e:
            if attempt < max_retries - 1:
                wait = (attempt + 1) * 2
                logger.warning(f"Garmin API error: {e}. Retrying in {wait}s... (Attempt {attempt + 1}/{max_retries})")
                time.sleep(wait)
                # Force re-login on next attempt if it seems like a session issue
                if any(err in str(e).lower() for err in ["403", "session", "login", "auth", "expired"]):
                    garmin_client = None
            else:
                logger.error(f"Garmin API failed after {max_retries} attempts: {e}")
                raise e

def get_user_profile_data(client):
    """Get user profile data (age, height, gender, weight) with caching for BMR calculation."""
    global user_profile_cache
    
    # Check cache (24 hour expiry since profile data doesn't change often)
    now = time.time()
    if user_profile_cache['data'] and (now - user_profile_cache['timestamp'] < 86400):
        return user_profile_cache['data']
    
    try:
        profile = garmin_request(client.get_user_profile)
        
        # Debug: Log the full profile structure to find where height is stored
        logger.info(f"Full profile keys: {profile.keys()}")
        
        user_data = profile.get('userData', {})
        bio_data = profile.get('biometricProfile', {})
        
        logger.info(f"userData keys: {user_data.keys()}")
        logger.info(f"biometricProfile keys: {bio_data.keys()}")
        
        # Get age from birth date
        age = None
        birth_str = user_data.get('birthDate')
        if birth_str:
            birth_date = date.fromisoformat(birth_str)
            today = get_today()
            age = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
        
        # Get height in cm - check multiple possible locations
        height_cm = bio_data.get('height') or user_data.get('height') or bio_data.get('heightInCentimeters')
        
        # Fallback: Check settings.json for manually specified height
        if not height_cm:
            settings = load_settings()
            height_cm = settings.get('height_cm')
            if height_cm:
                logger.info(f"Using height from settings.json: {height_cm}cm")
        
        # Get weight in grams from user profile
        weight_grams = user_data.get('weight')
        
        # Get gender ('MALE' or 'FEMALE')
        gender = user_data.get('gender')
        
        profile_data = {
            'age': age,
            'height_cm': height_cm,
            'gender': gender,
            'weight_grams': weight_grams
        }
        
        user_profile_cache = {'data': profile_data, 'timestamp': now}
        logger.info(f"User profile cached: age={age}, height={height_cm}cm, weight={weight_grams}g, gender={gender}")
        return profile_data
    except Exception as e:
        logger.warning(f"Failed to get user profile: {e}")
        return {'age': None, 'height_cm': None, 'gender': None, 'weight_grams': None}

def get_user_height(mgr=None):
    try:
        prof = None
        if mgr and getattr(mgr, 'client', None):
            prof = get_user_profile_data(mgr.client)
        elif user_profile_cache.get('data'):
            prof = user_profile_cache.get('data')
        if prof and prof.get('height_cm'):
            return float(prof['height_cm'])
    except Exception:
        pass
    settings = load_settings()
    return float(settings.get('height_cm') or 182.88)

def get_user_max_hr(client):
    try:
        profile = get_user_profile_data(client)
        age = profile.get('age')
        if age:
            return 220 - age
    except:
        pass
    return 190 # Default fallback

def get_calorie_data(client, date_str):
    """Fetch calorie data prioritizing Garmin's direct stats using the Centralized Sync Manager."""
    mgr = get_sync_manager()
    # stats_data will be {total, active, resting, steps, ...}
    stats_data = mgr.get_metric_for_date('stats', date_str)
    if (not stats_data or not stats_data.get('total')) and mgr.client is not None:
        try:
            if date_str <= get_today().isoformat():
                refreshed = mgr.get_metric_for_date('stats', date_str, force_refresh=True)
                if refreshed and refreshed.get('total'):
                    stats_data = refreshed
        except Exception as e:
            logger.debug(f"Historical calorie refresh failed for {date_str}: {e}")
    
    if stats_data:
        return stats_data
    
    # Fallback to empty context if sync completely fails and no cache exists
    return {'total': 0, 'active': 0, 'resting': 0, 'steps': 0, 'steps_goal': 10000, 'resting_hr': 0, 'stress_avg': 0}

# ==============================================================================
# CACHE SYSTEM
# ==============================================================================

CACHE_FILE = os.path.join(GARMIN_DATA_DIR, 'polyline_cache.pkl')
polyline_lock = threading.Lock()

class PolylineCache:
    def __init__(self):
        self.cache = {}
        self.last_mtime = 0.0
        self.load()

    def _norm_id(self, activity_id):
        if activity_id is None:
            return None
        try:
            return int(activity_id)
        except (ValueError, TypeError):
            return activity_id

    def load(self):
        if os.path.exists(CACHE_FILE):
            try:
                mtime = os.path.getmtime(CACHE_FILE)
                with open(CACHE_FILE, 'rb') as f:
                    loaded = pickle.load(f)
                if isinstance(loaded, dict):
                    self.cache = {self._norm_id(k): v for k, v in loaded.items() if k is not None}
                else:
                    self.cache = {}
                self.last_mtime = mtime
            except Exception as e:
                logger.error(f"Failed to load cache: {e}")
                self.cache = {}

    def reload_if_changed(self):
        if not os.path.exists(CACHE_FILE):
            return
        try:
            mtime = os.path.getmtime(CACHE_FILE)
            if mtime > self.last_mtime:
                with polyline_lock:
                    if mtime > self.last_mtime:
                        with open(CACHE_FILE, 'rb') as f:
                            loaded = pickle.load(f)
                        if isinstance(loaded, dict):
                            for k, v in loaded.items():
                                if k is not None:
                                    self.cache[self._norm_id(k)] = v
                        self.last_mtime = mtime
        except Exception as e:
            logger.debug(f"Could not reload polyline cache: {e}")

    def save(self):
        try:
            with polyline_lock:
                tmp_file = f"{CACHE_FILE}.tmp.{os.getpid()}"
                with open(tmp_file, 'wb') as f:
                    pickle.dump(self.cache, f, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp_file, CACHE_FILE)
                self.last_mtime = os.path.getmtime(CACHE_FILE)
        except Exception as e:
            logger.error(f"Failed to save cache: {e}")

    def get(self, activity_id):
        nid = self._norm_id(activity_id)
        if nid in self.cache:
            return self.cache[nid]
        return self.cache.get(activity_id)

    def set(self, activity_id, polyline):
        nid = self._norm_id(activity_id)
        if nid is None:
            return
        with polyline_lock:
            self.cache[nid] = polyline

    def has(self, activity_id):
        nid = self._norm_id(activity_id)
        return (nid in self.cache) or (activity_id in self.cache)

# ==============================================================================
# PERSISTENT SYNC SYSTEM
# ==============================================================================


def cleanup_stale_activity_caches():
    """Wipe legacy activity detail files and weather cache created prior to the timezone fix."""
    try:
        detail_dir = os.path.join(GARMIN_DATA_DIR, "activity_details")
        if os.path.exists(detail_dir):
            for f in glob.glob(os.path.join(detail_dir, "*.json")):
                try:
                    data = load_json(f, {})
                    w = (data.get('telemetry') or {}).get('weather') or {}
                    if w.get('v') != 2:
                        os.remove(f)
                except Exception:
                    pass
        wfile = os.path.join("data", "weather_cache.json")
        if os.path.exists(wfile):
            wc = load_json(wfile, {})
            cleaned = {k: v for k, v in wc.items() if isinstance(v, dict) and v.get('v') == 2}
            save_json(wfile, cleaned)
    except Exception:
        pass

cleanup_stale_activity_caches()

class GarminPersistence:
    """Handles structured JSON storage for Garmin metrics by month with fast in-memory caching."""
    BASE_DIR = GARMIN_DATA_DIR
    _month_cache = {}
    _cache_mtimes = {}
    _lock = threading.Lock()

    @staticmethod
    def _get_path(metric, date_str):
        # date_str is YYYY-MM-DD
        year_month = date_str[:7] # YYYY-MM
        return os.path.join(GarminPersistence.BASE_DIR, metric, f"{year_month}.json")

    @staticmethod
    def load_month(metric, date_str):
        path = GarminPersistence._get_path(metric, date_str)
        cache_key = f"{metric}:{date_str[:7]}"
        
        with GarminPersistence._lock:
            if os.path.exists(path):
                try:
                    mtime = os.path.getmtime(path)
                    if cache_key in GarminPersistence._month_cache and GarminPersistence._cache_mtimes.get(cache_key) == mtime:
                        cached = GarminPersistence._month_cache[cache_key]
                        return dict(cached) if isinstance(cached, dict) else list(cached)
                    
                    data = load_json(path, {})
                    GarminPersistence._month_cache[cache_key] = data
                    GarminPersistence._cache_mtimes[cache_key] = mtime
                    return dict(data) if isinstance(data, dict) else list(data)
                except Exception:
                    pass
            elif cache_key in GarminPersistence._month_cache:
                cached = GarminPersistence._month_cache[cache_key]
                return dict(cached) if isinstance(cached, dict) else list(cached)
        res = load_json(path, {})
        return dict(res) if isinstance(res, dict) else list(res)

    @staticmethod
    def save_month(metric, date_str, data):
        path = GarminPersistence._get_path(metric, date_str)
        cache_key = f"{metric}:{date_str[:7]}"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with GarminPersistence._lock:
            data_copy = dict(data) if isinstance(data, dict) else (list(data) if isinstance(data, list) else data)
            save_json(path, data_copy)
            GarminPersistence._month_cache[cache_key] = data_copy
            try:
                if os.path.exists(path):
                    GarminPersistence._cache_mtimes[cache_key] = os.path.getmtime(path)
            except Exception:
                GarminPersistence._month_cache[cache_key] = data_copy

    @staticmethod
    def get_singleton(metric):
        """Loads a non-date-specific persistent object from the cache directory."""
        path = os.path.join(GarminPersistence.BASE_DIR, f"{metric}.json")
        return load_json(path, None)

    @staticmethod
    def save_singleton(metric, data):
        """Saves a non-date-specific persistent object to the cache directory."""
        os.makedirs(GarminPersistence.BASE_DIR, exist_ok=True)
        path = os.path.join(GarminPersistence.BASE_DIR, f"{metric}.json")
        save_json(path, data)

    @staticmethod
    def record_sync(timestamp=None, metrics=None):
        """Records a successful Garmin data sync event with timestamp."""
        if timestamp is None:
            timestamp = time.time()
        try:
            dt_est = datetime.fromtimestamp(timestamp, EST)
            data = {
                'timestamp': timestamp,
                'iso': dt_est.isoformat(),
                'time_str': dt_est.strftime("%I:%M:%S %p"),
                'date_str': dt_est.strftime("%Y-%m-%d"),
                'display': dt_est.strftime("%I:%M:%S %p") if dt_est.date() == get_today() else dt_est.strftime("%b %d, %I:%M %p"),
                'metrics': metrics or []
            }
            GarminPersistence.save_singleton("last_sync", data)
            return data
        except Exception as e:
            logger.warning(f"Error recording sync timestamp: {e}")
            return {'timestamp': timestamp}

    @staticmethod
    def get_last_sync_info():
        """Returns the most recent sync metadata or infers it from cached files."""
        try:
            info = GarminPersistence.get_singleton("last_sync")
            if not info or not isinstance(info, dict) or not info.get('timestamp'):
                highest_ts = 0.0
                for metric in ['stats', 'hr', 'stress', 'sleep', 'weight', 'steps']:
                    metric_dir = os.path.join(GarminPersistence.BASE_DIR, metric)
                    if os.path.exists(metric_dir):
                        files = sorted([os.path.join(metric_dir, f) for f in os.listdir(metric_dir) if f.endswith('.json')], reverse=True)
                        if files:
                            try:
                                m_data = load_json(files[0], {})
                                for k, v in m_data.items():
                                    if isinstance(v, dict):
                                        ts = v.get('timestamp')
                                        if ts and ts > highest_ts:
                                            highest_ts = ts
                                if highest_ts == 0.0:
                                    highest_ts = max(highest_ts, os.path.getmtime(files[0]))
                            except Exception:
                                pass
                if highest_ts > 0:
                    dt_est = datetime.fromtimestamp(highest_ts, EST)
                    info = {
                        'timestamp': highest_ts,
                        'iso': dt_est.isoformat(),
                        'time_str': dt_est.strftime("%I:%M:%S %p"),
                        'date_str': dt_est.strftime("%Y-%m-%d"),
                        'display': dt_est.strftime("%I:%M:%S %p") if dt_est.date() == get_today() else dt_est.strftime("%b %d, %I:%M %p"),
                        'metrics': []
                    }
                    GarminPersistence.save_singleton("last_sync", info)
                else:
                    return {'timestamp': 0, 'display': 'Never', 'time_str': '', 'date_str': ''}

            ts = info.get('timestamp', 0)
            if ts:
                dt_est = datetime.fromtimestamp(ts, EST)
                if dt_est.date() == get_today():
                    info['display'] = dt_est.strftime("%I:%M:%S %p")
                else:
                    info['display'] = dt_est.strftime("%b %d, %I:%M %p")
            return info
        except Exception as e:
            logger.warning(f"Error fetching last sync info: {e}")
            return {'timestamp': 0, 'display': 'Unknown'}

    @staticmethod
    def get_latest_cached_day(metric):
        """Find the most recent date with non-empty data in the cache for a given metric."""
        try:
            metric_dir = os.path.join(GarminPersistence.BASE_DIR, metric)
            if not os.path.exists(metric_dir):
                return None, None
            month_files = sorted([f for f in os.listdir(metric_dir) if f.endswith('.json')], reverse=True)
            for mf in month_files[:3]:
                data = GarminPersistence.load_month(metric, f"{mf[:7]}-01")
                if isinstance(data, dict):
                    sorted_dates = sorted(data.keys(), reverse=True)
                    for d in sorted_dates:
                        val = data[d]
                        if val:
                            if metric == 'stats' and (val.get('steps') or val.get('resting_hr') or val.get('total')):
                                return d, val
                            elif metric == 'hr' and (val.get('heartRateValues') or val.get('restingHeartRate') or val.get('maxHeartRate')):
                                return d, val
                            elif val:
                                return d, val
        except Exception as e:
            logger.warning(f"Error getting latest cached day for {metric}: {e}")
        return None, None

class GarminSyncManager:
    """Central manager for syncing and retrieving Garmin data with local priority."""
    _api_lock = threading.Lock()
    _last_api_call = 0.0

    # Garmin-safe polling cadence (avoid rate-limiting Oracle Cloud IPs)
    NORMAL_SYNC_INTERVAL = 15 * 60          # 15 minutes normal on-load stale threshold
    MORNING_SLEEP_RETRY_INTERVAL = 10 * 60  # 10 minutes gentle morning sleep retry (6-9 AM EST)
    MANUAL_SYNC_COOLDOWN = 5 * 60           # 5 minutes cooldown for manual Sync Now button

    def __init__(self, client):
        self.client = client
        self.sync_times = {}

    def _throttle_api(self):
        """Throttle live Garmin API calls with spacing to avoid connection reset and rate limits."""
        with GarminSyncManager._api_lock:
            now = time.time()
            elapsed = now - GarminSyncManager._last_api_call
            if elapsed < 0.35:
                time.sleep(0.35 - elapsed)
            GarminSyncManager._last_api_call = time.time()

    _bg_sync_lock = threading.Lock()
    _bg_syncing_keys = set()

    _dashboard_sync_lock = threading.Lock()
    _dashboard_sync_active = False
    _dashboard_sync_time = 0.0
    _dashboard_sync_count = 0

    @staticmethod
    def _stamp_metric(data, fallback_date_str, synced_ts=None):
        """Stamp canonical `date` (YYYY-MM-DD, preferring Garmin calendarDate) and `synced_at` (America/New_York ISO)."""
        if not isinstance(data, dict):
            return data
        ts = synced_ts if synced_ts is not None else time.time()
        dt_est = datetime.fromtimestamp(ts, EST)
        metric_date = data.get('calendarDate') or data.get('date') or fallback_date_str
        if isinstance(metric_date, str) and len(metric_date) >= 10:
            metric_date = metric_date[:10]
        data['date'] = metric_date
        data['synced_at'] = dt_est.isoformat()
        data['timestamp'] = ts
        return data

    def is_morning_sleep_retry_window(self, today_str=None):
        """Return True between 6:00 AM and 9:00 AM EST when today's sleep has not yet landed."""
        now_est = datetime.now(EST)
        if not (6 <= now_est.hour < 9):
            return False
        t_str = today_str or now_est.date().isoformat()
        sleep_month = GarminPersistence.load_month('sleep', t_str)
        today_sleep = sleep_month.get(t_str) if isinstance(sleep_month, dict) else None
        if isinstance(today_sleep, dict) and n(today_sleep.get('sleepTimeSeconds', 0)) > 0:
            sleep_date = (today_sleep.get('calendarDate') or today_sleep.get('date') or '')[:10]
            if sleep_date == t_str:
                return False
        return True

    def get_effective_sync_interval(self, today_str=None, metric=None):
        """Return the effective stale threshold in seconds respecting morning sleep retry."""
        if (metric is None or metric == 'sleep') and self.is_morning_sleep_retry_window(today_str):
            return self.MORNING_SLEEP_RETRY_INTERVAL
        return self.NORMAL_SYNC_INTERVAL

    def should_auto_sync(self, today_str=None):
        """Return True if an automatic on-load background sync is due."""
        if not self.client or self.is_dashboard_syncing():
            return False
        last_sync_info = GarminPersistence.get_last_sync_info()
        last_ts = last_sync_info.get('timestamp', 0) or 0
        interval = self.get_effective_sync_interval(today_str)
        return (time.time() - last_ts) >= interval

    def manual_sync_cooldown_remaining(self):
        """Return remaining cooldown seconds for manual Sync Now (0 if allowed)."""
        last_sync_info = GarminPersistence.get_last_sync_info()
        last_ts = max(GarminSyncManager._dashboard_sync_time or 0.0, last_sync_info.get('timestamp', 0) or 0.0)
        if last_ts <= 0:
            return 0
        elapsed = time.time() - last_ts
        remaining = int(round(self.MANUAL_SYNC_COOLDOWN - elapsed))
        return remaining if remaining > 0 else 0

    @classmethod
    def is_dashboard_syncing(cls):
        return cls._dashboard_sync_active

    def trigger_dashboard_sync(self, force=False):
        """Asynchronously update all core today metrics from Garmin Connect in the background."""
        if not self.client:
            return False

        with GarminSyncManager._dashboard_sync_lock:
            if GarminSyncManager._dashboard_sync_active:
                return False

            today_str = get_today().isoformat()
            if force:
                if self.manual_sync_cooldown_remaining() > 0:
                    return False
            else:
                if not self.should_auto_sync(today_str):
                    return False

            GarminSyncManager._dashboard_sync_active = True

        def worker():
            try:
                today_str = get_today().isoformat()
                logger.info(f"Background dashboard sync started for {today_str}...")

                # 1. stats (steps, cals, resting HR, max HR, stress avg)
                self.get_metric_for_date('stats', today_str, force_refresh=True)
                # 2. hr (detailed continuous samples, resting HR, max HR)
                self.get_metric_for_date('hr', today_str, force_refresh=True)
                # 3. stress
                self.get_metric_for_date('stress', today_str, force_refresh=True)
                # 4. sleep
                self.get_metric_for_date('sleep', today_str, force_refresh=True)
                # 5. hydration
                self.get_metric_for_date('hydration', today_str, force_refresh=True)
                # 6. hrv
                self.get_metric_for_date('hrv', today_str, force_refresh=True)
                # 7. intensity minutes
                self.get_metric_for_date('intensity_minutes', today_str, force_refresh=True)
                # 8. activities
                self.get_metric_for_date('activities', today_str, force_refresh=True)
                # 9. weight
                self.get_metric_for_date('weight', today_str, force_refresh=True)

                finish_ts = time.time()
                GarminPersistence.record_sync(finish_ts, ['stats', 'hr', 'stress', 'sleep', 'hydration', 'hrv', 'intensity_minutes', 'activities', 'weight'])
                GarminSyncManager._dashboard_sync_time = finish_ts
                GarminSyncManager._dashboard_sync_count += 1

                # Invalidate AI insights cache if underlying Garmin metrics changed
                try:
                    new_sig = compute_ai_metrics_signature(self, today_str)
                    cached_ai = ai_insights_cache.get('data') if isinstance(ai_insights_cache, dict) else None
                    if cached_ai and cached_ai.get('metrics_signature') != new_sig:
                        logger.info("Background sync updated Garmin metrics; invalidating stale AI insights cache.")
                        save_ai_insights_cache(None, 0)
                except Exception as sig_err:
                    logger.debug(f"AI cache signature check skipped: {sig_err}")

                logger.info(f"Background dashboard sync completed successfully at {finish_ts}!")
            except Exception as e:
                logger.error(f"Background dashboard sync error: {e}")
            finally:
                with GarminSyncManager._dashboard_sync_lock:
                    GarminSyncManager._dashboard_sync_active = False

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _trigger_bg_refresh(self, metric, date_str):
        """Asynchronously refresh stale data in the background without blocking the HTTP thread."""
        if not self.client:
            return
        key = f"{metric}_{date_str}"
        with GarminSyncManager._bg_sync_lock:
            if key in GarminSyncManager._bg_syncing_keys:
                return
            GarminSyncManager._bg_syncing_keys.add(key)
        
        def worker():
            try:
                self.get_metric_for_date(metric, date_str, force_refresh=True)
            except Exception as e:
                logger.warning(f"Background refresh failed for {metric} {date_str}: {e}")
            finally:
                with GarminSyncManager._bg_sync_lock:
                    GarminSyncManager._bg_syncing_keys.discard(key)
        
        threading.Thread(target=worker, daemon=True).start()

    def get_metric_for_date(self, metric, date_str, force_refresh=False):
        """Get metric for a specific day, returning local cache immediately and refreshing in background if stale."""
        month_data = GarminPersistence.load_month(metric, date_str)
        
        today = get_today()
        dt = datetime.strptime(date_str, '%Y-%m-%d').date()
        is_today = (date_str == today.isoformat())
        is_near_past = (today - dt).days <= 3 and (today - dt).days >= 0

        if not force_refresh:
            if date_str in month_data:
                cached = month_data[date_str]
                # Stale-while-revalidate for today (15 min normal, 10 min morning sleep retry) or near past (4 hr)
                if (is_today or is_near_past) and self.client is not None:
                    expiry = self.get_effective_sync_interval(today.isoformat(), metric=metric) if is_today else 14400
                    cached_ts = cached.get('timestamp', 0) if isinstance(cached, dict) else self.sync_times.get(f"{metric}_{date_str}", 0)
                    if time.time() - cached_ts > expiry:
                        self._trigger_bg_refresh(metric, date_str)
                return cached
            elif is_today and self.client is not None:
                # Trigger background fetch for today on cache miss so the request returns instantly
                self._trigger_bg_refresh(metric, date_str)
                return month_data.get(date_str)
        
        # If no client available (offline mode / mock / error), return cache directly
        if self.client is None:
            return month_data.get(date_str)

        # Sync required
        logger.info(f"Syncing {metric} for {date_str}...")
        try:
            self._throttle_api()
            if metric == 'stats':
                res = self.client.get_stats(date_str)
                
                # Robust Max HR fetching
                max_v = n(res.get('maxHeartRate')) if res else 0
                rhr_v = n(res.get('restingHeartRate')) if res else 0
                
                if (not max_v or not rhr_v) and (is_today or is_near_past):
                    # Fallback to detailed heart rate only for recent days
                    try:
                        self._throttle_api()
                        hr_det = self.client.get_heart_rates(date_str) or {}
                        if not max_v: max_v = hr_det.get('maxHeartRate') or 0
                        if not rhr_v: rhr_v = hr_det.get('sleepingRestingHeartRate') or hr_det.get('restingHeartRate') or 0
                    except Exception: pass

                data = {
                    'total': n(res.get('totalKilocalories') or res.get('totalCalories')) if res else 0,
                    'active': n(res.get('activeKilocalories') or res.get('activeCalories')) if res else 0,
                    'resting': n(res.get('bmrKilocalories') or res.get('bmrCalories') or res.get('restingCalories')) if res else 0,
                    'steps': n(res.get('totalSteps')) if res else 0,
                    'steps_goal': n(res.get('totalStepsGoal')) if res else 10000,
                    'resting_hr': rhr_v,
                    'max_hr': max_v,
                    'min_hr': n(res.get('minHeartRate')) if res else 0,
                    'stress_avg': n(res.get('averageStressLevel')) if res else 0,
                    'timestamp': time.time()
                }
            elif metric == 'activities':
                dt = datetime.strptime(date_str, '%Y-%m-%d').date()
                s_api = (dt - timedelta(days=1)).isoformat()
                e_api = (dt + timedelta(days=1)).isoformat()
                raw_acts = self.client.get_activities_by_date(s_api, e_api)
                data = []
                for a in raw_acts:
                    sl = a.get('startTimeLocal')
                    if sl and sl.startswith(date_str):
                        data.append(a)
            elif metric == 'steps':
                res = self.client.get_daily_steps(date_str, date_str)
                data = res[0] if res else {'totalSteps': 0, 'stepGoal': 10000}
                data['timestamp'] = time.time()
            elif metric == 'weight':
                res = self.client.get_body_composition(date_str)
                data = res.get('totalAverage', {}) if res else {}
                data['timestamp'] = time.time()
            elif metric == 'sleep':
                res = self.client.get_sleep_data(date_str)
                data = res.get('dailySleepDTO', {}) if res else {}
                if res and isinstance(res, dict):
                    for extra_k in ('sleepLevels', 'restlessMomentsCount', 'sleepMovement', 'remSleepData', 'sleepHeartRate', 'sleepStress', 'sleepBodyBattery'):
                        if extra_k in res:
                            data[extra_k] = res[extra_k]
                data['timestamp'] = time.time()
            elif metric == 'hrv':
                res = self.client.get_hrv_data(date_str)
                data = res.get('hrvSummary', {}) if res else {}
                data['timestamp'] = time.time()
            elif metric == 'stress':
                res = self.client.get_stress_data(date_str)
                data = {
                    'avg': n(res.get('avgStressLevel')) if res else 0,
                    'max': n(res.get('maxStressLevel')) if res else 0,
                    'stressValuesArray': res.get('stressValuesArray', []) if res else [],
                    'timestamp': time.time()
                }
            elif metric == 'intensity_minutes':
                res = self.client.get_intensity_minutes_data(date_str)
                data = {
                    'moderate': n(res.get('moderateMinutes')) if res else 0,
                    'vigorous': n(res.get('vigorousMinutes')) if res else 0,
                    'total': (n(res.get('moderateMinutes')) + 2 * n(res.get('vigorousMinutes'))) if res else 0,
                    'goal': (n(res.get('weekGoal')) or 150) if res else 150,
                    'startDayMinutes': n(res.get('startDayMinutes')) if res else 0,
                    'endDayMinutes': n(res.get('endDayMinutes')) if res else 0,
                    'weeklyTotal': n(res.get('weeklyTotal')) if res else 0,
                    'weeklyModerate': n(res.get('weeklyModerate')) if res else 0,
                    'weeklyVigorous': n(res.get('weeklyVigorous')) if res else 0,
                    'imValuesArray': res.get('imValuesArray', []) if res else [],
                    'timestamp': time.time()
                }
            elif metric == 'hr':
                res = self.client.get_heart_rates(date_str)
                data = res if res else {}
                data['timestamp'] = time.time()
            elif metric == 'hydration':
                res = self.client.get_hydration_data(date_str)
                data = {
                    'intake': n(res.get('valueInML')) if res else 0,
                    'goal': n(res.get('goalInML')) if res and res.get('goalInML') else 2839.0,
                    'timestamp': time.time()
                }
            else:
                return None

            # Preserve valid existing cached values if Garmin returns an empty/partial snapshot
            sync_ts = time.time()
            existing_cached = month_data.get(date_str)
            preserved_existing = False
            if isinstance(existing_cached, dict) and isinstance(data, dict):
                if metric == 'sleep' and not data.get('sleepTimeSeconds') and existing_cached.get('sleepTimeSeconds'):
                    merged = existing_cached.copy()
                    merged['timestamp'] = sync_ts
                    data = merged
                    preserved_existing = True
                elif metric == 'hrv' and not data.get('weeklyAvg') and not data.get('lastNightAvg') and (existing_cached.get('weeklyAvg') or existing_cached.get('lastNightAvg')):
                    merged = existing_cached.copy()
                    merged['timestamp'] = sync_ts
                    data = merged
                    preserved_existing = True
                elif metric == 'stats' and data.get('total', 0) == 0 and data.get('steps', 0) == 0 and data.get('resting_hr', 0) == 0 and (existing_cached.get('steps', 0) > 0 or existing_cached.get('total', 0) > 0):
                    merged = existing_cached.copy()
                    merged['timestamp'] = sync_ts
                    data = merged
                    preserved_existing = True
                elif metric == 'hydration' and data.get('intake', 0) == 0 and existing_cached.get('intake', 0) > 0:
                    merged = existing_cached.copy()
                    merged['timestamp'] = sync_ts
                    data = merged
                    preserved_existing = True

            if isinstance(data, dict) and not preserved_existing:
                self._stamp_metric(data, date_str, sync_ts)
            elif isinstance(data, dict) and preserved_existing and not data.get('synced_at'):
                self._stamp_metric(data, data.get('date') or date_str, sync_ts)

            month_data[date_str] = data
            GarminPersistence.save_month(metric, date_str, month_data)
            self.sync_times[f"{metric}_{date_str}"] = sync_ts
            GarminPersistence.record_sync(sync_ts, [metric])
            return data
        except Exception as e:
            logger.warning(f"Sync failed for {metric} on {date_str}: {e}")
            return month_data.get(date_str)

    def _sync_activities_range(self, start_date, end_date):
        logger.info(f"Batch syncing activities from {start_date} to {end_date}...")
        try:
            self._throttle_api()
            api_start = (start_date - timedelta(days=1)).isoformat()
            api_end = (end_date + timedelta(days=1)).isoformat()
            activities = self.client.get_activities_by_date(api_start, api_end)
            by_date = {}
            for act in activities:
                start_local = act.get('startTimeLocal')
                if start_local and len(start_local) >= 10:
                    d_str = start_local[:10]
                    if d_str not in by_date: by_date[d_str] = []
                    by_date[d_str].append(act)
            
            # Mark all dates in range as processed and save by month
            months_to_save = {}
            current = start_date
            while current <= end_date:
                d_str = current.isoformat()
                ym = d_str[:7]
                if ym not in months_to_save:
                    months_to_save[ym] = GarminPersistence.load_month('activities', d_str)
                months_to_save[ym][d_str] = by_date.get(d_str, [])
                self.sync_times[f"activities_{d_str}"] = time.time()
                current += timedelta(days=1)
            
            for ym, m_data in months_to_save.items():
                GarminPersistence.save_month('activities', f"{ym}-01", m_data)
        except Exception as e:
            logger.error(f"Batch sync activities failed: {e}")

    def _sync_steps_range(self, start_date, end_date):
        logger.info(f"Batch syncing steps from {start_date} to {end_date}...")
        try:
            self._throttle_api()
            steps_list = self.client.get_daily_steps(start_date.isoformat(), end_date.isoformat())
            for entry in steps_list:
                d_str = entry.get('calendarDate')
                if d_str:
                    self._stamp_metric(entry, d_str, time.time())
                    month_data = GarminPersistence.load_month('steps', d_str)
                    month_data[d_str] = entry
                    GarminPersistence.save_month('steps', d_str, month_data)
        except Exception as e:
            logger.error(f"Batch sync steps failed: {e}")

    def _sync_weight_range(self, start_date, end_date):
        logger.info(f"Batch syncing weight from {start_date} to {end_date}...")
        try:
            self._throttle_api()
            bc = self.client.get_body_composition(start_date.isoformat(), end_date.isoformat())
            weight_list = bc.get('dateWeightList', []) if bc else []
            if not weight_list:
                weigh_ins = self.client.get_weigh_ins(start_date.isoformat(), end_date.isoformat())
                for s in (weigh_ins.get('dailyWeightSummaries', []) if weigh_ins else []):
                    latest = s.get('latestWeight') or {}
                    d = s.get('summaryDate') or latest.get('calendarDate')
                    if d and latest.get('weight') is not None:
                        weight_list.append(latest)

            by_month = {}
            for s in weight_list:
                d_str = s.get('calendarDate') or s.get('summaryDate')
                if d_str and s.get('weight') is not None:
                    ym = d_str[:7]
                    if ym not in by_month:
                        by_month[ym] = GarminPersistence.load_month('weight', d_str)
                    data = dict(s)
                    self._stamp_metric(data, d_str, time.time())
                    by_month[ym][d_str] = data

            for ym, m_data in by_month.items():
                GarminPersistence.save_month('weight', f"{ym}-01", m_data)
        except Exception as e:
            logger.error(f"Batch sync weight failed: {e}")

    def get_range(self, metric, start_date, end_date, force_refresh=False, allow_live_sync=True):
        """Fetch a range of data, using cache where possible and batch fetching for gaps."""
        today = get_today()
        # For historical queries, only live sync the last 30 days unless force_refresh is requested
        threshold_date = today - timedelta(days=30)
        
        missing_ranges = []
        current = start_date
        range_start = None
        loaded_months = {}
        
        while current <= end_date:
            d_str = current.isoformat()
            ym = d_str[:7]
            if ym not in loaded_months:
                loaded_months[ym] = GarminPersistence.load_month(metric, d_str)
            month_data = loaded_months[ym]
            
            is_today = (d_str == today.isoformat())
            is_missing = False
            
            if force_refresh:
                if allow_live_sync:
                    is_missing = True
            elif d_str not in month_data:
                # Missing from disk: only live-sync if within last 30 days and live sync is permitted
                if allow_live_sync and current >= threshold_date:
                    is_missing = True
            else:
                # Present on disk: trigger background refresh if today or near past is stale, but don't block
                age = (today - current).days
                is_near_past = 0 <= age <= 3
                if (is_today or is_near_past) and self.client is not None and allow_live_sync:
                    expiry = self.get_effective_sync_interval(today.isoformat(), metric=metric) if is_today else 14400
                    cached = month_data[d_str]
                    cached_ts = cached.get('timestamp', 0) if isinstance(cached, dict) else self.sync_times.get(f"{metric}_{d_str}", 0)
                    if time.time() - cached_ts > expiry:
                        self._trigger_bg_refresh(metric, d_str)
            
            if is_missing:
                if range_start is None:
                    range_start = current
            else:
                if range_start is not None:
                    missing_ranges.append((range_start, current - timedelta(days=1)))
                    range_start = None
            current += timedelta(days=1)
            
        if range_start is not None:
            missing_ranges.append((range_start, end_date))

        # Batch fetch missing ranges if live sync is allowed
        if missing_ranges and self.client and allow_live_sync:
            if metric == 'activities':
                for rs, re in missing_ranges:
                    self._sync_activities_range(rs, re)
            elif metric == 'steps':
                for rs, re in missing_ranges:
                    self._sync_steps_range(rs, re)
            elif metric == 'weight':
                for rs, re in missing_ranges:
                    self._sync_weight_range(rs, re)
            else:
                # Parallelize sync with conservative workers (max 2) to prevent rate limits
                missing_dates = []
                for rs, re in missing_ranges:
                    curr = rs
                    while curr <= re:
                        missing_dates.append(curr.isoformat())
                        curr += timedelta(days=1)
                
                if missing_dates:
                    max_w = min(len(missing_dates), 2)
                    try:
                        with ThreadPoolExecutor(max_workers=max_w) as executor:
                            futures = {executor.submit(self.get_metric_for_date, metric, d, True): d for d in missing_dates}
                            for f in as_completed(futures):
                                try:
                                    f.result()
                                except Exception as e:
                                    logger.warning(f"Parallel sync failed for {metric} on {futures[f]}: {e}")
                    except Exception as e:
                        logger.error(f"ThreadPoolExecutor error for {metric}: {e}")

        # Collect results
        results = []
        current = start_date
        if missing_ranges and self.client and allow_live_sync:
            loaded_months = {}
        while current <= end_date:
            d_str = current.isoformat()
            ym = d_str[:7]
            if ym not in loaded_months:
                loaded_months[ym] = GarminPersistence.load_month(metric, d_str)
            month_data = loaded_months[ym]
            val = month_data.get(d_str)
            if val is not None:
                if isinstance(val, dict):
                    results.append({**val, 'date': d_str, 'calendarDate': d_str})
                elif isinstance(val, list):
                    results.extend(val)
            elif force_refresh:
                val = self.get_metric_for_date(metric, d_str, force_refresh=True)
                if val is not None:
                    if isinstance(val, dict):
                        results.append({**val, 'date': d_str, 'calendarDate': d_str})
                    elif isinstance(val, list):
                        results.extend(val)
            current += timedelta(days=1)
        logger.info(f"get_range: {metric} from {start_date} to {end_date} returned {len(results)} items")
        return results

    def sync_range(self, metric, start_date, end_date):
        """Forces a sync for a range, useful for warmup."""
        return self.get_range(metric, start_date, end_date)

# Initialize Globals
sync_manager = None

def get_sync_manager():
    global sync_manager
    if not sync_manager:
        client = get_garmin_client()
        sync_manager = GarminSyncManager(client)
    elif not sync_manager.client:
        sync_manager.client = get_garmin_client()
    return sync_manager

# AI Memory and State Cache
AI_MEMORY_FILE = os.path.join(GARMIN_DATA_DIR, 'ai_memory_cache.json')

def load_ai_memory():
    try:
        if os.path.exists(AI_MEMORY_FILE):
            with open(AI_MEMORY_FILE, 'r') as f:
                return json.load(f)
    except:
        pass
    return {'activity_summaries': {}, 'last_health_state': {}}

def save_ai_memory(memory):
    try:
        with open(AI_MEMORY_FILE, 'w') as f:
            json.dump(memory, f)
    except:
        pass

# Initialize Cache
poly_cache = PolylineCache()
ai_memory = load_ai_memory()

def group_activities_into_sessions(activities, hours_gap=2):
    """Group activities into sessions based on a time window."""
    if not activities:
        return []
        
    # Filter out None values and ensure we have a list of dicts
    activities = [a for a in activities if a is not None]
    if not activities:
        return []
        
    # Sort by time ascending for grouping
    sorted_acts = sorted(activities, key=lambda x: x.get('startTimeLocal', ''))
    
    sessions = []
    current_session = []
    last_end_time = None
    
    for a in sorted_acts:
        start_str = a.get('startTimeLocal', '')
        # Handle duration (some activities might not have it)
        dur = a.get('duration', 0)
        if dur is None: dur = 0
            
        try:
            # Garmin format is usually YYYY-MM-DD HH:MM:SS or ISO with 'T'
            if 'T' in start_str:
                clean_str = start_str.split('.')[0].replace('Z', '')
                start_dt = datetime.fromisoformat(clean_str)
            else:
                start_dt = datetime.strptime(start_str, '%Y-%m-%d %H:%M:%S')
        except:
            start_dt = None
            
        if last_end_time and start_dt and (start_dt - last_end_time).total_seconds() < (hours_gap * 3600):
            current_session.append(a)
        else:
            if current_session:
                sessions.append(current_session)
            current_session = [a]
        
        if start_dt:
            last_end_time = start_dt + timedelta(seconds=dur)
            
    if current_session:
        sessions.append(current_session)
        
    # Return most recent first
    sessions.reverse()
    return sessions

# Global state for background fetch management
fetch_generation = 0
active_fetch_range = None
is_fetching = False
fetch_lock = threading.Lock()

# AI Insights Cache (Persistent & In-Memory)
AI_CACHE_EXPIRY = 21600 # 6 Hours
_cached_ai = GarminPersistence.get_singleton("ai_insights")
ai_insights_cache = _cached_ai if _cached_ai else {
    'data': None,
    'timestamp': None
}

def save_ai_insights_cache(data, timestamp):
    """Persist AI insights cache to storage."""
    global ai_insights_cache
    ai_insights_cache = {'data': data, 'timestamp': timestamp}
    GarminPersistence.save_singleton("ai_insights", ai_insights_cache)

# Heatmap Cache
heatmap_cache = {
    'data': None,
    'timestamp': None,
    'range': None
}
HEATMAP_CACHE_EXPIRY = 120  # 2 minute cache duration (used when all routes loaded)
HEATMAP_CACHE_EXPIRY_SYNCING = 10  # 10 second cache during active syncing

# Activity Heatmap Cache (Persisted)
ACT_HEATMAP_CACHE_EXPIRY = 86400 # 24 Hours
_cached_heatmap = GarminPersistence.get_singleton("activity_heatmap")
activity_heatmap_cache = _cached_heatmap if _cached_heatmap else {
    'data': None,
    'timestamp': None
}

# Background Worker
def server_warmup():
    """Warms up the Garmin client and pre-fills caches on startup."""
    global ai_insights_cache, activity_heatmap_cache
    
    # 1. JITTER & LOCK: Stagger workers so they don't all slam RAM at once
    # Random wait between 2-15 seconds
    time.sleep(random.uniform(2.0, 15.0))
    
    lock_file = os.path.join(GarminPersistence.BASE_DIR, "warmup.lock")
    os.makedirs(GarminPersistence.BASE_DIR, exist_ok=True)
    
    # Check if another worker is already warming up (within last 10 mins)
    if os.path.exists(lock_file):
        try:
            mtime = os.path.getmtime(lock_file)
            if time.time() - mtime < 600: # 10 minute lock
                logger.info("Server Warmup: Another worker is already warming up. Skipping to save RAM.")
                return
        except: pass
            
    # Create/Update lock
    try:
        with open(lock_file, 'w') as f: f.write(str(os.getpid()))
    except: pass

    logger.info("Server Warmup: Starting deep background pre-fetch...")
    try:
        mgr = get_sync_manager()
        now = time.time()
        
        # Proactively refresh last 3 days of core metrics
        logger.info("Server Warmup: Refreshing last 3 days of core metrics...")
        for i in range(4): # 0 (today) to 3 days ago
            d_str = (get_today() - timedelta(days=i)).isoformat()
            mgr.get_metric_for_date('stats', d_str)
            mgr.get_metric_for_date('sleep', d_str)
            mgr.get_metric_for_date('weight', d_str)
            mgr.get_metric_for_date('hr', d_str)
            mgr.get_metric_for_date('stress', d_str)
            mgr.get_metric_for_date('hrv', d_str)
            mgr.get_metric_for_date('intensity_minutes', d_str)
        
        # Pre-fetch activity heatmap (lightweight, but slow to build)
        # Check if disk cache is expired or missing
        is_heatmap_expired = not activity_heatmap_cache['data'] or (now - (activity_heatmap_cache.get('timestamp') or 0) > ACT_HEATMAP_CACHE_EXPIRY)
        
        if is_heatmap_expired:
            logger.info("Server Warmup: Activity heatmap cache empty/expired. Fetching 1 year of metadata...")
            today = get_today()
            start_date = today - timedelta(days=366)
            activities = mgr.client.get_activities_by_date(start_date.isoformat(), today.isoformat()) if mgr.client else []
            
            heatmap = {}
            for activity in activities:
                if not activity: continue
                # Extract date and basic stats without loading full activity details
                start_local = activity.get('startTimeLocal')
                if start_local and len(start_local) >= 10:
                    date_str = start_local[:10]
                    if date_str not in heatmap:
                        heatmap[date_str] = []
                    
                    dist_mi = round(n(activity.get('distance')) / 1609.34, 1)
                    dur_m = round(n(activity.get('duration')) / 60)
                    
                    heatmap[date_str].append({
                        'name': activity.get('activityName', 'Activity'),
                        'type': activity.get('activityType', {}).get('typeKey', 'other'),
                        'dist': dist_mi,
                        'dur': dur_m
                    })
            activity_heatmap_cache = {'data': heatmap, 'timestamp': now}
            GarminPersistence.save_singleton("activity_heatmap", activity_heatmap_cache)
            logger.info("Server Warmup: Activity heatmap persisted to disk.")
        else:
            logger.info(f"Server Warmup: Activity heatmap is fresh ({round((now - activity_heatmap_cache['timestamp']) / 3600, 1)}h old). Skipping.")

        # Trigger AI Insight Generation in background only if no fresh cache exists
        from fitness.routes import generate_insights_logic
        if ai_insights_cache['data'] and ai_insights_cache['timestamp'] and (now - ai_insights_cache['timestamp'] < AI_CACHE_EXPIRY):
            logger.info(f"Server Warmup: AI Insights cache is fresh ({round((now - ai_insights_cache['timestamp']) / 60)}min old). Skipping.")
        elif not ai_insights_cache['data']:
            logger.info("Server Warmup: No cached AI Insights found. Generating in advance...")
            generate_insights_logic()
        else:
            logger.info("Server Warmup: AI Insights cache expired. Regenerating...")
            generate_insights_logic()
            
        logger.info("Server Warmup: Sequence Completed.")
    except Exception as e:
        logger.error(f"Server Warmup Failed: {e}")
    finally:
        # Remove lock file when done
        try:
            if os.path.exists(lock_file): os.remove(lock_file)
        except: pass

# Track repeated polyline fetch failures so broken/deleted activities don't block syncing forever
poly_fail_counts = {}

# Background Worker for polylines (and optional historical activity range backfill)
def background_polyline_fetcher(client, activity_ids, generation_id, missing_act_ranges=None):
    """Backfill any missing historical activity ranges and fetch polylines in background."""
    global is_fetching, heatmap_cache
    
    if not client:
        client = get_garmin_client()
    if not client:
        logger.warning(f"Background fetch gen:{generation_id} aborted: no Garmin client available.")
        if generation_id == fetch_generation:
            is_fetching = False
        return

    activity_ids = list(activity_ids or [])

    # Step 1: If historical activity months are missing from disk, backfill them in 1-year chunks (newest first)
    if missing_act_ranges:
        mgr = get_sync_manager()
        chunks = []
        for rs, re in missing_act_ranges:
            curr_end = re
            while curr_end >= rs:
                curr_start = max(rs, curr_end - timedelta(days=364))
                chunks.append((curr_start, curr_end))
                curr_end = curr_start - timedelta(days=1)

        logger.info(f"Background fetch gen:{generation_id} backfilling {len(chunks)} historical activity chunks...")
        existing_ids = set(activity_ids)
        for cs, ce in chunks:
            if generation_id != fetch_generation:
                logger.info("Historical activity backfill aborted by newer generation.")
                return
            try:
                mgr._sync_activities_range(cs, ce)
                chunk_acts = mgr.get_range('activities', cs, ce, allow_live_sync=False)
                fast_skipped = 0
                for act in chunk_acts:
                    if isinstance(act, dict):
                        aid = act.get('activityId')
                        if aid is not None and not poly_cache.has(aid):
                            if act.get('hasPolyline') is False:
                                poly_cache.set(aid, [])
                                fast_skipped += 1
                            elif aid not in existing_ids:
                                activity_ids.append(aid)
                                existing_ids.add(aid)
                if fast_skipped:
                    poly_cache.save()
                heatmap_cache['timestamp'] = 0
            except Exception as e:
                logger.warning(f"Historical chunk sync failed for {cs}..{ce}: {e}")

    logger.info(f"Background fetch gen:{generation_id} started for {len(activity_ids)} items using parallel threads.")
    count = 0
    
    # Helper to fetch a single item
    def fetch_item(aid):
        # Quick check inside thread (though outer loop handles most)
        if generation_id != fetch_generation:
            return None
        
        last_err = None
        for attempt in range(2):
            try:
                details = client.get_activity_details(aid)
                if not details or not isinstance(details, dict):
                    return (aid, [])
                poly = (details.get('geoPolylineDTO') or {}).get('polyline') or []
                if not poly:
                    return (aid, [])
                
                # Optimize: Convert to compact [[lat, lon]] format, filtering out null/invalid coords
                compact = []
                for p in poly:
                    if isinstance(p, dict) and p.get('lat') is not None and p.get('lon') is not None:
                        try:
                            lat_v = float(p['lat'])
                            lon_v = float(p['lon'])
                            compact.append([lat_v, lon_v])
                        except (ValueError, TypeError):
                            continue
                
                # Downsample for heatmap (200 pts is plenty of resolution for a global map line)
                if len(compact) > 200:
                    step = max(1, len(compact) // 200)
                    compact = compact[::step]
                    
                poly_fail_counts.pop(aid, None)
                return (aid, compact)
            except Exception as e:
                last_err = e
                if attempt == 0:
                    time.sleep(0.4)

        fail_cnt = poly_fail_counts.get(aid, 0) + 1
        poly_fail_counts[aid] = fail_cnt
        err_str = str(last_err)
        # Mark as empty polyline [] if permanent error (404/403/400) or after 2 failed background passes
        if fail_cnt >= 2 or any(code in err_str for code in ('404', '403', '400', 'Not Found')):
            logger.warning(f"Error fetching polyline for {aid} (attempt {fail_cnt}, caching empty route): {last_err}")
            return (aid, [])
        logger.warning(f"Transient error fetching polyline for {aid} (attempt {fail_cnt}): {last_err}")
        return None

    try:
        # Use 6 workers for faster polyline fetching
        with ThreadPoolExecutor(max_workers=6) as executor:
            # Filter IDs that need fetching
            to_fetch = [aid for aid in activity_ids if aid is not None and not poly_cache.has(aid)]
            
            # Submit all
            future_to_aid = {executor.submit(fetch_item, aid): aid for aid in to_fetch}
            
            for future in as_completed(future_to_aid):
                # Check cancellation
                if generation_id != fetch_generation:
                    logger.info("Fetch aborted by newer generation.")
                    executor.shutdown(wait=False, cancel_futures=True)
                    return

                res = future.result()
                if res:
                    aid, poly = res
                    poly_cache.set(aid, poly)
                    count += 1
                    
                    if count % 20 == 0:
                        poly_cache.save()
                        heatmap_cache['timestamp'] = 0
                        logger.info(f"Background fetch gen:{generation_id} progress: {count}")

    finally:
        if generation_id == fetch_generation:
            is_fetching = False
            poly_cache.save()
            heatmap_cache['timestamp'] = 0
            logger.info(f"Background fetch gen:{generation_id} completed. Updated {count} activities.")

