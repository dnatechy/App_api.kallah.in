"""Narrow login test and token lifecycle; no sales/media/sync operations."""
from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.auth import service

blueprint = Blueprint("auth", __name__)


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return data


@blueprint.post("/auth/login")
def login():
    value = _body()
    # Database login is email-based; the UI may label it "Username (email)".
    return success(service.sign_in(value.get("email"), value.get("password"),
                                   value.get("device_id")))


@blueprint.post("/auth/refresh")
def refresh():
    value = _body()
    return success(service.refresh_session(value.get("refresh_token"),
                                           value.get("device_id")))


@blueprint.post("/auth/logout")
@require_authentication
def logout():
    service.sign_out(g.auth_session["session_id"])
    return success({"message": "Session revoked"})
