"""Authenticated, disabled-by-default Phase-0 sync transport."""
from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.sync import service

blueprint = Blueprint("sync", __name__)


@blueprint.get("/sync/capabilities")
@require_authentication
def capabilities():
    return success(service.capabilities(g.auth_session))


@blueprint.get("/sync/bootstrap")
@require_authentication
def bootstrap():
    return success(service.bootstrap(
        g.auth_session,
        after_product_id=request.args.get("after_product_id", "0"),
        limit=request.args.get("limit", "50"),
        expected_revision=request.args.get("expected_revision"),
        expected_catalog_snapshot=request.args.get("expected_catalog_snapshot"),
    ))


@blueprint.post("/sync/push")
@require_authentication
def push():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) != {"operations"}:
        raise ApiError(400, "INVALID_JSON", "Expected operations array")
    return success(service.push(g.auth_session, body["operations"]))


@blueprint.get("/sync/pull")
@require_authentication
def pull():
    return success(service.pull(
        g.auth_session, cursor=request.args.get("cursor", "0"),
        limit=request.args.get("limit", "50"),
    ))
