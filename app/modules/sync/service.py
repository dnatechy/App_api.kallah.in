"""Phase-0, fail-closed sync transport for a nonfinancial probe event.

Only entity_type=sync_probe is writable here; business mutations must be
implemented with their own validated transaction handlers in later phases.
All SQL uses the validated server-side auth session, never body scope IDs.
"""
from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID

from flask import current_app
from sqlalchemy import text

from app.core.database import get_engine
from app.core.errors import ApiError
from app.core import pilot

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_PROBE_LENGTH = 80

BRANCH_SQL = text("""
SELECT t.tenant_id,t.branch_id,t.tenant_name,t.branch_name,t.sync_revision,
       t.tenant_status,t.branch_status
FROM org_tenants t
WHERE t.tenant_id=:tid AND t.branch_id=:bid
  AND t.tenant_status='active' AND t.branch_status='active'
""")

SCOPE_SQL = text("""
SELECT t.tenant_id,t.branch_id,t.tenant_name,t.branch_name,t.sync_revision,
       p.plan_code
FROM org_tenants t
JOIN org_devices d ON d.device_id=:did AND d.branch_id=t.branch_id AND d.tenant_id=t.tenant_id
JOIN org_licenses l ON l.license_id=d.license_id AND l.branch_id=t.branch_id AND l.tenant_id=t.tenant_id
JOIN org_plans p ON p.plan_id=l.plan_id
WHERE t.tenant_id=:tid AND t.branch_id=:bid
  AND t.tenant_status='active' AND t.branch_status='active'
  AND l.status='active'
""")

CATALOG_SQL = text("""
SELECT bp.product_id,p.product_code,p.product_name,p.product_type,
       p.track_stock,p.barcode,p.category_id,c.category_name,
       p.unit_id,u.unit_symbol,u.quantity_decimals,
       bp.selling_price,bp.is_available,bp.is_visible_online,
       bp.record_version
FROM mst_branch_products bp
JOIN mst_products p ON p.product_id=bp.product_id
JOIN mst_categories c ON c.category_id=p.category_id
JOIN mst_units u ON u.unit_id=p.unit_id
WHERE bp.tenant_id=:tid AND bp.branch_id=:bid
  AND bp.product_id>:after_id
  AND p.status='active' AND c.status='active' AND u.status='active'
ORDER BY bp.product_id
LIMIT :limit
""")

CHANGE_SQL = text("""
SELECT change_seq,entity_type,entity_key,record_version,change_kind,
       origin_operation_id
FROM ops_sync_changes
WHERE tenant_id=:tid AND branch_id=:bid AND change_seq>:cursor
ORDER BY change_seq LIMIT :limit
""")

OPERATION_SQL = text("""
SELECT operation_id,device_id,request_sha256,process_status,result_code,
       result_entity_key,last_change_seq
FROM ops_sync_operations
WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid
""")

INSERT_RECEIPT_SQL = text("""
INSERT INTO ops_sync_operations
(tenant_id,branch_id,device_id,user_id,operation_id,local_sequence,
 request_sha256,entity_type,entity_key,operation_kind,process_status,
 result_code,result_entity_key,last_change_seq)
VALUES
(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,'sync_probe',:entity_key,
 'update','applied','PROBE_ACCEPTED',:entity_key,:seq)
""")

SEQUENCE_SQL = text("""
SELECT operation_id FROM ops_sync_operations
WHERE device_id=:did AND local_sequence=:local_seq
""")

INSERT_CHANGE_SQL = text("""
INSERT INTO ops_sync_changes
(tenant_id,branch_id,change_seq,entity_type,entity_key,
 record_version,change_kind,origin_operation_id)
VALUES (:tid,:bid,:seq,'sync_probe',:entity_key,1,'upsert',:opid)
""")

def _active(session=None):
    return pilot.enabled("KALLAH_SYNC_PHASE0_ENABLED", session, "inventory.view")


def _enabled(session):
    if not _active(session):
        raise ApiError(503, "SYNC_DISABLED", "Phase-0 sync is not enabled for this device")


def capabilities(session: dict) -> dict:
    """Authenticated owner-only configuration visibility, no DB secrets."""
    _actor(session, require_enabled=False)
    active = _active(session)
    return {
        "api_feature": "phase0_sync_probe",
        "contract_version": 1,
        "feature_enabled": active,
        "required_environment": "production_pilot" if current_app.config.get("APP_ENV") == "production" and active else "staging",
        "sync_operations": ["sync_probe"] if active else [],
        "catalog_scope": "branch",
        "catalog_snapshot": "bounded_branch_content_v1",
        "business_writes": False,
        "ready_for_production": False,
    }

def _actor(session: dict, *, write: bool = False, require_enabled: bool = True) -> dict:
    if require_enabled:
        _enabled(session)
    if not isinstance(session, dict):
        raise ApiError(401, "AUTH_REQUIRED", "Authentication required")
    for key in ("tenant_id", "branch_id", "device_id", "user_id"):
        v = session.get(key)
        if type(v) is not int or v <= 0:
            raise ApiError(401, "INVALID_SESSION", "Invalid device scope")
    # Until a signed effective permission snapshot is approved, expose this
    # Phase-0-only diagnostic transport to the owner, never staff.
    if session.get("role_code") != "owner":
        raise ApiError(403, "NOT_ALLOWED", "Owner authorization required")
    return {
        "tid": session["tenant_id"], "bid": session["branch_id"],
        "did": session["device_id"], "uid": session["user_id"],
    }

def _positive(value, field, *, allow_zero=False, default=None, maximum=None):
    if value is None:
        if default is not None:
            return default
        raise ApiError(400, "INVALID_INPUT", f"{field} is required")
    try:
        # Reject bools, floats, negative values, scientific notation.
        s = str(value)
        if not re.fullmatch(r"0|[1-9][0-9]{0,17}", s):
            raise ValueError()
        n = int(s)
    except (TypeError, ValueError):
        raise ApiError(400, "INVALID_INPUT", f"Invalid {field}")
    if (n < 0 if allow_zero else n <= 0) or (maximum is not None and n > maximum):
        raise ApiError(400, "INVALID_INPUT", f"Invalid {field}")
    return n

def _uuid(value):
    try:
        normalized = str(UUID(str(value)))
        if len(str(value)) != 36:
            raise ValueError()
        return normalized
    except (ValueError, TypeError, AttributeError):
        raise ApiError(400, "INVALID_OPERATION", "Invalid operation ID")

def _row(conn, query, args):
    return conn.execute(query, args).mappings().first()

def _lock_clause(engine):
    # SQLite is only used for deterministic unit tests. It has no MySQL row
    # locks, so those tests are NOT concurrency/prod-DB proof.
    return "" if engine.dialect.name == "sqlite" else " FOR UPDATE"

def _branch(conn, scope, *, lock=False, engine=None):
    query = BRANCH_SQL if not lock else text(str(BRANCH_SQL) + _lock_clause(engine))
    row = _row(conn, query, scope)
    if row is None:
        raise ApiError(403, "BRANCH_REVOKED", "Branch is unavailable")
    return row


MAX_SNAPSHOT_PRODUCTS = 10000


def bootstrap(session, after_product_id=0, limit=DEFAULT_LIMIT, expected_revision=None,
              *, require_enabled=True, expected_catalog_snapshot=None):
    """Bounded content-consistent branch projection, including global masters.

    Every page hashes the same ordered scoped projection. Global edits,
    removals and category/unit changes invalidate continuation even when the
    branch revision does not change. This staging-only bounded approach is
    deliberately not a claim of production-scale snapshot performance.
    """
    scope = _actor(session, require_enabled=require_enabled)
    after = _positive(after_product_id, "after_product_id", allow_zero=True)
    page_size = _positive(limit, "limit", maximum=MAX_LIMIT)
    revision = None if expected_revision is None else _positive(
        expected_revision, "expected_revision", allow_zero=True)
    snapshot = expected_catalog_snapshot
    if snapshot is not None and (not isinstance(snapshot, str) or
                                not re.fullmatch(r"[0-9a-f]{64}", snapshot)):
        raise ApiError(400, "INVALID_INPUT", "Invalid catalog snapshot")
    if after and (snapshot is None or revision is None):
        raise ApiError(400, "CATALOG_SNAPSHOT_REQUIRED", "Restart catalog from its first page")
    engine = get_engine()
    with engine.connect() as db:
        if engine.dialect.name in ("mysql", "mariadb"):
            db = db.execution_options(isolation_level="REPEATABLE READ")
        with db.begin():
            pilot.recheck(session, "inventory.view", db)
            branch = _row(db, SCOPE_SQL, scope)
            if branch is None:
                raise ApiError(403, "BRANCH_REVOKED", "Branch is unavailable")
            branch_rev = int(branch["sync_revision"])
            if revision is not None and revision != branch_rev:
                raise ApiError(409, "REBOOTSTRAP_REQUIRED", "Branch changed during bootstrap")
            raw = db.execute(CATALOG_SQL, {
                **scope, "after_id": 0, "limit": MAX_SNAPSHOT_PRODUCTS + 1,
            }).mappings().all()
    if len(raw) > MAX_SNAPSHOT_PRODUCTS:
        raise ApiError(503, "CATALOG_SNAPSHOT_LIMIT", "Catalog requires the scalable snapshot service")
    products = []
    for row in raw:
        products.append({
            "product_id": int(row["product_id"]),
            "product_code": row["product_code"], "product_name": row["product_name"],
            "product_type": row["product_type"], "track_stock": bool(row["track_stock"]),
            "barcode": row["barcode"], "category_id": int(row["category_id"]),
            "category_name": row["category_name"], "unit_id": int(row["unit_id"]),
            "unit_symbol": row["unit_symbol"], "quantity_decimals": int(row["quantity_decimals"]),
            "selling_price": str(row["selling_price"]) if row["selling_price"] is not None else None,
            "is_available": bool(row["is_available"]), "is_visible_online": bool(row["is_visible_online"]),
            "record_version": int(row["record_version"]),
        })
    identity = {
        "tenant_id": scope["tid"], "branch_id": scope["bid"],
        "tenant_name": branch["tenant_name"], "branch_name": branch["branch_name"],
        "plan": branch["plan_code"], "server_cursor": branch_rev,
    }
    digest = hashlib.sha256(json.dumps(
        {**identity, "products": products}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if snapshot is not None and snapshot != digest:
        raise ApiError(409, "REBOOTSTRAP_REQUIRED", "Catalog changed during bootstrap")
    remaining = [product for product in products if product["product_id"] > after]
    page = remaining[:page_size]
    more = len(remaining) > page_size
    return {
        **identity, "schema_version": 1, "entity_type": "branch_products",
        "catalog_snapshot": digest, "products": page,
        "has_more": more, "next_after_product_id": page[-1]["product_id"] if more else None,
        "consistency": "bounded_branch_content_v1",
    }


def _validate_op(operation):
    if not isinstance(operation, dict):
        raise ApiError(400, "INVALID_OPERATION", "Operation must be an object")
    opid = _uuid(operation.get("operation_id"))
    seq = _positive(operation.get("local_sequence"), "local_sequence")
    if operation.get("entity_type") != "sync_probe" or operation.get("operation_kind") != "update":
        raise ApiError(403, "ENTITY_NOT_ENABLED", "Business operations are not yet enabled")
    payload = operation.get("payload")
    if not isinstance(payload, dict) or set(payload) != {"nonce"}:
        raise ApiError(400, "INVALID_OPERATION", "Only a nonfinancial sync probe is allowed")
    nonce = payload["nonce"]
    if not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", nonce):
        raise ApiError(400, "INVALID_OPERATION", "Invalid probe nonce")
    canonical = json.dumps({
        "entity_type": "sync_probe", "operation_kind": "update",
        "local_sequence": seq, "payload": {"nonce": nonce},
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return {
        "opid": opid, "local_seq": seq,
        "digest": hashlib.sha256(canonical).digest(),
        "entity_key": f"probe:{nonce}",
    }

def _receipt(row, *, replay):
    return {
        "operation_id": row["operation_id"],
        "status": row["process_status"],
        "result_code": row["result_code"],
        "entity_key": row["result_entity_key"],
        "change_seq": int(row["last_change_seq"]),
        "replayed": replay,
    }

def push(session, operations):
    scope = _actor(session, write=True)
    if not isinstance(operations, list) or not 1 <= len(operations) <= 20:
        raise ApiError(400, "INVALID_INPUT", "Use 1 to 20 operations")
    # Full validation before a transaction ensures malformed batches never
    # commit earlier operations in that same request.
    parsed = [_validate_op(op) for op in operations]
    ids = [v["opid"] for v in parsed]
    if len(ids) != len(set(ids)):
        raise ApiError(400, "INVALID_INPUT", "Duplicate operation in request")
    engine = get_engine()
    receipts = []
    for operation in parsed:
        params = {**scope, **operation}
        # Per-operation transaction: retrying a partially acknowledged batch
        # is safe because each operation is independently idempotent.
        with engine.begin() as db:
            branch = _branch(db, scope, lock=True, engine=engine)
            pilot.recheck(session, "inventory.view", db)
            previous = _row(db, OPERATION_SQL, params)
            if previous is not None:
                if previous["device_id"] != scope["did"] or previous["request_sha256"] != operation["digest"]:
                    raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Operation ID reused with different content")
                receipts.append(_receipt(previous, replay=True))
                continue
            reused_sequence = _row(db, SEQUENCE_SQL, params)
            if reused_sequence is not None:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT",
                               "Local sequence reused for another operation")
            next_seq = int(branch["sync_revision"]) + 1
            updated = db.execute(text("""
                UPDATE org_tenants SET sync_revision=:next
                WHERE tenant_id=:tid AND branch_id=:bid AND sync_revision=:prev
            """), {**scope, "next": next_seq,
                   "prev": int(branch["sync_revision"])})
            if updated.rowcount != 1:
                raise ApiError(409, "SYNC_RETRY", "Branch revision changed")
            args = {**params, "seq": next_seq}
            db.execute(INSERT_CHANGE_SQL, args)
            db.execute(INSERT_RECEIPT_SQL, args)
            receipts.append({
                "operation_id": operation["opid"],
                "status": "applied", "result_code": "PROBE_ACCEPTED",
                "entity_key": operation["entity_key"],
                "change_seq": next_seq, "replayed": False,
            })
    return {"receipts": receipts, "scope": {"tenant_id": scope["tid"], "branch_id": scope["bid"]}}

def pull(session, cursor=0, limit=DEFAULT_LIMIT):
    scope = _actor(session)
    current = _positive(cursor, "cursor", allow_zero=True)
    page_size = _positive(limit, "limit", maximum=MAX_LIMIT)
    with get_engine().connect() as db:
        pilot.recheck(session, "inventory.view", db)
        branch = _branch(db, scope)
        latest = int(branch["sync_revision"])
        if current > latest:
            raise ApiError(409, "REBOOTSTRAP_REQUIRED", "Cursor exceeds server revision")
        rows = db.execute(CHANGE_SQL, {
            **scope, "cursor": current, "limit": page_size + 1,
        }).mappings().all()
    has_more = len(rows) > page_size
    page = rows[:page_size]
    if ((latest > current and not page) or
            any(int(row["change_seq"]) != current + index + 1 for index, row in enumerate(page))):
        raise ApiError(409, "REBOOTSTRAP_REQUIRED", "Change history has a gap")
    if any(r["entity_type"] not in ("sync_probe", "stock_balance", "supplier", "phase1_document", "cash_session", "branch_product") for r in page):
        raise ApiError(409, "CLIENT_UPGRADE_REQUIRED", "Unsupported sync entity")
    if any(r["entity_type"] == "stock_balance" for r in page):
        # Stock transport uses the same reviewed staging policy as posting.
        from app.modules.inventory.stock import policy_actor
        policy_actor(session)
        with get_engine().connect() as db:
            registered = _row(db, SCOPE_SQL, scope)
        if registered is None or registered["plan_code"] != "diamond":
            raise ApiError(403, "STOCK_NOT_ALLOWED", "Device license does not permit stock sync")
    if any(r["entity_type"] == "branch_product" for r in page):
        from app.modules.suppliers.access import require_feature
        with get_engine().connect() as db:
            require_feature(db,session,"inventory.view",qa=True)
    if any(r["entity_type"] == "supplier" for r in page):
        from app.modules.suppliers.access import require_feature
        with get_engine().connect() as db:
            require_feature(db, session, "supplier.view")
    if any(r["entity_type"] in ("phase1_document","cash_session") for r in page):
        from app.modules.suppliers.access import require_feature
        with get_engine().connect() as db:
            for feature in ("sales.view","purchase.view","cash.view"):
                require_feature(db,session,feature,qa=True)
    changes = [{
        "change_seq": int(r["change_seq"]),
        "entity_type": r["entity_type"],
        "entity_key": r["entity_key"],
        "record_version": int(r["record_version"]) if r["record_version"] else None,
        "change_kind": r["change_kind"],
        "origin_operation_id": r["origin_operation_id"],
    } for r in page]
    return {
        "changes": changes,
        "next_cursor": changes[-1]["change_seq"] if changes else current,
        "server_cursor": latest,
        "has_more": has_more,
    }
