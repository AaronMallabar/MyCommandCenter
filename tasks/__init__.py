from flask import Blueprint

tasks_bp = Blueprint(
    "tasks",
    __name__,
    url_prefix="/tasks",
    template_folder="templates",
    static_folder="static",
)

from . import routes  # noqa: E402, F401
