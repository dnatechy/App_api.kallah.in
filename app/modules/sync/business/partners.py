"""Scoped supplier and CRM group projections, writes and snapshots."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import text

from app.core.errors import ApiError
from app.modules.sync.business.customers import (
    normalize_customer_fields as _normalize_v2_customer_fields,
)
from app.modules.sync.replica_contract import V2_MAX_SNAPSHOT_ITEMS, _v2_projection_required
from app.modules.sync.replica_store import (
    _lock_clause,
    _v2_get_identity,
    _v2_table_cols,
    _v2_upsert_identity,
)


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
