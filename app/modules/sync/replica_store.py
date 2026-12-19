"""Database schema checks, branch scope, identity mapping and exact amounts."""
from __future__ import annotations

import re
import time

from sqlalchemy import text

from app.core.errors import ApiError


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


def _lock_clause(engine):
    # SQLite is only used for deterministic unit tests. It has no MySQL row
    # locks, so those tests are NOT concurrency/prod-DB proof.
    return "" if engine.dialect.name == "sqlite" else " FOR UPDATE"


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
