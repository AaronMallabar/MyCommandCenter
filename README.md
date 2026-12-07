# MyCommandCenter

Personal Command Center built with Flask, integrating Fitness & Health (Garmin Connect), Tasks & Habits, and The Daily Dispatch (Newspaper).

## Architecture Overview

```mermaid
flowchart TB
    User["Browser / PWA"] -->|HTTPS :443| Nginx["Nginx Reverse Proxy\n(mydashboardmallabar.duckdns.org)"]
    Nginx -->|HTTP :5000| Gunicorn["Gunicorn (commandcenter.service)\napp:app"]

    subgraph Flask["Flask Application"]
        App["app.py\nAuth, Home Hub, Settings, Warmup & Updates"]
        Core["core/\nShared Helpers (login_required, JSON, Gemini, timezone)"]
        Comp["companion/ Blueprint\nShared AI Companion (routes.py, engine.py)"]
        Fitness["fitness/ Blueprint\nFitness, Garmin Sync, Nutrition & PBs\n(routes.py, garmin_client.py, pb_parser.py)"]
        News["newspaper/ Blueprint\nDaily Dispatch\n(routes.py, engine.py, storage.py)"]
        Tasks["tasks/ Blueprint\nTasks & Habits\n(routes.py, engine.py, storage.py)"]
    end

    Gunicorn --> App
    App --> Core
    App --> Comp
    App --> Fitness
    App --> News
    App --> Tasks
    Comp --> Core
    Fitness --> Core
    News --> Core
    Tasks --> Core

    subgraph Storage["Local Storage & Caches"]
        GarminCache["garmin_cache/\nGarmin metrics, newspaper/, tasks/ & companion_*"]
        DataDir["data/\nupdate.log & weather_cache.json"]
        RootJson["food_logs.json, custom_foods.json,\nsettings.json & muscle_mapping.json"]
    end

    App --> DataDir
    Comp --> GarminCache
    Comp --> RootJson
    Fitness --> GarminCache
    Fitness --> DataDir
    Fitness --> RootJson
    News --> GarminCache
    Tasks --> GarminCache

    subgraph External["External APIs"]
        GarminAPI["Garmin Connect"]
        Gemini["Google Gemini API"]
        OpenMeteo["Open-Meteo & Nominatim"]
        WebFeeds["RSS Feeds, Wikipedia & Comics"]
    end

    Fitness --> GarminAPI
    Fitness --> Gemini
    Fitness --> OpenMeteo
    Comp --> Gemini
    News --> Gemini
    News --> OpenMeteo
    News --> WebFeeds
    Tasks --> Gemini
    Tasks --> OpenMeteo
```

## Folder Structure

```text
MyCommandCenter/
├── app.py                     # Slim Flask entrypoint: auth, home hub, settings, warmup, updates, & blueprint registration
├── muscle_mapping.json        # Muscle group mapping data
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
│   └── pb_parser.py           # Personal bests parser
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
