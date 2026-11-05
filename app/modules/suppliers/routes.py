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
