# Step 2 Plan: Modularize `app.py` into a `fitness/` Blueprint

## Context (What Was Done in Step 1)
- Renamed repo, local folder, and Oracle VM directory from `MyGarminDash` → `MyCommandCenter` (`/home/ubuntu/MyCommandCenter`).
- Switched systemd service from `garmin.service` → `commandcenter.service` (Gunicorn on `0.0.0.0:5000`, proxied by Nginx at `mydashboardmallabar.duckdns.org`).
- Moved shared runtime files (`update.log`, `weather_cache.json`) out of `garmin_cache/` into `data/`.

## Goal of Step 2
Extract the Fitness / Garmin / Nutrition / Companion logic out of `app.py` (~7,670 lines, 68 routes) into a clean top-level `fitness/` Flask Blueprint—matching `newspaper/` and `tasks/`—while keeping **all existing URL paths unchanged** so frontend JS and PWA routes continue working without breaking changes.

## Target Structure
```text
MyCommandCenter/
├── app.py                  # Slim core shell: Flask setup, auth, /, /api/home_summary, /api/settings, /api/*_update, blueprint registration
├── core/                   # (Optional) shared helpers: auth decorator, load_json/save_json, Gemini helper, date/timezone helpers
├── fitness/                # New Flask Blueprint
│   ├── __init__.py
│   ├── routes.py           # /fitness, /api/dashboard_bootstrap, /api/stats, /api/activity/*, /api/nutrition/*, /api/companion/*, /api/personal_bests, etc.
│   ├── garmin_client.py    # GarminPersistence, Garmin sync, polyline/weather/PB fetchers
│   ├── companion.py        # Moved from root companion.py
│   └── pb_parser.py        # Moved from root pb_parser.py
├── newspaper/              # Existing Blueprint
└── tasks/                  # Existing Blueprint
```

## Route Ownership Split (`app.py` → `fitness/`)
- **Keep in `app.py` (Core Command Center)**:
  - `/login`, `/logout`, `/` (Home Hub), `/api/home_summary`
  - `/api/settings` (global settings), `/api/warmup`
  - `/api/check_update`, `/api/perform_update`, `/api/update_log`
- **Move to `fitness/` Blueprint**:
  - `/fitness`
  - Garmin sync & stats: `/api/cache/refresh`, `/api/sync_status`, `/api/trigger_sync`, `/api/stats`, `/api/goals`, `/api/goals_config`, `/api/longterm_stats`, `/api/ytd_mileage_comparison`, `/api/dashboard_bootstrap`
  - Health & history: `/api/steps_history`, `/api/hr_history`, `/api/stress_history`, `/api/sleep_history`, `/api/calorie_history`, `/api/weight_history`, `/api/hydration`, `/api/hydration/log`, `/api/hrv`, `/api/hydration_history`, `/api/intensity_minutes_history`, `/api/add_weight`
  - Activities, analytics & PBs: `/api/activity/<id>`, `/api/analytics/compare`, `/api/analytics/explore`, `/api/activity_heatmap`, `/api/calendar_activities`, `/api/heatmap_data`, `/api/personal_bests`, `/api/exclude_activity`, `/api/trigger_pb_sync`, `/api/pb_sync_status`, `/api/settings/muscle_mapping`
  - AI & Companion: `/api/ai_insights`, `/api/companion`, `/api/companion/settings`, `/api/companion/chat`
  - Nutrition: all `/api/nutrition/*` and `/api/food/*` routes

## Recommended Incremental Execution Order
1. **Shared helpers**: Extract `load_json`, `save_json`, `login_required`, `get_today`, `generate_gemini_content`, and shared config/paths into a small shared module (or `core/`) so `app.py` and `fitness/` don't circular-import each other (same pattern `newspaper/routes.py` and `tasks/routes.py` already use).
2. **Create `fitness/` Blueprint**: Register it in `app.py` with no URL prefix (`url_prefix=""`) so every `/fitness` and `/api/...` route keeps its exact URL.
3. **Move in 3 small, testable commits**:
   - Commit A: `companion.py` + `pb_parser.py` + Garmin persistence/sync helpers into `fitness/`.
   - Commit B: Nutrition + Companion + AI routes into `fitness/routes.py`.
   - Commit C: Remaining fitness/health/activity/analytics/PB routes into `fitness/routes.py`.
4. **Verify after each commit**:
   - `python -m py_compile` on all modified files.
   - Smoke-test Flask app boot and key endpoints (`/`, `/fitness`, `/api/dashboard_bootstrap`, `/newspaper`, `/tasks`) before pushing and pulling on the Oracle VM.
