"""Authenticated, disabled-by-default Phase-0 sync transport."""
from flask import Blueprint, g, request, make_response

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.sync import service

blueprint = Blueprint("sync", __name__)


@blueprint.get('/sync/operational/policy')
@require_authentication
def operational_effective_policy():
    from . import operational
    from app.modules.business_counter.routes import query
    query()
    response = make_response(success(operational.lease(g.auth_session, full_policy=True)))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/policy-v2')
@require_authentication
def operational_effective_policy_v2():
    from . import operational
    from app.modules.business_counter.routes import query
    query()
    response = make_response(success(
        operational.lease(g.auth_session, full_policy=True, long_offline=True)
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/lease')
@require_authentication
def operational_read_lease():
    from . import operational
    from app.modules.business_counter.routes import query
    query()
    response = make_response(success(operational.lease(g.auth_session)))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/dashboard/<kind>')
@require_authentication
def operational_dashboard_sources(kind):
    from . import dashboard_sources
    from app.modules.business_counter.routes import query
    response = make_response(success(dashboard_sources.read(g.auth_session, kind, **query('policy_revision'))))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/sales/changes')
@require_authentication
def operational_sales_changes():
    from . import sales_changes
    from app.modules.business_counter.routes import query
    response = make_response(success(sales_changes.read(
        g.auth_session, **query('cursor', 'limit', 'policy_revision'))))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/customers/<mode>')
@require_authentication
def operational_customers(mode):
    from . import operational
    from app.modules.business_counter.routes import query
    if mode not in ('bootstrap', 'pull'):
        raise ApiError(404, 'SYNC_DOMAIN_UNSUPPORTED', 'Unsupported synchronization mode')
    keys = ('after_id', 'limit', 'expected_snapshot', 'expected_cursor', 'policy_revision') if mode == 'bootstrap' else ('cursor', 'limit', 'policy_revision')
    response = make_response(success(operational.read(g.auth_session, mode, **query(*keys))))
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.get('/sync/operational/entities/<domain>')
@require_authentication
def operational_entity_sources(domain):
    from . import module_sources
    from app.modules.business_counter.routes import query
    response = make_response(success(module_sources.read(g.auth_session, domain, **query(
        'policy_revision', 'after_id', 'limit', 'expected_snapshot', 'expected_cursor'))))
    response.headers['Cache-Control'] = 'no-store'
    return response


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


@blueprint.get("/sync/v2/capabilities")
@require_authentication
def v2_capabilities():
    response = make_response(success(service.v2_capabilities(g.auth_session)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.post("/sync/v2/commands")
@require_authentication
def v2_commands():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    response = make_response(success(service.v2_commands(g.auth_session, body)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.post("/sync/v2/record-check")
@require_authentication
def v2_record_check():
    import json

    raw = request.stream.read(768 * 1024 + 1)
    if len(raw) > 768 * 1024:
        raise ApiError(413, "RECORD_CHECK_TOO_LARGE", "Record check exceeds the supported size")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    handler = service.v2_manual_record_repair if "repair" in body else service.v2_record_check
    response = make_response(success(handler(g.auth_session, body)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.post("/sync/v2/report-issue")
@require_authentication
def v2_report_issue():
    import json

    raw = request.stream.read(16 * 1024 + 1)
    if len(raw) > 16 * 1024:
        raise ApiError(413, "REPORT_TOO_LARGE", "Sync issue report exceeds the supported size")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    response = make_response(success(service.v2_report_issue(g.auth_session, body)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.get("/sync/v2/changes")
@require_authentication
def v2_changes():
    response = make_response(success(service.v2_changes(g.auth_session, request.args)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.post("/sync/v2/checkpoints")
@require_authentication
def v2_checkpoints():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    response = make_response(success(service.v2_checkpoints(g.auth_session, body)))
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.get("/sync/v2/snapshot")
@require_authentication
def v2_snapshot():
    response = make_response(success(service.v2_snapshot(g.auth_session, request.args)))
    response.headers["Cache-Control"] = "no-store"
    return response
