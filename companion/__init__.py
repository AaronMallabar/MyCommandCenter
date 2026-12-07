from flask import Blueprint

companion_bp = Blueprint(
    "companion",
    __name__,
    url_prefix="",
)

from . import routes  # noqa: E402, F401
