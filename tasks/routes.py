import logging
import os
import threading
import time
from flask import jsonify, render_template, request

from core import login_required
from . import engine, storage, tasks_bp

logger = logging.getLogger(__name__)


@tasks_bp.route("/")
@login_required
def index():
    return render_template("tasks/index.html")


def _maybe_trigger_garmin_sync():
    """Kick off a non-blocking Garmin background sync if cache is stale and credentials are configured."""
    try:
        if not os.getenv("GARMIN_EMAIL") or not os.getenv("GARMIN_PASSWORD"):
            return False
        from fitness import garmin_client as gc
        if gc.GarminSyncManager.is_dashboard_syncing():
            return True
        last_sync_info = gc.GarminPersistence.get_last_sync_info()
        last_ts = last_sync_info.get("timestamp", 0) or 0
        if time.time() - last_ts <= 120:
            return False

        def _bg():
            try:
                mgr = gc.get_sync_manager()
                if mgr and mgr.client is not None:
                    mgr.trigger_dashboard_sync()
            except Exception as exc:
                logger.debug(f"Tasks Garmin background sync skipped: {exc}")

        threading.Thread(target=_bg, daemon=True).start()
        return True
    except Exception as exc:
        logger.debug(f"Tasks Garmin sync check skipped: {exc}")
        return False


@tasks_bp.route("/api/state", methods=["GET"])
@login_required
def api_state():
    date_param = request.args.get("date")
    garmin_syncing = _maybe_trigger_garmin_sync() if not date_param else False
    try:
        state = engine.get_full_state(target_date=date_param)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    state["garmin_syncing"] = garmin_syncing
    return jsonify(state)


@tasks_bp.route("/api/tasks", methods=["POST"])
@login_required
def api_create_task():
    payload = request.get_json(silent=True) or {}
    try:
        task = engine.create_task(payload)
        return jsonify({"task": task, "state": engine.get_full_state()}), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"Error creating task: {e}")
        return jsonify({"error": "Failed to create task"}), 500


@tasks_bp.route("/api/tasks/reorder", methods=["POST"])
@login_required
def api_reorder_tasks():
    payload = request.get_json(silent=True) or {}
    ordered_ids = payload.get("ordered_ids")
    if ordered_ids is None:
        ordered_ids = []
    status_overrides = payload.get("status_overrides") or {}
    project_overrides = payload.get("project_overrides") or {}
    time_of_day_overrides = payload.get("time_of_day_overrides") or {}
    try:
        updated = engine.reorder_tasks(
            ordered_ids,
            status_overrides=status_overrides,
            project_overrides=project_overrides,
            time_of_day_overrides=time_of_day_overrides,
        )
        return jsonify({"updated": updated, "state": engine.get_full_state()})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"Error reordering tasks: {e}")
        return jsonify({"error": "Failed to reorder tasks"}), 500


@tasks_bp.route("/api/tasks/<task_id>", methods=["PUT"])
@login_required
def api_update_task(task_id):
    payload = request.get_json(silent=True) or {}
    try:
        updated = engine.update_task(task_id, payload)
        if not updated:
            return jsonify({"error": "Task not found"}), 404
        return jsonify({"task": updated, "state": engine.get_full_state()})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"Error updating task {task_id}: {e}")
        return jsonify({"error": "Failed to update task"}), 500


@tasks_bp.route("/api/tasks/<task_id>", methods=["DELETE"])
@login_required
def api_delete_task(task_id):
    ok = engine.delete_task(task_id)
    if not ok:
        return jsonify({"error": "Task not found"}), 404
    return jsonify({"deleted": True, "state": engine.get_full_state()})


@tasks_bp.route("/api/tasks/<task_id>/complete", methods=["POST"])
@login_required
def api_complete_task(task_id):
    payload = request.get_json(silent=True) or {}
    try:
        delta = int(payload.get("delta", 1))
    except (TypeError, ValueError):
        delta = 1
    target_date = payload.get("date")
    try:
        res = engine.toggle_completion(task_id, delta=delta, target_date=target_date)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not res:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(res)


@tasks_bp.route("/api/tasks/<task_id>/dismiss", methods=["POST"])
@login_required
def api_dismiss_task(task_id):
    payload = request.get_json(silent=True) or {}
    undo = bool(payload.get("undo", False))
    target_date = payload.get("date")
    try:
        res = engine.dismiss_task_today(task_id, undo=undo, target_date=target_date)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not res:
        return jsonify({"error": "Task not found"}), 404
    return jsonify(res)


@tasks_bp.route("/api/tasks/<task_id>/subtasks/<subtask_id>/toggle", methods=["POST"])
@login_required
def api_toggle_subtask(task_id, subtask_id):
    task = engine.toggle_subtask(task_id, subtask_id)
    if not task:
        return jsonify({"error": "Task or subtask not found"}), 404
    return jsonify({"task": task, "state": engine.get_full_state()})


@tasks_bp.route("/api/tasks/<task_id>/push", methods=["POST"])
@login_required
def api_push_task(task_id):
    payload = request.get_json(silent=True) or {}
    target = str(payload.get("target") or "").strip()
    if not target:
        return jsonify({"error": "Missing push target"}), 400
    try:
        task = engine.push_task(task_id, target)
        if not task:
            return jsonify({"error": "Task not found"}), 404
        return jsonify({"task": task, "state": engine.get_full_state()})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@tasks_bp.route("/api/projects", methods=["POST"])
@login_required
def api_create_project():
    payload = request.get_json(silent=True) or {}
    try:
        proj = engine.create_project(payload)
        return jsonify({"project": proj, "state": engine.get_full_state()}), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@tasks_bp.route("/api/projects/<project_id>", methods=["PUT"])
@login_required
def api_update_project(project_id):
    payload = request.get_json(silent=True) or {}
    proj = engine.update_project(project_id, payload)
    if not proj:
        return jsonify({"error": "Project not found"}), 404
    return jsonify({"project": proj, "state": engine.get_full_state()})


@tasks_bp.route("/api/projects/<project_id>", methods=["DELETE"])
@login_required
def api_delete_project(project_id):
    ok = engine.delete_project(project_id)
    if not ok:
        return jsonify({"error": "Project not found"}), 404
    return jsonify({"deleted": True, "state": engine.get_full_state()})


@tasks_bp.route("/api/stats", methods=["GET"])
@login_required
def api_stats():
    return jsonify(engine.compute_stats())


@tasks_bp.route("/api/weekend-planner", methods=["GET"])
@login_required
def api_weekend_planner():
    return jsonify(engine.get_weekend_planner_data())


@tasks_bp.route("/api/weekend-planner/apply", methods=["POST"])
@login_required
def api_weekend_planner_apply():
    payload = request.get_json(silent=True) or {}
    assignments = payload.get("assignments") or {}
    if not isinstance(assignments, dict):
        return jsonify({"error": "assignments must be an object"}), 400
    updated = engine.apply_weekend_plan(
        assignments,
        sat_hours=payload.get("sat_hours"),
        sun_hours=payload.get("sun_hours"),
    )
    return jsonify({"updated": updated, "state": engine.get_full_state()})


@tasks_bp.route("/api/week-planner/apply", methods=["POST"])
@login_required
def api_week_planner_apply():
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list"}), 400
    updated = engine.apply_week_plan(items)
    return jsonify({"updated": updated, "state": engine.get_full_state()})


@tasks_bp.route("/api/week-review", methods=["GET"])
@login_required
def api_week_review():
    return jsonify(engine.get_week_review_data())


@tasks_bp.route("/api/ai/suggest-task", methods=["POST"])
@login_required
def api_ai_suggest_task():
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "").strip()
    section_hint = str(payload.get("section") or "").strip()
    notes = str(payload.get("notes") or "").strip()
    if not title:
        return jsonify({"error": "Enter a task title first"}), 400
    try:
        suggestion = engine.ai_suggest_task(title, section_hint, notes)
        return jsonify(suggestion)
    except Exception as e:
        logger.error(f"AI task suggestion error: {e}")
        return jsonify({"error": str(e)}), 500


@tasks_bp.route("/api/ai/suggest-weekend", methods=["POST"])
@login_required
def api_ai_suggest_weekend():
    return jsonify(engine.ai_suggest_weekend_plan())


@tasks_bp.route("/api/ai/suggest-week", methods=["POST"])
@login_required
def api_ai_suggest_week():
    return jsonify(engine.ai_suggest_week_plan())


@tasks_bp.route("/api/settings", methods=["PUT"])
@login_required
def api_update_settings():
    payload = request.get_json(silent=True) or {}
    saved = storage.save_settings(payload)
    return jsonify({"settings": saved, "state": engine.get_full_state()})


@tasks_bp.route("/api/seed-samples", methods=["POST"])
@login_required
def api_seed_samples():
    added = engine.seed_starter_tasks()
    return jsonify({"added": added, "state": engine.get_full_state()})


@tasks_bp.route("/api/backup", methods=["GET"])
@login_required
def api_backup():
    return jsonify(storage.export_backup())
