"""Public sync entry points, legacy transport and v2 command transactions."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from uuid import UUID

from flask import current_app
from sqlalchemy import text
from sqlalchemy.exc import DataError, IntegrityError

from app.core import pilot
from app.core.database import get_engine
from app.core.errors import ApiError
# Keep the existing service imports available to other modules and diagnostics.
from app.modules.sync import record_recovery, snapshots
from app.modules.sync.business.branch import (
    _v2_apply_branch_settings,
    _v2_apply_regional_name,
    _v2_apply_work_items,
    _v2_regional_authorized,
    _v2_regional_source,
    record_direct_branch_setting_change,
)
from app.modules.sync.business.customers import apply_customer as _v2_apply_customer
from app.modules.sync.business.finance.graph import (
    _V2_FINANCIAL_DOMAINS,
    _V2_GRAPH_NATIVE,
    _v2_financial_graph,
    _v2_financial_key,
    _v2_financial_permission,
    _v2_financial_ready,
    _v2_graph_host,
    _v2_graph_uid,
)
from app.modules.sync.business.finance.mapping import _v2_graph_mapped_values
from app.modules.sync.business.finance.projection import _v2_financial_projection
from app.modules.sync.business.inventory import (
    _v2_apply_inv_branch_item,
    _v2_apply_inv_category,
    _v2_apply_inv_product,
    _v2_apply_inv_stock_cost,
    _v2_apply_inv_stock_movement,
    _v2_apply_inv_stock_reservation,
    _v2_apply_inv_unit,
    _v2_apply_inv_unit_conversion,
    _v2_authorize_inventory_command,
)
from app.modules.sync.business.partners import (
    _v2_apply_crm_group,
    _v2_apply_supplier,
    _v2_crm_group_snapshot_items,
    _v2_supplier_snapshot_items,
)
from app.modules.sync.financial_sync import _v2_apply_financial_graph
from app.modules.sync.replica_contract import (
    V2_CONTRACT_VERSION,
    V2_ENABLED_DOMAINS,
    V2_FILTER_VERSION,
    V2_HEX64_RE,
    V2_IDENTIFIER_RE,
    V2_INVENTORY_DOMAINS,
    V2_MAX_CHANGES,
    V2_MAX_COMMANDS,
    V2_MAX_SNAPSHOT_ITEMS,
    V2_MODULE_DOMAINS,
    V2_PAGE_DOMAINS,
    V2_REGIONAL_NAME_DOMAINS,
    V2_REGIONAL_NAME_PARENTS,
    V2_SCHEMA_MAX,
    V2_SCHEMA_MIN,
    _REGIONAL_ENTITIES,
    _v2_validate_regional_snapshot,
)
from app.modules.sync.replica_policy import (
    _v2_authorize_module_command,
    _v2_enabled_domains_for_policy,
    _v2_scope_envelope,
    _v2_stream_domains,
    _v2_verify_scope,
)
from app.modules.sync.replica_store import (
    _lock_clause,
    _positive,
    _v2_ensure_epoch,
    _v2_get_identity,
    _v2_has_device_commands_table,
    _v2_has_schema,
    _v2_load_context,
    _v2_now_ms,
    _v2_schema_table_cols,
    _v2_table_cols,
)


_SYNC_LOG = logging.getLogger(__name__)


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
    partial_receipts = body.get("partial_receipts") is True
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
        # Only a well-formed, unique operation can receive an isolated HOLD.
        # Never execute, persist or acknowledge a body with an invalid hash.
        invalid_body = None
        body_obj = None
        actual_hash = hashlib.sha256(cmd_body.encode("utf-8")).hexdigest()
        if actual_hash != req_hash:
            invalid_body = ApiError(400, "HASH_MISMATCH", "Command request_hash does not match command_body")
        else:
            try:
                body_obj = json.loads(cmd_body)
            except (ValueError, RecursionError):
                pass
            if not isinstance(body_obj, dict):
                invalid_body = ApiError(400, "INVALID_COMMAND", "command_body must be a JSON object")
        if invalid_body and not partial_receipts:
            raise invalid_body
        seen_ops.add(op_uid)
        parsed.append({
            "invalid_body": invalid_body,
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
        receipt_start = len(receipts)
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
                if cmd["invalid_body"]:
                    raise cmd["invalid_body"]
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
                if status == "ALREADY_APPLIED":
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
                    if agg_kind == "sales_document":
                        conflict_msg = (
                            f"Bill edited on another device (hosting v{cur_rev}, "
                            f"local base v{cmd['base_revision']}). Local changes kept for review. "
                            "Compare both bills before choosing Use Hosting."
                        )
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
        except (DataError, IntegrityError) as exc:
            # The per-command transaction has rolled back, including any log
            # entry. A deferred commit can fail after building its receipt.
            if not partial_receipts or not cmd_scope_verified or exc.connection_invalidated:
                raise
            del receipts[receipt_start:]
            receipts.append({
                "operation_uid": cmd["operation_uid"],
                "request_hash": cmd["request_hash"],
                "status": "HOLD",
                "error_code": "RECORD_CONSTRAINT",
                "error_message": "Hosting could not store this record. Review its values and references.",
                "http_status": 409,
            })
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


def v2_manual_record_repair(session, body):
    return record_recovery.v2_manual_record_repair(session, body, get_engine=get_engine)


def v2_record_check(session: dict, body: dict) -> dict:
    return record_recovery.v2_record_check(session, body, get_engine=get_engine)


def v2_report_issue(session: dict, body: dict) -> dict:
    return record_recovery.v2_report_issue(session, body, get_engine=get_engine)


def v2_snapshot(session: dict, args) -> dict:
    return snapshots.v2_snapshot(session, args, get_engine=get_engine)
