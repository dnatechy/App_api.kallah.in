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
    raise ApiError(410, "USE_DEVICE_ACTIVATION",
                   "Use POST /api/v1/devices/activate for initial setup")


@blueprint.post("/auth/refresh")
def refresh():
    value = _body()
    return success(service.refresh_session(value.get("refresh_token"), value.get("device_id"),
        installation_instance_id=value.get("installation_instance_id"),
        refresh_request_id=value.get("refresh_request_id"),
        installation_proof=value.get("installation_proof"),
        license_proof=value.get("license_proof")))


@blueprint.post("/auth/logout")
@require_authentication
def logout():
    service.sign_out(g.auth_session["session_id"])
    return success({"message": "Session revoked"})
