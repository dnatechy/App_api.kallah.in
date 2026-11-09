from flask import Blueprint,g,request
from app.core.security import require_authentication
from app.core.response import success
from . import service

blueprint=Blueprint("suppliers",__name__)

@blueprint.get("/suppliers")
@require_authentication
def suppliers():
    return success(service.read(g.auth_session, search=request.args.get("search",""),
        status=request.args.get("status"), after_supplier_id=request.args.get("after_supplier_id","0"),
        limit=request.args.get("limit","40"), expected_snapshot=request.args.get("expected_snapshot")))

@blueprint.post("/suppliers/operations")
@require_authentication
def supplier_operation():
    return success(service.post(g.auth_session,request.get_json(silent=True)))

@blueprint.get("/suppliers/<int:supplier_id>")
@require_authentication
def supplier_detail(supplier_id):
    return success(service.detail(g.auth_session,supplier_id))

@blueprint.get("/suppliers/receipts/<operation_id>")
@require_authentication
def receipt(operation_id):return success(service.lookup_receipt(g.auth_session,operation_id))


@blueprint.get("/supplier-directory")
@require_authentication
def normal_supplier_directory():
    from . import directory
    allowed = {"search", "status", "after_supplier_id", "limit"}
    if set(request.args) - allowed or any(len(request.args.getlist(key)) != 1 for key in request.args):
        from app.core.errors import ApiError
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Invalid supplier query or scope override")
    return success(directory.list_directory(g.auth_session, **request.args.to_dict()))


@blueprint.get("/supplier-directory/<int:supplier_id>")
@require_authentication
def normal_supplier_detail(supplier_id):
    from . import directory
    if request.args:
        from app.core.errors import ApiError
        raise ApiError(400, "INVALID_SUPPLIER_QUERY", "Supplier detail does not accept scope overrides")
    return success(directory.supplier_detail(g.auth_session, supplier_id))


@blueprint.post('/supplier-directory/operations')
@require_authentication
def normal_supplier_operation():
    return success(service.post(g.auth_session, request.get_json(silent=True), normal=True))


@blueprint.get('/supplier-directory/receipts/<operation_id>')
@require_authentication
def normal_supplier_receipt(operation_id):
    return success(service.lookup_receipt(g.auth_session, operation_id, normal=True))
