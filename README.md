# MyCommandCenter

Personal Command Center built with Flask, integrating Fitness & Health (Garmin Connect), Tasks & Habits, and The Daily Dispatch (Newspaper).

## Architecture Overview

```mermaid
flowchart TB
    User["Browser / PWA"] -->|HTTPS :443| Nginx["Nginx Reverse Proxy\n(mydashboardmallabar.duckdns.org)"]
    Nginx -->|HTTP :5000| Gunicorn["Gunicorn (commandcenter.service)\napp:app"]

    subgraph Flask["Flask Application"]
        App["app.py\nAuth, Home Hub, Settings, Warmup & Updates"]
        Core["core/\nShared Helpers (auth, JSON, Gemini, timezone)"]
        Fitness["fitness/ Blueprint\nFitness, Garmin Sync, Nutrition, Companion & PBs"]
        News["newspaper/ Blueprint\nDaily Dispatch (12 routes)"]
        Tasks["tasks/ Blueprint\nTasks & Habits (24 routes)"]
    end

    Gunicorn --> App
    App --> Core
    App --> Fitness
    App --> News
    App --> Tasks
    Fitness --> Core

    subgraph Storage["Local Storage & Caches"]
        GarminCache["garmin_cache/\nGarmin metrics & activity_details/"]
        DataDir["data/\nupdate.log & weather_cache.json"]
    end

    App --> DataDir
    Fitness --> GarminCache
    Fitness --> DataDir
    Fitness -->|Sync| GarminAPI["Garmin Connect"]
    Fitness -->|AI| Gemini["Google Gemini API"]
    Fitness -->|Weather| OpenMeteo["Open-Meteo API"]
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
├── fitness/                   # Fitness, Health, Nutrition & Companion module (Flask Blueprint, url_prefix="")
│   ├── __init__.py            # fitness_bp blueprint definition
│   ├── routes.py              # Fitness dashboard, Garmin stats/history, analytics, nutrition, companion & PB routes
│   ├── garmin_client.py       # GarminPersistence, GarminSyncManager, PolylineCache, warmup & background fetchers
│   ├── companion.py           # AI Companion logic
│   └── pb_parser.py           # Personal bests parser
│
├── newspaper/                 # Daily Dispatch module (Flask Blueprint)
│   ├── routes.py              # 12 newspaper routes
│   ├── engine.py              # Content & Wikipedia/news fetching
│   ├── storage.py             # Persistence helpers
│   ├── static/                # Module JS & CSS
│   └── templates/             # Module HTML templates
│
├── tasks/                     # Tasks & Habits module (Flask Blueprint)
│   ├── routes.py              # 24 task/habit routes
│   ├── engine.py              # Task & weather engine
│   ├── storage.py             # Persistence helpers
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
