from flask import Blueprint,g,request
from app.core.security import require_authentication
from app.core.response import success
from . import service
blueprint=Blueprint("phase1_qa",__name__)
@blueprint.get("/phase1/state")
@require_authentication
def state(): return success(service.read_state(g.auth_session))
@blueprint.post("/phase1/operations")
@require_authentication
def operation(): return success(service.post(g.auth_session,request.get_json(silent=True)))

@blueprint.get("/phase1/documents/<int:document_id>")
@require_authentication
def document(document_id): return success(service.detail(g.auth_session,document_id))

@blueprint.get("/phase1/receipts/<operation_id>")
@require_authentication
def receipt(operation_id):return success(service.lookup_receipt(g.auth_session,operation_id))

@blueprint.get("/phase1/cash-sessions/<int:session_id>/entries")
@require_authentication
def cash_entries(session_id):
    return success(service.cash_ledger(g.auth_session, session_id,
        after_entry_id=request.args.get("after_entry_id", "0"),
        limit=request.args.get("limit", "100"), snapshot=request.args.get("snapshot")))

@blueprint.get("/phase1/history")
@require_authentication
def history():
    return success(service.document_history(g.auth_session, request.args.get("kind"),
        before_document_id=request.args.get("before_document_id", "0"), limit=request.args.get("limit", "50"),
        supplier_id=request.args.get("supplier_id"), expected_revision=request.args.get("expected_revision")))

@blueprint.get("/phase1/branch-products/<int:product_id>")
@require_authentication
def branch_product(product_id):
    return success(service.branch_product_detail(g.auth_session, product_id))

@blueprint.get("/phase1/stock-movements/<int:product_id>")
@require_authentication
def stock_movements(product_id):
    return success(service.stock_movements(g.auth_session, product_id,
        before_movement_id=request.args.get("before_movement_id", "0"), limit=request.args.get("limit", "50"),
        expected_revision=request.args.get("expected_revision")))
