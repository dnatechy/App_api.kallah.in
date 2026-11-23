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


# ---------------------------------------------------------------------------
# Sync v2: Authenticated business replication (commands, changes, checkpoints,
# signed snapshot recovery). Unsupported domains remain disabled.
# ---------------------------------------------------------------------------

V2_CONTRACT_VERSION = 2
V2_SCHEMA_MIN = 7
V2_SCHEMA_MAX = 7
V2_FILTER_VERSION = 1
V2_MAX_COMMANDS = 20
V2_MAX_CHANGES = 50
V2_MAX_SNAPSHOT_ITEMS = 5000

# Only validated, domain-owned adapters are enabled.
V2_ENABLED_DOMAINS = frozenset({"customer", "branch_settings", "work_items"})
V2_PAGE_DOMAINS = {
    "customers": frozenset({"customer"}),
    "people": frozenset({"customer"}),
    "sales": frozenset({"customer", "branch_settings"}),
    "administration": frozenset({"branch_settings", "work_items"}),
}
V2_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
V2_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _v2_now_ms() -> int:
    from datetime import datetime, timezone
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _v2_has_schema(db) -> bool:
    from sqlalchemy import inspect as sa_inspect
    insp = sa_inspect(db)
    for table in ("ops_replica_log", "syn_replica_identity", "syn_replica_checkpoints"):
        if not insp.has_table(table):
            return False
    cols = {c["name"] for c in insp.get_columns("org_tenants")}
    return {"replica_epoch", "replica_floor_seq", "replica_head_seq"}.issubset(cols)


def _v2_has_device_commands_table(db) -> bool:
    from sqlalchemy import inspect as sa_inspect
    return sa_inspect(db).has_table("ops_device_commands")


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


def _v2_enabled_domains_for_policy(decisions, db=None) -> list[str]:
    allowed = []
    if (decisions.get("customer.view") and decisions["customer.view"].allowed) or (
        decisions.get("customer.manage") and decisions["customer.manage"].allowed
    ):
        allowed.append("customer")
    has_branch_settings = False
    has_work_items = False
    if db is not None:
        from sqlalchemy import inspect as sa_inspect
        insp = sa_inspect(db)
        has_branch_settings = insp.has_table("ops_branch_settings")
        has_work_items = insp.has_table("ops_work_items")
    # Every active branch device needs branch settings (tax, invoice, receipt,
    # session policy) for offline billing & POS operation.
    if has_branch_settings:
        allowed.append("branch_settings")
    if has_work_items and any(
        d.allowed and (k == "admin.view" or k.startswith("admin."))
        for k, d in decisions.items()
    ):
        allowed.append("work_items")
    return sorted(d for d in allowed if d in V2_ENABLED_DOMAINS)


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
            db, session, lock_branch=True, engine=engine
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
            "business_writes": bool(domains and has_signing_key),
            "device_commands": bool(has_cmd and has_signing_key),
        }


def _v2_apply_customer(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    from app.modules.business_counter import customer as cust
    action = body_obj.get("action")
    if action not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
    """), {"bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    known_rev = int(identity["server_revision"]) if identity is not None else 0
    if base_revision != known_rev:
        return "CONFLICT", None, None, None

    before_img = None
    cid = int(identity["host_key"]) if (identity and identity["host_key"]) else None
    if cid is not None:
        existing = db.execute(text("""
            SELECT customer_id,client_record_id,customer_code,customer_name,contact_name,
                   phone_e164,email,address_line,gstin,status,record_version
            FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
        """), {**scope, "cid": cid}).mappings().first()
        if existing is not None:
            before_img = dict(existing)

    if action == "archive":
        if cid is None or before_img is None:
            return "REJECTED", None, None, None
        db.execute(text("""
            UPDATE mst_customers
            SET status='deleted', record_version=record_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
        """), {**scope, "cid": cid})
    else:
        raw_fields = body_obj.get("fields")
        try:
            normalized = cust.fields(raw_fields)
        except ApiError:
            return "REJECTED", None, None, None
        dup = db.execute(text("""
            SELECT customer_id FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid
              AND customer_id<>:cid
              AND (customer_code=:code OR client_record_id=:client)
        """), {
            **scope, "cid": cid or 0,
            "code": normalized["customer_code"], "client": aggregate_uid,
        }).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        args = {**scope, **normalized, "client": aggregate_uid}
        if cid is None:
            cid = db.execute(text(
                "INSERT INTO mst_customers(tenant_id,branch_id,client_record_id,"
                + ",".join(cust.FIELDS)
                + ",record_version,marketing_opt_in) VALUES(:tid,:bid,:client,"
                + ",".join(":" + f for f in cust.FIELDS)
                + ",1,0)"
            ), args).lastrowid
        else:
            db.execute(text(
                "UPDATE mst_customers SET client_record_id=:client,"
                + ",".join(f + "=:" + f for f in cust.FIELDS)
                + ",record_version=record_version+1 "
                "WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid"
            ), {**args, "cid": cid})

    updated = db.execute(text("""
        SELECT customer_id,client_record_id,customer_code,customer_name,contact_name,
               phone_e164,email,address_line,gstin,status,record_version
        FROM mst_customers
        WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
    """), {**scope, "cid": cid}).mappings().one()
    new_rev = known_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id,branch_id,record_uid,entity_kind,entity_uid,host_key,
             server_revision,record_version,modified_at_ms)
            VALUES (:tid,:bid,:ruid,'customer',:uid,:hkey,:srev,1,:now)
        """), {
            **scope, "ruid": str(uuid4()), "uid": aggregate_uid,
            "hkey": str(cid), "srev": new_rev, "now": now_ms,
        })
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
        """), {
            "bid": scope["bid"], "hkey": str(cid), "srev": new_rev,
            "now": now_ms, "uid": aggregate_uid,
        })
    aggregate = {
        "customer_uid": aggregate_uid,
        "customer_code": updated["customer_code"],
        "customer_name": updated["customer_name"],
        "contact_name": updated["contact_name"],
        "phone_e164": updated["phone_e164"],
        "email": updated["email"],
        "address_line": updated["address_line"],
        "gstin": updated["gstin"],
        "status": updated["status"],
        "deleted": updated["status"] == "deleted",
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_branch_settings(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
    if body_obj.get("action") != "upsert":
        return "REJECTED", None, None, None
    setting_code = str(body_obj.get("setting_code") or "").strip()
    value = body_obj.get("value")
    if setting_code not in REPLICABLE_BRANCH_SETTING_KEYS or not isinstance(value, dict):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
    """), {"bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    known_rev = int(identity["server_revision"]) if identity is not None else 0
    if base_revision != known_rev:
        return "CONFLICT", None, None, None

    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    existing = db.execute(text("""
        SELECT record_uid, config_version, value_json
        FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid
          AND owner_scope='BRANCH' AND setting_code=:code
        LIMIT 1
    """), {**scope, "code": setting_code}).mappings().first()
    before_img = dict(existing) if existing is not None else None
    if existing is None:
        host_uid = aggregate_uid[:128]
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
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": aggregate_uid,
               "hkey": host_uid, "srev": new_rev, "now": now_ms})
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
        """), {"bid": scope["bid"], "hkey": host_uid, "srev": new_rev,
               "now": now_ms, "uid": aggregate_uid})
    aggregate = {
        "setting_code": setting_code,
        "owner_scope": "BRANCH",
        "config_version": cfg_ver,
        "value": value,
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_work_items(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    action = body_obj.get("action")
    if action not in ("upsert", "cancel"):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind='work_items' AND entity_uid=:uid
    """), {"bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    known_rev = int(identity["server_revision"]) if identity is not None else 0
    if base_revision != known_rev:
        return "CONFLICT", None, None, None

    existing = db.execute(text("""
        SELECT record_uid, source_kind, source_uid, action_code, state,
               requested_by, assignee_uid, reason, request_key, record_version
        FROM ops_work_items
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        LIMIT 1
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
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
    receipts = []
    envelope = None
    for cmd in parsed:
        with engine.begin() as db:
            if not _v2_has_schema(db):
                raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
            scope, _, decisions, _, installation_uid, branch = _v2_load_context(
                db, session, lock_branch=True, engine=engine
            )
            epoch = _v2_ensure_epoch(db, scope, branch)
            _v2_verify_scope(body, scope, installation_uid, epoch)
            envelope = _v2_scope_envelope(scope, installation_uid, epoch)
            if cmd["actor_uid"] != str(scope["uid"]):
                raise ApiError(403, "ACTOR_MISMATCH", "Command actor does not match authenticated user")

            existing = db.execute(text("""
                SELECT installation_uid, request_hash, result_code
                FROM ops_replica_log
                WHERE branch_id=:bid AND record_uid=:op
            """), {"bid": scope["bid"], "op": cmd["operation_uid"]}).mappings().first()
            if existing is not None:
                if (existing["installation_uid"] != installation_uid
                        or existing["request_hash"] != cmd["request_hash"]):
                    raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Operation UID reused with different content")
                receipts.append({
                    "operation_uid": cmd["operation_uid"],
                    "request_hash": cmd["request_hash"],
                    "status": existing["result_code"],
                })
                continue

            dup_seq = db.execute(text("""
                SELECT record_uid FROM ops_replica_log
                WHERE branch_id=:bid AND installation_uid=:inst AND local_seq=:seq
            """), {"bid": scope["bid"], "inst": installation_uid, "seq": cmd["local_seq"]}).first()
            if dup_seq is not None:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "Installation sequence reused")

            now_ms = _v2_now_ms()
            decision = decisions.get(cmd["function_key"])
            if decision is None and cmd["aggregate_kind"] in ("branch_settings", "work_items"):
                decision = decisions.get("admin.manage") or decisions.get("admin.view")
            enabled_domains = _v2_enabled_domains_for_policy(decisions, db)
            if (cmd["aggregate_kind"] not in enabled_domains
                    or decision is None or not decision.allowed):
                status, new_rev, aggregate, before_img = "REJECTED", None, None, None
            elif cmd["aggregate_kind"] == "customer":
                status, new_rev, aggregate, before_img = _v2_apply_customer(
                    db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                )
            elif cmd["aggregate_kind"] == "branch_settings":
                if str(session.get("role_code") or "").strip().lower() not in ("owner", "manager"):
                    status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                else:
                    status, new_rev, aggregate, before_img = _v2_apply_branch_settings(
                        db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                    )
            elif cmd["aggregate_kind"] == "work_items":
                if str(session.get("role_code") or "").strip().lower() not in ("owner", "manager"):
                    status, new_rev, aggregate, before_img = "REJECTED", None, None, None
                else:
                    status, new_rev, aggregate, before_img = _v2_apply_work_items(
                        db, scope, cmd["aggregate_uid"], cmd["body_obj"], cmd["base_revision"], now_ms
                    )
            else:
                status, new_rev, aggregate, before_img = "REJECTED", None, None, None

            change_seq = None
            event_body = None
            if status == "APPLIED":
                head = int(branch.get("replica_head_seq") or 0)
                change_seq = head + 1
                db.execute(text("""
                    UPDATE org_tenants SET replica_head_seq=:next
                    WHERE tenant_id=:tid AND branch_id=:bid
                """), {**scope, "next": change_seq})
                event_body = json.dumps(
                    aggregate, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                if sa_inspect(db).has_table("ops_revision_audit"):
                    db.execute(text("""
                        INSERT INTO ops_revision_audit
                        (tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,
                         actor_uid,device_ref,operation_uid,event_ms,before_patch,after_patch,
                         record_version,modified_at_ms)
                        VALUES (:tid,:bid,:ruid,:kind,:auid,:rev,:actor,:dev,:op,:now,
                                :before,:after,1,:now)
                    """), {
                        **scope, "ruid": str(uuid4()), "kind": cmd["aggregate_kind"],
                        "auid": cmd["aggregate_uid"], "rev": new_rev,
                        "actor": cmd["actor_uid"], "dev": str(scope["did"]),
                        "op": cmd["operation_uid"], "now": now_ms,
                        "before": None if before_img is None else json.dumps(before_img, default=str),
                        "after": event_body,
                    })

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
                "auid": cmd["aggregate_uid"], "actor": cmd["actor_uid"],
                "pol": cmd["policy_revision"], "base": cmd["base_revision"],
                "res_rev": new_rev, "status": status, "rhash": cmd["request_hash"],
                "cseq": change_seq, "ebody": event_body, "now": now_ms,
            })
            receipts.append({
                "operation_uid": cmd["operation_uid"],
                "request_hash": cmd["request_hash"],
                "status": status,
            })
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
                "more": False,
                "changes": [],
            }
        placeholders = ",".join(f":d{i}" for i in range(len(domains)))
        dom_params = {f"d{i}": d for i, d in enumerate(domains)}
        rows = db.execute(text(f"""
            SELECT change_seq, aggregate_kind, aggregate_uid, base_revision,
                   result_revision, event_body
            FROM ops_replica_log
            WHERE branch_id=:bid AND result_code='APPLIED'
              AND change_seq>:after AND aggregate_kind IN ({placeholders})
            ORDER BY change_seq ASC
            LIMIT :lim
        """), {"bid": scope["bid"], "after": after, "lim": limit + 1, **dom_params}).mappings().all()
    more = len(rows) > limit
    page = rows[:limit]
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
            WHERE branch_id=:bid AND installation_uid=:inst
              AND stream_key=:stream AND filter_version=:fver
        """), {
            "bid": scope["bid"], "inst": installation_uid,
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
                WHERE branch_id=:bid AND record_uid=:ruid
            """), {
                "epoch": epoch, "seq": applied_seq, "now": now_ms,
                "bid": scope["bid"], "ruid": existing["record_uid"],
            })
    return {
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "stream": stream,
        "filter_version": filter_ver,
        "applied_seq": applied_seq,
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
        if "customer" in domains:
            rows = db.execute(text("""
                SELECT c.customer_id, c.client_record_id, c.customer_code, c.customer_name,
                       c.contact_name, c.phone_e164, c.email, c.address_line, c.gstin,
                       c.status, c.record_version,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM mst_customers c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=c.branch_id AND i.entity_kind='customer'
                 AND i.host_key=CAST(c.customer_id AS CHAR)
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.customer_id ASC
                LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Snapshot exceeds bounded item limit")
            for r in rows:
                uid = r["client_record_id"] or cust.legacy_client(scope, r["customer_id"])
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
                       COALESCE(i.server_revision, s.config_version) AS server_revision
                FROM ops_branch_settings s
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=s.branch_id AND i.entity_kind='branch_settings'
                 AND i.host_key=s.record_uid
                WHERE s.tenant_id=:tid AND s.branch_id=:bid
                  AND s.owner_scope='BRANCH' AND s.deleted_at_ms IS NULL
                ORDER BY s.setting_code ASC
                LIMIT :lim
            """), {**scope, "lim": 200}).mappings().all()
            for r in brows:
                if r["setting_code"] not in REPLICABLE_BRANCH_SETTING_KEYS:
                    continue
                try:
                    val = json.loads(r["value_json"])
                except Exception:
                    continue
                if not isinstance(val, dict):
                    continue
                items.append({
                    "aggregate_kind": "branch_settings",
                    "aggregate_uid": str(r["record_uid"]),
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
            """), {**scope, "lim": 200}).mappings().all()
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
