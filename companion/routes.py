import logging

from flask import jsonify, request

from core import login_required

from . import companion_bp, engine

logger = logging.getLogger(__name__)


@companion_bp.route("/api/companion", methods=["GET"])
@login_required
def get_companion_api():
    """Return Suite Companion mood, fitness/nutrition/task bars, and AI nudges."""
    try:
        refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes")
        seed = request.args.get("seed") or None
        page = request.args.get("page") or ""
        return jsonify(engine.get_companion_state(force_refresh=refresh, seed=seed, page_context=page))
    except Exception as e:
        logger.error(f"Error building companion state: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/settings", methods=["PUT"])
@login_required
def update_companion_settings_api():
    """Update Suite Companion animal, name, personality, and preferences."""
    try:
        payload = request.get_json(silent=True) or {}
        seed = payload.get("seed") or request.args.get("seed") or None
        page = payload.get("page") or request.args.get("page") or ""
        engine.save_companion_settings(payload)
        return jsonify(engine.get_companion_state(seed=seed, page_context=page))
    except Exception as e:
        logger.error(f"Error updating companion settings: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/chat", methods=["POST"])
@login_required
def chat_companion_api():
    """Interactive AI chat with the Suite Companion using full live suite context."""
    try:
        payload = request.get_json(silent=True) or {}
        message = payload.get("message", "")
        history = payload.get("history") or []
        seed = payload.get("seed") or None
        page = payload.get("page") or ""
        return jsonify(engine.chat_with_companion(message, history=history, seed=seed, page_context=page))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"Error chatting with companion: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/memory", methods=["GET", "POST"])
@login_required
def companion_memory_api():
    """Read or add persistent companion memory notes."""
    try:
        if request.method == "POST":
            payload = request.get_json(silent=True) or {}
            entry = engine.add_companion_memory(payload.get("text"))
            if not entry:
                return jsonify({"error": "Memory text must be at least 3 characters"}), 400
            return jsonify({"memory": entry, "memories": engine.load_companion_memories()}), 201
        return jsonify({"memories": engine.load_companion_memories()})
    except Exception as e:
        logger.error(f"Error managing companion memory: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/memory/<mem_id>", methods=["DELETE"])
@login_required
def delete_companion_memory_api(mem_id):
    """Delete a saved companion memory note."""
    try:
        memories = engine.delete_companion_memory(mem_id)
        return jsonify({"memories": memories})
    except Exception as e:
        logger.error(f"Error deleting companion memory: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/quick_water", methods=["POST"])
@login_required
def companion_quick_water_api():
    """Log quick hydration ounces directly from the companion widget."""
    try:
        payload = request.get_json(silent=True) or {}
        ounces = payload.get("ounces", 16)
        seed = payload.get("seed") or None
        page = payload.get("page") or ""
        water = engine.log_quick_water(ounces)
        return jsonify({
            "water": water,
            "companion": engine.get_companion_state(seed=seed, page_context=page),
        })
    except Exception as e:
        logger.error(f"Error logging quick water: {e}")
        return jsonify({"error": str(e)}), 500
