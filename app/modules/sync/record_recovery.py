"""Record comparison, manual reconciliation and device issue reports."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime

from sqlalchemy import bindparam, text

from app.core.errors import ApiError
from app.modules.sync.business.customers import apply_customer as _v2_apply_customer
from app.modules.sync.business.finance.graph import (
    _V2_GRAPH_NATIVE,
    _v2_financial_graph,
    _v2_financial_key,
    _v2_financial_permission,
    _v2_graph_host,
    _v2_graph_stamp,
    _v2_graph_uid,
)
from app.modules.sync.business.finance.mapping import _v2_graph_mapped_values
from app.modules.sync.business.finance.projection import _v2_financial_projection
from app.modules.sync.financial_sync import _v2_apply_financial_graph
from app.modules.sync.replica_contract import _v2_projection_required
from app.modules.sync.replica_policy import (
    _v2_enabled_domains_for_policy,
    _v2_scope_envelope,
    _v2_verify_scope,
)
from app.modules.sync.replica_store import (
    _v2_get_identity,
    _v2_has_schema,
    _v2_load_context,
    _v2_now_ms,
    _v2_table_cols,
)


_SYNC_LOG = logging.getLogger(__name__)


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


def _missing_sales(db, scope, uids):
    # Resolve against durable document rows, not just the current feed window.
    if not isinstance(uids, list) or not 1 <= len(uids) <= 250:
        raise ApiError(400, "INVALID_RECORD", "Expected a bounded bill list")
    for uid in uids:
        _v2_graph_uid(uid)
    present = set(db.execute(text("""
        SELECT i.entity_uid FROM syn_replica_identity i
        JOIN ops_documents d ON d.tenant_id=i.tenant_id AND d.branch_id=i.branch_id
          AND CAST(d.document_id AS CHAR)=i.host_key AND d.doc_type='sale'
        WHERE i.tenant_id=:tid AND i.branch_id=:bid AND i.entity_kind='row:pos_sales'
          AND i.entity_uid IN :uids
    """).bindparams(bindparam("uids", expanding=True)), {**scope, "uids": uids}).scalars())
    return [uid for uid in uids if uid not in present]


def _ambiguous_sales(db, scope, candidates):
    """A new register series can reuse old display numbers after a reset."""
    tagged = {}
    for uid, (number, created) in candidates.items():
        match = re.match(r"^POS-?([A-Z]+)([0-9]+)(?:-|$)", str(number).strip().upper())
        if match:
            series, digits = match.groups()
            tagged[uid] = (series, digits.lstrip("0").zfill(4), created)
    if not tagged:
        return set()
    # Read just the requested display numbers and the start of each series.
    keys = {s + n for s, n, _ in tagged.values()} | {s + "0001" for s, _, _ in tagged.values()}
    params = dict(scope)
    filters = []
    for size in sorted({len(k) for k in keys}):
        labels = []
        for key in sorted(k for k in keys if len(k) == size):
            label = "tag" + str(len(params))
            params[label] = key
            labels.append(":" + label)
        filters.append(f"SUBSTR(REPLACE(UPPER(doc_number),'POS-','POS'),4,{size}) IN ({','.join(labels)})")
    rows = db.execute(text("""
        SELECT doc_number,document_at FROM ops_documents
        WHERE tenant_id=:tid AND branch_id=:bid AND doc_type='sale'
          AND doc_number LIKE 'POS%'
          AND (""" + " OR ".join(filters) + ")"), params)
    seen, starts = set(), {}
    for number, stamp in rows:
        match = re.match(r"^POS-?([A-Z]+)([0-9]+)(?:-|$)", str(number).strip().upper())
        if not match:
            continue
        series, digits = match.groups()
        key = series + digits.lstrip("0").zfill(4)
        if key not in keys:
            continue
        seen.add(key)
        if key == series + "0001" and stamp:
            when = stamp if isinstance(stamp, datetime) else datetime.fromisoformat(str(stamp))
            starts[series] = max(when, starts.get(series, when))
    return {uid for uid, (series, digits, created) in tagged.items()
            if series + digits in seen or (series in starts and
               (type(created) is not int or _v2_graph_stamp(created) < starts[series]))}


def _require_new_bill(db, scope, uid, entries, identity, before):
    # Called under the branch lock. Never resurrect a retired bill, overwrite
    # another device's version or turn a partial projection into a second sale.
    root = next(e for e in entries if e["table"] == "pos_sales")
    sale = root["row"]
    number = sale.get("sale_no")
    if (identity or before or root["deleted"] or sale.get("deleted_at_ms") is not None
            or sale.get("status") != "POSTED" or not isinstance(number, str) or not number.strip()
            or not any(e["table"] == "pos_sale_lines" and not e["deleted"] for e in entries)):
        raise ApiError(409, "REPAIR_REVIEW_REQUIRED", "Only absent posted bills can be restored")
    prior = db.execute(text("""
        SELECT 1 FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND (doc_number=:number OR request_key=:key)
        UNION ALL SELECT 1 FROM syn_replica_identity WHERE tenant_id=:tid AND branch_id=:bid
          AND entity_kind IN ('sales_document','row:pos_sales') AND entity_uid=:sale
        UNION ALL SELECT 1 FROM ops_replica_log WHERE tenant_id=:tid AND branch_id=:bid
          AND aggregate_kind='sales_document' AND aggregate_uid=:sale AND result_code='APPLIED'
        UNION ALL SELECT 1 FROM ops_revision_audit WHERE tenant_id=:tid AND branch_id=:bid
          AND aggregate_kind IN ('sales_source','sales_document','manual_record_repair')
          AND aggregate_uid=:sale LIMIT 1
    """), {**scope, "number": number, "key": _v2_financial_key("sale", uid), "sale": uid}).first()
    if prior or _ambiguous_sales(db, scope, {uid: (number, sale.get("created_at_ms"))}):
        raise ApiError(409, "REPAIR_REVIEW_REQUIRED", "Existing bill evidence needs review")
    for e in entries:
        if e["table"] in ("pos_sale_lines", "fin_payments", "inv_stock_movements",
                          "crd_obligations", "crd_allocations") and _v2_get_identity(
                              db, scope["bid"], "row:" + e["table"], e["uid_val"]):
            raise ApiError(409, "REPAIR_REVIEW_REQUIRED", "Existing ledger entry needs review")


def v2_manual_record_repair(session, body, *, get_engine):
    from itsdangerous import BadSignature, URLSafeTimedSerializer
    from uuid import uuid4
    from app.core.config import required
    from sqlalchemy.exc import IntegrityError

    domain, uid, local = body.get("aggregate_kind"), body.get("aggregate_uid"), body.get("local")
    mode = body.get("repair")
    insert_only = domain == "sales_document" and mode in ("preview_missing", "insert_missing")
    if insert_only:
        mode = "preview" if mode == "preview_missing" else "apply"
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
        request_key = digest([scope["uid"], reply, local] + (["insert_missing"] if insert_only else []))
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
        if insert_only:
            _require_new_bill(db, scope, uid, entries, identity, before)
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


def v2_record_check(session: dict, body: dict, *, get_engine) -> dict:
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
        if domain == "sales_document" and isinstance(local, dict) and "posted_uids" in local:
            missing = _missing_sales(db, scope, local["posted_uids"])
            hints = local.get("bill_hints", {})
            if not isinstance(hints, dict) or len(hints) > 250:
                raise ApiError(400, "INVALID_RECORD", "Invalid bill metadata")
            held = _ambiguous_sales(db, scope, {
                key: pair for key in missing if isinstance((pair := hints.get(key)), list)
                and len(pair) == 2 and isinstance(pair[0], str)
            })
            return {**reply, "status": "inventory", "missing_uids": missing,
                    "review_uids": sorted(held)}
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


def v2_report_issue(session: dict, body: dict, *, get_engine) -> dict:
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
