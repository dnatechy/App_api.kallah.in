"""Quantity-only stock adjustments. Scoped QA gate and reviewed policy required.

No costing, automatic conflict resolution, or stock initialization is inferred.
Existing Phase-02 documents/items/ledger/balances and sync receipts are reused.
"""
from decimal import Decimal
import hashlib
import json
import re

from flask import current_app
from sqlalchemy import text

from app.core.errors import ApiError
from app.core import pilot
from app.modules.sync import service as sync

MAX_MILLI = 99999999999999


def quantity(value, decimals=3):
    if (type(decimals) is not int or not 0 <= decimals <= 3 or
            not isinstance(value, str) or
            not re.fullmatch(r"-?(0|[1-9][0-9]{0,10})(\.[0-9]{1,3})?", value)):
        raise ApiError(400, "INVALID_QUANTITY", "Use a decimal quantity matching the unit")
    milli = int(Decimal(value) * 1000)
    if abs(milli) > MAX_MILLI or milli % (10 ** (3 - decimals)):
        raise ApiError(400, "INVALID_QUANTITY", "Quantity exceeds unit precision or range")
    return milli


def decimal_text(milli):
    return f"{'-' if milli < 0 else ''}{abs(milli) // 1000}.{abs(milli) % 1000:03d}"


def policy_actor(session, feature="inventory.view", db=None):
    if not pilot.enabled("KALLAH_PHASE1_STOCK_ENABLED", session, feature, db):
        raise ApiError(503, "STOCK_DISABLED", "Stock adjustments are not enabled for this device")
    actor = sync._actor(session, require_enabled=False)
    policy = current_app.config.get("KALLAH_STOCK_ADJUSTMENT_POLICY")
    if (not isinstance(policy, dict) or policy.get("approved") is not True or
            policy.get("roles") != ["owner"] or policy.get("plans") != ["diamond"] or
            policy.get("conflict") != "reject_stale" or policy.get("allow_negative") is not False):
        raise ApiError(503, "STOCK_POLICY_REQUIRED", "Reviewed stock adjustment policy required")
    return actor


def _product(db, scope, product_id, *, require_stock=True):
    row = db.execute(text("""
        SELECT p.product_id,p.product_name,p.track_stock,u.unit_symbol,u.quantity_decimals,
               pl.plan_code
        FROM mst_branch_products bp
        JOIN mst_products p ON p.product_id=bp.product_id
        JOIN mst_units u ON u.unit_id=p.unit_id
        JOIN org_tenants t ON t.branch_id=bp.branch_id AND t.tenant_id=bp.tenant_id
        JOIN org_devices d ON d.device_id=:did AND d.branch_id=t.branch_id AND d.tenant_id=t.tenant_id
        JOIN org_licenses l ON l.license_id=d.license_id AND l.branch_id=t.branch_id AND l.tenant_id=t.tenant_id
        JOIN org_plans pl ON pl.plan_id=l.plan_id
        WHERE bp.tenant_id=:tid AND bp.branch_id=:bid AND bp.product_id=:pid
          AND p.status='active' AND u.status='active' AND l.status='active'
          AND t.tenant_status='active' AND t.branch_status='active'
    """), {**scope, "pid": product_id}).mappings().first()
    if row is None:
        raise ApiError(404, "PRODUCT_UNAVAILABLE", "Branch product unavailable")
    if row["plan_code"] != "diamond" or (require_stock and not row["track_stock"]):
        raise ApiError(403, "STOCK_NOT_ALLOWED", "Plan or product does not allow this adjustment")
    if type(row["quantity_decimals"]) is not int or not 0 <= row["quantity_decimals"] <= 3:
        raise ApiError(409, "UNIT_UNSUPPORTED", "Unit precision requires review")
    return row


def _balance(db, scope, product_id, engine, lock=False):
    row = db.execute(text("""
        SELECT on_hand_qty,balance_version FROM inv_stock_balances
        WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
    """ + (sync._lock_clause(engine) if lock else "")),
        {**scope, "pid": product_id}).mappings().first()
    if row is None:
        raise ApiError(409, "STOCK_BASELINE_REQUIRED", "Verified stock baseline required")
    ledger = db.execute(text("""
        SELECT quantity_change FROM inv_stock_movements
        WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
    """), {**scope, "pid": product_id}).scalars()
    on_hand = quantity(str(row["on_hand_qty"]))
    if sum(quantity(str(value)) for value in ledger) != on_hand:
        raise ApiError(409, "STOCK_RECONCILIATION_REQUIRED", "Ledger and balance require review")
    return on_hand, int(row["balance_version"])


def read_stock(session, product_id):
    scope = policy_actor(session)
    product_id = sync._positive(product_id, "product_id")
    engine = sync.get_engine()
    with engine.connect() as db:
        if engine.dialect.name in ("mysql", "mariadb"):
            db = db.execution_options(isolation_level="REPEATABLE READ")
        with db.begin():
            sync._branch(db, scope)
            pilot.recheck(session, "inventory.view", db)
            product = _product(db, scope, product_id)
            on_hand, version = _balance(db, scope, product_id, engine)
    return {"tenant_id": scope["tid"], "branch_id": scope["bid"],
            "device_id": scope["did"], "product_id": product_id,
            "on_hand_qty": decimal_text(on_hand), "balance_version": version,
            "quantity_decimals": product["quantity_decimals"],
            "unit_symbol": product["unit_symbol"], "reconciled": True,
            "adjustment_permission": "online_owner_diamond_v1"}


def post_adjustment(session, operation):
    scope = policy_actor(session, "inventory.adjust")
    required = {"operation_id", "local_sequence", "product_id", "quantity_change",
                "reason", "expected_balance_version"}
    if not isinstance(operation, dict) or set(operation) != required:
        raise ApiError(400, "INVALID_OPERATION", "Invalid stock adjustment fields")
    opid = sync._uuid(operation["operation_id"])
    seq = sync._positive(operation["local_sequence"], "local_sequence")
    pid = sync._positive(operation["product_id"], "product_id")
    expected = sync._positive(operation["expected_balance_version"],
                              "expected_balance_version", allow_zero=True)
    reason = operation["reason"]
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 255:
        raise ApiError(400, "INVALID_REASON", "An adjustment reason is required")
    delta = quantity(operation["quantity_change"])
    if not delta:
        raise ApiError(400, "INVALID_QUANTITY", "Adjustment must change quantity")
    normalized = {**operation, "operation_id": opid,
                  "quantity_change": decimal_text(delta)}
    digest = hashlib.sha256(json.dumps(normalized, sort_keys=True,
                            separators=(",", ":")).encode()).digest()
    args = {**scope, "opid": opid, "local_seq": seq}
    engine = sync.get_engine()
    with engine.begin() as db:
        branch = sync._branch(db, scope, lock=True, engine=engine)
        pilot.recheck(session, "inventory.adjust", db)
        product = _product(db, scope, pid)
        quantity(decimal_text(delta), product["quantity_decimals"])
        previous = db.execute(sync.OPERATION_SQL, args).mappings().first()
        if previous:
            if (previous["device_id"] != scope["did"] or
                    bytes(previous["request_sha256"]) != digest or
                    previous["result_code"] != "STOCK_ADJUSTED"):
                raise ApiError(409, "OPERATION_CONFLICT", "Operation identity already used")
            return _receipt(opid, previous["result_entity_key"],
                            previous["last_change_seq"], True)
        if db.execute(sync.SEQUENCE_SQL, args).first():
            raise ApiError(409, "SEQUENCE_CONFLICT", "Device sequence already used")
        before, version = _balance(db, scope, pid, engine, lock=True)
        if version != expected:
            raise ApiError(409, "STOCK_VERSION_CONFLICT", "Stock changed; review before retrying")
        after = before + delta
        if after < 0:
            raise ApiError(409, "NEGATIVE_STOCK_BLOCKED", "Negative stock policy is not enabled")
        if abs(after) > MAX_MILLI:
            raise ApiError(400, "INVALID_QUANTITY", "Stock balance exceeds supported range")
        doc = db.execute(text("""
            INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,
                request_key,doc_status,created_by_user_id,document_note,posted_at)
            VALUES(:tid,:bid,'stock_adjustment',:number,:opid,'posted',:uid,:reason,CURRENT_TIMESTAMP)
        """), {**args, "number": "ADJ-" + opid, "reason": reason}).lastrowid
        line = db.execute(text("""
            INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,
                product_id,product_name_snapshot,unit_symbol_snapshot,quantity)
            VALUES(:doc,:tid,:bid,1,:pid,:name,:unit,:quantity)
        """), {**scope, "doc": doc, "pid": pid, "name": product["product_name"],
                "unit": product["unit_symbol"], "quantity": decimal_text(abs(delta))}).lastrowid
        db.execute(text("""
            INSERT INTO inv_stock_movements(document_id,document_line_id,tenant_id,
                branch_id,product_id,movement_type,quantity_change)
            VALUES(:doc,:line,:tid,:bid,:pid,:kind,:quantity)
        """), {**scope, "doc": doc, "line": line, "pid": pid,
                "kind": "adjust_in" if delta > 0 else "adjust_out",
                "quantity": decimal_text(delta)})
        db.execute(text("""
            UPDATE inv_stock_balances SET on_hand_qty=:quantity,balance_version=balance_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
        """), {**scope, "pid": pid, "quantity": decimal_text(after)})
        change = int(branch["sync_revision"]) + 1
        db.execute(text("UPDATE org_tenants SET sync_revision=:seq WHERE tenant_id=:tid AND branch_id=:bid"),
                   {**scope, "seq": change})
        db.execute(text("""
            INSERT INTO ops_sync_changes(tenant_id,branch_id,change_seq,entity_type,
                entity_key,record_version,change_kind,origin_operation_id)
            VALUES(:tid,:bid,:seq,'stock_balance',:pid,:version,'upsert',:opid)
        """), {**args, "seq": change, "pid": str(pid), "version": version + 1})
        db.execute(text("""
            INSERT INTO ops_sync_operations(tenant_id,branch_id,device_id,user_id,
                operation_id,local_sequence,request_sha256,entity_type,entity_key,
                operation_kind,process_status,result_code,result_entity_key,last_change_seq)
            VALUES(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,'stock_adjustment',:doc,
                'post','applied','STOCK_ADJUSTED',:doc,:change)
        """), {**args, "digest": digest, "doc": str(doc), "change": change})
    return _receipt(opid, str(doc), change, False)


def _receipt(opid, document_id, change_seq, replayed):
    return {"operation_id": opid, "document_id": str(document_id),
            "change_seq": int(change_seq), "status": "applied", "replayed": replayed}


def lookup_receipt(session, operation_id):
    """Read-only original-actor/device receipt check before manual conflict review."""
    from app.modules.suppliers.access import write_transaction
    scope=policy_actor(session, "inventory.adjust")
    opid=sync._uuid(operation_id)
    engine=sync.get_engine()
    with write_transaction(engine) as db:
        sync._branch(db,scope,lock=True,engine=engine)
        pilot.recheck(session, "inventory.adjust", db)
        registered=sync._row(db,sync.SCOPE_SQL,scope)
        if registered is None or registered["plan_code"]!="diamond":
            raise ApiError(403,"STOCK_NOT_ALLOWED","Current device license does not permit stock review")
        row=db.execute(text("SELECT user_id,device_id,result_code,result_entity_key,last_change_seq FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid"),{**scope,"opid":opid}).mappings().first()
        if row is None:raise ApiError(404,"STOCK_RECEIPT_NOT_FOUND","No committed adjustment receipt exists")
        if row["user_id"]!=scope["uid"] or row["device_id"]!=scope["did"] or row["result_code"]!="STOCK_ADJUSTED":
            raise ApiError(403,"RECEIPT_NOT_ALLOWED","Receipt belongs to another actor, device or workflow")
        return _receipt(opid,row["result_entity_key"],row["last_change_seq"],True)
