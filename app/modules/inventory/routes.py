"""Phase 1 M01: authorized branch inventory READ, no mutations."""
from flask import Blueprint, g, request, current_app

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.sync import service as sync_service

blueprint = Blueprint("inventory", __name__)


@blueprint.get('/inventory/catalog')
@require_authentication
def normal_catalog():
    from app.core.business_catalog import catalog
    if set(request.args) - {'search', 'barcode', 'after_product_id', 'limit', 'product_id'} or any(
            len(request.args.getlist(key)) != 1 for key in request.args):
        raise ApiError(400, 'INVALID_CATALOG_QUERY', 'Unsupported product filter or scope override')
    return success(catalog(g.auth_session, **request.args.to_dict()))


@blueprint.get("/inventory/products")
@require_authentication
def branch_products():
    from app.core import pilot
    if not pilot.enabled("KALLAH_PHASE1_INVENTORY_READ_ENABLED", g.auth_session, "inventory.view"):
        raise ApiError(503, "INVENTORY_READ_DISABLED", "Phase-1 inventory read is disabled for this device")
    # Reuse the same strictly branch-scoped projection and owner
    # authorization, but with a separately controlled read-only gate.
    result = sync_service.bootstrap(
        g.auth_session,
        after_product_id=request.args.get("after_product_id", "0"),
        limit=request.args.get("limit", "50"),
        expected_revision=request.args.get("expected_revision"),
        expected_catalog_snapshot=request.args.get("expected_catalog_snapshot"),
        require_enabled=False,
    )
    return success(result)


@blueprint.get("/inventory/stock/<int:product_id>")
@require_authentication
def stock_balance(product_id):
    from .stock import read_stock
    return success(read_stock(g.auth_session, product_id))


@blueprint.post("/inventory/adjustments")
@require_authentication
def stock_adjustment():
    from .stock import post_adjustment
    return success(post_adjustment(g.auth_session, request.get_json(silent=True)))


@blueprint.get("/inventory/adjustments/receipts/<operation_id>")
@require_authentication
def stock_adjustment_receipt(operation_id):
    from .stock import lookup_receipt
    return success(lookup_receipt(g.auth_session, operation_id))
