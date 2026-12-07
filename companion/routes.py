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
        return jsonify(engine.get_companion_state(force_refresh=refresh))
    except Exception as e:
        logger.error(f"Error building companion state: {e}")
        return jsonify({"error": str(e)}), 500


@companion_bp.route("/api/companion/settings", methods=["PUT"])
@login_required
def update_companion_settings_api():
    """Update Suite Companion animal, name, personality, and preferences."""
    try:
        payload = request.get_json(silent=True) or {}
        engine.save_companion_settings(payload)
        return jsonify(engine.get_companion_state())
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
        return jsonify(engine.chat_with_companion(message, history=history))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logger.error(f"Error chatting with companion: {e}")
        return jsonify({"error": str(e)}), 500
