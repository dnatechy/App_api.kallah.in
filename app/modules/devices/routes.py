"""Verified one-time activation and authenticated daily license check."""
from flask import Blueprint, g, request
from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.devices import service

blueprint = Blueprint("devices", __name__)


@blueprint.post("/devices/activate")
def activate():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.activate(body))


@blueprint.post("/devices/activation-check")
def activation_check():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.activate(body, check_only=True))


@blueprint.get("/devices/status")
@require_authentication
def status():
    return success(service.get_status(g.auth_session))
