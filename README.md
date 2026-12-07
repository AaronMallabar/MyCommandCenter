# MyCommandCenter

Personal Command Center built with Flask, integrating Fitness & Health (Garmin Connect), Tasks & Habits, and The Daily Dispatch (Newspaper).

## Architecture Overview

```mermaid
%%{init: {'flowchart': {'nodeSpacing': 35, 'rankSpacing': 50, 'curve': 'stepAfter'}}}%%
flowchart TB
    User["Browser / PWA"] -->|HTTPS :443| Nginx["Nginx\n(mydashboardmallabar.duckdns.org)"]
    Nginx -->|HTTP :5000| Gunicorn["Gunicorn\ncommandcenter.service"]
    Gunicorn --> App["app.py\nAuth · Home Hub · Settings · Updates"]
    App --> Core["core/\nlogin_required · JSON · Gemini · EST"]

    Core --> Comp
    Core --> Fitness
    Core --> Tasks
    Core --> News

    subgraph PillarComp[" "]
        direction TB
        Comp["companion/\nShared AI Companion"] --> CompExt["External: Google Gemini API"]
        Comp --> CompStore["Storage: data/companion/"]
        CompExt ~~~ CompStore
    end

    subgraph PillarFit[" "]
        direction TB
        Fitness["fitness/\nGarmin · Health · Nutrition · PBs"] --> FitExt["External: Garmin Connect\nGoogle Gemini · Open-Meteo"]
        Fitness --> FitStore["Storage: data/garmin/\ndata/food_logs.json · data/custom_foods.json"]
        FitExt ~~~ FitStore
    end

    subgraph PillarTasks[" "]
        direction TB
        Tasks["tasks/\nTasks & Habits"] --> TaskExt["External: Google Gemini\nOpen-Meteo"]
        Tasks --> TaskStore["Storage: data/tasks/\n(reads data/garmin/)"]
        TaskExt ~~~ TaskStore
    end

    subgraph PillarNews[" "]
        direction TB
        News["newspaper/\nDaily Dispatch"] --> NewsExt["External: RSS · Wikipedia · Comics\nOpen-Meteo & Nominatim · Gemini"]
        News --> NewsStore["Storage: data/newspaper/"]
        NewsExt ~~~ NewsStore
    end

    style PillarComp fill:none,stroke:none
    style PillarFit fill:none,stroke:none
    style PillarTasks fill:none,stroke:none
    style PillarNews fill:none,stroke:none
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
│   ├── storage.py             # Persistence helpers (data/newspaper/)
│   ├── static/                # Module JS & CSS
│   └── templates/             # Module HTML templates
│
├── tasks/                     # Tasks & Habits module (Flask Blueprint, url_prefix="/tasks")
│   ├── __init__.py            # tasks_bp blueprint definition
│   ├── routes.py              # Tasks, habits, & planner routes
│   ├── engine.py              # Task/habit engine, Garmin auto-completion, & weekend weather
│   ├── storage.py             # Persistence helpers (data/tasks/)
│   ├── static/                # Module JS & CSS
│   └── templates/             # Module HTML templates
│
├── templates/                 # Core HTML templates (home.html, index.html, login.html, etc.)
├── static/                    # Core static assets, PWA manifest.json, sw.js, & JS modules
│   └── js/                    # Dashboard, API, charts, map, health, companion, etc.
│
├── data/                      # Unified local data & caches (gitignored: garmin/, newspaper/, tasks/, companion/, settings, logs)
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
└── .env.example               # Example environment variables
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
