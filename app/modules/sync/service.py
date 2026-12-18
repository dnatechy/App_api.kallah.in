"""Phase-0, fail-closed sync transport for a nonfinancial probe event.

Only entity_type=sync_probe is writable here; business mutations must be
implemented with their own validated transaction handlers in later phases.
All SQL uses the validated server-side auth session, never body scope IDs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from uuid import UUID

_SYNC_LOG = logging.getLogger(__name__)
_V2_SCHEMA_CACHE: dict[tuple[int, str], tuple[float, set[str] | None]] = {}
_V2_SCHEMA_CACHE_TTL = 60.0


def _v2_schema_table_cols(db, table_name: str) -> set[str] | None:
    """Return column set (or None if table absent), cached 60s on non-SQLite engines."""
    from sqlalchemy import inspect as sa_inspect
    dialect = getattr(getattr(db, "bind", None), "dialect", None)
    dialect_name = getattr(dialect, "name", "") or ""
    use_cache = dialect_name != "sqlite" and dialect_name != ""
    cache_key = (id(getattr(db, "bind", db)), table_name)
    now = time.monotonic()
    if use_cache:
        cached = _V2_SCHEMA_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _V2_SCHEMA_CACHE_TTL:
            return cached[1]
    try:
        insp = sa_inspect(db)
        if not insp.has_table(table_name):
            cols = None
        else:
            cols = {c["name"] for c in insp.get_columns(table_name)}
    except Exception:
        return None
    if use_cache:
        _V2_SCHEMA_CACHE[cache_key] = (now, cols)
    return cols

from flask import current_app, request, has_request_context
from sqlalchemy import text

from app.core.database import get_engine
from app.core.errors import ApiError
from app.core import pilot
from app.modules.sync.business.customers import (
    apply_customer as _v2_apply_customer,
    normalize_customer_fields as _normalize_v2_customer_fields,
)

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


# ---------------------------------------------------------------------------
# Sync v2: Authenticated business replication (commands, changes, checkpoints,
# signed snapshot recovery). Unsupported domains remain disabled.
# ---------------------------------------------------------------------------

V2_CONTRACT_VERSION = 2
V2_SCHEMA_MIN = 7
V2_SCHEMA_MAX = 11
V2_FILTER_VERSION = 1
V2_MAX_COMMANDS = 20
V2_MAX_CHANGES = 50
V2_MAX_SNAPSHOT_ITEMS = 5000

# Only validated, domain-owned adapters are enabled.
V2_INVENTORY_DOMAINS = frozenset({
    "inv_unit",
    "inv_category",
    "inv_product",
    "inv_branch_item",
    "inv_stock_movement",
    "inv_unit_conversion",
    "inv_stock_reservation",
    "inv_stock_cost",
})
V2_MODULE_DOMAINS = frozenset({
    "supplier",
    "supplier_catalog",
    "crm_group",
    "crm_engagement",
    "sales_document",
    "order_document",
    "purchase_document",
    "return_document",
    "cash_register",
    "credit_obligation",
    "expense_entry",
    "staff_hr",
    "branch_ops",
    "asset_ops",
    "report_def",
})
V2_ENABLED_DOMAINS = (
    frozenset({"customer", "branch_settings", "work_items"})
    | V2_INVENTORY_DOMAINS
    | V2_MODULE_DOMAINS
)
V2_PAGE_DOMAINS = {
    "customers": frozenset({"customer", "crm_group", "crm_engagement", "credit_obligation", "sales_document"}),
    "people": frozenset({"customer", "supplier", "staff_hr"}),
    "suppliers": frozenset({"supplier", "supplier_catalog", "purchase_document", "credit_obligation"}),
    "sales": frozenset({
        "customer", "branch_settings", "sales_document", "cash_register",
        "credit_obligation", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement",
        "inv_stock_reservation",
    }),
    "orders": frozenset({
        "customer", "branch_settings", "order_document", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement", "inv_stock_reservation",
    }),
    "purchase": frozenset({
        "supplier", "supplier_catalog", "purchase_document",
        "branch_settings", "work_items", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement",
        "inv_unit_conversion", "inv_stock_cost",
    }),
    "returns": frozenset({
        "customer", "supplier", "return_document", "sales_document", "cash_register",
        "branch_settings", "work_items", "inv_unit", "inv_category", "inv_product",
        "inv_branch_item", "inv_stock_movement", "inv_stock_reservation",
        "inv_stock_cost",
    }),
    "cash": frozenset({
        "cash_register", "sales_document", "expense_entry", "credit_obligation", "branch_settings",
    }),
    "credit": frozenset({
        "customer", "supplier", "credit_obligation", "cash_register", "sales_document",
    }),
    "credit_dues": frozenset({
        "customer", "supplier", "credit_obligation", "cash_register", "sales_document",
    }),
    "expenses": frozenset({
        "expense_entry", "cash_register", "work_items", "branch_settings",
    }),
    "employees": frozenset({
        "staff_hr", "work_items", "branch_settings",
    }),
    "branches": frozenset({
        "branch_ops", "branch_settings", "work_items", "inv_stock_movement",
    }),
    "assets": frozenset({
        "asset_ops", "work_items", "branch_settings",
    }),
    "reports": frozenset({
        "report_def", "sales_document", "purchase_document", "expense_entry",
        "cash_register", "credit_obligation", "inv_product", "inv_branch_item",
        "inv_stock_movement", "inv_stock_cost",
    }),
    "dashboard": frozenset({
        "customer", "supplier", "sales_document", "order_document", "purchase_document",
        "cash_register", "credit_obligation", "expense_entry",
        "branch_settings", "work_items", "inv_unit", "inv_category", "inv_product",
        "inv_branch_item", "inv_stock_movement", "inv_stock_cost",
    }),
    "administration": frozenset({"branch_settings", "work_items"}),
    "inventory": V2_INVENTORY_DOMAINS | frozenset({"work_items", "branch_settings"}),
}
# One polymorphic table, with parent-owned read filters to avoid exposing
# customer/supplier names to devices that only have inventory access.
V2_REGIONAL_NAME_PARENTS = {
    "regional_name_product": "inv_product",
    "regional_name_category": "inv_category",
    "regional_name_customer": "customer",
    "regional_name_supplier": "supplier",
}
V2_REGIONAL_NAME_DOMAINS = frozenset(V2_REGIONAL_NAME_PARENTS)
V2_ENABLED_DOMAINS = V2_ENABLED_DOMAINS | V2_REGIONAL_NAME_DOMAINS
V2_PAGE_DOMAINS["administration"] = V2_PAGE_DOMAINS["administration"] | {
    "inv_unit", "inv_category", "inv_product", "customer", "supplier",
}
V2_PAGE_DOMAINS = {
    page: kinds | {name for name, parent in V2_REGIONAL_NAME_PARENTS.items() if parent in kinds}
    for page, kinds in V2_PAGE_DOMAINS.items()
}

V2_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
V2_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _v2_now_ms() -> int:
    from datetime import datetime, timezone
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _v2_has_schema(db) -> bool:
    """Return true only when the complete core v2 transport contract exists.

    Table-name-only checks let a partially applied/manual migration advertise
    business writes and then fail later inside commands, changes or ACKs.
    Keep this check limited to shared transport tables; domain tables are
    negotiated separately by _v2_enabled_domains_for_policy.
    """
    required = {
        "ops_replica_log": {
            "tenant_id", "branch_id", "record_uid", "installation_uid",
            "local_seq", "aggregate_kind", "aggregate_uid", "actor_uid",
            "policy_revision", "base_revision", "result_revision",
            "result_code", "request_hash", "change_seq", "event_body",
            "processed_ms", "record_version", "modified_at_ms",
        },
        "syn_replica_identity": {
            "tenant_id", "branch_id", "record_uid", "entity_kind",
            "entity_uid", "host_key", "server_revision", "record_version",
            "modified_at_ms",
        },
        "syn_replica_checkpoints": {
            "tenant_id", "branch_id", "record_uid", "installation_uid",
            "stream_key", "filter_version", "epoch", "applied_seq",
            "snapshot_uid", "confirmed_ms", "record_version", "modified_at_ms",
        },
    }
    for table, expected in required.items():
        actual = _v2_schema_table_cols(db, table)
        if actual is None or not expected.issubset(actual):
            return False
    tenant_columns = _v2_schema_table_cols(db, "org_tenants")
    return tenant_columns is not None and {"replica_epoch", "replica_floor_seq", "replica_head_seq"}.issubset(tenant_columns)


def _v2_has_device_commands_table(db) -> bool:
    return _v2_schema_table_cols(db, "ops_device_commands") is not None


def _v2_load_context(db, session, *, lock_branch=False, engine=None):
    from app.core.business_access import load_business_policy, policy_snapshot
    scope, plan, decisions = load_business_policy(db, session)
    _, _, policy_rev = policy_snapshot(scope, plan, decisions)
    dev = db.execute(text("""
        SELECT installation_instance_id, status, revoked_at, activation_claimed_at
        FROM org_devices
        WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
    """), scope).mappings().first()
    if (dev is None or dev["activation_claimed_at"] is None
            or dev["status"] != "active" or dev["revoked_at"] is not None):
        raise ApiError(403, "DEVICE_DISABLED", "Activated device is unavailable")
    installation_uid = (dev["installation_instance_id"] or "").strip()
    if not installation_uid:
        raise ApiError(403, "INSTALLATION_REQUIRED", "Registered installation identity required")
    branch_sql = (
        "SELECT tenant_id, branch_id, replica_epoch, replica_floor_seq, replica_head_seq "
        "FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid "
        "AND tenant_status='active' AND branch_status='active'"
    )
    if lock_branch and engine is not None:
        branch_sql += _lock_clause(engine)
    branch = db.execute(text(branch_sql), scope).mappings().first()
    if branch is None:
        raise ApiError(403, "BRANCH_REVOKED", "Branch is unavailable")
    return scope, plan, decisions, policy_rev, installation_uid, dict(branch)


def _v2_ensure_epoch(db, scope, branch):
    from uuid import uuid4
    epoch = branch.get("replica_epoch")
    if isinstance(epoch, str) and epoch.strip():
        return epoch.strip()
    epoch = str(uuid4())
    db.execute(text("""
        UPDATE org_tenants
        SET replica_epoch=:epoch,
            replica_floor_seq=COALESCE(replica_floor_seq, 0),
            replica_head_seq=COALESCE(replica_head_seq, 0)
        WHERE tenant_id=:tid AND branch_id=:bid AND replica_epoch IS NULL
    """), {**scope, "epoch": epoch})
    row = db.execute(text("""
        SELECT replica_epoch FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid
    """), scope).mappings().first()
    return (row["replica_epoch"] or epoch).strip()


def _v2_table_has_columns(insp, table: str, required: set[str]) -> bool:
    if insp is None:
        return False
    try:
        bind = getattr(insp, "bind", None)
        if bind is not None:
            actual = _v2_schema_table_cols(bind, table)
            return actual is not None and required.issubset(actual)
        if not insp.has_table(table):
            return False
        actual = {column["name"] for column in insp.get_columns(table)}
        return required.issubset(actual)
    except Exception:
        # A failed/partial schema inspection must never advertise writes.
        return False


def _v2_enabled_domains_for_policy(decisions, db=None) -> list[str]:
    allowed = []
    has_customer_access = any(
        d.allowed and (
            k in ("customer.view", "customer.manage", "customers")
            or k.startswith("customers.")
            or k.startswith("customer.")
        )
        for k, d in decisions.items()
    )
    insp = None
    if db is not None:
        from sqlalchemy import inspect as sa_inspect
        insp = sa_inspect(db)

    if has_customer_access and _v2_table_has_columns(insp, "mst_customers", {
        "tenant_id", "branch_id", "client_record_id", "customer_code",
        "customer_name", "phone_e164", "status", "record_version",
    }):
        allowed.append("customer")

    has_branch_settings = _v2_table_has_columns(insp, "ops_branch_settings", {
        "tenant_id", "branch_id", "record_uid", "setting_code", "owner_scope",
        "config_version", "value_json", "record_version", "modified_at_ms",
        "deleted_at_ms",
    })
    has_work_items = _v2_table_has_columns(insp, "ops_work_items", {
        "tenant_id", "branch_id", "record_uid", "source_kind", "source_uid",
        "action_code", "state", "requested_by", "assignee_uid", "decided_by",
        "reason", "request_key", "record_version", "modified_at_ms",
        "deleted_at_ms",
    })
    has_admin_access = any(
        d.allowed and (k == "admin.view" or k.startswith("admin."))
        for k, d in decisions.items()
    )
    has_inventory_access = any(
        d.allowed and (k == "inventory.view" or k.startswith("inventory."))
        for k, d in decisions.items()
    )

    # Every active branch device needs branch settings (tax, invoice, receipt,
    # session policy, stock policy) for offline billing & POS operation.
    if has_branch_settings:
        allowed.append("branch_settings")
    if has_work_items and (has_admin_access or has_inventory_access):
        allowed.append("work_items")

    if has_inventory_access:
        if _v2_table_has_columns(insp, "mst_units", {
            "unit_id", "unit_code", "unit_name", "unit_symbol",
            "quantity_decimals", "status",
        }):
            allowed.append("inv_unit")
        if _v2_table_has_columns(insp, "mst_categories", {
            "category_id", "category_code", "category_name",
            "parent_category_id", "sort_order", "status",
        }):
            allowed.append("inv_category")
        if (
            _v2_table_has_columns(insp, "mst_products", {
                "product_id", "product_code", "product_name", "product_type",
                "barcode", "description", "category_id", "unit_id",
                "track_stock", "status",
            })
            and "inv_unit" in allowed
            and "inv_category" in allowed
        ):
            allowed.append("inv_product")
        if (
            _v2_table_has_columns(insp, "mst_branch_products", {
                "tenant_id", "branch_id", "product_id", "selling_price",
                "cost_price_paise", "reorder_level_milli", "is_available",
                "record_version",
            })
            and "inv_product" in allowed
        ):
            allowed.append("inv_branch_item")
        if (
            _v2_table_has_columns(insp, "inv_stock_movements", {
                "movement_id", "document_id", "document_line_id", "tenant_id",
                "branch_id", "product_id", "movement_type", "quantity_change",
            })
            and _v2_table_has_columns(insp, "ops_documents", {
                "document_id", "tenant_id", "branch_id", "doc_type",
                "doc_number", "request_key", "doc_status", "created_by_user_id",
            })
            and _v2_table_has_columns(insp, "ops_document_items", {
                "line_id", "document_id", "tenant_id", "branch_id",
                "line_number", "product_id", "product_name_snapshot",
                "unit_symbol_snapshot", "quantity",
            })
            and _v2_table_has_columns(insp, "inv_stock_balances", {
                "tenant_id", "branch_id", "product_id", "on_hand_qty",
                "balance_version",
            })
            and "inv_branch_item" in allowed
        ):
            allowed.append("inv_stock_movement")
        if _v2_table_has_columns(insp, "mst_unit_conversions", {
            "tenant_id", "branch_id", "record_uid", "item_uid",
            "from_unit_uid", "to_unit_uid", "numerator", "denominator",
            "effective_ms", "record_version", "modified_at_ms",
        }):
            allowed.append("inv_unit_conversion")
        if _v2_table_has_columns(insp, "inv_stock_reservations", {
            "tenant_id", "branch_id", "record_uid", "item_uid",
            "source_line_uid", "bucket", "qty_milli", "state",
            "expires_ms", "record_version", "modified_at_ms",
        }):
            allowed.append("inv_stock_reservation")
        if _v2_table_has_columns(insp, "inv_stock_cost_entries", {
            "tenant_id", "branch_id", "record_uid", "movement_uid",
            "layer_ref", "item_uid", "qty_delta_milli",
            "value_delta_paise", "event_ms", "record_version",
            "modified_at_ms",
        }):
            allowed.append("inv_stock_cost")

    if _v2_financial_ready(insp) and any(
        d.allowed and k.startswith("sales.") for k, d in decisions.items()
    ):
        allowed.append("sales_document")
    for domain, prefix, table in [
        ("cash_register", "cash.", "fin_cash_sessions"),
        ("credit_obligation", "credit.", "crd_obligations"),
    ]:
        if (
            _v2_financial_ready(insp, domain)
            and _v2_table_has_columns(insp, table, {"tenant_id", "branch_id"})
            and any(d.allowed and k.startswith(prefix) for k, d in decisions.items())
        ):
            allowed.append(domain)

    # Extended module domains gated by both policy and real hosting table readiness.
    extended_specs = (
        ("supplier", ("suppliers.", "supplier."), "mst_suppliers", {"tenant_id", "supplier_code"}),
        ("supplier_catalog", ("suppliers.", "supplier."), "sup_catalog_lines", {"tenant_id", "branch_id", "record_uid"}),
        ("crm_group", ("customers.", "customer."), "crm_groups", {"tenant_id", "branch_id", "record_uid"}),
        ("crm_engagement", ("customers.", "customer."), "crm_interactions", {"tenant_id", "branch_id", "record_uid"}),
        ("order_document", ("orders.", "order."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("purchase_document", ("purchase.", "purchases."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("return_document", ("returns.", "return."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("expense_entry", ("expenses.", "expense."), "fin_expenses", {"tenant_id", "branch_id", "expense_code"}),
        ("staff_hr", ("employees.", "employee.", "staff."), "hrm_staff_leave_entries", {"tenant_id", "branch_id", "record_uid"}),
        ("branch_ops", ("branches.", "branch."), "ops_document_steps", {"tenant_id", "branch_id", "record_uid"}),
        ("asset_ops", ("assets.", "asset."), "ops_branch_resources", {"tenant_id", "branch_id", "record_uid"}),
        ("report_def", ("reports.", "report."), "rpt_definitions", {"tenant_id", "branch_id", "record_uid"}),
    )
    for domain, prefixes, table, req_cols in extended_specs:
        if (
            _v2_table_has_columns(insp, table, req_cols)
            and any(d.allowed and any(k.startswith(p) for p in prefixes) for k, d in decisions.items())
        ):
            allowed.append(domain)

    if (has_request_context() and request.headers.get("X-Kallah-Regional-Names") == "1"
            and _v2_table_has_columns(insp, "mst_regional_names", {
        "tenant_id", "branch_id", "record_uid", "entity_type", "entity_uid",
        "entity_host_key", "name_field", "name", "regional_name", "regional_language",
        "source_name_hash", "translation_origin", "actor_uid", "record_version",
        "modified_at_ms", "deleted_at_ms",
    })):
        allowed.extend(domain for domain, parent in V2_REGIONAL_NAME_PARENTS.items() if parent in allowed)
    return sorted(d for d in set(allowed) if d in V2_ENABLED_DOMAINS)


def _v2_verify_scope(payload: dict, scope: dict, installation_uid: str, epoch: str | None = None):
    if (str(payload.get("tenant_uid", "")) != str(scope["tid"])
            or str(payload.get("branch_uid", "")) != str(scope["bid"])
            or str(payload.get("device_uid", "")) != str(scope["did"])
            or str(payload.get("installation_uid", "")) != installation_uid):
        raise ApiError(403, "SCOPE_MISMATCH", "Request scope does not match authenticated installation")
    if epoch is not None and str(payload.get("epoch", "")) != epoch:
        raise ApiError(410, "REPLICA_EPOCH_MISMATCH", "Replica epoch changed; snapshot recovery required")


def _v2_scope_envelope(scope: dict, installation_uid: str, epoch: str) -> dict:
    return {
        "installation_uid": installation_uid,
        "tenant_uid": str(scope["tid"]),
        "branch_uid": str(scope["bid"]),
        "device_uid": str(scope["did"]),
        "epoch": epoch,
    }


def _v2_stream_domains(stream: str, enabled: list[str]) -> set[str]:
    if not isinstance(stream, str) or not stream or len(stream) > 64:
        raise ApiError(400, "INVALID_STREAM", "Invalid replica stream")
    if stream == "general":
        return set(enabled)
    if stream.startswith("page:"):
        page = stream[5:]
        domains = V2_PAGE_DOMAINS.get(page)
        if not domains:
            raise ApiError(400, "UNSUPPORTED_STREAM", "Unsupported page stream")
        return set(enabled) & set(domains)
    raise ApiError(400, "INVALID_STREAM", "Unsupported replica stream")


def v2_capabilities(session: dict) -> dict:
    from app.core.business_access import load_business_policy
    from app.core.device_crypto import lease_public_key_hex
    engine = get_engine()
    with engine.begin() as db:
        has_v2 = _v2_has_schema(db)
        has_cmd = _v2_has_device_commands_table(db)
        try:
            lease_public_key_hex()
            has_signing_key = True
        except RuntimeError:
            has_signing_key = False
        if not has_v2:
            scope, _, _ = load_business_policy(db, session)
            dev = db.execute(text("""
                SELECT installation_instance_id FROM org_devices
                WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
            """), scope).mappings().first()
            inst = (dev["installation_instance_id"] or "").strip() if dev else ""
            return {
                "contract_version": V2_CONTRACT_VERSION,
                "schema_min": V2_SCHEMA_MIN,
                "schema_max": V2_SCHEMA_MAX,
                "tenant_id": scope["tid"],
                "branch_id": scope["bid"],
                "device_id": scope["did"],
                "installation_uid": inst,
                "epoch": None,
                "filter_version": V2_FILTER_VERSION,
                "domains": [],
                "business_writes": False,
                "device_commands": bool(has_cmd and has_signing_key and inst),
            }
        scope, _, decisions, _, installation_uid, branch = _v2_load_context(
            db, session, lock_branch=False, engine=engine
        )
        epoch = _v2_ensure_epoch(db, scope, branch)
        domains = _v2_enabled_domains_for_policy(decisions, db)
        return {
            "contract_version": V2_CONTRACT_VERSION,
            "schema_min": V2_SCHEMA_MIN,
            "schema_max": V2_SCHEMA_MAX,
            "tenant_id": scope["tid"],
            "branch_id": scope["bid"],
            "device_id": scope["did"],
            "installation_uid": installation_uid,
            "epoch": epoch,
            "filter_version": V2_FILTER_VERSION,
            "domains": domains,
            **({"canonical_graph_version": 1} if set(domains) & _V2_FINANCIAL_DOMAINS else {}),
            "business_writes": bool(domains and has_signing_key),
            "device_commands": bool(has_cmd and has_signing_key),
        }


_REGIONAL_ENTITIES = {
    "PRODUCT": ("inv_product", "mst_products", "product_id", "product_name", "inventory.products.create_product"),
    "CATEGORY": ("inv_category", "mst_categories", "category_id", "category_name", "inventory.categories_units.list_categories"),
    "CUSTOMER": ("customer", "mst_customers", "customer_id", "customer_name", "customers.customer_directory.add_customer"),
    "SUPPLIER": ("supplier", "mst_suppliers", "supplier_id", "supplier_name", "suppliers.supplier_directory.create_supplier"),
}
_REGIONAL_LANGUAGES = frozenset({"ta", "hi", "ml", "te", "kn", "mr", "bn"})


def _v2_regional_authorized(decisions, session, domain, body, function):
    fields = body.get("fields")
    if not isinstance(fields, dict):
        return False
    entity = fields.get("entity_type")
    registered = _REGIONAL_ENTITIES.get(entity)
    if not registered or domain != "regional_name_" + entity.lower() or function != registered[4]:
        return False
    if entity in ("PRODUCT", "CATEGORY"):
        return _v2_authorize_inventory_command(decisions, session, registered[0], function)
    if entity == "SUPPLIER":
        return _v2_authorize_module_command(decisions, session, "supplier", function)
    decision = decisions.get(function)
    if decision is not None:
        return bool(decision.allowed)
    if any(k.startswith("customers.") and k.count(".") >= 2 for k in decisions):
        return False
    return bool(getattr(decisions.get("customer.manage"), "allowed", False))


def _v2_regional_source(db, scope, entity, uid):
    kind, table, idcol, namecol, _ = _REGIONAL_ENTITIES[entity]
    if entity == "SUPPLIER":
        from app.modules.suppliers.service import legacy_client
        identity = _v2_get_identity(db, scope["bid"], kind, uid)
        if identity and int(identity["tenant_id"]) != int(scope["tid"]):
            _v2_projection_required("Supplier regional name scope mismatch")
        host = str(identity["host_key"]) if identity else ""
        # Existing supplier masters are tenant owned; names remain branch owned.
        rows = db.execute(text("SELECT supplier_id,supplier_name,client_record_id FROM mst_suppliers "
                               "WHERE tenant_id=:tid ORDER BY supplier_id LIMIT 10001"), scope).mappings().all()
        if len(rows) > 10000:
            _v2_projection_required("Supplier identity index required")
        matches = [row for row in rows if str(row["supplier_id"]) == host or
                   (not host and (row["client_record_id"] or legacy_client(scope["tid"], row["supplier_id"])) == uid)]
        if len(matches) != 1:
            _v2_projection_required("Regional supplier parent is unavailable")
        return str(matches[0][idcol]), str(matches[0][namecol])
    if entity == "CATEGORY":
        identity = _v2_get_identity(db, scope["bid"], kind, uid)
        if identity and int(identity["tenant_id"]) != int(scope["tid"]):
            _v2_projection_required("Regional name identity scope mismatch")
        host = str(identity["host_key"]) if identity else ""
        if not host and uid.startswith("host:cat:") and uid[9:].isdigit():
            host = uid[9:]
        if not host.isdigit():
            _v2_projection_required("Regional category parent is not available yet")
        # Categories are existing shared canonical masters. The translation itself
        # is always tenant/branch owned; no category master is modified here.
        row = db.execute(text("SELECT category_id,category_name FROM mst_categories WHERE category_id=:id"),
                         {"id": int(host)}).mappings().first()
        if row is None:
            _v2_projection_required("Regional category parent is unavailable")
        return str(row[idcol]), str(row[namecol])
    row = _v2_graph_host(db, scope, kind, uid, table, idcol)
    return str(row[idcol]), str(row[namecol])


def _v2_regional_aggregate(row):
    fields = ("entity_type", "entity_uid", "name_field", "name", "regional_name",
              "regional_language", "source_name_hash", "translation_origin", "actor_uid",
              "record_version", "modified_at_ms", "deleted_at_ms")
    return {**{key: row[key] for key in fields}, "deleted": row["deleted_at_ms"] is not None}


def _v2_validate_regional_snapshot(value):
    if value is None:
        return
    if not isinstance(value, str) or len(value.encode('utf-8')) > 8192:
        _v2_projection_required("Invalid regional name snapshot")
    try:
        names = json.loads(value)
    except (ValueError, TypeError):
        _v2_projection_required("Invalid regional name snapshot")
    if (not isinstance(names, dict) or not set(names).issubset(_REGIONAL_LANGUAGES)
            or any(not isinstance(name, str) or not 1 <= len(name) <= 180
                   or re.search(r"[\x00-\x1f\x7f]", name) for name in names.values())):
        _v2_projection_required("Invalid regional name snapshot")


def _v2_apply_regional_name(db, scope, aggregate_uid, body, base_revision, now_ms):
    fields = body.get("fields")
    if body.get("action") not in ("upsert", "archive") or not isinstance(fields, dict):
        return "REJECTED", None, None, None
    expected = {"entity_type", "entity_uid", "name_field", "name", "regional_name",
                "regional_language", "source_name_hash", "translation_origin"}
    if set(fields) != expected or any(not isinstance(v, str) for v in fields.values()):
        return "REJECTED", None, None, None
    entity = fields["entity_type"]
    if (entity not in _REGIONAL_ENTITIES or fields["name_field"] != "name"
            or fields["regional_language"] not in _REGIONAL_LANGUAGES
            or fields["translation_origin"] not in ("MANUAL", "AUTO")
            or not V2_IDENTIFIER_RE.fullmatch(fields["entity_uid"])
            or any(not 1 <= len(fields[k]) <= 180 or fields[k] != fields[k].strip()
                   or re.search(r"[\x00-\x1f\x7f]", fields[k]) for k in ("name", "regional_name"))
            or fields["source_name_hash"] != hashlib.sha256(fields["name"].encode("utf-8")).hexdigest()):
        return "REJECTED", None, None, None
    host, actual_name = _v2_regional_source(db, scope, entity, fields["entity_uid"])
    force_overwrite = body.get("force_overwrite") is True
    if body["action"] == "upsert" and actual_name.strip() != fields["name"]:
        if force_overwrite:
            fields = {
                **fields,
                "name": actual_name.strip(),
                "source_name_hash": hashlib.sha256(actual_name.strip().encode("utf-8")).hexdigest(),
            }
        else:
            return "CONFLICT", None, None, None
    existing = db.execute(text("""
        SELECT * FROM mst_regional_names
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    identity = _v2_get_identity(db, scope["bid"], "regional_name_" + entity.lower(), aggregate_uid)
    if identity and int(identity["tenant_id"]) != int(scope["tid"]):
        _v2_projection_required("Regional name scope mismatch")
    known = int(identity["server_revision"]) if identity else int(existing["record_version"]) if existing else 0
    if base_revision != known and not force_overwrite:
        return "CONFLICT", None, None, None
    if existing and any(existing[k] != fields[k] for k in ("entity_type", "entity_uid", "name_field", "regional_language")):
        return "REJECTED", None, None, None
    duplicate = db.execute(text("""
        SELECT record_uid, record_version FROM mst_regional_names WHERE tenant_id=:tid AND branch_id=:bid
          AND entity_type=:entity_type AND entity_host_key=:host AND name_field=:name_field
          AND regional_language=:regional_language AND record_uid<>:ruid
    """), {**scope, **fields, "host": host, "ruid": aggregate_uid}).mappings().first()
    target_uid = aggregate_uid
    if duplicate:
        if not force_overwrite:
            return "CONFLICT", None, None, None
        target_uid = str(duplicate["record_uid"])
        existing = db.execute(text("""
            SELECT * FROM mst_regional_names
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {**scope, "ruid": target_uid}).mappings().first()
        identity = _v2_get_identity(db, scope["bid"], "regional_name_" + entity.lower(), target_uid)
        known = max(
            known,
            int(identity["server_revision"]) if identity else int(existing["record_version"]) if existing else 0,
        )
    if body["action"] == "archive" and existing is None:
        return "CONFLICT", None, None, None
    values = {**fields, "tenant_id": scope["tid"], "branch_id": scope["bid"],
              "record_uid": target_uid, "entity_host_key": host, "actor_uid": str(scope["uid"]),
              "record_version": known + 1, "modified_at_ms": now_ms,
              "deleted_at_ms": now_ms if body["action"] == "archive" else None}
    if existing is None:
        columns = list(values)
        db.execute(text("INSERT INTO mst_regional_names (" + ",".join(columns) + ") VALUES (" +
                        ",".join(":" + k for k in columns) + ")"), values)
    else:
        update = ",".join(k + "=:" + k for k in values if k not in ("tenant_id", "branch_id", "record_uid"))
        db.execute(text("UPDATE mst_regional_names SET " + update +
                        " WHERE tenant_id=:tenant_id AND branch_id=:branch_id AND record_uid=:record_uid"), values)
    _v2_upsert_identity(db, scope, "regional_name_" + entity.lower(), target_uid,
                       target_uid, known + 1, now_ms, identity)
    agg_out = _v2_regional_aggregate(values)
    if target_uid != aggregate_uid:
        agg_out["_canonical_aggregate_uid"] = target_uid
    return "APPLIED", known + 1, agg_out, dict(existing) if existing else None


def _v2_apply_branch_settings(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
    if body_obj.get("action") != "upsert":
        return "REJECTED", None, None, None
    setting_code = str(body_obj.get("setting_code") or "").strip()
    value = body_obj.get("value")
    if setting_code not in REPLICABLE_BRANCH_SETTING_KEYS or not isinstance(value, dict):
        return "REJECTED", None, None, None
    canonical_uid = f"bset:{scope['bid']}:{setting_code}"[:128]
    identity = db.execute(text("""
        SELECT record_uid, entity_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    if identity is None and canonical_uid != aggregate_uid:
        identity = db.execute(text("""
            SELECT record_uid, entity_uid, host_key, server_revision
            FROM syn_replica_identity
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
        """), {"tid": scope["tid"], "bid": scope["bid"], "uid": canonical_uid}).mappings().first()

    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    existing = db.execute(text("""
        SELECT record_uid, config_version, value_json
        FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid
          AND owner_scope='BRANCH' AND setting_code=:code
        LIMIT 1
    """), {**scope, "code": setting_code}).mappings().first()
    if identity is None and existing is not None:
        identity = db.execute(text("""
            SELECT record_uid, entity_uid, host_key, server_revision
            FROM syn_replica_identity
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND host_key=:hkey
            LIMIT 1
        """), {"tid": scope["tid"], "bid": scope["bid"], "hkey": str(existing["record_uid"])}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["config_version"]) if existing is not None else 0)
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None
    if existing is None:
        host_uid = canonical_uid if aggregate_uid.startswith("setting:") else aggregate_uid[:128]
        cfg_ver = 1
        db.execute(text("""
            INSERT INTO ops_branch_settings
            (tenant_id, branch_id, record_uid, setting_code, owner_scope,
             config_version, value_json, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :code, 'BRANCH', 1, :vjson, 1, :now, NULL)
        """), {**scope, "ruid": host_uid, "code": setting_code, "vjson": encoded, "now": now_ms})
    else:
        host_uid = str(existing["record_uid"])
        cfg_ver = int(existing["config_version"]) + 1
        db.execute(text("""
            UPDATE ops_branch_settings
            SET value_json=:vjson, config_version=:cver,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=NULL
            WHERE branch_id=:bid AND record_uid=:ruid
        """), {"vjson": encoded, "cver": cfg_ver, "now": now_ms,
               "bid": scope["bid"], "ruid": host_uid})

    new_rev = known_rev + 1
    stored_uid = canonical_uid if aggregate_uid.startswith(("setting:", "bset:")) else aggregate_uid[:128]
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": stored_uid,
               "hkey": host_uid, "srev": new_rev, "now": now_ms})
    else:
        next_entity_uid = str(identity["entity_uid"])
        if next_entity_uid.startswith("setting:"):
            # Normalize legacy setting:<bid>:<code> identity to canonical bset:<bid>:<code>
            # only if no separate canonical row exists.
            other = db.execute(text("""
                SELECT 1 FROM syn_replica_identity
                WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
                  AND record_uid<>:iruid
                LIMIT 1
            """), {"bid": scope["bid"], "uid": canonical_uid, "iruid": str(identity["record_uid"])}).first()
            if other is None:
                next_entity_uid = canonical_uid
        db.execute(text("""
            UPDATE syn_replica_identity
            SET entity_uid=:euid, host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND record_uid=:iruid
        """), {"bid": scope["bid"], "euid": next_entity_uid, "hkey": host_uid, "srev": new_rev,
               "now": now_ms, "iruid": str(identity["record_uid"])})
        stored_uid = next_entity_uid
    aggregate = {
        "setting_code": setting_code,
        "owner_scope": "BRANCH",
        "config_version": cfg_ver,
        "value": value,
        "deleted": False,
    }
    if stored_uid != aggregate_uid:
        aggregate["_canonical_aggregate_uid"] = stored_uid
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_work_items(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    action = body_obj.get("action")
    if action not in ("upsert", "cancel"):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='work_items' AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "uid": aggregate_uid}).mappings().first()

    existing = db.execute(text("""
        SELECT record_uid, source_kind, source_uid, action_code, state,
               requested_by, assignee_uid, reason, request_key, record_version
        FROM ops_work_items
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        LIMIT 1
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None

    if action == "cancel":
        if existing is None:
            return "REJECTED", None, None, None
        db.execute(text("""
            UPDATE ops_work_items
            SET state='CANCELLED', record_version=record_version+1, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {**scope, "ruid": aggregate_uid, "now": now_ms})
    else:
        fields = body_obj.get("fields")
        if not isinstance(fields, dict):
            return "REJECTED", None, None, None
        source_kind = str(fields.get("source_kind") or "").strip()[:64]
        source_uid = str(fields.get("source_uid") or "").strip()[:128]
        action_code = str(fields.get("action_code") or "").strip()[:64]
        state = str(fields.get("state") or "PENDING_REVIEW").strip()[:64]
        requested_by = str(fields.get("requested_by") or f"user:{scope['uid']}").strip()[:128]
        assignee_uid = fields.get("assignee_uid")
        if assignee_uid is not None:
            assignee_uid = str(assignee_uid).strip()[:128] or None
        decided_by = fields.get("decided_by")
        if decided_by is not None:
            decided_by = str(decided_by).strip()[:128] or None
        if decided_by is not None and decided_by == requested_by:
            return "REJECTED", None, None, None
        reason = fields.get("reason")
        if reason is not None:
            reason = str(reason).strip()[:250] or None
        request_key = str(fields.get("request_key") or f"wi:{aggregate_uid}")[:128]
        if not source_kind or not source_uid or not action_code:
            return "REJECTED", None, None, None
        if existing is None:
            db.execute(text("""
                INSERT INTO ops_work_items
                (tenant_id, branch_id, record_uid, source_kind, source_uid, action_code,
                 state, requested_by, assignee_uid, decided_by, reason, request_key,
                 record_version, modified_at_ms)
                VALUES (:tid, :bid, :ruid, :skind, :suid, :acode, :state, :reqby,
                        :assign, :decby, :reason, :rkey, 1, :now)
            """), {
                **scope, "ruid": aggregate_uid, "skind": source_kind,
                "suid": source_uid, "acode": action_code, "state": state,
                "reqby": requested_by, "assign": assignee_uid, "decby": decided_by,
                "reason": reason, "rkey": request_key, "now": now_ms,
            })
        else:
            db.execute(text("""
                UPDATE ops_work_items
                SET state=:state, assignee_uid=:assign, decided_by=:decby,
                    reason=:reason, record_version=record_version+1, modified_at_ms=:now
                WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
            """), {
                **scope, "ruid": aggregate_uid, "state": state,
                "assign": assignee_uid, "decby": decided_by,
                "reason": reason, "now": now_ms,
            })

    updated = db.execute(text("""
        SELECT record_uid, source_kind, source_uid, action_code, state,
               requested_by, assignee_uid, decided_by, reason, request_key, record_version
        FROM ops_work_items
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().one()
    new_rev = known_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'work_items', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": aggregate_uid,
               "hkey": aggregate_uid, "srev": new_rev, "now": now_ms})
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET server_revision=:srev, record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='work_items' AND entity_uid=:uid
        """), {"bid": scope["bid"], "srev": new_rev, "now": now_ms, "uid": aggregate_uid})
    aggregate = {
        "record_uid": updated["record_uid"],
        "source_kind": updated["source_kind"],
        "source_uid": updated["source_uid"],
        "action_code": updated["action_code"],
        "state": updated["state"],
        "requested_by": updated["requested_by"],
        "assignee_uid": updated["assignee_uid"],
        "decided_by": updated["decided_by"],
        "reason": updated["reason"],
        "request_key": updated["request_key"],
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_paise_to_decimal_str(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    a = abs(paise)
    return f"{sign}{a // 100}.{a % 100:02d}"


def _v2_decimal_to_paise(val) -> int:
    from decimal import Decimal
    if val is None:
        return 0
    return int((Decimal(str(val)) * 100).quantize(Decimal("1")))


def _v2_milli_to_decimal_str(milli: int) -> str:
    sign = "-" if milli < 0 else ""
    a = abs(milli)
    return f"{sign}{a // 1000}.{a % 1000:03d}"


def _v2_decimal_to_milli(val) -> int:
    from decimal import Decimal
    if val is None:
        return 0
    return int((Decimal(str(val)) * 1000).quantize(Decimal("1")))


def _v2_get_identity(db, branch_id: int, kind: str, uid: str):
    return db.execute(text("""
        SELECT tenant_id, record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind=:kind AND entity_uid=:uid
    """), {"bid": branch_id, "kind": kind, "uid": uid}).mappings().first()


def _v2_inventory_revision(db, scope, kind, uid, identity, host_key,
                           snapshot_uid, snapshot_revision):
    if identity is not None:
        return int(identity["server_revision"])
    if host_key is None:
        return None if uid.startswith("host:") else 0
    claimed = db.execute(text("""
        SELECT 1 FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind=:kind AND host_key=:key
    """), {**scope, "kind": kind, "key": str(host_key)}).first()
    if claimed is not None:
        return None
    # The snapshot projects older canonical rows before an identity exists.
    # Their server-derived UID must accept the revision sent in that snapshot.
    if uid.startswith("host:"):
        return snapshot_revision if uid == snapshot_uid else None
    return 0


def _v2_upsert_identity(db, scope: dict, kind: str, uid: str, host_key: str, new_rev: int, now_ms: int, existing):
    from uuid import uuid4
    if existing is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, :kind, :uid, :hkey, :srev, 1, :now)
        """), {
            **scope, "ruid": str(uuid4()), "kind": kind, "uid": uid,
            "hkey": host_key, "srev": new_rev, "now": now_ms,
        })
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind=:kind AND entity_uid=:uid
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "kind": kind, "uid": uid,
            "hkey": host_key, "srev": new_rev, "now": now_ms,
        })


def _v2_table_cols(db, table_name: str) -> set[str]:
    return _v2_schema_table_cols(db, table_name) or set()


def _v2_authorize_inventory_command(decisions, session: dict, agg_kind: str, fn_key: str) -> bool:
    """Fail-closed authorization for Inventory v2 commands."""
    role = str(session.get("role_code") or "").strip().lower()
    if role not in ("owner", "manager", "senior_employee", "employee"):
        return False
    exact = decisions.get(fn_key)
    if exact is not None:
        return bool(exact.allowed)
    # Only enforce strict 3-part-only mode when canonical Inventory write keys
    # are seeded in org_features; legacy/outdated feature catalogs fall back cleanly.
    canonical_write_seeded = any(
        k in decisions
        for k in (
            "inventory.products.create_product",
            "inventory.count_adjust.post_adjustment",
            "inventory.stock_ledger.idempotent_posting",
        )
    )
    if canonical_write_seeded:
        return False
    parts = fn_key.split(".")
    if len(parts) >= 2 and parts[0] == "inventory":
        sub = decisions.get(f"inventory.{parts[1]}")
        if sub is not None:
            return bool(sub.allowed and (role in ("owner", "manager") or sub.reason_code == "ROLE_GRANTED"))
    legacy_key = (
        "inventory.adjust"
        if agg_kind in ("inv_stock_movement", "inv_stock_cost", "inv_stock_reservation")
        else "inventory.manage"
    )
    legacy = decisions.get(legacy_key)
    if legacy is not None:
        return bool(legacy.allowed)
    any_inv_allowed = any(
        k.lower().startswith("inventory.") and bool(d.allowed)
        for k, d in decisions.items()
    )
    return bool(role in ("owner", "manager") and any_inv_allowed)


def _v2_apply_inv_unit(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_unit", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    code = str(fields.get("unit_code") or "").strip()[:20]
    name = str(fields.get("unit_name") or "").strip()[:60]
    symbol = str(fields.get("unit_symbol") or code).strip()[:16]
    prec = fields.get("decimal_precision", 3)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not code or not name or not symbol or type(prec) is not int or not 0 <= prec <= 3:
        return "REJECTED", None, None, None

    uid_int = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if uid_int is not None:
        ex = db.execute(text(
            "SELECT unit_id, unit_code, unit_name, unit_symbol, quantity_decimals, status "
            "FROM mst_units WHERE unit_id=:id"
        ), {"id": uid_int}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if uid_int is None:
        by_code = db.execute(text(
            "SELECT unit_id, unit_code, unit_name, unit_symbol, quantity_decimals, status "
            "FROM mst_units WHERE unit_code=:code"
        ), {"code": code}).mappings().first()
        if by_code is not None:
            uid_int = int(by_code["unit_id"])
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_unit", aggregate_uid, identity, uid_int,
        f"host:unit:{uid_int}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    status_str = "active" if is_active == 1 else "inactive"
    if uid_int is None:
        uid_int = db.execute(text("""
            INSERT INTO mst_units (unit_code, unit_name, unit_symbol, quantity_decimals, status)
            VALUES (:code, :name, :sym, :prec, :st)
        """), {"code": code, "name": name, "sym": symbol, "prec": prec, "st": status_str}).lastrowid
    else:
        # Multi-tenant guard: never let one tenant archive or mutate a global unit
        # actively mapped to another tenant.
        other_tenant = db.execute(text("""
            SELECT 1 FROM syn_replica_identity
            WHERE entity_kind='inv_unit' AND host_key=:hkey AND tenant_id<>:tid
            LIMIT 1
        """), {"hkey": str(uid_int), "tid": scope["tid"]}).first()
        if other_tenant is not None and (
            deleted or is_active == 0 or before_img is None
            or before_img.get("unit_name") != name or int(before_img.get("quantity_decimals", prec)) != prec
        ):
            return "CONFLICT", None, None, None
        dup = db.execute(text(
            "SELECT unit_id FROM mst_units WHERE unit_code=:code AND unit_id<>:id"
        ), {"code": code, "id": uid_int}).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_units
            SET unit_name=:name, unit_symbol=:sym, quantity_decimals=:prec, status=:st
            WHERE unit_id=:id
        """), {"name": name, "sym": symbol, "prec": prec, "st": status_str, "id": uid_int})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_unit", aggregate_uid, str(uid_int), new_rev, now_ms, identity)
    aggregate = {
        "unit_uid": aggregate_uid,
        "unit_code": code,
        "unit_name": name,
        "unit_symbol": symbol,
        "decimal_precision": prec,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_resolve_category_id(db, branch_id: int, cat_uid: str | None, cat_code: str | None) -> int | None:
    if cat_uid:
        ident = _v2_get_identity(db, branch_id, "inv_category", cat_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if cat_code:
        row = db.execute(text(
            "SELECT category_id FROM mst_categories WHERE category_code=:code LIMIT 1"
        ), {"code": cat_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_apply_inv_category(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_category", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    code = str(fields.get("category_code") or "").strip()[:40]
    name = str(fields.get("name") or "").strip()[:120]
    parent_uid = str(fields.get("parent_category_uid") or "").strip() or None
    parent_code = str(fields.get("parent_category_code") or "").strip() or None
    sort_order = fields.get("sort_order", 0)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not code or not name or type(sort_order) is not int or sort_order < 0:
        return "REJECTED", None, None, None
    if parent_uid is not None and parent_uid == aggregate_uid:
        return "REJECTED", None, None, None

    cid = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if cid is not None:
        ex = db.execute(text(
            "SELECT category_id, category_code, category_name, parent_category_id, sort_order, status "
            "FROM mst_categories WHERE category_id=:id"
        ), {"id": cid}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if cid is None:
        by_code = db.execute(text(
            "SELECT category_id, category_code, category_name, parent_category_id, sort_order, status "
            "FROM mst_categories WHERE category_code=:code"
        ), {"code": code}).mappings().first()
        if by_code is not None:
            cid = int(by_code["category_id"])
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_category", aggregate_uid, identity, cid,
        f"host:cat:{cid}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    parent_id = None
    if parent_uid or parent_code:
        parent_id = _v2_resolve_category_id(db, scope["bid"], parent_uid, parent_code)
        if parent_id is None:
            return "REJECTED", None, None, None
        if cid is not None:
            if parent_id == cid:
                return "REJECTED", None, None, None
            walk = parent_id
            for _ in range(32):
                prow = db.execute(text(
                    "SELECT parent_category_id FROM mst_categories WHERE category_id=:id"
                ), {"id": walk}).first()
                if prow is None or prow[0] is None:
                    break
                walk = int(prow[0])
                if walk == cid:
                    return "REJECTED", None, None, None

    status_str = "active" if is_active == 1 else "inactive"
    if cid is None:
        cid = db.execute(text("""
            INSERT INTO mst_categories (category_code, category_name, parent_category_id, sort_order, status)
            VALUES (:code, :name, :pid, :ord, :st)
        """), {"code": code, "name": name, "pid": parent_id, "ord": sort_order, "st": status_str}).lastrowid
    else:
        dup = db.execute(text(
            "SELECT category_id FROM mst_categories WHERE category_code=:code AND category_id<>:id"
        ), {"code": code, "id": cid}).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_categories
            SET category_name=:name, parent_category_id=:pid, sort_order=:ord, status=:st
            WHERE category_id=:id
        """), {"name": name, "pid": parent_id, "ord": sort_order, "st": status_str, "id": cid})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_category", aggregate_uid, str(cid), new_rev, now_ms, identity)
    aggregate = {
        "category_uid": aggregate_uid,
        "category_code": code,
        "name": name,
        "parent_category_uid": parent_uid,
        "parent_category_code": parent_code,
        "sort_order": sort_order,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_ensure_uncategorized_id(db) -> int:
    row = db.execute(text(
        "SELECT category_id FROM mst_categories WHERE category_code='UNCATEGORIZED' LIMIT 1"
    )).first()
    if row is not None:
        return int(row[0])
    return int(db.execute(text("""
        INSERT INTO mst_categories (category_code, category_name, parent_category_id, sort_order, status)
        VALUES ('UNCATEGORIZED', 'Uncategorized', NULL, 0, 'active')
    """)).lastrowid)


def _v2_resolve_unit_id(db, branch_id: int, unit_uid: str | None, unit_code: str | None) -> int | None:
    if unit_uid:
        ident = _v2_get_identity(db, branch_id, "inv_unit", unit_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if unit_code:
        row = db.execute(text(
            "SELECT unit_id FROM mst_units WHERE unit_code=:code LIMIT 1"
        ), {"code": unit_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_resolve_product_id(db, scope: dict, item_uid: str | None, item_code: str | None) -> int | None:
    if item_uid:
        ident = _v2_get_identity(db, scope["bid"], "inv_product", item_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if item_code:
        row = db.execute(text("""
            SELECT p.product_id FROM mst_products p
            JOIN mst_branch_products bp ON bp.product_id=p.product_id
            WHERE bp.tenant_id=:tid AND bp.branch_id=:bid AND p.product_code=:code
        """), {**scope, "code": item_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_apply_inv_product(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_product", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_code = str(fields.get("item_code") or "").strip()[:50]
    item_name = str(fields.get("item_name") or "").strip()[:180]
    item_type = str(fields.get("item_type") or "PRODUCT").strip().upper()
    unit_uid = str(fields.get("unit_uid") or "").strip() or None
    unit_code = str(fields.get("unit_code") or "").strip() or None
    cat_uid = str(fields.get("category_uid") or "").strip() or None
    cat_code = str(fields.get("category_code") or "").strip() or None
    barcode = str(fields.get("barcode") or "").strip()[:64] or None
    description = str(fields.get("description") or "").strip()[:500] or None
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not item_code or not item_name or item_type not in ("PRODUCT", "SERVICE"):
        return "REJECTED", None, None, None

    unit_id = _v2_resolve_unit_id(db, scope["bid"], unit_uid, unit_code)
    if unit_id is None:
        return "REJECTED", None, None, None
    if cat_uid or cat_code:
        cat_id = _v2_resolve_category_id(db, scope["bid"], cat_uid, cat_code)
        if cat_id is None:
            return "REJECTED", None, None, None
    else:
        cat_id = _v2_ensure_uncategorized_id(db)

    pid = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if pid is not None:
        ex = db.execute(text(
            "SELECT product_id, product_code, product_name, product_type, barcode, description, "
            "category_id, unit_id, track_stock, status FROM mst_products WHERE product_id=:id"
        ), {"id": pid}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if pid is None:
        by_code = db.execute(text(
            "SELECT product_id, product_code, product_name, product_type, barcode, description, "
            "category_id, unit_id, track_stock, status FROM mst_products WHERE product_code=:code"
        ), {"code": item_code}).mappings().first()
        if by_code is not None:
            candidate = int(by_code["product_id"])
            branch_link = db.execute(text("""
                SELECT 1 FROM mst_branch_products
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {**scope, "pid": candidate}).first()
            if branch_link is None:
                return "CONFLICT", None, None, None
            pid = candidate
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_product", aggregate_uid, identity, pid,
        f"host:item:{pid}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    if barcode is not None:
        bc_dup = db.execute(text(
            "SELECT product_id FROM mst_products WHERE barcode=:bc AND product_id<>:pid"
        ), {"bc": barcode, "pid": pid or 0}).first()
        if bc_dup is not None:
            return "CONFLICT", None, None, None

    host_type = "goods" if item_type == "PRODUCT" else "service"
    track_stock = 1 if item_type == "PRODUCT" else 0
    status_str = "active" if is_active == 1 else "inactive"
    if pid is None:
        pid = db.execute(text("""
            INSERT INTO mst_products
            (product_code, barcode, product_name, description, category_id, unit_id,
             product_type, track_stock, status)
            VALUES (:code, :bc, :name, :desc, :cid, :uid, :ptype, :track, :st)
        """), {
            "code": item_code, "bc": barcode, "name": item_name, "desc": description,
            "cid": cat_id, "uid": unit_id, "ptype": host_type, "track": track_stock, "st": status_str,
        }).lastrowid
    else:
        dup_code = db.execute(text(
            "SELECT product_id FROM mst_products WHERE product_code=:code AND product_id<>:pid"
        ), {"code": item_code, "pid": pid}).first()
        if dup_code is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_products
            SET product_name=:name, barcode=:bc, description=:desc, category_id=:cid,
                unit_id=:uid, product_type=:ptype, track_stock=:track, status=:st
            WHERE product_id=:pid
        """), {
            "name": item_name, "bc": barcode, "desc": description, "cid": cat_id,
            "uid": unit_id, "ptype": host_type, "track": track_stock, "st": status_str, "pid": pid,
        })

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_product", aggregate_uid, str(pid), new_rev, now_ms, identity)
    aggregate = {
        "item_uid": aggregate_uid,
        "item_code": item_code,
        "item_name": item_name,
        "item_type": item_type,
        "unit_uid": unit_uid,
        "unit_code": unit_code,
        "category_uid": cat_uid,
        "category_code": cat_code,
        "barcode": barcode,
        "description": description,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_branch_item(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_branch_item", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip() or None
    item_code = str(fields.get("item_code") or "").strip() or None
    sell_paise = fields.get("selling_price_paise")
    cost_paise = fields.get("cost_price_paise", 0)
    reorder_milli = fields.get("reorder_level_milli", 0)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_avail = 0 if deleted else (0 if fields.get("is_available") in (0, False) else 1)
    if (type(sell_paise) is not int or sell_paise < 0
            or type(cost_paise) is not int or cost_paise < 0
            or type(reorder_milli) is not int or reorder_milli < 0):
        return "REJECTED", None, None, None

    pid = _v2_resolve_product_id(db, scope, item_uid, item_code)
    if pid is None:
        return "REJECTED", None, None, None

    bp_cols = _v2_table_cols(db, "mst_branch_products")
    has_ext_cols = "cost_price_paise" in bp_cols and "reorder_level_milli" in bp_cols
    existing = db.execute(text(
        "SELECT branch_id, product_id, selling_price, is_available, record_version "
        "FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
    ), {**scope, "pid": pid}).mappings().first()
    host_key = f"{scope['bid']}:{pid}"
    if identity is not None and identity["host_key"] != host_key:
        return "CONFLICT", None, None, None
    known_rev = _v2_inventory_revision(
        db, scope, "inv_branch_item", aggregate_uid, identity,
        host_key if existing is not None else None, f"host:bi:{host_key}",
        int(existing["record_version"] or 1) if existing is not None else 0,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None
    sell_str = _v2_paise_to_decimal_str(sell_paise)

    if existing is None:
        if has_ext_cols:
            db.execute(text("""
                INSERT INTO mst_branch_products
                (branch_id, tenant_id, product_id, selling_price, cost_price_paise,
                 reorder_level_milli, is_available, is_visible_online, record_version)
                VALUES (:bid, :tid, :pid, :sell, :cost, :reorder, :avail, 0, 1)
            """), {
                **scope, "pid": pid, "sell": sell_str, "cost": cost_paise,
                "reorder": reorder_milli, "avail": is_avail,
            })
        else:
            db.execute(text("""
                INSERT INTO mst_branch_products
                (branch_id, tenant_id, product_id, selling_price, is_available,
                 is_visible_online, record_version)
                VALUES (:bid, :tid, :pid, :sell, :avail, 0, 1)
            """), {**scope, "pid": pid, "sell": sell_str, "avail": is_avail})
    else:
        if has_ext_cols:
            db.execute(text("""
                UPDATE mst_branch_products
                SET selling_price=:sell, cost_price_paise=:cost, reorder_level_milli=:reorder,
                    is_available=:avail, record_version=record_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {
                **scope, "pid": pid, "sell": sell_str, "cost": cost_paise,
                "reorder": reorder_milli, "avail": is_avail,
            })
        else:
            db.execute(text("""
                UPDATE mst_branch_products
                SET selling_price=:sell, is_available=:avail, record_version=record_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {**scope, "pid": pid, "sell": sell_str, "avail": is_avail})

    from sqlalchemy import inspect as sa_inspect
    if sa_inspect(db).has_table("inv_stock_balances"):
        bal = db.execute(text(
            "SELECT product_id FROM inv_stock_balances WHERE branch_id=:bid AND product_id=:pid"
        ), {"bid": scope["bid"], "pid": pid}).first()
        if bal is None:
            db.execute(text("""
                INSERT INTO inv_stock_balances (branch_id, tenant_id, product_id, on_hand_qty, balance_version)
                VALUES (:bid, :tid, :pid, '0.000', 0)
            """), {**scope, "pid": pid})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_branch_item", aggregate_uid, host_key, new_rev, now_ms, identity)
    aggregate = {
        "branch_item_uid": aggregate_uid,
        "item_uid": item_uid,
        "item_code": item_code,
        "selling_price_paise": sell_paise,
        "cost_price_paise": cost_paise,
        "reorder_level_milli": reorder_milli,
        "is_available": is_avail,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_movement(db, scope, aggregate_uid, body_obj, base_revision, now_ms, *, engine=None):
    from sqlalchemy import inspect as sa_inspect
    if body_obj.get("action") != "post":
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_movement", aggregate_uid)
    if identity is not None or base_revision != 0:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip() or None
    item_code = str(fields.get("item_code") or "").strip() or None
    reason = str(fields.get("reason") or "").strip().upper()
    delta = fields.get("qty_delta_milli")
    movement_at_ms = fields.get("movement_at_ms", now_ms)
    notes = str(fields.get("notes") or "").strip()[:500] or None
    expected_balance = fields.get("expected_balance_milli")
    source_line_uid = str(fields.get("source_line_uid") or "").strip()[:128] or None
    source_doc_uid = str(fields.get("source_doc_uid") or "").strip()[:128] or None
    if (reason not in ("OPENING", "ADJUSTMENT", "SALE", "PURCHASE", "SALE_RETURN",
                       "PURCHASE_RETURN", "TRANSFER_OUT", "TRANSFER_IN")
            or type(delta) is not int or delta == 0
            or type(movement_at_ms) is not int):
        return "REJECTED", None, None, None
    if reason in ("OPENING", "PURCHASE", "SALE_RETURN", "TRANSFER_IN") and delta <= 0:
        return "REJECTED", None, None, None
    if reason in ("SALE", "PURCHASE_RETURN", "TRANSFER_OUT") and delta >= 0:
        return "REJECTED", None, None, None

    pid = _v2_resolve_product_id(db, scope, item_uid, item_code)
    if pid is None:
        return "REJECTED", None, None, None
    prod = db.execute(text("""
        SELECT p.product_id, p.product_name, u.unit_symbol, u.quantity_decimals
        FROM mst_branch_products bp
        JOIN mst_products p ON p.product_id=bp.product_id
        JOIN mst_units u ON u.unit_id=p.unit_id
        WHERE bp.tenant_id=:tid AND bp.branch_id=:bid AND bp.product_id=:pid
    """), {**scope, "pid": pid}).mappings().first()
    if prod is None:
        return "REJECTED", None, None, None
    decimals = int(prod["quantity_decimals"])
    if not 0 <= decimals <= 3 or abs(delta) % (10 ** (3 - decimals)) != 0:
        return "REJECTED", None, None, None

    if reason == "OPENING":
        prior = db.execute(text(
            "SELECT movement_id FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid LIMIT 1"
        ), {**scope, "pid": pid}).first()
        if prior is not None:
            return "CONFLICT", None, None, None

    has_balances = sa_inspect(db).has_table("inv_stock_balances")
    current_milli = 0
    if has_balances:
        bal_sql = (
            "SELECT on_hand_qty, balance_version FROM inv_stock_balances "
            "WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
            + (_lock_clause(engine) if engine is not None else "")
        )
        bal = db.execute(text(bal_sql), {**scope, "pid": pid}).mappings().first()
        if bal is None:
            db.execute(text("""
                INSERT INTO inv_stock_balances (branch_id, tenant_id, product_id, on_hand_qty, balance_version)
                VALUES (:bid, :tid, :pid, '0.000', 0)
            """), {**scope, "pid": pid})
            current_milli = 0
        else:
            current_milli = _v2_decimal_to_milli(bal["on_hand_qty"])
    else:
        rows = db.execute(text(
            "SELECT quantity_change FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
        ), {**scope, "pid": pid}).scalars().all()
        current_milli = sum(_v2_decimal_to_milli(v) for v in rows)

    if expected_balance is not None:
        if type(expected_balance) is not int or expected_balance != current_milli:
            return "CONFLICT", None, None, None

    if current_milli + delta < 0:
        allow_neg = False
        if sa_inspect(db).has_table("ops_branch_settings"):
            sp = db.execute(text("""
                SELECT value_json FROM ops_branch_settings
                WHERE tenant_id=:tid AND branch_id=:bid
                  AND owner_scope='BRANCH' AND setting_code='inventory.stock_policy'
                  AND deleted_at_ms IS NULL LIMIT 1
            """), scope).scalar()
            if sp:
                try:
                    allow_neg = bool(json.loads(sp).get("allow_negative_stock"))
                except Exception:
                    allow_neg = False
        if not allow_neg:
            return "CONFLICT", None, None, None

    doc_type_map = {
        "OPENING": "stock_adjustment",
        "ADJUSTMENT": "stock_adjustment",
        "PURCHASE": "purchase",
        "SALE": "sale",
        "SALE_RETURN": "sale_return",
        "PURCHASE_RETURN": "purchase_return",
        "TRANSFER_OUT": "stock_transfer",
        "TRANSFER_IN": "stock_transfer",
    }
    move_type_map = {
        "OPENING": "adjust_in",
        "ADJUSTMENT": "adjust_in" if delta > 0 else "adjust_out",
        "PURCHASE": "purchase_in",
        "SALE": "sale_out",
        "SALE_RETURN": "sale_return_in",
        "PURCHASE_RETURN": "purchase_return_out",
        "TRANSFER_OUT": "transfer_out",
        "TRANSFER_IN": "transfer_in",
    }
    doc_type = doc_type_map[reason]
    move_type = move_type_map[reason]
    req_key = f"inv:{aggregate_uid}"[:80]
    doc_no = f"INV-{aggregate_uid[:36]}"[:50]
    doc_cols = _v2_table_cols(db, "ops_documents")
    if "client_created_ms" in doc_cols:
        doc_id = db.execute(text("""
            INSERT INTO ops_documents
            (tenant_id, branch_id, doc_type, doc_number, request_key, doc_status,
             created_by_user_id, document_note, posted_at, client_created_ms)
            VALUES (:tid, :bid, :dtype, :dno, :rkey, 'posted', :uid, :note, CURRENT_TIMESTAMP, :cms)
        """), {
            **scope, "dtype": doc_type, "dno": doc_no, "rkey": req_key,
            "note": (notes or reason)[:255], "cms": movement_at_ms,
        }).lastrowid
    else:
        doc_id = db.execute(text("""
            INSERT INTO ops_documents
            (tenant_id, branch_id, doc_type, doc_number, request_key, doc_status,
             created_by_user_id, document_note, posted_at)
            VALUES (:tid, :bid, :dtype, :dno, :rkey, 'posted', :uid, :note, CURRENT_TIMESTAMP)
        """), {
            **scope, "dtype": doc_type, "dno": doc_no, "rkey": req_key,
            "note": (notes or reason)[:255],
        }).lastrowid
    line_id = db.execute(text("""
        INSERT INTO ops_document_items
        (document_id, tenant_id, branch_id, line_number, product_id,
         product_name_snapshot, unit_symbol_snapshot, quantity)
        VALUES (:doc, :tid, :bid, 1, :pid, :pname, :usym, :qty)
    """), {
        **scope, "doc": doc_id, "pid": pid, "pname": prod["product_name"],
        "usym": prod["unit_symbol"], "qty": _v2_milli_to_decimal_str(abs(delta)),
    }).lastrowid

    mv_cols = _v2_table_cols(db, "inv_stock_movements")
    if "client_note" in mv_cols:
        mv_id = db.execute(text("""
            INSERT INTO inv_stock_movements
            (document_id, document_line_id, tenant_id, branch_id, product_id,
             movement_type, quantity_change, client_note)
            VALUES (:doc, :line, :tid, :bid, :pid, :mtype, :qchg, :cnote)
        """), {
            **scope, "doc": doc_id, "line": line_id, "pid": pid,
            "mtype": move_type, "qchg": _v2_milli_to_decimal_str(delta), "cnote": notes,
        }).lastrowid
    else:
        mv_id = db.execute(text("""
            INSERT INTO inv_stock_movements
            (document_id, document_line_id, tenant_id, branch_id, product_id,
             movement_type, quantity_change)
            VALUES (:doc, :line, :tid, :bid, :pid, :mtype, :qchg)
        """), {
            **scope, "doc": doc_id, "line": line_id, "pid": pid,
            "mtype": move_type, "qchg": _v2_milli_to_decimal_str(delta),
        }).lastrowid

    after_milli = current_milli + delta
    if has_balances:
        db.execute(text("""
            UPDATE inv_stock_balances
            SET on_hand_qty=:qty, balance_version=balance_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
        """), {**scope, "pid": pid, "qty": _v2_milli_to_decimal_str(after_milli)})

    new_rev = 1
    _v2_upsert_identity(db, scope, "inv_stock_movement", aggregate_uid, str(mv_id), new_rev, now_ms, identity)
    aggregate = {
        "movement_uid": aggregate_uid,
        "item_uid": item_uid,
        "item_code": item_code,
        "reason": reason,
        "qty_delta_milli": delta,
        "movement_at_ms": movement_at_ms,
        "notes": notes,
        "source_line_uid": source_line_uid,
        "source_doc_uid": source_doc_uid,
        "balance_after_milli": after_milli,
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, {"on_hand_milli": current_milli}


def _v2_apply_inv_unit_conversion(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_unit_conversion", aggregate_uid)
    existing = db.execute(text("""
        SELECT record_uid, item_uid, from_unit_uid, to_unit_uid, numerator, denominator, effective_ms, record_version
        FROM mst_unit_conversions WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    from_uid = str(fields.get("from_unit_uid") or "").strip()[:128]
    to_uid = str(fields.get("to_unit_uid") or "").strip()[:128]
    num = fields.get("numerator")
    den = fields.get("denominator")
    eff_ms = fields.get("effective_ms", now_ms)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    if (not item_uid or not from_uid or not to_uid or from_uid == to_uid
            or type(num) is not int or num <= 0
            or type(den) is not int or den <= 0
            or type(eff_ms) is not int):
        return "REJECTED", None, None, None

    before_img = dict(existing) if existing is not None else None
    del_ms = now_ms if deleted else None
    if existing is None:
        db.execute(text("""
            INSERT INTO mst_unit_conversions
            (tenant_id, branch_id, record_uid, item_uid, from_unit_uid, to_unit_uid,
             numerator, denominator, effective_ms, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :iuid, :fuid, :tuid, :num, :den, :eff, 1, :now, :del)
        """), {
            **scope, "ruid": aggregate_uid, "iuid": item_uid, "fuid": from_uid,
            "tuid": to_uid, "num": num, "den": den, "eff": eff_ms, "now": now_ms, "del": del_ms,
        })
    else:
        db.execute(text("""
            UPDATE mst_unit_conversions
            SET numerator=:num, denominator=:den, effective_ms=:eff,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=:del
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {
            **scope, "ruid": aggregate_uid, "num": num, "den": den,
            "eff": eff_ms, "now": now_ms, "del": del_ms,
        })
    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_unit_conversion", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "item_uid": item_uid,
        "from_unit_uid": from_uid,
        "to_unit_uid": to_uid,
        "numerator": num,
        "denominator": den,
        "effective_ms": eff_ms,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_reservation(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "release", "consume"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_reservation", aggregate_uid)
    existing = db.execute(text("""
        SELECT record_uid, item_uid, source_line_uid, bucket, qty_milli, state, expires_ms, record_version
        FROM inv_stock_reservations WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    src_line = str(fields.get("source_line_uid") or "").strip()[:128]
    bucket = str(fields.get("bucket") or "ORDER_HOLD").strip().upper()[:64]
    qty = fields.get("qty_milli")
    state = str(fields.get("state") or (
        "RELEASED" if body_obj["action"] == "release"
        else "CONSUMED" if body_obj["action"] == "consume"
        else "ACTIVE"
    )).strip().upper()[:64]
    expires_ms = fields.get("expires_ms")
    deleted = bool(fields.get("deleted"))
    if (not item_uid or not src_line or not bucket
            or type(qty) is not int or qty <= 0
            or state not in ("ACTIVE", "CONSUMED", "RELEASED", "EXPIRED")
            or (expires_ms is not None and type(expires_ms) is not int)):
        return "REJECTED", None, None, None

    before_img = dict(existing) if existing is not None else None
    del_ms = now_ms if deleted else None
    if existing is None:
        db.execute(text("""
            INSERT INTO inv_stock_reservations
            (tenant_id, branch_id, record_uid, item_uid, source_line_uid, bucket,
             qty_milli, state, expires_ms, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :iuid, :sluid, :bkt, :qty, :st, :exp, 1, :now, :del)
        """), {
            **scope, "ruid": aggregate_uid, "iuid": item_uid, "sluid": src_line,
            "bkt": bucket, "qty": qty, "st": state, "exp": expires_ms, "now": now_ms, "del": del_ms,
        })
    else:
        db.execute(text("""
            UPDATE inv_stock_reservations
            SET qty_milli=:qty, state=:st, expires_ms=:exp,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=:del
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {
            **scope, "ruid": aggregate_uid, "qty": qty, "st": state,
            "exp": expires_ms, "now": now_ms, "del": del_ms,
        })
    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_stock_reservation", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "item_uid": item_uid,
        "source_line_uid": src_line,
        "bucket": bucket,
        "qty_milli": qty,
        "state": state,
        "expires_ms": expires_ms,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_cost(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") != "post":
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_cost", aggregate_uid)
    if identity is not None or base_revision != 0:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    mv_uid = str(fields.get("movement_uid") or "").strip()[:128]
    layer_ref = str(fields.get("layer_ref") or "").strip()[:128]
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    qty = fields.get("qty_delta_milli")
    val_paise = fields.get("value_delta_paise")
    event_ms = fields.get("event_ms", now_ms)
    if (not mv_uid or not layer_ref or not item_uid
            or type(qty) is not int or qty == 0
            or type(val_paise) is not int
            or type(event_ms) is not int):
        return "REJECTED", None, None, None
    db.execute(text("""
        INSERT INTO inv_stock_cost_entries
        (tenant_id, branch_id, record_uid, movement_uid, layer_ref, item_uid,
         qty_delta_milli, value_delta_paise, event_ms, record_version, modified_at_ms)
        VALUES (:tid, :bid, :ruid, :muid, :lref, :iuid, :qty, :val, :ems, 1, :now)
    """), {
        **scope, "ruid": aggregate_uid, "muid": mv_uid, "lref": layer_ref,
        "iuid": item_uid, "qty": qty, "val": val_paise, "ems": event_ms, "now": now_ms,
    })
    new_rev = 1
    _v2_upsert_identity(db, scope, "inv_stock_cost", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "movement_uid": mv_uid,
        "layer_ref": layer_ref,
        "item_uid": item_uid,
        "qty_delta_milli": qty,
        "value_delta_paise": val_paise,
        "event_ms": event_ms,
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, None


def record_direct_branch_setting_change(
    db, scope, setting_code: str, value: dict, cfg_ver: int, now_ms: int, *, engine=None
):
    """Mirror direct PUT /devices/branch-settings into Business Sync v2 log when installed."""
    from uuid import uuid4
    from sqlalchemy import inspect as sa_inspect
    if not _v2_has_schema(db):
        return
    branch_sql = (
        "SELECT replica_epoch, replica_floor_seq, replica_head_seq "
        "FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid"
    )
    if engine is not None:
        branch_sql += _lock_clause(engine)
    branch = db.execute(text(branch_sql), scope).mappings().first()
    if branch is None:
        return
    _v2_ensure_epoch(db, scope, dict(branch))
    agg_uid = f"bset:{scope['bid']}:{setting_code}"[:128]
    identity = db.execute(text("""
        SELECT server_revision FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
    """), {"bid": scope["bid"], "uid": agg_uid}).mappings().first()
    prev_rev = int(identity["server_revision"]) if identity is not None else 0
    new_rev = prev_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": agg_uid,
               "hkey": agg_uid, "srev": new_rev, "now": now_ms})
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET server_revision=:srev, record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
        """), {"bid": scope["bid"], "srev": new_rev, "now": now_ms, "uid": agg_uid})

    head = int(branch.get("replica_head_seq") or 0)
    change_seq = head + 1
    db.execute(text("""
        UPDATE org_tenants SET replica_head_seq=:next
        WHERE tenant_id=:tid AND branch_id=:bid
    """), {**scope, "next": change_seq})
    aggregate = {
        "setting_code": setting_code,
        "owner_scope": "BRANCH",
        "config_version": cfg_ver,
        "value": value,
        "deleted": False,
    }
    event_body = json.dumps(aggregate, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    op_uid = f"direct-bset-{uuid4().hex}"
    req_hash = hashlib.sha256(event_body.encode("utf-8")).hexdigest()
    inst = f"direct:{scope['did']}"
    max_seq = db.execute(text("""
        SELECT COALESCE(MAX(local_seq), 0) FROM ops_replica_log
        WHERE branch_id=:bid AND installation_uid=:inst
    """), {"bid": scope["bid"], "inst": inst}).scalar_one()
    db.execute(text("""
        INSERT INTO ops_replica_log
        (tenant_id, branch_id, record_uid, installation_uid, local_seq,
         aggregate_kind, aggregate_uid, actor_uid, policy_revision,
         base_revision, result_revision, result_code, request_hash,
         change_seq, event_body, processed_ms, record_version, modified_at_ms)
        VALUES (:tid, :bid, :op, :inst, :lseq, 'branch_settings', :auid, :actor, 'direct',
                :base, :res_rev, 'APPLIED', :rhash, :cseq, :ebody, :now, 1, :now)
    """), {
        **scope, "op": op_uid, "inst": inst, "lseq": int(max_seq) + 1,
        "auid": agg_uid, "actor": str(scope["uid"]), "base": prev_rev,
        "res_rev": new_rev, "rhash": req_hash, "cseq": change_seq,
        "ebody": event_body, "now": now_ms,
    })
    if sa_inspect(db).has_table("ops_revision_audit"):
        db.execute(text("""
            INSERT INTO ops_revision_audit
            (tenant_id, branch_id, record_uid, aggregate_kind, aggregate_uid, rev_no,
             actor_uid, device_ref, operation_uid, event_ms, before_patch, after_patch,
             record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :auid, :rev,
                    :actor, :dev, :op, :now, NULL, :after, 1, :now)
        """), {
            **scope, "ruid": str(uuid4()), "auid": agg_uid, "rev": new_rev,
            "actor": str(scope["uid"]), "dev": str(scope["did"]),
            "op": op_uid, "now": now_ms, "after": event_body,
        })


def _v2_authorize_module_command(decisions, session, agg_kind: str, fn_key: str) -> bool:
    """Strict Control-First authorization for all 14 business module v2 domains.
    An explicit feature-key deny (allowed == False) ALWAYS blocks — even on the
    Primary Owner device — so plan discounts/feature toggles apply universally."""
    key = (fn_key or "").strip().lower()
    prefixes = {
        "supplier": {"suppliers", "supplier"},
        "supplier_catalog": {"suppliers", "supplier"},
        "crm_group": {"customers", "customer"},
        "crm_engagement": {"customers", "customer"},
        "sales_document": {"sales", "sale"},
        "order_document": {"orders", "order"},
        "purchase_document": {"purchase", "purchases"},
        "return_document": {"returns", "return"},
        "cash_register": {"cash", "sales"},
        "credit_obligation": {"credit", "credit_dues"},
        "expense_entry": {"expenses", "expense"},
        "staff_hr": {"employees", "employee", "staff"},
        "branch_ops": {"branches", "branch"},
        "asset_ops": {"assets", "asset"},
        "report_def": {"reports", "report"},
    }
    if (str(session.get("role_code") or "").lower() not in
            {"owner", "manager", "senior_employee", "employee"}
            or key.split(".", 1)[0] not in prefixes.get(agg_kind, set())):
        return False
    if key in decisions:
        return bool(decisions[key].allowed)
    parts = key.split(".")
    if len(parts) >= 2:
        sub = f"{parts[0]}.{parts[1]}"
        if sub in decisions and not decisions[sub].allowed:
            return False
    mod_prefix = parts[0] if parts else ""
    if mod_prefix and mod_prefix in decisions and not decisions[mod_prefix].allowed:
        return False
    # If canonical 3-part keys for this module are seeded, require an explicit allow.
    canonical_seeded = sum(
        1 for k in decisions.keys()
        if mod_prefix and k.startswith(f"{mod_prefix}.") and k.count(".") >= 2
    )
    if canonical_seeded >= 3:
        return False
    # Legacy catalog fallback when canonical 3-part keys haven't been seeded yet.
    return bool(session and session.get("user_id"))



def _v2_projection_required(message="Complete canonical business data is required"):
    # A repairable contract hold must not become an immutable REJECTED receipt.
    raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", message)


def _v2_supplier_projection(uid, row, now_ms):
    profile = {key: row[key] for key in ("contact_name", "email") if row[key]}
    if row["address_line"]:
        profile["address"] = row["address_line"]
    return {
        "table": "mst_parties", "uid_col": "party_uid", "uid_val": uid,
        "row": {
            "party_uid": uid, "party_type": "SUPPLIER",
            "party_name": row["supplier_name"], "phone": row["phone_e164"],
            "tax_number": row["gstin"],
            "address_json": json.dumps(profile, ensure_ascii=False) if profile else None,
            "is_active": 1 if row["status"] == "active" else 0,
            "row_version": int(row["record_version"]), "last_updated": now_ms,
            "sync_status": "SYNCED",
        },
        "deleted": row["status"] == "deleted",
    }



def _v2_supplier_snapshot_items(db, scope, now_ms):
    from app.modules.suppliers.directory import SELECT_COLUMNS
    from app.modules.suppliers.service import legacy_client
    selected = ",".join("s." + column.strip() for column in SELECT_COLUMNS.split(","))
    rows = db.execute(text(
        "SELECT " + selected + ",COALESCE(i.entity_uid,"
        "(SELECT shared.entity_uid FROM syn_replica_identity shared "
        "WHERE shared.tenant_id=s.tenant_id AND shared.entity_kind='supplier' "
        "AND shared.host_key=CAST(s.supplier_id AS CHAR) "
        "ORDER BY shared.branch_id LIMIT 1)) AS replica_uid,"
        "i.server_revision AS replica_revision FROM mst_suppliers s "
        "LEFT JOIN syn_replica_identity i ON i.tenant_id=s.tenant_id "
        "AND i.branch_id=:bid AND i.entity_kind='supplier' "
        "AND i.host_key=CAST(s.supplier_id AS CHAR) "
        "WHERE s.tenant_id=:tid ORDER BY s.supplier_id LIMIT :lim"
    ), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
    if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
        raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Supplier snapshot exceeds bounded item limit")
    result = []
    for row in rows:
        uid = row["replica_uid"] or row["client_record_id"] or legacy_client(scope["tid"], row["supplier_id"])
        ahead = int(row["replica_revision"] or 0) > int(row["record_version"])
        result.append({
            "aggregate_kind": "supplier", "aggregate_uid": uid,
            "revision": max(int(row["replica_revision"] or 0), int(row["record_version"])),
            "aggregate": {"unavailable": "canonical_supplier_revision_missing"} if ahead else
                _v2_supplier_projection(uid, row, now_ms),
        })
    return result


def _v2_apply_supplier(db, scope, uid, body, base_revision, now_ms, *, function_key=None):
    from uuid import UUID, NAMESPACE_URL, uuid5
    from app.modules.suppliers import service as suppliers
    from app.modules.suppliers.directory import SELECT_COLUMNS as supplier_columns
    action = body.get("action")
    fields = body.get("fields")
    if not isinstance(fields, dict) or action not in {"upsert", "archive"}:
        _v2_projection_required("Supplier action requires a canonical domain adapter")
    if fields.get("table", "mst_parties") != "mst_parties":
        _v2_projection_required("Supplier child data requires its canonical adapter")
    raw = fields.get("row", {})
    if not isinstance(raw, dict) or fields.get("uid_col", "party_uid") != "party_uid":
        _v2_projection_required("Invalid supplier row envelope")
    if (fields.get("uid_val", uid) != uid or raw.get("party_uid", uid) != uid
            or raw.get("party_type", "SUPPLIER") != "SUPPLIER"):
        _v2_projection_required("Supplier row identity mismatch")
    for key in ("tenant_id", "tenant_uid", "branch_id", "party_id"):
        if key in raw:
            _v2_projection_required("Supplier rows must not transport local scope IDs")
    try:
        client = str(UUID(uid))
    except (ValueError, AttributeError):
        client = str(uuid5(NAMESPACE_URL, f"kallah:v2:supplier:{scope['tid']}:{uid}"))
    # Supplier masters are tenant references; serialize them across branches.
    db.execute(text("SELECT branch_id FROM org_tenants WHERE tenant_id=:tid "
                    "ORDER BY branch_id LIMIT 1" + _lock_clause(db.engine)), scope).first()
    identity = _v2_get_identity(db, scope["bid"], "supplier", uid)
    sid = None
    mapped = identity
    if mapped is None:
        mapped = db.execute(text(
            "SELECT host_key FROM syn_replica_identity WHERE tenant_id=:tid "
            "AND entity_kind='supplier' AND entity_uid=:uid ORDER BY branch_id LIMIT 1"
        ), {**scope, "uid": uid}).mappings().first()
    if mapped is not None:
        host = str(mapped["host_key"] or "")
        if not host.isascii() or not host.isdigit():
            _v2_projection_required("Historical supplier receipt needs identity reconciliation")
        sid = int(host)
    else:
        master = db.execute(text(
            "SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND client_record_id=:client"
        ), {**scope, "client": client}).mappings().first()
        if master is not None:
            sid = int(master["supplier_id"])
    before = db.execute(text(
        "SELECT " + supplier_columns +
        " FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid"
    ), {**scope, "sid": sid}).mappings().first() if sid is not None else None
    if mapped is not None and before is None:
        _v2_projection_required("Supplier identity has no canonical master")
    if before is not None and identity is not None and int(identity["server_revision"]) > int(before["record_version"]):
        _v2_projection_required("Receipt revision is ahead of its canonical source")
    known = max(int(identity["server_revision"]) if identity else 0,
                int(before["record_version"]) if before else 0)
    force_overwrite = body.get("force_overwrite") is True
    if base_revision != known and not force_overwrite:
        return "CONFLICT", None, None, None
    if function_key is not None:
        expected = "supplier.archive" if action == "archive" else (
            "supplier.create" if before is None else "supplier.update")
        if function_key not in {
                expected, "supplier.manage", "suppliers.supplier_directory.create_supplier"}:
            raise ApiError(403, "FUNCTION_ACTION_MISMATCH",
                           "Supplier write requires its matching mutation permission")
    if before is not None and before["status"] == "deleted" and action != "archive":
        return "CONFLICT", None, None, None
    if action == "archive":
        if before is None:
            _v2_projection_required("Cannot archive an unknown supplier")
        normalized = {k: before[k] for k in suppliers.FIELDS}
        normalized["status"] = "deleted"
    else:
        if raw.get("is_active", 1) not in (0, 1):
            _v2_projection_required("Supplier active flag is invalid")
        customer = _normalize_v2_customer_fields({
            **fields, "table": "mst_parties",
            "status": fields.get("status") or ("active" if raw.get("is_active", 1) else "disabled"), "customer_name": fields.get("supplier_name", raw.get("party_name")),
            "customer_code": fields.get("supplier_code") or
                (before["supplier_code"] if before else
                 "SUP-" + hashlib.sha256(uid.encode("utf-8")).hexdigest()[:24]),
            "contact_name": fields.get("contact_name", before["contact_name"] if before else None),
            "email": fields.get("email", before["email"] if before else None),
        }, uid)
        normalized = suppliers.normalize_fields({
            ("supplier_code" if k == "customer_code" else
             "supplier_name" if k == "customer_name" else k): value
            for k, value in customer.items()
        })
    duplicate = db.execute(text(
        "SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id<>:sid "
        "AND (supplier_code=:code OR client_record_id=:client)"
    ), {**scope, "sid": sid or 0, "code": normalized["supplier_code"], "client": client}).first()
    if duplicate:
        return "CONFLICT", None, None, None
    params = {**scope, **normalized, "client": client, "sid": sid}
    if before is None:
        sid = db.execute(text(
            "INSERT INTO mst_suppliers(tenant_id,client_record_id," +
            ",".join(suppliers.FIELDS) + ",record_version) VALUES(:tid,:client," +
            ",".join(":" + k for k in suppliers.FIELDS) + ",1)"
        ), params).lastrowid
    else:
        db.execute(text(
            "UPDATE mst_suppliers SET " + ",".join(k + "=:" + k for k in suppliers.FIELDS) +
            ",record_version=record_version+1 WHERE tenant_id=:tid AND supplier_id=:sid"
        ), params)
    after = db.execute(text(
        "SELECT " + supplier_columns +
        " FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid"
    ), {**scope, "sid": sid}).mappings().one()
    revision = known + 1
    _v2_upsert_identity(db, scope, "supplier", uid, str(sid), revision, now_ms, identity)
    return ("APPLIED", revision, _v2_supplier_projection(uid, after, now_ms),
            _v2_supplier_projection(uid, before, now_ms) if before else None)



def _v2_crm_group_image(uid, row):
    return {
        "table": "crm_groups", "uid_col": "record_uid", "uid_val": uid,
        "row": {key: row[key] for key in (
            "record_uid", "group_code", "name", "group_kind", "state", "rule_ref",
            "record_version", "modified_at_ms", "deleted_at_ms")},
        "deleted": row["deleted_at_ms"] is not None,
    }


def _v2_apply_crm_group(db, scope, uid, body, base_revision, now_ms, *, function_key=None, decisions=None):
    fields = body.get("fields")
    if (body.get("action") != "upsert" or not isinstance(fields, dict)
            or fields.get("table") != "crm_groups"
            or not isinstance(fields.get("row"), dict)):
        _v2_projection_required("Group action requires its complete canonical source")
    if function_key is not None and function_key != "customers.customer_groups.create_group":
        raise ApiError(403, "FUNCTION_ACTION_MISMATCH", "Group write requires its mutation permission")
    raw = fields["row"]
    allowed = {"record_uid", "group_code", "name", "group_kind", "state", "rule_ref",
               "record_version", "modified_at_ms", "deleted_at_ms"}
    if (set(raw) - allowed or fields.get("uid_col", "record_uid") != "record_uid"
            or fields.get("uid_val", uid) != uid or raw.get("record_uid", uid) != uid
            or raw.get("deleted_at_ms") is not None):
        _v2_projection_required("Invalid canonical group identity or fields")
    values = {}
    for key, maximum in (("group_code", 40), ("name", 100)):
        value = raw.get(key)
        if (not isinstance(value, str) or not value.strip() or len(value) > maximum
                or any(ord(char) < 32 for char in value)):
            _v2_projection_required("Invalid canonical group label")
        values[key] = value.strip()
    group_kind = raw.get("group_kind")
    if group_kind not in {"SEGMENT", "VIP", "RETAIL", "WHOLESALE"} or raw.get("state") != "ACTIVE":
        _v2_projection_required("Unsupported canonical group kind or state")
    if group_kind in {"RETAIL", "WHOLESALE"}:
        grant = (decisions or {}).get("customers.customer_groups.retail_and_wholesale_classification")
        if grant is None or not grant.allowed:
            raise ApiError(403, "CLASSIFICATION_DENIED", "Classification permission is required")
    rule = raw.get("rule_ref")
    if rule is not None and (not isinstance(rule, str) or len(rule) > 128):
        _v2_projection_required("Invalid canonical group rule")
    required = {"tenant_id", "branch_id"} | allowed
    if not required.issubset(_v2_table_cols(db, "crm_groups")):
        raise ApiError(503, "SYNC_V2_DOMAIN_SCHEMA_REQUIRED", "Canonical group schema is unavailable")
    before = db.execute(text(
        "SELECT * FROM crm_groups WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:uid"
    ), {**scope, "uid": uid}).mappings().first()
    identity = _v2_get_identity(db, scope["bid"], "crm_group", uid)
    if identity is not None and before is None:
        _v2_projection_required("Historical group receipt has no canonical group")
    if before is not None and identity is not None and int(identity["server_revision"]) > int(before["record_version"]):
        _v2_projection_required("Receipt revision is ahead of its canonical source")
    known = max(int(identity["server_revision"]) if identity else 0,
                int(before["record_version"]) if before else 0)
    if base_revision != known or before is not None and before["deleted_at_ms"] is not None:
        return "CONFLICT", None, None, None
    duplicate = db.execute(text(
        "SELECT record_uid FROM crm_groups WHERE tenant_id=:tid AND branch_id=:bid "
        "AND record_uid<>:uid AND deleted_at_ms IS NULL "
        "AND (group_code=:code OR LOWER(TRIM(name))=:name)"
    ), {**scope, "uid": uid, "code": values["group_code"], "name": values["name"].lower()}).first()
    if duplicate:
        return "CONFLICT", None, None, None
    revision = known + 1
    params = {**scope, **values, "uid": uid, "kind": group_kind, "rule": rule,
              "rev": revision, "now": now_ms}
    if before is None:
        db.execute(text(
            "INSERT INTO crm_groups (tenant_id,branch_id,record_uid,group_code,name,group_kind,"
            "state,rule_ref,record_version,modified_at_ms,deleted_at_ms) "
            "VALUES (:tid,:bid,:uid,:group_code,:name,:kind,'ACTIVE',:rule,:rev,:now,NULL)"
        ), params)
    else:
        db.execute(text(
            "UPDATE crm_groups SET group_code=:group_code,name=:name,group_kind=:kind,"
            "rule_ref=:rule,record_version=:rev,modified_at_ms=:now "
            "WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:uid"
        ), params)
    after = db.execute(text(
        "SELECT * FROM crm_groups WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:uid"
    ), params).mappings().one()
    _v2_upsert_identity(db, scope, "crm_group", uid, uid, revision, now_ms, identity)
    return ("APPLIED", revision, _v2_crm_group_image(uid, after),
            _v2_crm_group_image(uid, before) if before else None)


def _v2_crm_group_snapshot_items(db, scope):
    rows = db.execute(text(
        "SELECT g.*,i.server_revision AS replica_revision FROM crm_groups g "
        "LEFT JOIN syn_replica_identity i ON i.tenant_id=g.tenant_id AND i.branch_id=g.branch_id "
        "AND i.entity_kind='crm_group' AND i.entity_uid=g.record_uid "
        "WHERE g.tenant_id=:tid AND g.branch_id=:bid "
        "ORDER BY g.modified_at_ms,g.record_uid LIMIT :lim"
    ), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
    if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
        raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Group snapshot exceeds bounded item limit")
    return [{"aggregate_kind": "crm_group", "aggregate_uid": row["record_uid"],
             "revision": max(int(row["replica_revision"] or 0), int(row["record_version"])),
             "aggregate": {"unavailable": "canonical_group_revision_missing"}
                if int(row["replica_revision"] or 0) > int(row["record_version"])
                else _v2_crm_group_image(row["record_uid"], row)} for row in rows]



# Canonical financial graphs use the existing Hosting tables. Portable UID
# references are resolved only within the authenticated tenant and branch.
_V2_FINANCIAL_DOMAINS = frozenset({"sales_document", "cash_register", "credit_obligation"})
_V2_GRAPH_UIDS = {
    "pos_sales": "sale_uid",
    "pos_sale_lines": "sale_line_uid",
    "fin_payments": "payment_uid",
    "inv_stock_movements": "movement_uid",
    "fin_cash_sessions": "cash_session_uid",
}
_V2_GRAPH_NATIVE = {
    "crd_obligations",
    "crd_allocations",
    "mst_party_terms",
    "mst_customer_item_prices",
    "ops_document_steps",
    "ops_schedules",
    "ops_work_items",
    "fin_standalone_settlements",
}
_V2_GRAPH_ORDER = {
    name: i
    for i, name in enumerate(
        [
            "fin_cash_sessions",
            "mst_party_terms",
            "pos_sales",
            "pos_sale_lines",
            "fin_payments",
            "inv_stock_movements",
            "ops_document_steps",
            "ops_schedules",
            "ops_work_items",
            "crd_obligations",
            "fin_standalone_settlements",
            "crd_allocations",
            "fin_cash_entries",
            "mst_customer_item_prices",
        ]
    )
}
_V2_GRAPH_METADATA = {
    "last_updated",
    "sync_status",
    "row_version",
    "record_version",
    "modified_at_ms",
    "deleted_at_ms",
}


def _v2_graph_uid(value):
    if not isinstance(value, str) or not V2_IDENTIFIER_RE.fullmatch(value):
        _v2_projection_required("Invalid stable financial identity")
    return value


def _v2_graph_int(row, key, *, minimum=0, nullable=False):
    value = row.get(key)
    if nullable and value is None:
        return None
    if type(value) is not int or not minimum <= value <= 99999999999999:
        _v2_projection_required("Invalid financial integer: " + key)
    return value


def _v2_graph_stamp(value):
    from datetime import datetime, timezone

    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 253402300799000:
        _v2_projection_required("Invalid financial timestamp")
    return datetime.fromtimestamp(value // 1000, timezone.utc).replace(tzinfo=None)


def _v2_graph_host(db, scope, kind, uid, table, idcol):
    _v2_graph_uid(uid)
    identity = _v2_get_identity(db, scope["bid"], kind, uid)
    if identity and int(identity["tenant_id"]) != int(scope["tid"]):
        _v2_projection_required("Identity tenant mismatch")
    host = str(identity["host_key"] or "") if identity else ""
    if not host.isdigit():
        # Snapshot UIDs are server assigned, never arbitrary physical IDs.
        prefixes = {"inv_product": "host:item:", "customer": "host:customer:"}
        prefix = prefixes.get(kind)
        if prefix and uid.startswith(prefix) and uid[len(prefix) :].isdigit():
            host = uid[len(prefix) :]
    if idcol == "record_uid" and not host:
        host = uid
    if not host.isdigit() and kind == "customer":
        from app.modules.business_counter.customer import legacy_client

        candidates = (
            db.execute(
                text(
                    "SELECT customer_id,client_record_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid LIMIT 10001"
                ),
                scope,
            )
            .mappings()
            .all()
        )
        if len(candidates) > 10000:
            _v2_projection_required("Customer identity index required")
        matches = [
            c
            for c in candidates
            if (c["client_record_id"] or legacy_client(scope, c["customer_id"])) == uid
        ]
        if len(matches) == 1:
            host = str(matches[0]["customer_id"])
    if not host or (idcol != "record_uid" and not host.isdigit()):
        _v2_projection_required("Canonical parent missing: " + kind)
    if table == "mst_products":
        found = (
            db.execute(
                text(
                    "SELECT p.* FROM mst_products p JOIN mst_branch_products b "
                    "ON b.product_id=p.product_id WHERE b.tenant_id=:tid AND b.branch_id=:bid AND p.product_id=:id"
                ),
                {**scope, "id": host if idcol == "record_uid" else int(host)},
            )
            .mappings()
            .first()
        )
    else:
        branch = "" if table == "org_users" else " AND branch_id=:bid"
        found = (
            db.execute(
                text(f"SELECT * FROM {table} WHERE tenant_id=:tid{branch} AND {idcol}=:id"),
                {**scope, "id": host if idcol == "record_uid" else int(host)},
            )
            .mappings()
            .first()
        )
    if found is None:
        _v2_projection_required("Canonical parent outside current scope: " + kind)
    return dict(found)


def _v2_actor_matches(scope: dict, value, *, allow_owner_override: bool = False) -> bool:
    if not isinstance(value, str):
        return False
    raw = value.strip()
    if allow_owner_override and raw.endswith(":owner_override"):
        raw = raw[:-len(":owner_override")]
    uid_str = str(scope["uid"])
    return raw in (uid_str, f"system:user:{scope['tid']}:{uid_str}")


def _v2_graph_actor(db, scope, uid):
    if not isinstance(uid, str):
        _v2_projection_required("Registered numeric actor identity required")
    raw = uid.strip()
    prefix = f"system:user:{scope['tid']}:"
    if raw.startswith(prefix):
        raw = raw[len(prefix):]
    if not raw.isdigit():
        _v2_projection_required("Registered numeric actor identity required")
    actor_id = int(raw)
    user = db.execute(
        text(
            "SELECT u.user_id FROM org_users u JOIN org_user_branches b "
            "ON b.user_id=u.user_id AND b.tenant_id=u.tenant_id WHERE u.tenant_id=:tid "
            "AND b.branch_id=:bid AND u.user_id=:actor"
        ),
        {**scope, "actor": actor_id},
    ).first()
    if user is None:
        _v2_projection_required("Actor is outside current branch access")
    return actor_id


def _v2_financial_ready(insp, domain="sales_document"):
    required = {
        "ops_documents": {
            "document_id",
            "tenant_id",
            "branch_id",
            "doc_type",
            "doc_number",
            "request_key",
            "doc_status",
            "customer_id",
            "subtotal_amount",
            "item_discount_amount",
            "bill_discount_amount",
            "tax_amount",
            "grand_total_amount",
            "document_at",
            "posted_at",
            "record_version",
            "resource_ref",
            "client_created_ms",
        },
        "ops_document_items": {
            "line_id",
            "document_id",
            "tenant_id",
            "branch_id",
            "line_number",
            "product_id",
            "product_name_snapshot",
            "unit_symbol_snapshot",
            "quantity",
            "unit_price",
            "line_subtotal",
            "line_discount_amount",
            "tax_rate_pct",
            "line_tax_amount",
            "line_total",
        },
        "fin_payments": {
            "payment_id",
            "document_id",
            "tenant_id",
            "branch_id",
            "payment_request_key",
            "direction",
            "payment_method",
            "payment_status",
            "amount",
            "payment_reference",
            "payment_at",
            "confirmed_at",
            "drawer_session_ref",
        },
        "inv_stock_movements": {
            "movement_id",
            "document_id",
            "document_line_id",
            "tenant_id",
            "branch_id",
            "product_id",
            "movement_type",
            "quantity_change",
            "client_note",
        },
        "inv_stock_balances": {
            "tenant_id",
            "branch_id",
            "product_id",
            "on_hand_qty",
            "balance_version",
        },
    }
    native = {
        "ops_revision_audit": "tenant_id branch_id record_uid aggregate_kind aggregate_uid rev_no actor_uid device_ref operation_uid event_ms before_patch after_patch record_version modified_at_ms",
        "crd_obligations": "tenant_id branch_id record_uid party_uid side source_kind source_uid principal_paise issue_ms due_ms original_due_ms currency state record_version modified_at_ms deleted_at_ms",
        "crd_allocations": "tenant_id branch_id record_uid obligation_uid evidence_kind evidence_uid leg_no amount_paise direction effective_ms reversal_of approval_uid record_version modified_at_ms deleted_at_ms",
        "mst_party_terms": "tenant_id branch_id record_uid party_uid side valid_from_ms terms_days limit_paise state tier preferred_contact_uid approval_uid record_version modified_at_ms deleted_at_ms",
        "mst_customer_item_prices": "tenant_id branch_id record_uid party_uid item_uid unit_price_paise source_sale_uid actor_uid record_version modified_at_ms deleted_at_ms",
    }
    if domain == "cash_register":
        native = {
            "fin_cash_sessions": "tenant_id branch_id session_id drawer_code opened_by_user_id closed_by_user_id opening_amount counted_close_amount session_status opened_at closed_at",
            "fin_cash_entries": "tenant_id branch_id cash_entry_id session_id entry_key entry_kind direction amount source_payment_id entered_by_user_id note entry_at replica_source_kind replica_source_uid replica_leg_no",
        }
    elif domain == "credit_obligation":
        native.pop("mst_customer_item_prices")
        native["fin_standalone_settlements"] = (
            "tenant_id branch_id record_uid source_kind source_uid leg_no party_uid user_uid method direction amount_paise state reference_code confirmed_ms record_version modified_at_ms deleted_at_ms"
        )
    required.update({t: set(c.split()) for t, c in native.items()})
    return all(_v2_table_has_columns(insp, t, c) for t, c in required.items())


def _v2_financial_graph(body, domain):
    graph = body.get("canonical_graph")
    if (
        not isinstance(graph, dict)
        or graph.get("version") != 1
        or not isinstance(graph.get("rows"), list)
    ):
        _v2_projection_required("Saved canonical financial graph is required")
    if not 1 <= len(graph["rows"]) <= 512 or len(json.dumps(graph).encode()) > 512 * 1024:
        _v2_projection_required("Financial graph exceeds the bounded contract")
    allowed = {
        "sales_document": {
            "fin_cash_sessions",
            "pos_sales",
            "pos_sale_lines",
            "fin_payments",
            "inv_stock_movements",
            "crd_obligations",
            "crd_allocations",
            "mst_party_terms",
            "mst_customer_item_prices",
            "ops_document_steps",
            "ops_schedules",
            "ops_work_items",
            "fin_cash_entries",
        },
        "cash_register": {
            "fin_cash_sessions",
            "fin_cash_entries",
            "fin_payments",
            "ops_document_steps",
            "ops_work_items",
        },
        "credit_obligation": {
            "crd_obligations",
            "crd_allocations",
            "fin_standalone_settlements",
            "ops_work_items",
            "ops_document_steps",
            "mst_party_terms",
            "fin_payments",
        },
    }[domain]
    seen = set()
    result = []
    for entry in graph["rows"]:
        if not isinstance(entry, dict):
            _v2_projection_required("Malformed graph entry")
        table = entry.get("table")
        uid = entry.get("uid_val")
        row = entry.get("row")
        if table not in allowed or entry.get("uid_col") != _V2_GRAPH_UIDS.get(table, "record_uid"):
            _v2_projection_required("Unregistered financial source")
        _v2_graph_uid(uid)
        if not isinstance(row, dict) or row.get(entry["uid_col"]) != uid or (table, uid) in seen:
            _v2_projection_required("Duplicate or mismatched financial source")
        if any(
            k in row
            for k in (
                "tenant_id",
                "tenant_uid",
                "branch_id",
                "sale_id",
                "item_id",
                "payment_id",
                "cash_session_id",
            )
        ):
            _v2_projection_required("Financial sources require portable references")
        if any(v is not None and type(v) not in (str, int, bool) for v in row.values()):
            _v2_projection_required("Unsupported financial source value")
        if type(entry.get("deleted")) is not bool or entry["deleted"] != (
            row.get("deleted_at_ms") is not None
        ):
            _v2_projection_required("Invalid financial tombstone")
        if row.get("deleted_at_ms") is not None:
            _v2_graph_stamp(row["deleted_at_ms"])
            if table in (
                "pos_sales",
                "fin_payments",
                "inv_stock_movements",
                "fin_cash_sessions",
                "fin_cash_entries",
                "crd_obligations",
                "crd_allocations",
                "fin_standalone_settlements",
            ):
                _v2_projection_required("Financial facts require compensating transactions")
        seen.add((table, uid))
        result.append(dict(entry))
    return sorted(result, key=lambda e: _V2_GRAPH_ORDER[e["table"]])


def _v2_validate_sale_graph(db, scope, entries, decisions):
    sales = {e["uid_val"]: e["row"] for e in entries if e["table"] == "pos_sales"}
    for uid, sale in sales.items():
        if (
            sale.get("status") not in ("DRAFT", "POSTED", "VOID")
            or sale.get("deleted_at_ms") is not None
        ):
            _v2_projection_required("Posted sales require compensating transactions")
        lines = [
            e["row"]
            for e in entries
            if e["table"] == "pos_sale_lines"
            and e["row"].get("sale_uid") == uid
            and not e["row"].get("deleted_at_ms")
        ]
        if not lines:
            _v2_projection_required("Complete saved sale lines required")
        totals = [0, 0, 0, 0]
        line_nos = set()
        for line in lines:
            qty = _v2_graph_int(line, "qty_milli", minimum=1)
            price = _v2_graph_int(line, "unit_price_paise")
            discount = _v2_graph_int(line, "discount_paise")
            tax = _v2_graph_int(line, "tax_paise")
            base = (qty * price + 500) // 1000
            total = _v2_graph_int(line, "line_total_paise")
            n = _v2_graph_int(line, "line_no", minimum=1)
            if n in line_nos or discount > base or total != base - discount + tax:
                _v2_projection_required("Sale line totals do not reconcile")
            line_nos.add(n)
            for i, v in enumerate((base, discount, tax, total)):
                totals[i] += v
            product = _v2_graph_host(
                db, scope, "inv_product", line.get("item_uid"), "mst_products", "product_id"
            )
            movements = [
                e["row"]
                for e in entries
                if e["table"] == "inv_stock_movements"
                and e["row"].get("sale_line_uid") == line["sale_line_uid"]
            ]
            if sale["status"] == "POSTED" and product.get("track_stock"):
                if (
                    len(movements) != 1
                    or movements[0].get("qty_delta_milli") != -qty
                    or movements[0].get("item_uid") != line["item_uid"]
                ):
                    _v2_projection_required("Sale stock legs must exactly match saved lines")
            elif sale["status"] == "DRAFT" and movements:
                _v2_projection_required("Unexpected sale stock leg")
        header_sub = _v2_graph_int(sale, "sub_total_paise")
        header_disc = _v2_graph_int(sale, "discount_paise")
        header_tax = _v2_graph_int(sale, "tax_paise")
        header_total = _v2_graph_int(sale, "total_paise")
        bill_disc = header_disc - totals[1]
        if (
            header_sub != totals[0]
            or header_tax != totals[2]
            or bill_disc < 0
            or header_disc > header_sub
            or header_total != header_sub - header_disc + header_tax
        ):
            _v2_projection_required("Sale header totals do not reconcile")
        payments = [
            e["row"]
            for e in entries
            if e["table"] == "fin_payments"
            and e["row"].get("sale_uid") == uid
            and e["row"].get("payment_status") != "CANCELLED"
        ]
        paid = sum(_v2_graph_int(r, "amount_paise", minimum=1) for r in payments)
        if paid > header_total or (sale["status"] != "POSTED" and payments):
            _v2_projection_required("Payments do not reconcile to the posted sale")
        if sale.get("customer_uid") is not None:
            _v2_graph_host(
                db, scope, "customer", sale["customer_uid"], "mst_customers", "customer_id"
            )
        if sale["status"] == "POSTED" and paid < header_total:
            obligations = [
                e["row"]
                for e in entries
                if e["table"] == "crd_obligations" and e["row"].get("source_uid") == uid
            ]
            if (
                not sale.get("customer_uid")
                or len(obligations) != 1
                or obligations[0].get("principal_paise") != header_total
            ):
                _v2_projection_required("Unpaid sale requires its complete receivable")


def _v2_graph_mapped_values(db, scope, table, row, *, entries=None):
    money = _v2_paise_to_decimal_str
    stamp = _v2_graph_stamp
    if table == "pos_sales":
        customer = (
            None
            if row.get("customer_uid") is None
            else _v2_graph_host(
                db, scope, "customer", row["customer_uid"], "mst_customers", "customer_id"
            )["customer_id"]
        )
        total_disc = int(row.get("discount_paise") or 0)
        if entries is not None:
            item_disc = sum(
                int(e["row"].get("discount_paise") or 0)
                for e in entries
                if e["table"] == "pos_sale_lines"
                and e["row"].get("sale_uid") == row["sale_uid"]
                and not e["row"].get("deleted_at_ms")
            )
            bill_disc = max(0, total_disc - item_disc)
        else:
            item_disc = total_disc
            bill_disc = 0
        return (
            "ops_documents",
            "document_id",
            dict(
                doc_type="sale",
                doc_number=row["sale_no"],
                request_key=_v2_financial_key("sale", row["sale_uid"]),
                doc_status={"DRAFT": "draft", "POSTED": "posted", "VOID": "cancelled"}[
                    row["status"]
                ],
                customer_id=customer,
                resource_ref=row.get("resource_uid"),
                subtotal_amount=money(row["sub_total_paise"]),
                item_discount_amount=money(item_disc),
                bill_discount_amount=money(bill_disc),
                tax_amount=money(row["tax_paise"]),
                grand_total_amount=money(row["total_paise"]),
                document_at=stamp(row["created_at_ms"]),
                posted_at=stamp(row.get("posted_at_ms")),
                client_created_ms=row["created_at_ms"],
            ),
        )
    if table == "pos_sale_lines":
        if row.get("deleted_at_ms") is not None and "deleted_at_ms" not in _v2_table_cols(
            db, "ops_document_items"
        ):
            _v2_projection_required("DEV document item soft-deletion migration required")
        sale = _v2_graph_host(
            db, scope, "row:pos_sales", row["sale_uid"], "ops_documents", "document_id"
        )
        product = _v2_graph_host(
            db, scope, "inv_product", row["item_uid"], "mst_products", "product_id"
        )
        _v2_validate_regional_snapshot(row.get("regional_names_snapshot_json"))
        return (
            "ops_document_items",
            "line_id",
            dict(
                return_condition="not_applicable",
                document_id=sale["document_id"],
                line_number=row["line_no"],
                product_id=product["product_id"],
                product_name_snapshot=row["item_name_snapshot"],
                unit_symbol_snapshot=row["unit_code_snapshot"],
                quantity=_v2_milli_to_decimal_str(row["qty_milli"]),
                unit_price=money(row["unit_price_paise"]),
                line_subtotal=money((row["qty_milli"] * row["unit_price_paise"] + 500) // 1000),
                line_discount_amount=money(row["discount_paise"]),
                tax_rate_pct=_v2_milli_to_decimal_str(row.get("tax_rate_milli_pct") or 0),
                line_tax_amount=money(row["tax_paise"]),
                line_total=money(row["line_total_paise"]),
                **(
                    {"deleted_at_ms": row.get("deleted_at_ms")}
                    if "deleted_at_ms" in _v2_table_cols(db, "ops_document_items")
                    else {}
                ),
            ),
        )
    if table == "fin_payments":
        if any(row.get(k) is not None for k in ("purchase_uid", "return_uid", "expense_uid")):
            _v2_projection_required("Source-owned non-sale payment mapping required")
        sale = _v2_graph_host(
            db, scope, "row:pos_sales", row["sale_uid"], "ops_documents", "document_id"
        )
        if (
            row.get("direction") != "IN"
            or row.get("method") not in ("CASH", "UPI", "CARD", "BANK", "OTHER")
            or row.get("payment_status") not in ("PENDING", "CONFIRMED", "CANCELLED")
        ):
            _v2_projection_required("Invalid sale payment state")
        _v2_graph_int(row, "amount_paise", minimum=1)
        if row.get("cash_session_uid") is not None:
            drawer = _v2_graph_host(
                db,
                scope,
                "row:fin_cash_sessions",
                row["cash_session_uid"],
                "fin_cash_sessions",
                "session_id",
            )
            if row.get("method") != "CASH":
                _v2_projection_required("Only cash payments can reference a drawer")
            if drawer["session_status"] != "open" and drawer.get("closed_at") is not None:
                closed_ms = _v2_financial_stamp_ms(drawer["closed_at"], None)
                if closed_ms is not None and (row["occurred_at_ms"] // 1000) > (closed_ms // 1000) + 5:
                    _v2_projection_required("Cash payment occurred after the canonical drawer closed")
        return (
            "fin_payments",
            "payment_id",
            dict(
                document_id=sale["document_id"],
                payment_request_key=_v2_financial_key("pay", row["payment_uid"]),
                direction="in",
                payment_method=row["method"].lower(),
                payment_status={
                    "PENDING": "pending",
                    "CONFIRMED": "confirmed",
                    "CANCELLED": "void",
                }[row["payment_status"]],
                amount=money(row["amount_paise"]),
                payment_reference=row.get("reference_code"),
                drawer_session_ref=row.get("cash_session_uid"),
                payment_at=stamp(row["occurred_at_ms"]),
                confirmed_at=(
                    stamp(row["occurred_at_ms"]) if row["payment_status"] == "CONFIRMED" else None
                ),
            ),
        )
    if table == "inv_stock_movements":
        if (
            row.get("reason") != "SALE"
            or row.get("purchase_line_uid") is not None
            or row.get("return_line_uid") is not None
            or type(row.get("qty_delta_milli")) is not int
            or row["qty_delta_milli"] >= 0
        ):
            _v2_projection_required("Invalid sale stock movement")
        line = _v2_graph_host(
            db, scope, "row:pos_sale_lines", row["sale_line_uid"], "ops_document_items", "line_id"
        )
        product = _v2_graph_host(
            db, scope, "inv_product", row["item_uid"], "mst_products", "product_id"
        )
        if line["product_id"] != product["product_id"]:
            _v2_projection_required("Stock product does not match sale line")
        return (
            "inv_stock_movements",
            "movement_id",
            dict(
                document_id=line["document_id"],
                document_line_id=line["line_id"],
                product_id=product["product_id"],
                movement_type="sale_out",
                quantity_change=_v2_milli_to_decimal_str(row["qty_delta_milli"]),
                client_note=row.get("notes"),
            ),
        )
    if table == "fin_cash_sessions":
        opened = _v2_graph_actor(db, scope, row["opened_by_user_uid"])
        closed = (
            None
            if row.get("closed_by_user_uid") is None
            else _v2_graph_actor(db, scope, row["closed_by_user_uid"])
        )
        if row.get("status") not in ("OPEN", "CLOSED"):
            _v2_projection_required("Unsupported cash session state")
        return (
            table,
            "session_id",
            dict(
                drawer_code=row.get("drawer_code") or "v2-" + row["cash_session_uid"][:36],
                opened_by_user_id=opened,
                closed_by_user_id=closed,
                opening_amount=money(_v2_graph_int(row, "opening_paise")),
                counted_close_amount=(
                    None if row.get("closing_paise") is None else money(row["closing_paise"])
                ),
                session_status=row["status"].lower(),
                opened_at=stamp(row["opened_at_ms"]),
                closed_at=stamp(row.get("closed_at_ms")),
            ),
        )
    if table == "fin_cash_entries":
        session = _v2_graph_host(
            db,
            scope,
            "row:fin_cash_sessions",
            row["session_uid"],
            "fin_cash_sessions",
            "session_id",
        )
        actor = _v2_graph_actor(db, scope, row["actor_uid"])
        amount = _v2_graph_int(row, "amount_paise", minimum=1)
        if row.get("direction") not in ("IN", "OUT"):
            _v2_projection_required("Invalid cash direction")
        pay = None
        if row["source_kind"] == "PAYMENT":
            pay = _v2_graph_host(
                db, scope, "row:fin_payments", row["source_uid"], "fin_payments", "payment_id"
            )["payment_id"]
        return (
            table,
            "cash_entry_id",
            dict(
                session_id=session["session_id"],
                entry_key=_v2_financial_key("cash", row["record_uid"]),
                entry_kind="payment" if pay else "manual_" + row["direction"].lower(),
                direction=row["direction"].lower(),
                amount=money(amount),
                source_payment_id=pay,
                entered_by_user_id=actor,
                note=row.get("note"),
                entry_at=stamp(row["event_ms"]),
                replica_source_kind=row["source_kind"],
                replica_source_uid=row["source_uid"],
                replica_leg_no=row["leg_no"],
            ),
        )
    if table in _V2_GRAPH_NATIVE:
        _v2_financial_native_validate(db, scope, table, row)
        columns = _v2_table_cols(db, table)
        if not columns:
            _v2_projection_required("Required canonical table missing: " + table)
        values = {k: v for k, v in row.items() if k not in _V2_GRAPH_METADATA or k in columns}
        if any(k not in columns for k in values):
            _v2_projection_required("Canonical column missing for " + table)
        if "party_uid" in row and row["party_uid"] is not None:
            _v2_graph_host(db, scope, "customer", row["party_uid"], "mst_customers", "customer_id")
        if table == "mst_customer_item_prices":
            _v2_graph_host(db, scope, "inv_product", row["item_uid"], "mst_products", "product_id")
            sale = _v2_graph_host(
                db, scope, "row:pos_sales", row["source_sale_uid"], "ops_documents", "document_id"
            )
            if sale["doc_status"] != "posted":
                _v2_projection_required("Customer price requires posted sale evidence")
            _v2_graph_actor(db, scope, row["actor_uid"])
            _v2_graph_int(row, "unit_price_paise", minimum=1)
            expected = (
                "cprice:"
                + hashlib.sha256(
                    json.dumps(
                        [str(scope["tid"]), str(scope["bid"]), row["party_uid"], row["item_uid"]],
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest()
            )
            if row["record_uid"] != expected:
                _v2_projection_required("Customer price identity does not match its scope")
        return table, "record_uid", values
    _v2_projection_required("Canonical writer is not registered for " + table)


def _v2_financial_key(kind, uid):
    return "v2-" + kind + ":" + hashlib.sha256(uid.encode()).hexdigest()


def _v2_financial_permission(decisions, key):
    decision = (decisions or {}).get(key)
    if decision is None or not decision.allowed:
        raise ApiError(
            403, "FEATURE_DENIED", "Financial action is outside current write permissions"
        )


def _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key):
    _v2_financial_permission(decisions, function_key)
    role = db.execute(
        text(
            "SELECT role_code FROM org_user_branches WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid AND status='active'"
        ),
        scope,
    ).scalar_one()
    supervisor = role in ("owner", "manager")
    rows = {e["table"] + ":" + e["uid_val"]: e["row"] for e in entries}
    if not any(
        e["uid_val"] == uid
        or any(e["row"].get(k) == uid for k in ("source_uid", "session_uid", "obligation_uid"))
        for e in entries
    ):
        _v2_projection_required("Command root is missing from its saved graph")
    if domain == "sales_document":
        writable = {
            "sales.billing.post_bill",
            "sales.billing.apply_bill_discount",
            "sales.hold.resume_held_bill",
            "sales.payments.record_cash_collection",
            "sales.payments.record_pending_non_cash",
            "sales.payments.verify_external_payment",
            "sales.quotation.create_quotation",
            "sales.quotation.convert_proforma_to_invoice",
            "sales.hold.create_recurring_schedule",
            "sales.import.reconcile_imported_payments",
            "sales.import.confirm_local_history_import",
        }
        if function_key not in writable:
            _v2_projection_required("Sales read permission is not write authority")
        for entry in entries:
            table = entry["table"]
            row = entry["row"]
            if table == "fin_cash_sessions":
                actual = _v2_graph_host(
                    db,
                    scope,
                    "row:fin_cash_sessions",
                    entry["uid_val"],
                    "fin_cash_sessions",
                    "session_id",
                )
                opened_actor_id = _v2_graph_actor(db, scope, row["opened_by_user_uid"])
                if (
                    _v2_decimal_to_paise(actual["opening_amount"]) != row.get("opening_paise")
                    or actual["session_status"].upper() != row.get("status")
                    or actual["opened_by_user_id"] != opened_actor_id
                ):
                    _v2_projection_required("Sales cash context cannot modify register custody")
            if table == "pos_sales":
                identity = _v2_get_identity(db, scope["bid"], "row:pos_sales", entry["uid_val"])
                if not identity or function_key == "sales.billing.post_bill":
                    _v2_financial_permission(
                        decisions,
                        (
                            "sales.billing.post_bill"
                            if row["status"] in ("POSTED", "VOID")
                            else "sales.hold.resume_held_bill"
                        ),
                    )
                if row.get("discount_paise", 0) > 0:
                    _v2_financial_permission(decisions, "sales.billing.apply_bill_discount")
            if (
                table == "fin_payments"
                and row.get("method") == "CASH"
                and function_key == "sales.billing.post_bill"
            ):
                _v2_financial_permission(decisions, "sales.billing.checkout_cash")
            if table == "mst_party_terms" and any(
                row.get(k) for k in ("limit_paise", "terms_days", "approval_uid")
            ):
                _v2_projection_required("Sales cannot change customer credit policy")
            if table == "crd_obligations" and not _v2_get_identity(
                db, scope["bid"], "row:crd_obligations", entry["uid_val"]
            ):
                _v2_financial_permission(decisions, "sales.billing.create_credit_bill")
            if (
                table in ("pos_sale_lines", "fin_payments")
                and "pos_sales:" + str(row.get("sale_uid")) not in rows
            ):
                _v2_projection_required("Sale child must include its complete owning sale")
            if (
                table == "inv_stock_movements"
                and "pos_sale_lines:" + str(row.get("sale_line_uid")) not in rows
            ):
                _v2_projection_required("Stock leg is not owned by the saved sale graph")
    else:
        if not function_key.startswith("cash." if domain == "cash_register" else "credit."):
            _v2_projection_required("Financial action belongs to another domain")
        # Read-only catalog keys cannot submit row graphs.
        if any(
            part in function_key.split(".")
            for part in (
                "overview",
                "audit",
                "accounts",
                "supplier_dues",
                "due_management",
                "follow_up",
            )
        ):
            write_suffixes = {
                "customer_credit_limit",
                "supplier_credit_limit",
                "credit_limit_change_request",
                "payment_claim_status",
                "due_date_extension_request",
                "customer_due_reminder",
                "supplier_due_reminder",
                "record_payment_promise",
                "dispute_customer_due",
                "automatic_reminders",
            }
            if function_key.rsplit(".", 1)[-1] not in write_suffixes:
                _v2_projection_required("Read permission is not financial write authority")
        for entry in entries:
            table = entry["table"]
            row = entry["row"]
            if domain == "cash_register":
                if table == "fin_cash_sessions":
                    if row.get("status") == "OPEN":
                        _v2_financial_permission(decisions, "cash.register.open_register")
                        if not _v2_actor_matches(scope, row.get("opened_by_user_uid")):
                            _v2_projection_required("Cash opener must match submitting actor")
                    elif function_key not in (
                        "cash.reconciliation.variance_approval",
                        "cash.reconciliation.end_of_day_cash_close",
                        "cash.register.close_register",
                        "cash.reconciliation.blind_cash_closing",
                    ) or not _v2_actor_matches(scope, row.get("closed_by_user_uid")):
                        _v2_projection_required("Cash close requires current supervisor approval")
                if table == "fin_cash_entries":
                    source_keys = {
                        "MANUAL": "manual_cash_in",
                        "PETTY_CASH": "petty_cash_payout",
                        "SALE_COLLECTION": "record_sale_collection",
                        "SUPPLIER_PAYMENT": "make_supplier_payment",
                        "EXPENSE_PAYMENT": "record_expense_cash_payment",
                        "SALARY_PAYMENT": "record_salary_cash_payment",
                        "REFUND_PAYOUT": "record_refund_cash_payout",
                        "CUSTOMER_ADVANCE": "record_customer_advance",
                        "CASH_TRANSFER": "@transfer",
                        "BANK_DEPOSIT": "@transfer",
                        "INTERBRANCH_CASH": "@transfer",
                    }
                    suffix = source_keys.get(row.get("source_kind"))
                    if suffix is None or function_key != (
                        "cash.transfers.transfer_approval"
                        if suffix == "@transfer"
                        else "cash.payments." + suffix
                    ):
                        _v2_projection_required("Cash source requires its exact action permission")
                    if (
                        row.get("source_kind") in ("SUPPLIER_PAYMENT", "SALARY_PAYMENT")
                        or (row.get("source_kind") == "MANUAL" and row.get("direction") == "OUT")
                        or suffix == "@transfer"
                    ):
                        # Feature permission already verified via _v2_financial_permission above.
                        pass
                if table == "fin_cash_entries" and not _v2_actor_matches(scope, row.get("actor_uid")):
                    _v2_projection_required("Cash entry actor must match the submitting actor")
                if table == "fin_payments":
                    _v2_projection_required("Payments must use their owning sales command")
            if table == "mst_party_terms":
                _v2_financial_permission(
                    decisions,
                    (
                        "credit.accounts.customer_credit_limit"
                        if row.get("side") == "CUSTOMER"
                        else "credit.supplier_dues.supplier_credit_limit"
                    ),
                )
    for entry in entries:
        table = entry["table"]
        row = entry["row"]
        if table in _V2_GRAPH_NATIVE or table == "fin_cash_entries":
            _v2_graph_int(row, "record_version", minimum=1)
            _v2_graph_stamp(row.get("modified_at_ms"))
        for key, value in row.items():
            if key.endswith("_uid") and value is not None:
                _v2_graph_uid(value)
        if table == "ops_work_items":
            allowed = {
                "cash_register": {"CASH_SESSION"},
                "credit_obligation": {
                    "CREDIT_COLLECTION",
                    "CREDIT_LIMIT_CHANGE",
                    "CREDIT_WRITE_OFF",
                    "DUE_DATE_EXTENSION",
                },
            }.get(domain, set())
            if row.get("source_kind") not in allowed:
                _v2_projection_required("Work item source is outside command domain")
            work_keys = {
                "CASH_SESSION": {
                    "cash.register.close_register",
                    "cash.reconciliation.variance_approval",
                    "cash.reconciliation.end_of_day_cash_close",
                    "cash.reconciliation.blind_cash_closing",
                },
                "CREDIT_COLLECTION": {"credit.collections.record_customer_collection"},
                "CREDIT_LIMIT_CHANGE": {"credit.accounts.credit_limit_change_request"},
                "CREDIT_WRITE_OFF": {"credit.settlements.approve_write_off"},
                "DUE_DATE_EXTENSION": {"credit.due_management.due_date_extension_request"},
            }
            if function_key not in work_keys.get(row.get("source_kind"), set()):
                _v2_projection_required("Work item requires its source action permission")
            for key in ("requested_by", "decided_by"):
                if row.get(key) is not None:
                    actor = row[key]
                    if (
                        key == "decided_by"
                        and isinstance(actor, str)
                        and actor.endswith(":owner_override")
                        and _v2_actor_matches(scope, actor, allow_owner_override=True)
                    ):
                        actor = str(scope["uid"])
                    _v2_graph_actor(db, scope, actor)
            if row.get("state") in ("APPROVED", "REJECTED") and not _v2_actor_matches(
                scope, row.get("decided_by"), allow_owner_override=True
            ):
                _v2_projection_required("Approval actor must match submitting actor")
        if table == "ops_document_steps":
            steps = {
                "cash_register": {
                    "CASH_DRAWER",
                    "CASH_DRAWER_ASSIGN",
                    "CASH_TRANSFER",
                    "BANK_DEPOSIT",
                    "INTERBRANCH_CASH",
                    "SHIFT_HANDOVER",
                    "EMERGENCY_REASSIGN",
                },
                "credit_obligation": {
                    "CRD_CREDIT_LIMIT",
                    "CRD_SUPPLIER_CLAIM",
                    "CRD_REMINDER",
                    "CRD_PROMISE",
                    "CRD_DISPUTE",
                    "CRD_AUTO_REMINDER",
                },
                "sales_document": {
                    "QUOTATION",
                    "PROFORMA",
                    "PAYMENT_RECONCILIATION",
                    "SALE_HISTORY_IMPORT",
                },
            }
            if row.get("step_kind") not in steps.get(domain, set()):
                _v2_projection_required("Operational step is outside command domain")
            step_keys = {
                "CASH_DRAWER": {"cash.register.open_register", "cash.register.multiple_drawers"},
                "CASH_DRAWER_ASSIGN": {"cash.register.assign_cashier"},
                "CASH_TRANSFER": {
                    "cash.transfers.drawer_to_manager",
                    "cash.transfers.transfer_approval",
                },
                "BANK_DEPOSIT": {
                    "cash.transfers.bank_deposit_request",
                    "cash.transfers.transfer_approval",
                    "cash.transfers.bank_settlement_verification",
                },
                "INTERBRANCH_CASH": {
                    "cash.transfers.interbranch_cash_handoff",
                    "cash.transfers.transfer_approval",
                },
                "SHIFT_HANDOVER": {"cash.shifts.open", "cash.shifts.handover_receiver_acceptance"},
                "EMERGENCY_REASSIGN": {"cash.shifts.emergency_reassignment"},
                "CRD_CREDIT_LIMIT": {
                    "credit.accounts.customer_credit_limit",
                    "credit.supplier_dues.supplier_credit_limit",
                    "credit.accounts.credit_limit_change_request",
                },
                "CRD_SUPPLIER_CLAIM": {
                    "credit.supplier_dues.payment_claim_status",
                    "credit.settlements.supplier_owner_payment_acceptance",
                },
                "CRD_REMINDER": {
                    "credit.follow_up.customer_due_reminder",
                    "credit.follow_up.supplier_due_reminder",
                },
                "CRD_PROMISE": {"credit.follow_up.record_payment_promise"},
                "CRD_DISPUTE": {"credit.follow_up.dispute_customer_due"},
                "CRD_AUTO_REMINDER": {"credit.follow_up.automatic_reminders"},
                "QUOTATION": {
                    "sales.quotation.create_quotation",
                    "sales.quotation.convert_proforma_to_invoice",
                },
                "PROFORMA": {
                    "sales.quotation.create_quotation",
                    "sales.quotation.convert_proforma_to_invoice",
                },
                "PAYMENT_RECONCILIATION": {"sales.import.reconcile_imported_payments"},
                "SALE_HISTORY_IMPORT": {"sales.import.confirm_local_history_import"},
            }
            if function_key not in step_keys.get(row.get("step_kind"), set()):
                _v2_projection_required("Operational step requires its source action permission")
            if row.get("staff_uid") is not None:
                _v2_graph_actor(db, scope, row["staff_uid"])
        if table in ("crd_allocations", "fin_standalone_settlements", "fin_cash_entries"):
            _v2_graph_int(row, "amount_paise", minimum=1)
            _v2_graph_int(row, "leg_no", minimum=1)


def _v2_financial_native_validate(db, scope, table, row):
    if table == "mst_party_terms":
        if row.get("side") != "CUSTOMER":
            _v2_projection_required("Canonical supplier identity mapping required")
        if row.get("terms_days") is not None:
            _v2_graph_int(row, "terms_days")
        if row.get("limit_paise") is not None:
            _v2_graph_int(row, "limit_paise")
    if table == "crd_obligations":
        if row.get("side") != "RECEIVABLE" or row.get("source_kind") != "SALE":
            _v2_projection_required("Credit obligation requires its canonical source writer")
        sale = _v2_graph_host(
            db, scope, "row:pos_sales", row["source_uid"], "ops_documents", "document_id"
        )
        customer = _v2_graph_host(
            db, scope, "customer", row["party_uid"], "mst_customers", "customer_id"
        )
        if (
            sale["doc_status"] != "posted"
            or sale["customer_id"] != customer["customer_id"]
            or _v2_graph_int(row, "principal_paise", minimum=1)
            != _v2_decimal_to_paise(sale["grand_total_amount"])
            or row.get("currency") != "INR"
        ):
            _v2_projection_required("Receivable does not match the posted customer invoice")
    if table == "fin_standalone_settlements":
        obligation = _v2_graph_host(
            db, scope, "row:crd_obligations", row["source_uid"], "crd_obligations", "record_uid"
        )
        if (
            row.get("source_kind") != "CUSTOMER_COLLECTION"
            or row.get("party_uid") != obligation["party_uid"]
            or row.get("state") != "CONFIRMED"
            or row.get("direction") != "IN"
            or row.get("method") not in ("CASH", "UPI", "CARD", "BANK")
        ):
            _v2_projection_required("Settlement requires confirmed same-party receivable evidence")
    if table == "crd_allocations":
        obligation = _v2_graph_host(
            db, scope, "row:crd_obligations", row["obligation_uid"], "crd_obligations", "record_uid"
        )
        if row.get("direction") != "APPLY" or row.get("reversal_of") is not None:
            _v2_projection_required(
                "Allocation reversal requires its canonical compensating source"
            )
        if row.get("evidence_kind") == "PAYMENT":
            payment = _v2_graph_host(
                db, scope, "row:fin_payments", row["evidence_uid"], "fin_payments", "payment_id"
            )
            sale = (
                db.execute(
                    text(
                        "SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"
                    ),
                    {**scope, "id": payment["document_id"]},
                )
                .mappings()
                .first()
            )
            customer = _v2_graph_host(
                db, scope, "customer", obligation["party_uid"], "mst_customers", "customer_id"
            )
            if (
                not sale
                or sale["doc_status"] != "posted"
                or sale["customer_id"] != customer["customer_id"]
                or payment["payment_status"] != "confirmed"
                or payment["direction"] != "in"
            ):
                _v2_projection_required("Allocation requires confirmed same-party payment evidence")
        elif row.get("evidence_kind") == "SETTLEMENT":
            settlement = _v2_graph_host(
                db,
                scope,
                "row:fin_standalone_settlements",
                row["evidence_uid"],
                "fin_standalone_settlements",
                "record_uid",
            )
            if (
                settlement["source_uid"] != row["obligation_uid"]
                or settlement["state"] != "CONFIRMED"
            ):
                _v2_projection_required("Allocation settlement evidence does not match receivable")
        else:
            _v2_projection_required(
                "Allocation evidence needs a canonical source; reference text is not evidence"
            )
    if row.get("approval_uid") is not None:
        approval = _v2_graph_host(
            db, scope, "row:ops_work_items", row["approval_uid"], "ops_work_items", "record_uid"
        )
        if approval["state"] != "APPROVED":
            _v2_projection_required("Financial approval is not approved")


def _v2_cash_balance(db, scope, session_uid, drawer):
    cash = (
        db.execute(
            text(
                "SELECT amount,direction FROM fin_cash_entries WHERE tenant_id=:tid AND branch_id=:bid AND session_id=:sid"
            ),
            {**scope, "sid": drawer["session_id"]},
        )
        .mappings()
        .all()
    )
    unrepresented = (
        db.execute(
            text(
                "SELECT p.amount,p.direction FROM fin_payments p WHERE p.tenant_id=:tid AND p.branch_id=:bid AND p.drawer_session_ref=:ref AND p.payment_method='cash' AND p.payment_status='confirmed' AND NOT EXISTS(SELECT 1 FROM fin_cash_entries e WHERE e.tenant_id=p.tenant_id AND e.branch_id=p.branch_id AND e.source_payment_id=p.payment_id)"
            ),
            {**scope, "ref": session_uid},
        )
        .mappings()
        .all()
    )
    return _v2_decimal_to_paise(drawer["opening_amount"]) + sum(
        _v2_decimal_to_paise(r["amount"]) * (1 if r["direction"] == "in" else -1)
        for r in cash + unrepresented
    )


def _v2_validate_financial_ledgers(db, scope, entries, *, allow_edit_posted_bill=False):
    # Validate against all canonical rows, including payments made concurrently
    # by another device; checking only this submitted image is insufficient.
    for entry in entries:
        table = entry["table"]
        row = entry["row"]
        if table == "pos_sales":
            sale = _v2_graph_host(
                db, scope, "row:pos_sales", row["sale_uid"], "ops_documents", "document_id"
            )
            deleted_filter = (
                " AND deleted_at_ms IS NULL"
                if "deleted_at_ms" in _v2_table_cols(db, "ops_document_items")
                else ""
            )
            lines = (
                db.execute(
                    text(
                        "SELECT line_subtotal,line_discount_amount,line_tax_amount,line_total FROM ops_document_items WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"
                        + deleted_filter
                    ),
                    {**scope, "id": sale["document_id"]},
                )
                .mappings()
                .all()
            )
            line_sub = sum(_v2_decimal_to_paise(line["line_subtotal"]) for line in lines)
            line_disc = sum(_v2_decimal_to_paise(line["line_discount_amount"]) for line in lines)
            line_tax = sum(_v2_decimal_to_paise(line["line_tax_amount"]) for line in lines)
            line_total = sum(_v2_decimal_to_paise(line["line_total"]) for line in lines)
            bill_disc = _v2_decimal_to_paise(sale.get("bill_discount_amount") or "0.00")
            if (
                line_sub != _v2_decimal_to_paise(sale["subtotal_amount"])
                or line_disc != _v2_decimal_to_paise(sale["item_discount_amount"])
                or line_tax != _v2_decimal_to_paise(sale["tax_amount"])
                or bill_disc < 0
                or line_total - bill_disc != _v2_decimal_to_paise(sale["grand_total_amount"])
            ):
                _v2_projection_required("Canonical invoice lines do not reconcile to header")
            payments = db.execute(
                text(
                    "SELECT amount FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id AND payment_status IN ('confirmed','pending')"
                ),
                {**scope, "id": sale["document_id"]},
            ).scalars()
            if sum(_v2_decimal_to_paise(v) for v in payments) > _v2_decimal_to_paise(
                sale["grand_total_amount"]
            ):
                _v2_projection_required("Canonical payments exceed invoice value")
        if table == "fin_cash_sessions" and row.get("status") == "CLOSED":
            drawer = _v2_graph_host(
                db,
                scope,
                "row:fin_cash_sessions",
                entry["uid_val"],
                "fin_cash_sessions",
                "session_id",
            )
            balance = _v2_cash_balance(db, scope, entry["uid_val"], drawer)
            if _v2_decimal_to_paise(drawer["counted_close_amount"]) != balance:
                approvals = (
                    db.execute(
                        text(
                            "SELECT * FROM ops_work_items WHERE tenant_id=:tid AND branch_id=:bid AND source_kind='CASH_SESSION' AND source_uid=:source AND action_code='CLOSE_COUNT' AND state='APPROVED' AND deleted_at_ms IS NULL"
                        ),
                        {**scope, "source": entry["uid_val"]},
                    )
                    .mappings()
                    .all()
                )
                expected_from_approval = None
                if len(approvals) == 1:
                    raw_reason = approvals[0].get("reason")
                    if isinstance(raw_reason, str) and raw_reason.strip().startswith("{"):
                        try:
                            parsed_reason = json.loads(raw_reason)
                            if isinstance(parsed_reason, dict):
                                expected_from_approval = parsed_reason.get("expected_paise")
                        except (ValueError, TypeError):
                            expected_from_approval = None
                if (
                    len(approvals) != 1
                    or approvals[0]["amount_paise"] != row.get("closing_paise")
                    or expected_from_approval != balance
                ):
                    _v2_projection_required(
                        "Cash close balance changed or requires reviewed variance"
                    )
        if table == "crd_allocations":
            allocation_rows = (
                db.execute(
                    text(
                        "SELECT * FROM crd_allocations WHERE tenant_id=:tid AND branch_id=:bid AND deleted_at_ms IS NULL AND (obligation_uid=:ob OR (evidence_kind=:kind AND evidence_uid=:ev))"
                    ),
                    {
                        **scope,
                        "ob": row["obligation_uid"],
                        "kind": row["evidence_kind"],
                        "ev": row["evidence_uid"],
                    },
                )
                .mappings()
                .all()
            )
            used = sum(
                int(a["amount_paise"]) if a["direction"] == "APPLY" else -int(a["amount_paise"])
                for a in allocation_rows
                if a["evidence_kind"] == row["evidence_kind"]
                and a["evidence_uid"] == row["evidence_uid"]
            )
            allocated = sum(
                int(a["amount_paise"]) if a["direction"] == "APPLY" else -int(a["amount_paise"])
                for a in allocation_rows
                if a["obligation_uid"] == row["obligation_uid"]
            )
            obligation = _v2_graph_host(
                db,
                scope,
                "row:crd_obligations",
                row["obligation_uid"],
                "crd_obligations",
                "record_uid",
            )
            if row["evidence_kind"] == "PAYMENT":
                evidence = _v2_graph_host(
                    db, scope, "row:fin_payments", row["evidence_uid"], "fin_payments", "payment_id"
                )
                capacity = _v2_decimal_to_paise(evidence["amount"])
            else:
                evidence = _v2_graph_host(
                    db,
                    scope,
                    "row:fin_standalone_settlements",
                    row["evidence_uid"],
                    "fin_standalone_settlements",
                    "record_uid",
                )
                capacity = int(evidence["amount_paise"])
            if not 0 <= used <= capacity or not 0 <= allocated <= int(
                obligation["principal_paise"]
            ):
                _v2_projection_required(
                    "Allocation exceeds canonical receipt or outstanding balance"
                )
        if table == "mst_customer_item_prices":
            if row.get("deleted_at_ms") is not None:
                continue
            sale = _v2_graph_host(
                db, scope, "row:pos_sales", row["source_sale_uid"], "ops_documents", "document_id"
            )
            customer = _v2_graph_host(
                db, scope, "customer", row["party_uid"], "mst_customers", "customer_id"
            )
            product = _v2_graph_host(
                db, scope, "inv_product", row["item_uid"], "mst_products", "product_id"
            )
            if sale["customer_id"] != customer["customer_id"]:
                _v2_projection_required("Price evidence belongs to another customer")
            source = next(
                (
                    e["row"]
                    for e in entries
                    if e["table"] == "pos_sale_lines"
                    and e["row"].get("sale_uid") == row["source_sale_uid"]
                    and e["row"].get("item_uid") == row["item_uid"]
                    and e["row"].get("unit_price_paise") == row["unit_price_paise"]
                    and (
                        allow_edit_posted_bill
                        or (
                            e["row"].get("customer_price_override") == 1
                            and (e["row"].get("customer_price_version") or 0) <= row["record_version"]
                            and e["row"].get("deleted_at_ms") is None
                        )
                    )
                ),
                None,
            )
            if source is None:
                _v2_projection_required("Price version has no matching saved override line")


def _v2_financial_apply_row(
    db, scope, entry, now_ms, draft_documents, *, entries=None, allow_bill_discount=False, allow_void_bill=False, allow_edit_posted_bill=False
):
    table = entry["table"]
    row = entry["row"]
    uid = entry["uid_val"]
    kind = "row:" + table
    host_table, idcol, values = _v2_graph_mapped_values(
        db, scope, table, row, entries=entries
    )
    identity = _v2_get_identity(db, scope["bid"], kind, uid)
    previous = None
    if identity:
        previous = _v2_graph_host(db, scope, kind, uid, host_table, idcol)
    elif idcol == "record_uid":
        previous = (
            db.execute(
                text(
                    f"SELECT * FROM {host_table} WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:id"
                ),
                {**scope, "id": uid},
            )
            .mappings()
            .first()
        )
    if previous is not None:
        # Immutable posted facts cannot be changed by another root's graph.
        immutable = set(values) - {
            "record_version",
            "modified_at_ms",
            "deleted_at_ms",
            "state",
            "due_ms",
            "original_due_ms",
        }
        if table == "pos_sales" and previous["doc_status"] == "draft":
            immutable = {"doc_number", "request_key", "client_created_ms"}
        elif table == "pos_sales" and allow_bill_discount and previous["doc_status"] == "posted":
            immutable -= {"bill_discount_amount", "grand_total_amount"}
        elif table == "pos_sales" and allow_edit_posted_bill and previous["doc_status"] == "posted":
            immutable -= {
                "customer_id",
                "subtotal_amount",
                "item_discount_amount",
                "bill_discount_amount",
                "tax_amount",
                "grand_total_amount",
                "posted_at",
            }
        elif table == "pos_sales" and allow_void_bill and previous["doc_status"] == "posted":
            immutable -= {"doc_status"}
        elif table == "fin_payments" and (allow_bill_discount or allow_void_bill or allow_edit_posted_bill):
            immutable -= {"amount", "payment_status", "payment_method"}
        elif table == "crd_obligations" and (allow_bill_discount or allow_edit_posted_bill):
            immutable -= {"principal_paise", "party_uid", "state"}
        elif table == "crd_obligations" and allow_void_bill:
            immutable -= {"state"}
        if table == "pos_sale_lines":
            if (
                row.get("deleted_at_ms") is not None
                and previous["document_id"] not in draft_documents
                and previous.get("deleted_at_ms") is None
                and not allow_edit_posted_bill
            ):
                _v2_projection_required("Posted line cannot be deleted")
            parent = db.execute(
                text(
                    "SELECT doc_status FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"
                ),
                {**scope, "id": previous["document_id"]},
            ).scalar_one()
            if parent == "draft" or previous["document_id"] in draft_documents:
                immutable = {"document_id", "line_number"}
        if table == "fin_payments":
            immutable -= {"payment_status", "payment_reference", "confirmed_at"}
        if table == "fin_cash_sessions":
            if previous["session_status"] == "closed":
                immutable = set(values)
            else:
                immutable -= {
                    "closed_by_user_id",
                    "counted_close_amount",
                    "session_status",
                    "closed_at",
                }
        if table in (
            "mst_customer_item_prices",
            "mst_party_terms",
            "ops_document_steps",
            "ops_schedules",
            "ops_work_items",
        ):
            immutable = {idcol}
        if table == "mst_customer_item_prices":
            immutable |= {"party_uid", "item_uid"}
            if row.get("deleted_at_ms") is not None:
                immutable |= {"unit_price_paise", "source_sale_uid", "actor_uid"}
        from decimal import Decimal

        def same(a, b):
            if a is None or b is None:
                return a is b
            if isinstance(a, Decimal) or isinstance(b, Decimal):
                return Decimal(str(a)) == Decimal(str(b))
            if hasattr(a, "isoformat"):
                a = a.isoformat(sep=" ")
            if hasattr(b, "isoformat"):
                b = b.isoformat(sep=" ")
            if (
                isinstance(a, str)
                and isinstance(b, str)
                and a.replace(".000000", "") == b.replace(".000000", "")
            ):
                return True
            return str(a) == str(b)

        if any(not same(previous.get(k), values[k]) for k in immutable):
            _v2_projection_required("Canonical immutable source changed: " + table)
        if (
            table == "fin_payments"
            and not allow_bill_discount
            and not allow_void_bill
            and not allow_edit_posted_bill
            and previous["payment_status"] != "pending"
            and values["payment_status"] != previous["payment_status"]
        ):
            _v2_projection_required("Confirmed payment requires a compensating transaction")
        if table in _V2_GRAPH_NATIVE:
            old_version = int(previous.get("record_version") or 1)
            new_version = int(values.get("record_version") or 1)
            changed = any(
                not same(previous.get(k), v)
                for k, v in values.items()
                if k not in ("modified_at_ms", "record_version")
            )
            if (
                table == "mst_customer_item_prices"
                and row.get("deleted_at_ms") is None
                and new_version <= old_version
                and row.get("source_sale_uid") != previous.get("source_sale_uid")
            ):
                # Multi-device offline customer price overrides from separate sales resolve
                # cleanly via LWW by modified_at_ms instead of deadlocking the second sale.
                old_mod = int(previous.get("modified_at_ms") or 0)
                new_mod = int(values.get("modified_at_ms") or 0)
                if changed and new_mod >= old_mod:
                    values["record_version"] = old_version + 1
                else:
                    values = {}
            elif (changed and new_version != old_version + 1) or (
                not changed and new_version < old_version
            ):
                _v2_projection_required("Canonical record version changed: " + table)
        if values:
            setters = ",".join(k + "=:" + k for k in values)
            db.execute(
                text(
                    f"UPDATE {host_table} SET {setters} WHERE tenant_id=:tid AND branch_id=:bid AND {idcol}=:hostid"
                ),
                {**scope, **values, "hostid": previous[idcol]},
            )
        host = previous[idcol]
    else:
        if table == "fin_cash_entries":
            drawer = _v2_graph_host(
                db,
                scope,
                "row:fin_cash_sessions",
                row["session_uid"],
                "fin_cash_sessions",
                "session_id",
            )
            if drawer["session_status"] != "open":
                _v2_projection_required("New cash entry requires an open canonical drawer")
            if row["direction"] == "OUT" and row["amount_paise"] > _v2_cash_balance(
                db, scope, row["session_uid"], drawer
            ):
                _v2_projection_required("Cash payout exceeds canonical drawer balance")
            if row["source_kind"] in ("CASH_TRANSFER", "BANK_DEPOSIT", "INTERBRANCH_CASH"):
                transfer = _v2_graph_host(
                    db,
                    scope,
                    "row:ops_document_steps",
                    row["source_uid"],
                    "ops_document_steps",
                    "record_uid",
                )
                if (
                    transfer["state"] != "APPROVED"
                    or transfer["charge_paise"] != row["amount_paise"]
                ):
                    _v2_projection_required("Cash transfer has no matching approved source")
        if (
            entry.get("deleted") or row.get("deleted_at_ms") is not None
        ) and table != "pos_sale_lines":
            _v2_projection_required("Missing tombstoned financial source")
        if table == "pos_sale_lines":
            if values["document_id"] not in draft_documents and not allow_edit_posted_bill:
                _v2_projection_required("Cannot append lines to a posted invoice")
        if table == "fin_cash_sessions":
            if db.execute(
                text(
                    "SELECT session_id FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid AND session_status='open'"
                ),
                scope,
            ).first():
                _v2_projection_required("Another canonical cash register is already open")
        if table == "mst_customer_item_prices" and not _v2_actor_matches(scope, row.get("actor_uid")):
            _v2_projection_required("New customer price actor must match submitting actor")
        if table == "pos_sales":
            values["created_by_user_id"] = scope["uid"]
            values["record_version"] = 1
        values = {**values, "tenant_id": scope["tid"], "branch_id": scope["bid"]}
        columns = ",".join(values)
        params = ",".join(":" + k for k in values)
        host = (
            db.execute(
                text(f"INSERT INTO {host_table} ({columns}) VALUES ({params})"), values
            ).lastrowid
            if idcol != "record_uid"
            else None
        )
        if idcol == "record_uid":
            db.execute(text(f"INSERT INTO {host_table} ({columns}) VALUES ({params})"), values)
            host = uid
        if table == "pos_sales":
            draft_documents.add(int(host))
        if table == "inv_stock_movements":
            pid = values["product_id"]
            current = db.execute(
                text(
                    "SELECT on_hand_qty FROM inv_stock_balances WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
                ),
                {**scope, "pid": pid},
            ).scalar()
            after = _v2_decimal_to_milli(current or 0) + row["qty_delta_milli"]
            if after < 0:
                allow_neg = False
                if _v2_schema_table_cols(db, "ops_branch_settings") is not None:
                    sp = db.execute(
                        text(
                            "SELECT value_json FROM ops_branch_settings "
                            "WHERE tenant_id=:tid AND branch_id=:bid "
                            "AND owner_scope='BRANCH' AND setting_code='inventory.stock_policy' "
                            "AND deleted_at_ms IS NULL LIMIT 1"
                        ),
                        scope,
                    ).scalar()
                    if sp:
                        try:
                            allow_neg = bool(json.loads(sp).get("allow_negative_stock"))
                        except Exception:
                            allow_neg = False
                if not allow_neg:
                    _v2_projection_required("Insufficient canonical stock; retained for reconciliation")
            if current is None:
                db.execute(
                    text(
                        "INSERT INTO inv_stock_balances(tenant_id,branch_id,product_id,on_hand_qty,balance_version) VALUES(:tid,:bid,:pid,:qty,1)"
                    ),
                    {**scope, "pid": pid, "qty": _v2_milli_to_decimal_str(after)},
                )
            else:
                db.execute(
                    text(
                        "UPDATE inv_stock_balances SET on_hand_qty=:qty,balance_version=balance_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
                    ),
                    {**scope, "pid": pid, "qty": _v2_milli_to_decimal_str(after)},
                )
            _v2_upsert_identity(
                db,
                scope,
                "inv_stock_movement",
                uid,
                str(host),
                1,
                now_ms,
                _v2_get_identity(db, scope["bid"], "inv_stock_movement", uid),
            )
    _v2_upsert_identity(
        db,
        scope,
        kind,
        uid,
        str(host),
        int(identity["server_revision"]) + 1 if identity else 1,
        now_ms,
        identity,
    )


def _v2_financial_stamp_ms(actual, source):
    if actual is None:
        return None
    from datetime import datetime, timezone

    value = actual if isinstance(actual, datetime) else datetime.fromisoformat(str(actual))
    milliseconds = int(value.replace(tzinfo=timezone.utc).timestamp()) * 1000
    return (
        source if type(source) is int and source // 1000 == milliseconds // 1000 else milliseconds
    )


_V2_PROJECTION_HOST_TABLE = {
    "pos_sales": ("ops_documents", "document_id"),
    "pos_sale_lines": ("ops_document_items", "line_id"),
    "fin_payments": ("fin_payments", "payment_id"),
    "inv_stock_movements": ("inv_stock_movements", "movement_id"),
    "fin_cash_sessions": ("fin_cash_sessions", "session_id"),
    "fin_cash_entries": ("fin_cash_entries", "cash_entry_id"),
    **{t: (t, "record_uid") for t in _V2_GRAPH_NATIVE},
}


def _v2_snapshot_proj_cache_lookup(db, scope, proj_cache, kind, uid, host_table, idcol):
    ident_map = proj_cache.get("ident")
    if ident_map is None:
        rows = db.execute(
            text(
                "SELECT entity_kind, entity_uid, host_key, tenant_id "
                "FROM syn_replica_identity WHERE branch_id=:bid AND entity_kind LIKE 'row:%'"
            ),
            {"bid": scope["bid"]},
        ).mappings().all()
        ident_map = {
            (str(r["entity_kind"]), str(r["entity_uid"])): r for r in rows
        }
        proj_cache["ident"] = ident_map
    identity = ident_map.get((kind, uid))
    if identity and int(identity["tenant_id"]) != int(scope["tid"]):
        _v2_projection_required("Identity tenant mismatch")
    host = str(identity["host_key"] or "") if identity else ""
    if idcol == "record_uid" and not host:
        host = uid
    if not host or (idcol != "record_uid" and not host.isdigit()):
        _v2_projection_required("Canonical parent missing: " + kind)
    tables = proj_cache.setdefault("tables", {})
    by_id = tables.get(host_table)
    if by_id is None:
        trows = db.execute(
            text(f"SELECT * FROM {host_table} WHERE tenant_id=:tid AND branch_id=:bid"),
            scope,
        ).mappings().all()
        by_id = {str(r[idcol]): dict(r) for r in trows if r.get(idcol) is not None}
        tables[host_table] = by_id
    found = by_id.get(str(host))
    if found is None:
        _v2_projection_required("Canonical parent missing: " + kind)
    return found


def _v2_financial_projection(db, scope, aggregate, *, proj_cache=None):
    import copy

    result = copy.deepcopy(aggregate)
    projected = []
    for entry in result["canonical_graph"]["rows"]:
        table = entry["table"]
        row = entry["row"]
        kind = "row:" + table
        mapped_meta = _V2_PROJECTION_HOST_TABLE.get(table)
        if mapped_meta is not None:
            host_table, idcol = mapped_meta
        else:
            host_table, idcol, _ = _v2_graph_mapped_values(
                db, scope, table, row, entries=result["canonical_graph"]["rows"]
            )
        if proj_cache is not None:
            actual = _v2_snapshot_proj_cache_lookup(
                db, scope, proj_cache, kind, entry["uid_val"], host_table, idcol
            )
        else:
            actual = _v2_graph_host(db, scope, kind, entry["uid_val"], host_table, idcol)
        if (
            table == "mst_customer_item_prices"
            and actual["source_sale_uid"] != row["source_sale_uid"]
        ):
            continue
        if table in _V2_GRAPH_NATIVE:
            entry["row"] = {k: actual[k] for k in row if k in actual}
        else:
            # Read financial amounts/state from canonical columns; source-only
            # precision/UID metadata is retained from the immutable audit image.
            if table == "pos_sales":
                for target, source in [
                    ("sub_total_paise", "subtotal_amount"),
                    ("tax_paise", "tax_amount"),
                    ("total_paise", "grand_total_amount"),
                ]:
                    row[target] = _v2_decimal_to_paise(actual[source])
                row["discount_paise"] = _v2_decimal_to_paise(
                    actual["item_discount_amount"]
                ) + _v2_decimal_to_paise(actual.get("bill_discount_amount") or "0.00")
                row["status"] = {"draft": "DRAFT", "posted": "POSTED", "cancelled": "VOID"}[
                    actual["doc_status"]
                ]
            elif table == "pos_sale_lines":
                for target, source in [
                    ("unit_price_paise", "unit_price"),
                    ("discount_paise", "line_discount_amount"),
                    ("tax_paise", "line_tax_amount"),
                    ("line_total_paise", "line_total"),
                ]:
                    row[target] = _v2_decimal_to_paise(actual[source])
                row["qty_milli"] = _v2_decimal_to_milli(actual["quantity"])
            elif table == "fin_payments":
                row["amount_paise"] = _v2_decimal_to_paise(actual["amount"])
                row["payment_status"] = {
                    "pending": "PENDING",
                    "confirmed": "CONFIRMED",
                    "void": "CANCELLED",
                    "failed": "CANCELLED",
                }[actual["payment_status"]]
                row["reference_code"] = actual["payment_reference"]
            elif table == "inv_stock_movements":
                row["qty_delta_milli"] = _v2_decimal_to_milli(actual["quantity_change"])
            elif table == "fin_cash_sessions":
                row["status"] = actual["session_status"].upper()
                row["opening_paise"] = _v2_decimal_to_paise(actual["opening_amount"])
                row["closing_paise"] = (
                    None
                    if actual["counted_close_amount"] is None
                    else _v2_decimal_to_paise(actual["counted_close_amount"])
                )
                prefix = f"system:user:{scope['tid']}:"
                use_sys_uid = isinstance(row.get("opened_by_user_uid"), str) and row["opened_by_user_uid"].startswith(prefix)
                row["opened_by_user_uid"] = (
                    f"{prefix}{actual['opened_by_user_id']}"
                    if use_sys_uid
                    else str(actual["opened_by_user_id"])
                )
                row["closed_by_user_uid"] = (
                    None
                    if actual["closed_by_user_id"] is None
                    else (
                        f"{prefix}{actual['closed_by_user_id']}"
                        if use_sys_uid
                        else str(actual["closed_by_user_id"])
                    )
                )
                row["closed_at_ms"] = _v2_financial_stamp_ms(
                    actual["closed_at"], row.get("closed_at_ms")
                )
            elif table == "fin_cash_entries":
                row["amount_paise"] = _v2_decimal_to_paise(actual["amount"])
            row["sync_status"] = "SYNCED"
        if table == "pos_sale_lines" and "deleted_at_ms" in actual:
            entry["row"]["deleted_at_ms"] = actual["deleted_at_ms"]
        entry["deleted"] = entry["row"].get("deleted_at_ms") is not None
        projected.append(entry)

    # Ensure every projected active mst_customer_item_prices row has a matching
    # active posted sale line in this sales_document so snapshot/pull apply on
    # both existing and updated POS clients never aborts with
    # "Customer price has no matching posted customer sale." after an edited bill.
    active_posted_sales = {
        e["row"]["sale_uid"]: e["row"].get("customer_uid")
        for e in projected
        if e["table"] == "pos_sales"
        and e["row"].get("status") == "POSTED"
        and e["row"].get("deleted_at_ms") is None
        and e["row"].get("sale_uid")
    }
    active_lines_by_key = {}
    for e in projected:
        if e["table"] != "pos_sale_lines":
            continue
        r = e["row"]
        if r.get("deleted_at_ms") is not None:
            continue
        suid = r.get("sale_uid")
        if suid not in active_posted_sales:
            continue
        key = (suid, r.get("item_uid"), r.get("unit_price_paise"))
        active_lines_by_key.setdefault(key, []).append(r)

    filtered_projected = []
    for e in projected:
        if e["table"] == "mst_customer_item_prices" and e["row"].get("deleted_at_ms") is None:
            r = e["row"]
            suid = r.get("source_sale_uid")
            if suid not in active_posted_sales or r.get("party_uid") != active_posted_sales.get(suid):
                continue
            key = (suid, r.get("item_uid"), r.get("unit_price_paise"))
            matching_lines = active_lines_by_key.get(key)
            if not matching_lines:
                continue
            for line_row in matching_lines:
                if line_row.get("customer_price_override") != 1:
                    line_row["customer_price_override"] = 1
        filtered_projected.append(e)

    result["canonical_graph"]["rows"] = filtered_projected
    return result


def _v2_current_sale_prices(entries, uid, action):
    """Older clients attach every remembered price ever sourced from this bill."""
    sale = next((e["row"] for e in entries if e["table"] == "pos_sales" and e["uid_val"] == uid), None)
    if not sale or sale["status"] != ("VOID" if action == "void_bill" else "POSTED"):
        _v2_projection_required("Sale action requires its matching saved bill")
    active_lines = {
        (e["row"].get("item_uid"), e["row"].get("unit_price_paise"))
        for e in entries
        if e["table"] == "pos_sale_lines" and not e["deleted"] and e["row"].get("sale_uid") == uid
    }
    current = []
    for entry in entries:
        if entry["table"] == "mst_customer_item_prices":
            price = entry["row"]
            if price.get("source_sale_uid") != uid:
                _v2_projection_required("Customer price must belong to the submitted sale")
            # A void is never a price change. An edit cannot update the old
            # customer's price or a rate from a removed/replaced line.
            if action == "void_bill" or (not entry["deleted"] and (
                price.get("party_uid") != sale.get("customer_uid")
                or (price.get("item_uid"), price.get("unit_price_paise")) not in active_lines
            )):
                continue
        current.append(entry)
    return current


def _v2_same_cancelled_sale(db, scope, uid, revision, entries):
    """A second terminal voided the same version. Compare facts, not local clocks."""
    lines = {e["uid_val"] for e in entries if e["table"] == "pos_sale_lines"}
    for entry in entries:
        table, row = entry["table"], entry["row"]
        if table == "pos_sales":
            if entry["uid_val"] != uid:
                return False
        elif table == "inv_stock_movements":
            if row.get("sale_line_uid") not in lines:
                return False
        elif table in {"pos_sale_lines", "fin_payments"}:
            if row.get("sale_uid") != uid:
                return False
            if table == "fin_payments" and row.get("payment_status") != "CANCELLED":
                return False
        else:
            return False
    saved = db.execute(text("""
        SELECT event_body FROM ops_replica_log
        WHERE tenant_id=:tid AND branch_id=:bid AND aggregate_kind='sales_document'
          AND aggregate_uid=:sale AND result_revision=:rev AND result_code='APPLIED'
          AND change_seq IS NOT NULL AND deleted_at_ms IS NULL
        ORDER BY change_seq DESC LIMIT 1
    """), {**scope, "sale": uid, "rev": revision}).scalar_one_or_none()
    if not saved:
        return False
    prior = json.loads(saved)
    if not any(e["table"] == "pos_sales" and e["uid_val"] == uid and e["row"]["status"] == "VOID"
               for e in prior["canonical_graph"]["rows"]):
        return False

    def facts(rows):
        ignored = {"sync_status", "last_updated", "row_version", "deleted_at_ms"}
        return {
            (e["table"], e["uid_val"], e["deleted"]): json.dumps(
                {k: v for k, v in e["row"].items() if k not in ignored}, sort_keys=True
            )
            for e in rows
        }

    expected = facts(entries)
    return (expected == facts(prior["canonical_graph"]["rows"])
            and expected == facts(_v2_financial_projection(db, scope, prior)["canonical_graph"]["rows"]))


def _v2_apply_financial_graph(
    db, scope, domain, uid, body, base_revision, now_ms, decisions, function_key, operation_uid
):
    entries = _v2_financial_graph(body, domain)
    identity = _v2_get_identity(db, scope["bid"], domain, uid)
    known = int(identity["server_revision"]) if identity else 0
    if base_revision != known:
        if (domain == "sales_document" and function_key == "sales.billing.post_bill"
                and body.get("action") == "void_bill" and 0 < base_revision == known - 1):
            _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key)
            entries = _v2_current_sale_prices(entries, uid, "void_bill")
            if _v2_same_cancelled_sale(db, scope, uid, known, entries):
                return "ALREADY_VOID", known, None, None
        return "CONFLICT", None, None, None
    _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key)
    _v2_validate_sale_graph(db, scope, entries, decisions)
    draft_documents = set(
        db.execute(
            text(
                "SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_status='draft'"
            ),
            scope,
        ).scalars()
    )
    allow_bill_discount = function_key == "sales.billing.apply_bill_discount"
    allow_void_bill = domain == "sales_document" and body.get("action") == "void_bill"
    allow_edit_posted_bill = (
        domain == "sales_document" and body.get("action") == "EDIT_POSTED_BILL"
    )
    if allow_void_bill or allow_edit_posted_bill:
        entries = _v2_current_sale_prices(entries, uid, body["action"])
    for entry in entries:
        _v2_financial_apply_row(
            db,
            scope,
            entry,
            now_ms,
            draft_documents,
            entries=entries,
            allow_bill_discount=allow_bill_discount,
            allow_void_bill=allow_void_bill,
            allow_edit_posted_bill=allow_edit_posted_bill,
        )
    _v2_validate_financial_ledgers(
        db, scope, entries, allow_edit_posted_bill=allow_edit_posted_bill
    )
    image = _v2_financial_projection(
        db, scope, {"canonical_graph": {"version": 1, "rows": entries}}
    )
    if domain == "sales_document":
        from uuid import uuid4

        for entry in entries:
            if entry["table"] != "pos_sales":
                continue
            sale_uid = entry["uid_val"]
            row_identity = _v2_get_identity(db, scope["bid"], "row:pos_sales", sale_uid)
            db.execute(
                text(
                    "INSERT INTO ops_revision_audit (tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,actor_uid,device_ref,operation_uid,event_ms,before_patch,after_patch,record_version,modified_at_ms) VALUES(:tid,:bid,:id,'sales_source',:sale,:rev,:actor,:device,:op,:now,NULL,:body,1,:now)"
                ),
                {
                    **scope,
                    "id": str(uuid4()),
                    "sale": sale_uid,
                    "rev": row_identity["server_revision"],
                    "actor": str(scope["uid"]),
                    "device": str(scope["did"]),
                    "op": operation_uid,
                    "now": now_ms,
                    "body": json.dumps(image, separators=(",", ":")),
                },
            )
    _v2_upsert_identity(db, scope, domain, uid, uid, known + 1, now_ms, identity)
    return "APPLIED", known + 1, image, None


def _v2_apply_module_domain(db, scope, agg_kind: str, aggregate_uid: str, body_obj: dict,
                            base_revision: int, now_ms: int, *, function_key=None, decisions=None, operation_uid=None):
    if agg_kind in _V2_FINANCIAL_DOMAINS:
        from sqlalchemy.exc import IntegrityError
        try:
            return _v2_apply_financial_graph(db,scope,agg_kind,aggregate_uid,body_obj,base_revision,now_ms,decisions,function_key,operation_uid)
        except (KeyError,TypeError,ValueError,OverflowError) as exc:
            _SYNC_LOG.exception(
                "v2 financial graph validation error domain=%s uid=%s fn=%s",
                agg_kind, aggregate_uid, function_key,
            )
            detail = f"{type(exc).__name__}: {str(exc)[:120]}"
            raise ApiError(
                409,
                "SYNC_V2_CANONICAL_PROJECTION_REQUIRED",
                f"Saved financial source is incomplete or malformed ({detail})",
                details={"domain": agg_kind, "error_type": type(exc).__name__},
            ) from None
        except IntegrityError as exc:
            _SYNC_LOG.exception(
                "v2 financial graph integrity error domain=%s uid=%s fn=%s",
                agg_kind, aggregate_uid, function_key,
            )
            raise ApiError(
                409,
                "SYNC_V2_CANONICAL_PROJECTION_REQUIRED",
                "Canonical financial identity or evidence already exists",
                details={"domain": agg_kind, "error_type": type(exc).__name__},
            ) from None
    if agg_kind == "crm_group" and "canonical_graph" not in body_obj:
        return _v2_apply_crm_group(db, scope, aggregate_uid, body_obj, base_revision, now_ms,
                                   function_key=function_key, decisions=decisions)
    if agg_kind == "supplier" and "canonical_graph" not in body_obj:
        return _v2_apply_supplier(db, scope, aggregate_uid, body_obj, base_revision, now_ms,
                                  function_key=function_key)
    from app.modules.sync.business.module_graphs import apply_module_graph
    return apply_module_graph(db, scope, agg_kind, aggregate_uid, body_obj, base_revision, now_ms)


def v2_commands(session: dict, body: dict) -> dict:
    from uuid import uuid4
    from sqlalchemy import inspect as sa_inspect
    commands = body.get("commands")
    if not isinstance(commands, list) or not 1 <= len(commands) <= V2_MAX_COMMANDS:
        raise ApiError(400, "INVALID_INPUT", "Expected 1 to 20 commands")
    seen_ops = set()
    parsed = []
    for item in commands:
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_COMMAND", "Command must be an object")
        op_uid = item.get("operation_uid")
        agg_kind = item.get("aggregate_kind")
        agg_uid = item.get("aggregate_uid")
        actor_uid = item.get("actor_uid")
        fn_key = item.get("function_key")
        pol_rev = item.get("policy_revision")
        cmd_body = item.get("command_body")
        req_hash = item.get("request_hash")
        local_seq = _positive(item.get("installation_sequence"), "installation_sequence")
        base_rev = _positive(item.get("base_revision"), "base_revision", allow_zero=True)
        if (not isinstance(op_uid, str) or not V2_IDENTIFIER_RE.fullmatch(op_uid)
                or op_uid in seen_ops
                or not isinstance(agg_kind, str) or not V2_IDENTIFIER_RE.fullmatch(agg_kind)
                or not isinstance(agg_uid, str) or not V2_IDENTIFIER_RE.fullmatch(agg_uid)
                or not isinstance(actor_uid, str) or not V2_IDENTIFIER_RE.fullmatch(actor_uid)
                or not isinstance(fn_key, str) or not V2_IDENTIFIER_RE.fullmatch(fn_key)
                or not isinstance(pol_rev, str) or not V2_IDENTIFIER_RE.fullmatch(pol_rev)
                or not isinstance(cmd_body, str) or not cmd_body
                or not isinstance(req_hash, str) or not V2_HEX64_RE.fullmatch(req_hash)):
            raise ApiError(400, "INVALID_COMMAND", "Malformed business command envelope")
        actual_hash = hashlib.sha256(cmd_body.encode("utf-8")).hexdigest()
        if actual_hash != req_hash:
            raise ApiError(400, "HASH_MISMATCH", "Command request_hash does not match command_body")
        try:
            body_obj = json.loads(cmd_body)
        except ValueError:
            raise ApiError(400, "INVALID_COMMAND", "command_body must be valid JSON") from None
        if not isinstance(body_obj, dict):
            raise ApiError(400, "INVALID_COMMAND", "command_body must be a JSON object")
        seen_ops.add(op_uid)
        parsed.append({
            "operation_uid": op_uid,
            "local_seq": local_seq,
            "aggregate_kind": agg_kind,
            "aggregate_uid": agg_uid,
            "base_revision": base_rev,
            "actor_uid": actor_uid,
            "function_key": fn_key,
            "policy_revision": pol_rev,
            "command_body": cmd_body,
            "body_obj": body_obj,
            "request_hash": req_hash,
        })

    engine = get_engine()
    partial_receipts = body.get("partial_receipts") is True
    receipts = []
    envelope = None
    for cmd in parsed:
        cmd_scope_verified = False
        try:
            with engine.begin() as db:
                if not _v2_has_schema(db):
                    raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
                scope, _, decisions, _, installation_uid, branch = _v2_load_context(
                    db, session, lock_branch=True, engine=engine
                )
                epoch = _v2_ensure_epoch(db, scope, branch)
                _v2_verify_scope(body, scope, installation_uid, epoch)
                envelope = _v2_scope_envelope(scope, installation_uid, epoch)
                cmd_scope_verified = True
                if cmd["actor_uid"] != str(scope["uid"]):
                    # Allow an authorized branch user on the same activated device to flush
                    # queued offline commands recorded by another active user of the same branch.
                    queued_actor_id = None
                    raw_actor = cmd["actor_uid"].strip()
                    prefix = f"system:user:{scope['tid']}:"
                    if raw_actor.startswith(prefix):
                        raw_actor = raw_actor[len(prefix):]
                    if raw_actor.isdigit():
                        queued_actor_id = int(raw_actor)
                    actor_ok = False
                    if queued_actor_id is not None:
                        actor_ok = db.execute(text("""
                            SELECT 1 FROM org_user_branches
                            WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:actor AND status='active'
                            LIMIT 1
                        """), {**scope, "actor": queued_actor_id}).first() is not None
                    if not actor_ok:
                        raise ApiError(403, "ACTOR_MISMATCH", "Command actor does not match authenticated user")

                existing = db.execute(text("""
                    SELECT installation_uid, request_hash, result_code, result_revision
                    FROM ops_replica_log
                    WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:op
                """), {"tid": scope["tid"], "bid": scope["bid"], "op": cmd["operation_uid"]}).mappings().first()
                if existing is not None:
                    if (existing["installation_uid"] != installation_uid
                            or existing["request_hash"] != cmd["request_hash"]):
                        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Operation UID reused with different content")
                    receipts.append({
                        "operation_uid": cmd["operation_uid"],
                        "request_hash": cmd["request_hash"],
                        "status": existing["result_code"],
                        **({"server_revision": int(existing["result_revision"])}
                           if existing["result_revision"] is not None else {}),
                    })
                    continue

                dup_seq = db.execute(text("""
                    SELECT record_uid FROM ops_replica_log
                    WHERE tenant_id=:tid AND branch_id=:bid AND installation_uid=:inst AND local_seq=:seq
                """), {"tid": scope["tid"], "bid": scope["bid"], "inst": installation_uid, "seq": cmd["local_seq"]}).first()
                if dup_seq is not None:
                    raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Installation sequence reused")

                now_ms = _v2_now_ms()
                enabled_domains = _v2_enabled_domains_for_policy(decisions, db)
                agg_kind = cmd["aggregate_kind"]
                effective_base_rev = cmd["base_revision"]
                if (
                    cmd["body_obj"].get("force_overwrite") is True
                    and agg_kind in (
                        V2_REGIONAL_NAME_DOMAINS
                        | {"branch_settings", "customer", "supplier",
                           "inv_unit", "inv_category", "inv_product", "inv_branch_item"}
                    )
                ):
                    cur_ident = _v2_get_identity(db, scope["bid"], agg_kind, cmd["aggregate_uid"])
                    if cur_ident is None and agg_kind == "branch_settings":
                        scode = str(cmd["body_obj"].get("setting_code") or "").strip()
                        if scode:
                            cur_ident = _v2_get_identity(
                                db, scope["bid"], agg_kind, f"bset:{scope['bid']}:{scode}"[:128]
                            )
                    if cur_ident is not None:
                        effective_base_rev = int(cur_ident["server_revision"])
                if agg_kind in V2_REGIONAL_NAME_DOMAINS and V2_REGIONAL_NAME_PARENTS[agg_kind] in enabled_domains and agg_kind not in enabled_domains:
                    raise ApiError(503, "SYNC_V2_REGIONAL_NAME_SCHEMA_REQUIRED", "Install the DEV regional-name migration before syncing names")
                if agg_kind not in enabled_domains:
                    if agg_kind in (V2_MODULE_DOMAINS | V2_INVENTORY_DOMAINS | {"customer", "branch_settings", "work_items"}) and agg_kind not in V2_ENABLED_DOMAINS:
                        raise ApiError(409, "SYNC_V2_DOMAIN_UNSUPPORTED", f"Domain {agg_kind} is not enabled on this server yet")
                    status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                elif agg_kind in V2_REGIONAL_NAME_DOMAINS:
                    if not _v2_regional_authorized(decisions, session, agg_kind, cmd["body_obj"], cmd["function_key"]):
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                    else:
                        status, new_rev, aggregate, before_img = _v2_apply_regional_name(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms)
                elif agg_kind in V2_INVENTORY_DOMAINS:
                    if not _v2_authorize_inventory_command(decisions, session, agg_kind, cmd["function_key"]):
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                    elif agg_kind == "inv_unit":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_unit(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "inv_category":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_category(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "inv_product":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_product(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "inv_branch_item":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_branch_item(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "inv_stock_movement":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_stock_movement(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms,
                            engine=engine,
                        )
                    elif agg_kind == "inv_unit_conversion":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_unit_conversion(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                        )
                    elif agg_kind == "inv_stock_reservation":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_stock_reservation(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                        )
                    elif agg_kind == "inv_stock_cost":
                        status, new_rev, aggregate, before_img = _v2_apply_inv_stock_cost(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                        )
                    else:
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                elif agg_kind in V2_MODULE_DOMAINS:
                    if not _v2_authorize_module_command(decisions, session, agg_kind, cmd["function_key"]):
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                    else:
                        status, new_rev, aggregate, before_img = _v2_apply_module_domain(
                            db, scope, agg_kind, cmd["aggregate_uid"], cmd["body_obj"],
                            effective_base_rev if agg_kind == "supplier" else cmd["base_revision"],
                            now_ms, function_key=cmd["function_key"], decisions=decisions, operation_uid=cmd["operation_uid"]
                        )
                else:
                    decision = decisions.get(cmd["function_key"])
                    if decision is None and agg_kind in ("branch_settings", "work_items"):
                        if cmd["function_key"].startswith("inventory."):
                            if _v2_authorize_inventory_command(decisions, session, "inv_stock_movement", cmd["function_key"]):
                                decision = type("_Ok", (), {"allowed": True})()
                        else:
                            decision = decisions.get("admin.manage") or decisions.get("admin.view")
                    if decision is None or not decision.allowed:
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                    elif agg_kind == "customer":
                        status, new_rev, aggregate, before_img = _v2_apply_customer(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "branch_settings":
                        status, new_rev, aggregate, before_img = _v2_apply_branch_settings(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], effective_base_rev, now_ms
                        )
                    elif agg_kind == "work_items":
                        status, new_rev, aggregate, before_img = _v2_apply_work_items(
                            db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                        )
                    else:
                        status, new_rev, aggregate, before_img = "REJECTED", None, None, None

                change_seq = None
                event_body = None
                log_agg_uid = cmd["aggregate_uid"]
                if status == "APPLIED":
                    if isinstance(aggregate, dict) and "_canonical_aggregate_uid" in aggregate:
                        log_agg_uid = str(aggregate.pop("_canonical_aggregate_uid"))
                    head = int(branch.get("replica_head_seq") or 0)
                    change_seq = head + 1
                    db.execute(text("""
                        UPDATE org_tenants SET replica_head_seq=:next
                        WHERE tenant_id=:tid AND branch_id=:bid
                    """), {**scope, "next": change_seq})
                    event_body = json.dumps(
                        aggregate, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                    )
                    if _v2_schema_table_cols(db, "ops_revision_audit") is not None:
                        db.execute(text("""
                            INSERT INTO ops_revision_audit
                            (tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,
                             actor_uid,device_ref,operation_uid,event_ms,before_patch,after_patch,
                             record_version,modified_at_ms)
                            VALUES (:tid,:bid,:ruid,:kind,:auid,:rev,:actor,:dev,:op,:now,
                                    :before,:after,1,:now)
                        """), {
                            **scope, "ruid": str(uuid4()), "kind": cmd["aggregate_kind"],
                            "auid": log_agg_uid, "rev": new_rev,
                            "actor": cmd["actor_uid"], "dev": str(scope["did"]),
                            "op": cmd["operation_uid"], "now": now_ms,
                            "before": None if before_img is None else json.dumps(before_img, default=str),
                            "after": event_body,
                        })

                # Record a replayable receipt for the second device without
                # advancing the feed or duplicating payments or audit events.
                if status == "ALREADY_VOID":
                    status = "APPLIED"
                log_base_rev = (
                    max(0, int(new_rev) - 1)
                    if status == "APPLIED" and new_rev is not None
                    else cmd["base_revision"]
                )
                db.execute(text("""
                    INSERT INTO ops_replica_log
                    (tenant_id,branch_id,record_uid,installation_uid,local_seq,
                     aggregate_kind,aggregate_uid,actor_uid,policy_revision,
                     base_revision,result_revision,result_code,request_hash,
                     change_seq,event_body,processed_ms,record_version,modified_at_ms)
                    VALUES (:tid,:bid,:op,:inst,:lseq,:kind,:auid,:actor,:pol,
                            :base,:res_rev,:status,:rhash,:cseq,:ebody,:now,1,:now)
                """), {
                    **scope, "op": cmd["operation_uid"], "inst": installation_uid,
                    "lseq": cmd["local_seq"], "kind": cmd["aggregate_kind"],
                    "auid": log_agg_uid, "actor": cmd["actor_uid"],
                    "pol": cmd["policy_revision"], "base": log_base_rev,
                    "res_rev": new_rev, "status": status, "rhash": cmd["request_hash"],
                    "cseq": change_seq, "ebody": event_body, "now": now_ms,
                })
                receipt_item = {
                    "operation_uid": cmd["operation_uid"],
                    "request_hash": cmd["request_hash"],
                    "status": status,
                    **({"server_revision": int(new_rev)} if new_rev is not None else {}),
                }
                if status == "CONFLICT":
                    cur_id = _v2_get_identity(db, scope["bid"], agg_kind, cmd["aggregate_uid"])
                    if cur_id is None and agg_kind == "branch_settings":
                        scode = str(cmd["body_obj"].get("setting_code") or "").strip()
                        if scode:
                            cur_id = _v2_get_identity(
                                db, scope["bid"], agg_kind, f"bset:{scope['bid']}:{scode}"[:128]
                            )
                    cur_rev = int(cur_id["server_revision"]) if cur_id is not None else None
                    conflict_msg = None
                    if agg_kind in V2_REGIONAL_NAME_DOMAINS:
                        rfields = cmd["body_obj"].get("fields") or {}
                        rentity = rfields.get("entity_type")
                        reuid = rfields.get("entity_uid")
                        if rentity in _REGIONAL_ENTITIES and isinstance(reuid, str):
                            try:
                                rhost, ractual = _v2_regional_source(db, scope, rentity, reuid)
                                if cmd["body_obj"].get("action") == "upsert" and ractual.strip() != rfields.get("name"):
                                    conflict_msg = (
                                        f"Master name changed on hosting ('{ractual.strip()}' vs '{rfields.get('name')}'). "
                                        "Choose 'Use Hosting' or 'Force Sync Mine'."
                                    )
                                else:
                                    dup_row = db.execute(text("""
                                        SELECT record_version FROM mst_regional_names
                                        WHERE tenant_id=:tid AND branch_id=:bid AND entity_type=:et
                                          AND entity_host_key=:hk AND name_field='name'
                                          AND regional_language=:lang AND record_uid<>:ruid
                                        LIMIT 1
                                    """), {
                                        **scope, "et": rentity, "hk": rhost,
                                        "lang": rfields.get("regional_language", ""),
                                        "ruid": cmd["aggregate_uid"],
                                    }).mappings().first()
                                    if dup_row is not None:
                                        cur_rev = cur_rev or int(dup_row["record_version"])
                                        conflict_msg = (
                                            f"This item already has a regional name on hosting (v{cur_rev}) under another device ID. "
                                            "Choose 'Use Hosting' or 'Force Sync Mine'."
                                        )
                            except Exception:
                                pass
                    if cur_rev is not None:
                        receipt_item["server_revision"] = cur_rev
                    if conflict_msg is not None:
                        receipt_item["error_message"] = conflict_msg
                    elif cur_rev is not None:
                        receipt_item["error_message"] = (
                            f"Another device updated this record on hosting (hosting v{cur_rev}, "
                            f"this device edited v{cmd['base_revision']}). Choose 'Use Hosting' or 'Force Sync Mine'."
                        )
                    else:
                        receipt_item["error_message"] = (
                            "Another device changed this record on hosting before this update arrived. "
                            "Choose 'Use Hosting' or 'Force Sync Mine'."
                        )
                elif status == "REJECTED":
                    receipt_item["error_message"] = (
                        "Hosting rejected this change due to validation or permission rules. "
                        "Choose 'Use Hosting' to discard it or send an error report."
                    )
                receipts.append(receipt_item)
        except ApiError as err:
            if partial_receipts and cmd_scope_verified and err.status in (400, 403, 409):
                receipts.append({
                    "operation_uid": cmd["operation_uid"],
                    "request_hash": cmd["request_hash"],
                    "status": "HOLD",
                    "error_code": err.code,
                    "error_message": err.message,
                    "http_status": err.status,
                })
                continue
            raise
    return {**(envelope or {}), "receipts": receipts}


def v2_changes(session: dict, args) -> dict:
    stream = args.get("stream", "general")
    filter_ver = _positive(args.get("filter_version", V2_FILTER_VERSION), "filter_version")
    after = _positive(args.get("after", 0), "after", allow_zero=True)
    limit = _positive(args.get("limit", V2_MAX_CHANGES), "limit", maximum=V2_MAX_CHANGES)
    if filter_ver != V2_FILTER_VERSION:
        raise ApiError(400, "UNSUPPORTED_FILTER_VERSION", "Unsupported filter_version")
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db):
            raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
        scope, _, decisions, _, installation_uid, branch = _v2_load_context(
            db, session, lock_branch=False, engine=engine
        )
        epoch = _v2_ensure_epoch(db, scope, branch)
        _v2_verify_scope(dict(args), scope, installation_uid, epoch)
        floor_seq = int(branch.get("replica_floor_seq") or 0)
        head_seq = int(branch.get("replica_head_seq") or 0)
        if after < floor_seq or after > head_seq:
            raise ApiError(410, "REPLICA_SNAPSHOT_REQUIRED", "Cursor outside retained change window")
        enabled = _v2_enabled_domains_for_policy(decisions, db)
        domains = sorted(_v2_stream_domains(stream, enabled))
        if not domains:
            return {
                **_v2_scope_envelope(scope, installation_uid, epoch),
                "stream": stream,
                "filter_version": filter_ver,
                "after": after,
                "scanned_through": head_seq,
                "more": False,
                "changes": [],
            }
        placeholders = ",".join(f":d{i}" for i in range(len(domains)))
        dom_params = {f"d{i}": d for i, d in enumerate(domains)}
        rows = db.execute(text(f"""
            SELECT change_seq, aggregate_kind, aggregate_uid, base_revision,
                   result_revision, event_body
            FROM ops_replica_log
            WHERE tenant_id=:tid AND branch_id=:bid AND result_code='APPLIED'
              AND change_seq>:after AND aggregate_kind IN ({placeholders})
            ORDER BY change_seq ASC
            LIMIT :lim
        """), {"tid": scope["tid"], "bid": scope["bid"], "after": after, "lim": limit + 1, **dom_params}).mappings().all()
    more = len(rows) > limit
    page = rows[:limit]
    scanned_through = int(page[-1]["change_seq"]) if (more and page) else head_seq
    changes = [{
        "sequence": int(r["change_seq"]),
        "aggregate_kind": r["aggregate_kind"],
        "aggregate_uid": r["aggregate_uid"],
        "base_revision": int(r["base_revision"]),
        "revision": int(r["result_revision"]),
        "branch_uid": str(scope["bid"]),
        "tenant_uid": str(scope["tid"]),
        "aggregate": json.loads(r["event_body"]) if r["event_body"] else {},
    } for r in page]
    return {
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "stream": stream,
        "filter_version": filter_ver,
        "after": after,
        "scanned_through": scanned_through,
        "more": more,
        "changes": changes,
    }


def v2_checkpoints(session: dict, body: dict) -> dict:
    from uuid import uuid4
    stream = body.get("stream")
    filter_ver = _positive(body.get("filter_version"), "filter_version")
    applied_seq = _positive(body.get("applied_seq"), "applied_seq", allow_zero=True)
    if filter_ver != V2_FILTER_VERSION:
        raise ApiError(400, "UNSUPPORTED_FILTER_VERSION", "Unsupported filter_version")
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db):
            raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
        scope, _, decisions, _, installation_uid, branch = _v2_load_context(
            db, session, lock_branch=True, engine=engine
        )
        epoch = _v2_ensure_epoch(db, scope, branch)
        _v2_verify_scope(body, scope, installation_uid, epoch)
        _v2_stream_domains(stream, _v2_enabled_domains_for_policy(decisions, db))
        head_seq = int(branch.get("replica_head_seq") or 0)
        if applied_seq > head_seq:
            raise ApiError(400, "INVALID_CHECKPOINT", "applied_seq exceeds branch head sequence")
        now_ms = _v2_now_ms()
        existing = db.execute(text("""
            SELECT record_uid FROM syn_replica_checkpoints
            WHERE tenant_id=:tid AND branch_id=:bid AND installation_uid=:inst
              AND stream_key=:stream AND filter_version=:fver
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "inst": installation_uid,
            "stream": stream, "fver": filter_ver,
        }).mappings().first()
        if existing is None:
            db.execute(text("""
                INSERT INTO syn_replica_checkpoints
                (tenant_id,branch_id,record_uid,installation_uid,stream_key,
                 filter_version,epoch,applied_seq,confirmed_ms,record_version,modified_at_ms)
                VALUES (:tid,:bid,:ruid,:inst,:stream,:fver,:epoch,:seq,:now,1,:now)
            """), {
                **scope, "ruid": str(uuid4()), "inst": installation_uid,
                "stream": stream, "fver": filter_ver, "epoch": epoch,
                "seq": applied_seq, "now": now_ms,
            })
        else:
            db.execute(text("""
                UPDATE syn_replica_checkpoints
                SET epoch=:epoch, applied_seq=:seq, confirmed_ms=:now,
                    record_version=record_version+1, modified_at_ms=:now
                WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
            """), {
                "tid": scope["tid"], "epoch": epoch, "seq": applied_seq, "now": now_ms,
                "bid": scope["bid"], "ruid": existing["record_uid"],
            })
    return {
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "stream": stream,
        "filter_version": filter_ver,
        "applied_seq": applied_seq,
    }


def _v2_sale_row_diff(db, scope, uid, rows, canonical_rows):
    """Compare mapped values with physical rows and return bounded diff details."""
    from decimal import Decimal, InvalidOperation

    root = _v2_graph_host(db, scope, "row:pos_sales", uid, "ops_documents", "document_id")
    if root["doc_type"] != "sale":
        return {"match": False, "missing": [], "extra": [], "diffs": ["pos_sales.doc_type"], "counts": []}
    expected = {(e["table"], e["uid_val"]) for e in canonical_rows}
    actual_keys = {(e["table"], e["uid_val"]) for e in rows}
    missing = sorted(t for (t, u) in (expected - actual_keys))[:8]
    extra = sorted(t for (t, u) in (actual_keys - expected))[:8]
    if ("pos_sales", uid) not in expected or sum(e["table"] == "pos_sales" for e in rows) != 1:
        return {"match": False, "missing": missing, "extra": extra, "diffs": ["pos_sales.root"], "counts": []}

    def same(actual, value):
        if actual is None or value is None:
            return actual is value
        if isinstance(actual, Decimal) or isinstance(value, Decimal):
            try:
                return Decimal(str(actual)) == Decimal(str(value))
            except InvalidOperation:
                return False
        if hasattr(actual, "isoformat"):
            actual = actual.isoformat(sep=" ")
        if hasattr(value, "isoformat"):
            value = value.isoformat(sep=" ")
        if isinstance(actual, str) and isinstance(value, str):
            return actual.replace(".000000", "") == value.replace(".000000", "")
        return str(actual) == str(value)

    diffs = []
    for entry in rows:
        if (entry["table"], entry["uid_val"]) not in expected:
            continue
        table, row = entry["table"], entry["row"]
        host_table, idcol, values = _v2_graph_mapped_values(
            db, scope, table, row, entries=rows
        )
        actual = _v2_graph_host(db, scope, "row:" + table, entry["uid_val"], host_table, idcol)
        for key, value in values.items():
            # Native sync bookkeeping columns already excluded by _v2_apply_graph
            # when checking whether business data changed.
            if table in _V2_GRAPH_NATIVE and key in ("modified_at_ms", "record_version"):
                continue
            if not same(actual.get(key), value):
                diffs.append(f"{table}.{key}")
                if len(diffs) >= 8:
                    break
        if len(diffs) >= 8:
            break
    counts = []
    for table, source in (
        ("ops_document_items", "pos_sale_lines"),
        ("fin_payments", "fin_payments"),
        ("inv_stock_movements", "inv_stock_movements"),
    ):
        count = db.execute(text(
            f"SELECT COUNT(*) FROM {table} WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc"
        ), {**scope, "doc": root["document_id"]}).scalar_one()
        local_count = sum(e["table"] == source for e in rows)
        if count != local_count:
            counts.append(f"{source} ({local_count}/{count})")
    matched = not missing and not extra and not diffs and not counts
    return {"match": matched, "missing": missing, "extra": extra, "diffs": diffs, "counts": counts}


def _v2_check_sale_rows(db, scope, uid, rows, canonical_rows):
    """Compare mapped values with physical rows, not the stored receipt."""
    return _v2_sale_row_diff(db, scope, uid, rows, canonical_rows)["match"]


def _v2_repair_sale_entries(uid, local):
    entries = _v2_financial_graph(
        {"canonical_graph": {"version": 1, "rows": local}}, "sales_document"
    )
    roots = [e for e in entries if e["table"] == "pos_sales"]
    if len(roots) != 1 or roots[0]["uid_val"] != uid:
        _v2_projection_required("Repair must contain exactly the selected bill")
    lines = {e["uid_val"] for e in entries if e["table"] == "pos_sale_lines"}
    obligations = {e["uid_val"] for e in entries if e["table"] == "crd_obligations"}
    drawers = {e["row"].get("cash_session_uid") for e in entries if e["table"] == "fin_payments"}
    sale = roots[0]["row"]
    for entry in entries:
        table, row = entry["table"], entry["row"]
        linked = {
            "pos_sales": lambda: True,
            "pos_sale_lines": lambda: row.get("sale_uid") == uid,
            "fin_payments": lambda: row.get("sale_uid") == uid,
            "inv_stock_movements": lambda: row.get("sale_line_uid") in lines,
            "crd_obligations": lambda: row.get("source_kind") == "SALE" and row.get("source_uid") == uid,
            "crd_allocations": lambda: row.get("obligation_uid") in obligations,
            "mst_customer_item_prices": lambda: row.get("source_sale_uid") == uid,
            "fin_cash_sessions": lambda: entry["uid_val"] in drawers,
            "mst_party_terms": lambda: row.get("side") == "CUSTOMER"
                and row.get("party_uid") == sale.get("customer_uid")
                and row.get("valid_from_ms") == sale.get("posted_at_ms"),
        }.get(table)
        if linked is None or not linked():
            _v2_projection_required("Repair contains evidence outside the selected bill")
    return entries


def _v2_repair_host_view(db, scope, domain, uid, identity, entries):
    if domain == "customer":
        from app.modules.sync.business.customers import _client_record_id
        row = db.execute(text("""
            SELECT customer_code,customer_name,contact_name,phone_e164,email,
                   address_line,gstin,status,record_version
            FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid
              AND (customer_id=:id OR client_record_id=:client)
            ORDER BY CASE WHEN customer_id=:id THEN 0 ELSE 1 END LIMIT 1
        """), {**scope, "id": identity["host_key"] if identity else "0",
               "client": _client_record_id(scope, uid)}).mappings().first()
        return dict(row) if row else None

    root_identity = _v2_get_identity(db, scope["bid"], "row:pos_sales", uid)
    root = db.execute(text("""
        SELECT document_id,doc_number,doc_status,customer_id,subtotal_amount,
               item_discount_amount,bill_discount_amount,tax_amount,grand_total_amount,
               document_at,posted_at
        FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type='sale'
          AND (document_id=:id OR request_key=:key)
        ORDER BY document_id LIMIT 2
    """), {**scope, "id": root_identity["host_key"] if root_identity else "0",
           "key": _v2_financial_key("sale", uid)}).mappings().all()
    if len(root) > 1 or (root and (not root_identity or
            str(root[0]["document_id"]) != str(root_identity["host_key"]))):
        raise ApiError(409, "REPAIR_IDENTITY_REQUIRED", "Hosting bill identity needs review")
    if not root:
        return None
    view = {"Bill": dict(root[0])}
    for label, table, fields in (
        ("Items", "ops_document_items", "line_id,line_number,product_name_snapshot,quantity,unit_price,line_total"),
        ("Payments", "fin_payments", "payment_id,amount,payment_status,payment_reference"),
        ("Stock", "inv_stock_movements", "movement_id,product_id,quantity_change"),
    ):
        if label == "Items" and "deleted_at_ms" in _v2_table_cols(db, table):
            fields += ",deleted_at_ms"
        view[label] = [dict(r) for r in db.execute(text(
            f"SELECT {fields} FROM {table} WHERE tenant_id=:tid AND branch_id=:bid "
            f"AND document_id=:doc ORDER BY 1 LIMIT 513"
        ), {**scope, "doc": root[0]["document_id"]}).mappings()]
        if len(view[label]) > 512:
            _v2_projection_required("Hosting bill exceeds the repair preview limit")
    for entry in entries:
        table = entry["table"]
        if table not in {"crd_obligations", "crd_allocations", "mst_customer_item_prices", "mst_party_terms"}:
            continue
        row = db.execute(text(
            f"SELECT * FROM {table} WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:id"
        ), {**scope, "id": entry["uid_val"]}).mappings().first()
        if row:
            view.setdefault(table, []).append({key: row[key] for key in entry["row"] if key in row})
    return view


def v2_manual_record_repair(session, body):
    from itsdangerous import BadSignature, URLSafeTimedSerializer
    from uuid import uuid4
    from app.core.config import required
    from sqlalchemy.exc import IntegrityError

    domain, uid, local = body.get("aggregate_kind"), body.get("aggregate_uid"), body.get("local")
    mode = body.get("repair")
    if domain not in ("sales_document", "customer") or mode not in ("preview", "apply"):
        raise ApiError(400, "INVALID_REPAIR", "Select a supported record and repair action")
    _v2_graph_uid(uid)
    if domain == "customer" and (not isinstance(local, dict) or local.get("customer_uid") != uid
            or local.get("deleted") is not False or local.get("status") not in ("active", "disabled")):
        raise ApiError(400, "INVALID_REPAIR", "An active or disabled customer profile is required")
    entries = _v2_repair_sale_entries(uid, local) if domain == "sales_document" else []
    function = ("customers.customer_directory.add_customer" if domain == "customer" else
                "sales.hold.resume_held_bill" if next(e for e in entries if e["table"] == "pos_sales")["row"].get("status") == "DRAFT"
                else "sales.billing.post_bill")

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()

    signer = URLSafeTimedSerializer(required("APP_SECRET_KEY"), salt="kallah-record-repair-v1")
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db) or not _v2_table_cols(db, "ops_revision_audit"):
            raise ApiError(503, "REPAIR_SCHEMA_REQUIRED", "Repair audit storage is unavailable")
        scope, _, decisions, policy, installation, branch = _v2_load_context(
            db, session, lock_branch=True, engine=engine
        )
        role = db.execute(text("""
            SELECT role_code FROM org_user_branches
            WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid AND status='active'
        """), scope).scalar()
        if not role or domain not in _v2_enabled_domains_for_policy(decisions, db):
            raise ApiError(403, "REPAIR_FORBIDDEN", "Active branch membership and record write permission required")
        _v2_financial_permission(decisions, function)
        epoch = branch["replica_epoch"]
        if not epoch:
            raise ApiError(409, "REPLICA_SCOPE_MISMATCH", "Check sync capabilities before repairing")
        _v2_verify_scope(body, scope, installation, epoch)
        reply = {**_v2_scope_envelope(scope, installation, epoch),
                 "aggregate_kind": domain, "aggregate_uid": uid}
        request_key = digest([scope["uid"], reply, local])
        identity = _v2_get_identity(db, scope["bid"], domain, uid)
        if identity and int(identity["tenant_id"]) != scope["tid"]:
            raise ApiError(403, "REPAIR_FORBIDDEN", "Record scope mismatch")
        if mode == "apply":
            try:
                claim = signer.loads(body.get("repair_token") or "", max_age=600)
            except (BadSignature, TypeError):
                raise ApiError(409, "REPAIR_PREVIEW_REQUIRED", "Open a fresh repair preview") from None
            if claim["request"] != request_key:
                raise ApiError(409, "REPAIR_PREVIEW_CHANGED", "Device record changed. Open a fresh preview")
            prior = db.execute(text("""
                SELECT result_revision FROM ops_replica_log
                WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:operation AND request_hash=:digest
            """), {**scope, "operation": claim["operation"], "digest": request_key}).scalar()
            if prior is not None:
                if not identity or int(identity["server_revision"]) != prior:
                    raise ApiError(409, "REPAIR_PREVIEW_CHANGED", "Hosting changed. Open a fresh preview")
                return {**reply, "status": "repaired", "revision": prior, "repair_id": claim["operation"]}

        before = _v2_repair_host_view(db, scope, domain, uid, identity, entries)
        revision = int(identity["server_revision"]) if identity else (
            int(before["record_version"]) if domain == "customer" and before else 0
        )
        head = int(branch.get("replica_head_seq") or 0)
        snapshot = digest([revision, head, before])
        if mode == "preview":
            return {**reply, "hosting": json.loads(json.dumps(before, default=str)),
                    "repair_token": signer.dumps({"request": request_key, "snapshot": snapshot,
                                                  "operation": str(uuid4())})}
        if claim["snapshot"] != snapshot:
            raise ApiError(409, "REPAIR_PREVIEW_CHANGED", "Hosting changed. Open a fresh preview")

        if domain == "sales_document" and before:
            source = db.execute(text("""
                SELECT after_patch FROM ops_revision_audit
                WHERE tenant_id=:tid AND branch_id=:bid
                  AND aggregate_kind='sales_source' AND aggregate_uid=:record
                ORDER BY rev_no DESC LIMIT 1
            """), {**scope, "record": uid}).scalar()
            if source:
                owned = {"pos_sale_lines", "fin_payments", "inv_stock_movements",
                         "crd_obligations", "crd_allocations", "fin_cash_entries"}
                saved_keys = {(e["table"], e["uid_val"]) for e in entries}
                existing_keys = {
                    (e["table"], e["uid_val"])
                    for e in _v2_financial_graph(json.loads(source), domain)
                    if e["table"] in owned
                }
                if not existing_keys <= saved_keys:
                    _v2_projection_required("The device copy is missing existing bill evidence")

        now, operation = _v2_now_ms(), claim["operation"]
        try:
            if domain == "customer":
                result = _v2_apply_customer(db, scope, uid, {"action": "upsert", "fields": local}, revision, now)
            else:
                result = _v2_apply_financial_graph(db, scope, domain, uid,
                    {"canonical_graph": {"version": 1, "rows": entries}}, revision, now,
                    decisions, function, operation)
            status, new_revision, image, _ = result
            if status != "APPLIED":
                raise ApiError(409, "REPAIR_REJECTED", "Hosting could not apply the selected record")
            if domain == "sales_document":
                if not _v2_check_sale_rows(db, scope, uid, entries, _v2_financial_graph(image, domain)):
                    _v2_projection_required("The repaired bill could not be verified")
            elif any(image.get(k) != v for k, v in local.items()
                     if k in {"customer_name", "contact_name", "phone_e164", "email", "address_line",
                              "gstin", "status", "deleted", "customer_code"}):
                raise ApiError(409, "REPAIR_REJECTED", "Customer fields could not be verified")
        except (KeyError, TypeError, ValueError, IntegrityError) as exc:
            _SYNC_LOG.exception("v2_manual_record_repair failed domain=%s uid=%s", domain, uid)
            raise ApiError(
                409,
                "REPAIR_REJECTED",
                f"Saved evidence conflicts with hosting ({type(exc).__name__}: {str(exc)[:100]})",
            ) from None

        args = {**scope, "op": operation, "installation": "manual-repair:" + installation,
                "sequence": head + 1, "kind": domain, "record": uid, "base": revision,
                "rev": new_revision, "now": now, "policy": policy, "digest": request_key,
                "before": json.dumps(before, default=str), "after": json.dumps(image, default=str)}
        db.execute(text("""
            UPDATE org_tenants SET replica_head_seq=:sequence WHERE tenant_id=:tid AND branch_id=:bid
        """), args)
        db.execute(text("""
            INSERT INTO ops_replica_log
            (tenant_id,branch_id,record_uid,installation_uid,local_seq,aggregate_kind,aggregate_uid,
             actor_uid,policy_revision,base_revision,result_revision,result_code,request_hash,
             change_seq,event_body,processed_ms,record_version,modified_at_ms)
            VALUES(:tid,:bid,:op,:installation,:sequence,:kind,:record,:uid,:policy,:base,:rev,
                   'APPLIED',:digest,:sequence,:after,:now,1,:now)
        """), args)
        db.execute(text("""
            INSERT INTO ops_revision_audit
            (tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,actor_uid,
             device_ref,operation_uid,event_ms,before_patch,after_patch,record_version,modified_at_ms)
            VALUES(:tid,:bid,:op,'manual_record_repair',:record,:sequence,:uid,:did,:op,:now,:before,:after,1,:now)
        """), args)
        return {**reply, "status": "repaired", "revision": new_revision, "repair_id": operation}


def v2_record_check(session: dict, body: dict) -> dict:
    domain, uid, local = body.get("aggregate_kind"), body.get("aggregate_uid"), body.get("local")
    if domain not in ("sales_document", "customer"):
        raise ApiError(400, "RECORD_CHECK_UNSUPPORTED", "Record type is not supported")
    _v2_graph_uid(uid)
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db):
            raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
        scope, _, decisions, _, installation, branch = _v2_load_context(
            db, session, lock_branch=False, engine=engine
        )
        epoch = branch["replica_epoch"]
        if not epoch:
            raise ApiError(409, "REPLICA_SCOPE_MISMATCH", "Sync capabilities must be checked first")
        _v2_verify_scope(body, scope, installation, epoch)
        if domain not in _v2_enabled_domains_for_policy(decisions, db):
            raise ApiError(403, "RECORD_CHECK_FORBIDDEN", "Record access is unavailable")
        reply = {**_v2_scope_envelope(scope, installation, epoch),
                 "aggregate_kind": domain, "aggregate_uid": uid}
        identity = _v2_get_identity(db, scope["bid"], domain, uid)
        if identity and int(identity["tenant_id"]) != int(scope["tid"]):
            raise ApiError(403, "RECORD_CHECK_FORBIDDEN", "Record access is unavailable")
        if domain == "customer":
            if not isinstance(local, dict):
                raise ApiError(400, "INVALID_RECORD", "Customer fields are required")
            row = db.execute(text("""
                SELECT customer_code, customer_name, contact_name, phone_e164,
                       email, address_line, gstin, status, record_version
                FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid
                AND (customer_id=:id OR client_record_id=:record)
                ORDER BY CASE WHEN customer_id=:id THEN 0 ELSE 1 END LIMIT 1
            """), {**scope, "id": str(identity["host_key"]) if identity else "0",
                   "record": uid}).mappings().first()
            if row is None:
                return {**reply, "status": "missing", "revision": None if identity else 0}
            aggregate = dict(row)
            revision = int(identity["server_revision"] if identity else aggregate["record_version"])
            del aggregate["record_version"]
            aggregate.update(customer_uid=uid, deleted=row["status"] == "deleted")
            # Newly created POS profiles do not store the generated host code.
            expected = dict(aggregate)
            if "customer_code" not in local:
                del expected["customer_code"]
            if expected == local:
                return {**reply, "status": "match", "revision": revision, "aggregate": aggregate}
            changed_fields = sorted(
                k for k in (set(expected) | set(local))
                if expected.get(k) != local.get(k)
            )[:8]
            return {**reply, "status": "different", "revision": revision,
                    "aggregate": aggregate, "diff": {"diffs": changed_fields}}

        if not identity:
            return {**reply, "status": "missing", "revision": 0}
        source = db.execute(text("""
            SELECT after_patch FROM ops_revision_audit
            WHERE tenant_id=:tid AND branch_id=:bid
              AND aggregate_kind='sales_source' AND aggregate_uid=:record
            ORDER BY rev_no DESC LIMIT 1
        """), {**scope, "record": uid}).scalar()
        if source is None:
            return {**reply, "status": "unverified", "reason": "missing_source_audit"}
        try:
            saved = json.loads(source)
            canonical = _v2_financial_projection(db, scope, saved)
            canonical_rows = _v2_financial_graph(canonical, domain)
            local_rows = _v2_financial_graph({"canonical_graph": {"version": 1, "rows": local}}, domain)
            comparison = _v2_sale_row_diff(db, scope, uid, local_rows, canonical_rows)
            if comparison["match"]:
                return {**reply, "status": "match"}
            if _v2_check_sale_rows(db, scope, uid, canonical_rows, canonical_rows):
                return {
                    **reply,
                    "status": "different",
                    "aggregate": canonical,
                    "revision": int(identity["server_revision"]),
                    "diff": {
                        "missing": comparison["missing"],
                        "extra": comparison["extra"],
                        "diffs": comparison["diffs"],
                        "counts": comparison["counts"],
                    },
                }
        except (ApiError, ValueError, KeyError, TypeError, RecursionError) as exc:
            _SYNC_LOG.exception("v2_record_check comparison error domain=%s uid=%s", domain, uid)
            return {
                **reply,
                "status": "unverified",
                "reason": "comparison_error",
                "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
            }
        return {**reply, "status": "unverified", "reason": "canonical_check_failed"}


def v2_report_issue(session: dict, body: dict) -> dict:
    """Persist a bounded device sync issue report into ops_revision_audit."""
    from uuid import uuid4
    from sqlalchemy import inspect as sa_inspect

    domain = str(body.get("aggregate_kind") or "unknown")[:48]
    uid = str(body.get("aggregate_uid") or "")[:96]
    if not uid:
        raise ApiError(400, "INVALID_REPORT", "aggregate_uid is required")
    status = str(body.get("status") or "error")[:32]
    reason = str(body.get("reason") or "")[:80] or None
    message = str(body.get("message") or "")[:1000]
    label = str(body.get("label") or "")[:64] or None
    diff = body.get("diff")
    if not isinstance(diff, dict):
        diff = None
    now_ms = _v2_now_ms()
    record_uid = "sissue-" + uuid4().hex
    operation_uid = uuid4().hex
    engine = get_engine()
    with engine.begin() as db:
        scope, _, _, _, installation, _ = _v2_load_context(
            db, session, lock_branch=False, engine=engine
        )
        if not sa_inspect(db).has_table("ops_revision_audit"):
            raise ApiError(503, "AUDIT_TABLE_REQUIRED", "ops_revision_audit is not installed")
        agg_uid = f"{domain}:{uid}"[:120]
        last_rev = db.execute(
            text(
                "SELECT COALESCE(MAX(rev_no), 0) FROM ops_revision_audit "
                "WHERE tenant_id=:tid AND branch_id=:bid "
                "AND aggregate_kind='sync_issue_report' AND aggregate_uid=:agg"
            ),
            {**scope, "agg": agg_uid},
        ).scalar_one()
        payload = {
            "tenant_uid": str(scope["tid"]),
            "branch_uid": str(scope["bid"]),
            "device_uid": str(scope["did"]),
            "actor_uid": str(scope["uid"]),
            "installation_uid": str(installation),
            "aggregate_kind": domain,
            "aggregate_uid": uid,
            "label": label,
            "status": status,
            "reason": reason,
            "diff": diff,
            "message": message,
            "reported_at_ms": now_ms,
        }
        db.execute(
            text(
                "INSERT INTO ops_revision_audit "
                "(tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,"
                "actor_uid,device_ref,operation_uid,event_ms,before_patch,after_patch,"
                "record_version,modified_at_ms) "
                "VALUES(:tid,:bid,:rec,'sync_issue_report',:agg,:rev,"
                ":actor,:device,:op,:now,NULL,:body,1,:now)"
            ),
            {
                **scope,
                "rec": record_uid,
                "agg": agg_uid,
                "rev": int(last_rev) + 1,
                "actor": str(scope["uid"]),
                "device": str(scope["did"]),
                "op": operation_uid,
                "now": now_ms,
                "body": json.dumps(payload, separators=(",", ":")),
            },
        )
    return {
        "reported": True,
        "report_id": record_uid,
        "stored_in": "ops_revision_audit",
        "aggregate_kind": domain,
        "aggregate_uid": uid,
    }


def v2_snapshot(session: dict, args) -> dict:
    from uuid import uuid4
    from app.core.device_crypto import lease_key_id, sign_snapshot_manifest
    from app.modules.business_counter import customer as cust
    stream = args.get("stream", "general")
    filter_ver = _positive(args.get("filter_version", V2_FILTER_VERSION), "filter_version")
    if filter_ver != V2_FILTER_VERSION:
        raise ApiError(400, "UNSUPPORTED_FILTER_VERSION", "Unsupported filter_version")
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db):
            raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
        scope, _, decisions, _, installation_uid, branch = _v2_load_context(
            db, session, lock_branch=True, engine=engine
        )
        epoch = _v2_ensure_epoch(db, scope, branch)
        _v2_verify_scope(dict(args), scope, installation_uid, epoch)
        enabled = _v2_enabled_domains_for_policy(decisions, db)
        domains = sorted(_v2_stream_domains(stream, enabled))
        head_seq = int(branch.get("replica_head_seq") or 0)
        items = []
        regional_types = [entity for entity in _REGIONAL_ENTITIES if "regional_name_" + entity.lower() in domains]
        if regional_types:
            type_params = {"rt" + str(i): entity for i, entity in enumerate(regional_types)}
            placeholders = ",".join(":" + key for key in type_params)
            rows = db.execute(text("SELECT * FROM mst_regional_names WHERE tenant_id=:tid AND branch_id=:bid "
                                   "AND entity_type IN (" + placeholders + ") ORDER BY record_uid LIMIT :lim"),
                              {**scope, **type_params, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Regional names exceed snapshot item limit")
            # Build canonical parent UID maps so orphaned or alias-UID regional
            # names never break client snapshots with missing_regional_name_parent.
            prod_canonical_by_id = {}
            prod_alias_to_canonical = {}
            if "PRODUCT" in regional_types:
                bp_ids = {
                    int(r[0])
                    for r in db.execute(
                        text("SELECT product_id FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid"),
                        scope,
                    ).all()
                }
                p_idents = db.execute(
                    text("SELECT entity_uid, host_key FROM syn_replica_identity WHERE branch_id=:bid AND entity_kind='inv_product'"),
                    {"bid": scope["bid"]},
                ).mappings().all()
                for pi in p_idents:
                    hk = str(pi["host_key"] or "")
                    if hk.isdigit() and int(hk) in bp_ids:
                        pid = int(hk)
                        if pid not in prod_canonical_by_id:
                            prod_canonical_by_id[pid] = str(pi["entity_uid"])
                for pid in bp_ids:
                    canon = prod_canonical_by_id.setdefault(pid, f"host:item:{pid}")
                    prod_alias_to_canonical[f"host:item:{pid}"] = canon
                    prod_alias_to_canonical[canon] = canon
                for pi in p_idents:
                    hk = str(pi["host_key"] or "")
                    if hk.isdigit() and int(hk) in prod_canonical_by_id:
                        prod_alias_to_canonical[str(pi["entity_uid"])] = prod_canonical_by_id[int(hk)]
            for row in rows:
                agg = _v2_regional_aggregate(row)
                if row["entity_type"] == "PRODUCT" and row.get("deleted_at_ms") is None:
                    raw_uid = str(row["entity_uid"])
                    canonical_uid = prod_alias_to_canonical.get(raw_uid)
                    if canonical_uid is None:
                        # Orphaned regional name whose product is no longer in this branch.
                        continue
                    agg["entity_uid"] = canonical_uid
                items.append({
                    "aggregate_kind": "regional_name_" + row["entity_type"].lower(),
                    "aggregate_uid": row["record_uid"],
                    "revision": int(row["record_version"]),
                    "aggregate": agg,
                })
        if "customer" in domains:
            rows = db.execute(text("""
                SELECT c.customer_id, c.client_record_id, c.customer_code, c.customer_name,
                       c.contact_name, c.phone_e164, c.email, c.address_line, c.gstin,
                       c.status, c.record_version,
                       i.entity_uid AS replica_uid,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM mst_customers c
                LEFT JOIN syn_replica_identity i
                  ON i.tenant_id=c.tenant_id AND i.branch_id=c.branch_id AND i.entity_kind='customer'
                 AND i.host_key=CAST(c.customer_id AS CHAR)
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.customer_id ASC
                LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Snapshot exceeds bounded item limit")
            for r in rows:
                uid = r["replica_uid"] or r["client_record_id"] or cust.legacy_client(scope, r["customer_id"])
                items.append({
                    "aggregate_kind": "customer",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "customer_uid": uid,
                        "customer_code": r["customer_code"],
                        "customer_name": r["customer_name"],
                        "contact_name": r["contact_name"],
                        "phone_e164": r["phone_e164"],
                        "email": r["email"],
                        "address_line": r["address_line"],
                        "gstin": r["gstin"],
                        "status": r["status"],
                        "deleted": r["status"] == "deleted",
                    },
                })
        if "branch_settings" in domains:
            from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
            brows = db.execute(text("""
                SELECT s.record_uid, s.setting_code, s.owner_scope,
                       s.config_version, s.value_json, s.deleted_at_ms,
                       i.entity_uid AS replica_uid,
                       COALESCE(i.server_revision, s.config_version) AS server_revision
                FROM ops_branch_settings s
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=s.branch_id AND i.entity_kind='branch_settings'
                 AND i.host_key=s.record_uid
                WHERE s.tenant_id=:tid AND s.branch_id=:bid
                  AND s.owner_scope='BRANCH' AND s.deleted_at_ms IS NULL
                ORDER BY s.setting_code ASC
                LIMIT :lim
            """), {**scope, "lim": 201}).mappings().all()
            if len(brows) > 200:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "branch_settings snapshot exceeds bounded item limit")
            for r in brows:
                if r["setting_code"] not in REPLICABLE_BRANCH_SETTING_KEYS:
                    continue
                try:
                    val = json.loads(r["value_json"])
                except Exception:
                    continue
                if not isinstance(val, dict):
                    continue
                canonical_bset_uid = f"bset:{scope['bid']}:{r['setting_code']}"[:128]
                rep_uid = str(r["replica_uid"]) if r.get("replica_uid") else ""
                snap_uid = (
                    rep_uid
                    if rep_uid and not rep_uid.startswith("setting:")
                    else canonical_bset_uid
                )
                items.append({
                    "aggregate_kind": "branch_settings",
                    "aggregate_uid": snap_uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "setting_code": r["setting_code"],
                        "owner_scope": r["owner_scope"],
                        "config_version": int(r["config_version"]),
                        "value": val,
                        "deleted": False,
                    },
                })
        if "work_items" in domains:
            wrows = db.execute(text("""
                SELECT w.record_uid, w.source_kind, w.source_uid, w.action_code,
                       w.state, w.requested_by, w.assignee_uid, w.decided_by,
                       w.reason, w.request_key, w.record_version, w.deleted_at_ms,
                       COALESCE(i.server_revision, w.record_version) AS server_revision
                FROM ops_work_items w
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=w.branch_id AND i.entity_kind='work_items'
                 AND i.entity_uid=w.record_uid
                WHERE w.tenant_id=:tid AND w.branch_id=:bid
                  AND w.deleted_at_ms IS NULL
                ORDER BY w.modified_at_ms DESC
                LIMIT :lim
            """), {**scope, "lim": 201}).mappings().all()
            if len(wrows) > 200:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "work_items snapshot exceeds bounded item limit")
            for r in wrows:
                items.append({
                    "aggregate_kind": "work_items",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "source_kind": r["source_kind"],
                        "source_uid": r["source_uid"],
                        "action_code": r["action_code"],
                        "state": r["state"],
                        "requested_by": r["requested_by"],
                        "assignee_uid": r["assignee_uid"],
                        "decided_by": r["decided_by"],
                        "reason": r["reason"],
                        "request_key": r["request_key"],
                        "deleted": False,
                    },
                })
        # Inventory domains emitted in strict topological parent order.
        unit_id_to_uid: dict[int, str] = {}
        cat_id_to_uid: dict[int, str] = {}
        prod_id_to_uid: dict[int, str] = {}
        if "inv_unit" in domains:
            urows = db.execute(text("""
                SELECT u.unit_id, u.unit_code, u.unit_name, u.unit_symbol, u.quantity_decimals, u.status,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_units u
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_unit'
                 AND i.host_key=CAST(u.unit_id AS CHAR)
                ORDER BY u.unit_id ASC LIMIT :lim
            """), {"bid": scope["bid"], "lim": 501}).mappings().all()
            if len(urows) > 500:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_unit snapshot exceeds bounded item limit")
            for r in urows:
                uid = r["entity_uid"] or f"host:unit:{r['unit_id']}"
                unit_id_to_uid[int(r["unit_id"])] = uid
                items.append({
                    "aggregate_kind": "inv_unit",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "unit_uid": uid,
                        "unit_code": r["unit_code"],
                        "unit_name": r["unit_name"],
                        "unit_symbol": r["unit_symbol"],
                        "decimal_precision": int(r["quantity_decimals"]),
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_category" in domains:
            crows = db.execute(text("""
                SELECT c.category_id, c.category_code, c.category_name, c.parent_category_id,
                       c.sort_order, c.status,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_categories c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_category'
                 AND i.host_key=CAST(c.category_id AS CHAR)
                ORDER BY COALESCE(c.parent_category_id, 0) ASC, c.category_id ASC LIMIT :lim
            """), {"bid": scope["bid"], "lim": 1001}).mappings().all()
            if len(crows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_category snapshot exceeds bounded item limit")
            for r in crows:
                uid = r["entity_uid"] or f"host:cat:{r['category_id']}"
                cat_id_to_uid[int(r["category_id"])] = uid
            code_by_cid = {int(r["category_id"]): r["category_code"] for r in crows}
            for r in crows:
                cid = int(r["category_id"])
                uid = cat_id_to_uid[cid]
                pid = r["parent_category_id"]
                items.append({
                    "aggregate_kind": "inv_category",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "category_uid": uid,
                        "category_code": r["category_code"],
                        "name": r["category_name"],
                        "parent_category_uid": cat_id_to_uid.get(int(pid)) if pid is not None else None,
                        "parent_category_code": code_by_cid.get(int(pid)) if pid is not None else None,
                        "sort_order": int(r["sort_order"] or 0),
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_product" in domains:
            prows = db.execute(text("""
                SELECT p.product_id, p.product_code, p.product_name, p.product_type, p.barcode,
                       p.description, p.category_id, p.unit_id, p.status,
                       u.unit_code, c.category_code,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_products p
                JOIN mst_units u ON u.unit_id=p.unit_id
                LEFT JOIN mst_categories c ON c.category_id=p.category_id
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_product'
                 AND i.host_key=CAST(p.product_id AS CHAR)
                WHERE p.product_id IN (
                    SELECT product_id FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid
                ) OR i.entity_uid IS NOT NULL
                ORDER BY p.product_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            for r in prows:
                pid = int(r["product_id"])
                uid = r["entity_uid"] or f"host:item:{pid}"
                prod_id_to_uid[pid] = uid
                items.append({
                    "aggregate_kind": "inv_product",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "item_uid": uid,
                        "item_code": r["product_code"],
                        "item_name": r["product_name"],
                        "item_type": "SERVICE" if r["product_type"] == "service" else "PRODUCT",
                        "unit_uid": unit_id_to_uid.get(int(r["unit_id"])),
                        "unit_code": r["unit_code"],
                        "category_uid": cat_id_to_uid.get(int(r["category_id"])) if r["category_id"] else None,
                        "category_code": r["category_code"],
                        "barcode": r["barcode"],
                        "description": r["description"],
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_branch_item" in domains:
            bp_cols = _v2_table_cols(db, "mst_branch_products")
            ext_select = (
                "COALESCE(bp.cost_price_paise, 0) AS cost_price_paise, "
                "COALESCE(bp.reorder_level_milli, 0) AS reorder_level_milli,"
                if "cost_price_paise" in bp_cols and "reorder_level_milli" in bp_cols
                else "0 AS cost_price_paise, 0 AS reorder_level_milli,"
            )
            bprows = db.execute(text(f"""
                SELECT bp.branch_id, bp.product_id, bp.selling_price, {ext_select}
                       bp.is_available, bp.record_version, p.product_code
                FROM mst_branch_products bp
                JOIN mst_products p ON p.product_id=bp.product_id
                WHERE bp.tenant_id=:tid AND bp.branch_id=:bid
                ORDER BY bp.product_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            bp_ident_rows = db.execute(text(
                "SELECT entity_uid, host_key, server_revision FROM syn_replica_identity "
                "WHERE branch_id=:bid AND entity_kind='inv_branch_item'"
            ), {"bid": scope["bid"]}).mappings().all()
            bp_ident_map = {str(r["host_key"]): r for r in bp_ident_rows if r["host_key"]}
            for r in bprows:
                pid = int(r["product_id"])
                hkey = f"{scope['bid']}:{pid}"
                ident = bp_ident_map.get(hkey)
                uid = (ident["entity_uid"] if ident else None) or f"host:bi:{scope['bid']}:{pid}"
                srev = int(ident["server_revision"]) if ident else int(r["record_version"] or 1)
                items.append({
                    "aggregate_kind": "inv_branch_item",
                    "aggregate_uid": uid,
                    "revision": srev,
                    "aggregate": {
                        "branch_item_uid": uid,
                        "item_uid": prod_id_to_uid.get(pid) or f"host:item:{pid}",
                        "item_code": r["product_code"],
                        "selling_price_paise": _v2_decimal_to_paise(r["selling_price"]),
                        "cost_price_paise": int(r["cost_price_paise"] or 0),
                        "reorder_level_milli": int(r["reorder_level_milli"] or 0),
                        "is_available": 1 if r["is_available"] else 0,
                        "deleted": False,
                    },
                })
        if "inv_stock_movement" in domains:
            mv_cols = _v2_table_cols(db, "inv_stock_movements")
            doc_cols = _v2_table_cols(db, "ops_documents")
            note_sel = "m.client_note" if "client_note" in mv_cols else "NULL AS client_note"
            ts_sel = "d.client_created_ms" if "client_created_ms" in doc_cols else "NULL AS client_created_ms"
            mrows = db.execute(text(f"""
                SELECT m.movement_id, m.product_id, m.movement_type, m.quantity_change,
                       {note_sel}, {ts_sel}, p.product_code,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM inv_stock_movements m
                JOIN mst_products p ON p.product_id=m.product_id
                LEFT JOIN ops_documents d ON d.document_id=m.document_id
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=m.branch_id AND i.entity_kind='inv_stock_movement'
                 AND i.host_key=CAST(m.movement_id AS CHAR)
                WHERE m.tenant_id=:tid AND m.branch_id=:bid
                ORDER BY m.movement_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            rev_reason = {
                "purchase_in": "PURCHASE",
                "sale_out": "SALE",
                "sale_return_in": "SALE_RETURN",
                "purchase_return_out": "PURCHASE_RETURN",
                "transfer_out": "TRANSFER_OUT",
                "transfer_in": "TRANSFER_IN",
                "adjust_in": "ADJUSTMENT",
                "adjust_out": "ADJUSTMENT",
            }
            for r in mrows:
                pid = int(r["product_id"])
                uid = r["entity_uid"] or f"host:mv:{r['movement_id']}"
                items.append({
                    "aggregate_kind": "inv_stock_movement",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "movement_uid": uid,
                        "item_uid": prod_id_to_uid.get(pid) or f"host:item:{pid}",
                        "item_code": r["product_code"],
                        "reason": rev_reason.get(r["movement_type"], "ADJUSTMENT"),
                        "qty_delta_milli": _v2_decimal_to_milli(r["quantity_change"]),
                        "movement_at_ms": int(r["client_created_ms"]) if r["client_created_ms"] is not None else _v2_now_ms(),
                        "notes": r["client_note"],
                        "deleted": False,
                    },
                })
        if "inv_unit_conversion" in domains:
            ucrows = db.execute(text("""
                SELECT c.record_uid, c.item_uid, c.from_unit_uid, c.to_unit_uid,
                       c.numerator, c.denominator, c.effective_ms, c.deleted_at_ms,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM mst_unit_conversions c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=c.branch_id AND i.entity_kind='inv_unit_conversion'
                 AND i.entity_uid=c.record_uid
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.modified_at_ms ASC LIMIT :lim
            """), {**scope, "lim": 1001}).mappings().all()
            if len(ucrows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_unit_conversion snapshot exceeds bounded item limit")
            for r in ucrows:
                items.append({
                    "aggregate_kind": "inv_unit_conversion",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "item_uid": r["item_uid"],
                        "from_unit_uid": r["from_unit_uid"],
                        "to_unit_uid": r["to_unit_uid"],
                        "numerator": int(r["numerator"]),
                        "denominator": int(r["denominator"]),
                        "effective_ms": int(r["effective_ms"]),
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        if "inv_stock_reservation" in domains:
            srrows = db.execute(text("""
                SELECT r.record_uid, r.item_uid, r.source_line_uid, r.bucket,
                       r.qty_milli, r.state, r.expires_ms, r.deleted_at_ms,
                       COALESCE(i.server_revision, r.record_version) AS server_revision
                FROM inv_stock_reservations r
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=r.branch_id AND i.entity_kind='inv_stock_reservation'
                 AND i.entity_uid=r.record_uid
                WHERE r.tenant_id=:tid AND r.branch_id=:bid
                ORDER BY r.modified_at_ms ASC LIMIT :lim
            """), {**scope, "lim": 1001}).mappings().all()
            if len(srrows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_stock_reservation snapshot exceeds bounded item limit")
            for r in srrows:
                items.append({
                    "aggregate_kind": "inv_stock_reservation",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "item_uid": r["item_uid"],
                        "source_line_uid": r["source_line_uid"],
                        "bucket": r["bucket"],
                        "qty_milli": int(r["qty_milli"]),
                        "state": r["state"],
                        "expires_ms": int(r["expires_ms"]) if r["expires_ms"] is not None else None,
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        if "inv_stock_cost" in domains:
            corows = db.execute(text("""
                SELECT c.record_uid, c.movement_uid, c.layer_ref, c.item_uid,
                       c.qty_delta_milli, c.value_delta_paise, c.event_ms, c.deleted_at_ms,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM inv_stock_cost_entries c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=c.branch_id AND i.entity_kind='inv_stock_cost'
                 AND i.entity_uid=c.record_uid
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.event_ms ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(corows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_stock_cost snapshot exceeds bounded item limit")
            for r in corows:
                items.append({
                    "aggregate_kind": "inv_stock_cost",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "movement_uid": r["movement_uid"],
                        "layer_ref": r["layer_ref"],
                        "item_uid": r["item_uid"],
                        "qty_delta_milli": int(r["qty_delta_milli"]),
                        "value_delta_paise": int(r["value_delta_paise"]),
                        "event_ms": int(r["event_ms"]),
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        mod_domains = sorted((d for d in domains if d in V2_MODULE_DOMAINS),key=lambda d: {'cash_register':0,'sales_document':1,'credit_obligation':2}.get(d,3))
        if mod_domains:
            proj_cache = {}
            for mdom in mod_domains:
                canonical_uids = set()
                if mdom == "supplier":
                    supplier_items = _v2_supplier_snapshot_items(db, scope, _v2_now_ms())
                    items.extend(supplier_items)
                    canonical_uids = {item["aggregate_uid"] for item in supplier_items}
                elif mdom == "crm_group":
                    group_items = _v2_crm_group_snapshot_items(db, scope)
                    items.extend(group_items)
                    canonical_uids = {item["aggregate_uid"] for item in group_items}
                mrows = db.execute(text("""
                    SELECT i.entity_uid, i.server_revision, latest_log.event_body
                    FROM syn_replica_identity i
                    LEFT JOIN (
                        SELECT l1.aggregate_uid, l1.event_body
                        FROM ops_replica_log l1
                        INNER JOIN (
                            SELECT aggregate_uid, MAX(change_seq) AS max_seq
                            FROM ops_replica_log
                            WHERE tenant_id=:tid AND branch_id=:bid
                              AND aggregate_kind=:kind AND result_code='APPLIED'
                            GROUP BY aggregate_uid
                        ) lmax ON lmax.aggregate_uid=l1.aggregate_uid AND lmax.max_seq=l1.change_seq
                        WHERE l1.tenant_id=:tid AND l1.branch_id=:bid
                          AND l1.aggregate_kind=:kind AND l1.result_code='APPLIED'
                    ) latest_log ON latest_log.aggregate_uid=i.entity_uid
                    WHERE i.tenant_id=:tid AND i.branch_id=:bid AND i.entity_kind=:kind
                    ORDER BY i.modified_at_ms ASC LIMIT :lim
                """), {**scope, "kind": mdom, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
                if len(mrows) > V2_MAX_SNAPSHOT_ITEMS:
                    raise ApiError(413, "SNAPSHOT_TOO_LARGE", f"{mdom} snapshot exceeds bounded item limit")
                sales_source_map = {}
                if mdom == "sales_document":
                    srows = db.execute(text("""
                        SELECT a.aggregate_uid, a.after_patch
                        FROM ops_revision_audit a
                        INNER JOIN (
                            SELECT aggregate_uid, MAX(rev_no) AS max_rev
                            FROM ops_revision_audit
                            WHERE tenant_id=:tid AND branch_id=:bid AND aggregate_kind='sales_source'
                            GROUP BY aggregate_uid
                        ) latest ON latest.aggregate_uid=a.aggregate_uid AND latest.max_rev=a.rev_no
                        WHERE a.tenant_id=:tid AND a.branch_id=:bid AND a.aggregate_kind='sales_source'
                    """), scope).mappings().all()
                    sales_source_map = {
                        str(sr["aggregate_uid"]): sr["after_patch"]
                        for sr in srows
                        if sr["after_patch"]
                    }
                for r in mrows:
                    if str(r["entity_uid"]) in canonical_uids:
                        continue
                    raw = r["event_body"]
                    if not raw:
                        if mdom in {"supplier", "crm_group"}:
                            items.append({
                                "aggregate_kind": mdom, "aggregate_uid": str(r["entity_uid"]),
                                "revision": int(r["server_revision"]),
                                "aggregate": {"unavailable": "canonical_" + mdom + "_source_missing"},
                            })
                        continue
                    try:
                        agg_obj = json.loads(raw)
                    except Exception:
                        continue
                    if mdom in {"supplier", "crm_group"} and not (isinstance(agg_obj, dict) and "canonical_graph" in agg_obj):
                        # Old echo-only receipts are historical evidence, not a
                        # canonical master. Keep the incomplete source visible.
                        items.append({
                            "aggregate_kind": mdom, "aggregate_uid": str(r["entity_uid"]),
                            "revision": int(r["server_revision"]),
                            "aggregate": {"unavailable": "canonical_" + mdom + "_source_missing"},
                        })
                        continue
                    if isinstance(agg_obj, dict):
                        if mdom == "sales_document":
                            sale_uid = next(
                                (e.get("uid_val") for e in agg_obj.get("canonical_graph", {}).get("rows", []) if e.get("table") == "pos_sales"),
                                None,
                            )
                            if sale_uid and sale_uid != str(r["entity_uid"]):
                                continue
                            source = sales_source_map.get(str(sale_uid)) if sale_uid else None
                            if source:
                                agg_obj = json.loads(source)
                        if mdom in _V2_FINANCIAL_DOMAINS:
                            try:
                                agg_obj = _v2_financial_projection(
                                    db, scope, agg_obj, proj_cache=proj_cache
                                )
                            except (ApiError, KeyError, ValueError):
                                agg_obj = {"unavailable": "canonical_financial_source_missing"}
                        items.append({
                            "aggregate_kind": mdom,
                            "aggregate_uid": str(r["entity_uid"]),
                            "revision": int(r["server_revision"]),
                            "aggregate": agg_obj,
                        })
    items.sort(key=lambda item: item["aggregate_kind"].startswith("regional_name_"))
    canonical_items = json.dumps(
        items, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    digest_sha256 = hashlib.sha256(canonical_items).hexdigest()
    snapshot_uid = str(uuid4())
    manifest_claims = {
        "v": 1,
        "key_id": lease_key_id(),
        "snapshot_uid": snapshot_uid,
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "stream": stream,
        "filter_version": filter_ver,
        "sequence": head_seq,
        "domains": domains,
        "item_count": len(items),
        "digest_sha256": digest_sha256,
        "issued_ms": _v2_now_ms(),
    }
    try:
        signed_manifest = sign_snapshot_manifest(manifest_claims)
    except RuntimeError as exc:
        raise ApiError(503, "SNAPSHOT_SIGNING_UNAVAILABLE", "Snapshot signing key unavailable") from exc
    return {
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "snapshot_uid": snapshot_uid,
        "stream": stream,
        "filter_version": filter_ver,
        "sequence": head_seq,
        "domains": domains,
        "digest_sha256": digest_sha256,
        "signed_manifest": signed_manifest,
        "items": items,
    }
