from flask import Blueprint, g, request

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from . import service

blueprint = Blueprint("purchases", __name__)


@blueprint.get("/purchases")
@require_authentication
def purchases():
    if set(request.args) - {"before_document_id", "limit", "search", "status", "supplier_id"} or any(
            len(request.args.getlist(key)) != 1 for key in request.args):
        raise ApiError(400, "INVALID_PURCHASE_QUERY", "Unsupported or repeated purchase filter")
    return success(service.list_purchases(g.auth_session, **request.args.to_dict()))


@blueprint.get("/purchases/<int:document_id>")
@require_authentication
def purchase(document_id):
    if request.args:
        raise ApiError(400, "INVALID_PURCHASE_QUERY", "Purchase details do not accept scope overrides")
    return success(service.purchase_detail(g.auth_session, document_id))


@blueprint.post('/purchases/operations')
@require_authentication
def purchase_operation():
    from . import workflow
    if request.args:
        raise ApiError(400, 'INVALID_PURCHASE_QUERY', 'Purchase operations use the current scope')
    return success(workflow.post(g.auth_session, request.get_json(silent=True)))


@blueprint.get('/purchases/receipts/<operation_id>')
@require_authentication
def purchase_receipt(operation_id):
    from . import workflow
    if request.args:
        raise ApiError(400, 'INVALID_PURCHASE_QUERY', 'Purchase receipts use the current scope')
    return success(workflow.receipt(g.auth_session, operation_id))
