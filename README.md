# MyCommandCenter

Personal Command Center built with Flask, integrating Fitness & Health (Garmin Connect), Tasks & Habits, and The Daily Dispatch (Newspaper).

## Architecture Overview

```mermaid
flowchart TB
    User["Browser / PWA"] -->|HTTPS :443| Nginx["Nginx Reverse Proxy\n(mydashboardmallabar.duckdns.org)"]
    Nginx -->|HTTP :5000| Gunicorn["Gunicorn (commandcenter.service)\napp:app"]
    Gunicorn --> App

    subgraph AppLayer["Core Shell"]
        App["app.py\nAuth, Home Hub, Settings, Warmup & Updates"]
        Core["core/\nShared Helpers (login_required, JSON, Gemini, EST)"]
        App --> Core
    end

    subgraph Blueprints["Flask Blueprints"]
        direction LR
        Comp["companion/\nShared AI Companion\n(routes.py, engine.py)"]
        Fitness["fitness/\nGarmin, Health, Nutrition & PBs\n(routes.py, garmin_client.py, pb_parser.py)"]
        News["newspaper/\nDaily Dispatch\n(routes.py, engine.py, storage.py)"]
        Tasks["tasks/\nTasks & Habits\n(routes.py, engine.py, storage.py)"]
    end

    Core --> Blueprints

    Storage["Local Storage & Caches\ngarmin_cache/ (metrics, newspaper/, tasks/, companion_*)\ndata/ (update.log, weather_cache.json) · food_logs.json · settings.json"]
    External["External APIs\nGarmin Connect · Google Gemini · Open-Meteo & Nominatim · RSS / Wikipedia / Comics"]

    Blueprints --> Storage
    Blueprints --> External
```

## Folder Structure

```text
MyCommandCenter/
├── app.py                     # Slim Flask entrypoint: auth, home hub, settings, warmup, updates, & blueprint registration
│
├── core/                      # Shared core helpers (avoids circular imports across blueprints)
│   └── __init__.py            # login_required, load_json/save_json, Gemini helper, settings, EST/get_today
│
├── companion/                 # Shared Suite AI Companion (Flask Blueprint, url_prefix="")
│   ├── __init__.py            # companion_bp blueprint definition
│   ├── routes.py              # /api/companion, /api/companion/settings, /api/companion/chat
│   └── engine.py              # Cross-suite companion mood, context aggregation, & AI chat
│
├── fitness/                   # Fitness, Health, Nutrition & PBs module (Flask Blueprint, url_prefix="")
│   ├── __init__.py            # fitness_bp blueprint definition
│   ├── routes.py              # Fitness dashboard, Garmin stats/history, analytics, nutrition, & PB routes
│   ├── garmin_client.py       # GarminPersistence, GarminSyncManager, PolylineCache, warmup & background fetchers
│   ├── pb_parser.py           # Personal bests parser
│   └── muscle_mapping.json    # Muscle group mapping data
│
├── newspaper/                 # Daily Dispatch module (Flask Blueprint, url_prefix="/newspaper")
│   ├── __init__.py            # newspaper_bp blueprint definition
│   ├── routes.py              # Newspaper page & API routes
│   ├── engine.py              # RSS, Wikipedia, comics, weather, & Gemini editorial synthesis
│   ├── storage.py             # Persistence helpers (garmin_cache/newspaper/)
│   ├── static/                # Module JS & CSS
│   └── templates/             # Module HTML templates
│
├── tasks/                     # Tasks & Habits module (Flask Blueprint, url_prefix="/tasks")
│   ├── __init__.py            # tasks_bp blueprint definition
│   ├── routes.py              # Tasks, habits, & planner routes
│   ├── engine.py              # Task/habit engine, Garmin auto-completion, & weekend weather
│   ├── storage.py             # Persistence helpers (garmin_cache/tasks/)
│   ├── static/                # Module JS & CSS
│   └── templates/             # Module HTML templates
│
├── templates/                 # Core HTML templates (home.html, index.html, login.html, etc.)
├── static/                    # Core static assets, PWA manifest.json, sw.js, & JS modules
│   └── js/                    # Dashboard, API, charts, map, health, companion, etc.
│
├── data/                      # Runtime app logs & shared caches (gitignored: update.log, weather_cache.json)
├── garmin_cache/              # Garmin-specific cached metrics & activity_details/ (gitignored)
├── garmin_tokens_test/        # Garmin token test fixtures
│
├── Scripts/                   # Deployment & update scripts
│   ├── updateApp.sh           # Oracle VM auto-update script (restarts commandcenter.service)
│   ├── updateApp.ps1          # Windows update script
│   └── setup_oracle.sh        # Initial Oracle VM provisioning script
│
├── commandcenter.service      # Systemd unit template
├── gunicorn.conf.py           # Gunicorn configuration
├── nginx.conf                 # Nginx configuration template
├── Procfile                   # Process file
├── requirements.txt           # Python dependencies
├── .env.example               # Example environment variables
└── PI_SETUP.md                # Raspberry Pi Garmin token sync guide
```

## Server Deployment (Oracle VM)

- **App Directory**: `/home/ubuntu/MyCommandCenter`
- **Service**: `commandcenter.service` (Gunicorn on `0.0.0.0:5000`, proxied by Nginx)
- **Logs & Status**:
  ```bash
  sudo systemctl status commandcenter.service
  sudo journalctl -u commandcenter.service -n 100 --no-pager
  ```
- **Manual Update**:
  ```bash
  cd /home/ubuntu/MyCommandCenter && git pull && sudo systemctl restart commandcenter.service
  ```
