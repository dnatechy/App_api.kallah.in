"""Authenticated Cloudflare R2 endpoints for offline-first media sync and catalog search."""
from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.media_sync import service

blueprint = Blueprint("media_sync", __name__)


@blueprint.post("/media/upload-url")
@require_authentication
def media_upload_url():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_upload_url(g.auth_session, body))


@blueprint.post("/media/manifest")
@require_authentication
def media_manifest_upsert():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.upsert_manifest(g.auth_session, body))


@blueprint.get("/media/manifest")
@require_authentication
def media_manifest_get():
    raw_since = (request.args.get("since_ms") or "0").strip()
    try:
        since_ms = max(0, int(raw_since))
    except ValueError:
        since_ms = 0
    return success(service.get_manifest(
        g.auth_session, since_ms=since_ms,
        include_receipt_fonts=request.args.get("include_receipt_fonts") == "1",
    ))


@blueprint.post("/media/download-url")
@require_authentication
def media_download_url():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_download_url(g.auth_session, body))


@blueprint.get("/media/catalog/search")
@require_authentication
def media_catalog_search():
    kind = request.args.get("kind") or "product"
    query = request.args.get("q") or ""
    raw_limit = (request.args.get("limit") or "24").strip()
    try:
        limit = int(raw_limit)
    except ValueError:
        limit = 24
    return success(service.search_catalog(kind=kind, query=query, limit=limit))
