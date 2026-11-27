"""Authenticated Cloudflare R2 presigned endpoints for branch Voice Models."""
from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.voice_models import service

blueprint = Blueprint("voice_models", __name__)


@blueprint.post("/voice-models/upload-url")
@require_authentication
def upload_url():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_upload_url(g.auth_session, body))


@blueprint.get("/voice-models/latest")
@require_authentication
def latest_model():
    return success(service.get_latest_model_url(g.auth_session))
