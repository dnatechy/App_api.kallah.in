"""Routes for authenticated POS in-app feedback recordings (Cloudflare R2)."""
from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.feedback import service

blueprint = Blueprint("feedback", __name__)


@blueprint.post("/feedback/upload-url")
@require_authentication
def feedback_upload_url():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_upload_url(g.auth_session, body))


@blueprint.post("/feedback/complete")
@require_authentication
def feedback_complete():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.complete_upload(g.auth_session, body))
