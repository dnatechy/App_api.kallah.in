"""Canonical v2 graph writers and MariaDB projections for all 12 extended POS modules.

Handles portable `canonical_graph` v1 payloads and single-row envelopes for:
supplier, supplier_catalog, crm_group, crm_engagement, order_document,
purchase_document, return_document, expense_entry, staff_hr, branch_ops,
asset_ops, report_def.
"""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import inspect as sa_inspect, text

from app.core.errors import ApiError

# Exact SQLite -> MariaDB native 1:1 tables (all scoped by tenant_id, branch_id, record_uid).
NATIVE_TABLES = frozenset({
    "sup_catalog_lines",
    "mst_party_terms",
    "mst_party_contacts",
    "crm_groups",
    "crm_group_members",
    "crm_interactions",
    "crm_reward_entries",
    "ops_document_steps",
    "ops_step_lines",
    "ops_bookings",
    "ops_schedules",
    "ops_work_items",
    "fin_budgets",
    "fin_standalone_settlements",
    "hrm_staff_shifts",
    "hrm_staff_leave_entries",
    "hrm_staff_pay_lines",
    "ops_asset_agreements",
    "ops_asset_events",
    "rpt_definitions",
    "mst_customer_item_prices",
})

DOMAIN_ALLOWED_TABLES: dict[str, frozenset[str]] = {
    "supplier": frozenset({
        "mst_parties", "mst_party_contacts", "mst_party_terms", "ops_document_steps",
    }),
    "supplier_catalog": frozenset({"sup_catalog_lines"}),
    "crm_group": frozenset({"crm_groups", "crm_group_members"}),
    "crm_engagement": frozenset({
        "crm_interactions", "crm_reward_entries", "ops_document_steps",
    }),
    "order_document": frozenset({
        "pos_sales", "pos_sale_lines", "biz_resources",
        "ops_document_steps", "ops_step_lines", "ops_bookings",
    }),
    "purchase_document": frozenset({
        "pos_purchases", "pos_purchase_lines", "inv_stock_movements",
        "ops_document_steps", "ops_step_lines", "ops_work_items",
    }),
    "return_document": frozenset({
        "pos_returns", "pos_return_lines", "fin_payments",
        "inv_stock_movements", "ops_document_steps", "ops_work_items",
    }),
    "expense_entry": frozenset({
        "fin_expenses", "fin_budgets", "ops_schedules",
        "ops_work_items", "ops_document_steps",
    }),
    "staff_hr": frozenset({
        "hrm_staff_profiles", "hrm_staff_shifts", "hrm_staff_punches",
        "hrm_staff_leave_entries", "hrm_staff_pay_lines",
        "ops_work_items", "ops_document_steps",
    }),
    "branch_ops": frozenset({"ops_document_steps", "ops_work_items"}),
    "asset_ops": frozenset({
        "biz_resources", "ops_asset_jobs", "ops_asset_agreements",
        "ops_asset_events", "ops_work_items",
    }),
    "report_def": frozenset({"rpt_definitions", "ops_schedules"}),
}

FORBIDDEN_LOCAL_KEYS = frozenset({
    "tenant_id", "branch_id", "sale_id", "sale_line_id", "purchase_id",
    "purchase_line_id", "return_id", "return_line_id", "item_id",
    "customer_id", "supplier_id", "party_id", "resource_id",
    "payment_id", "expense_id", "cash_session_id", "movement_id",
    "opened_by_user_id", "closed_by_user_id",
})

UID_COL_MAP = {
    "mst_parties": "party_uid",
    "pos_sales": "sale_uid",
    "pos_sale_lines": "sale_line_uid",
    "pos_purchases": "purchase_uid",
    "pos_purchase_lines": "purchase_line_uid",
    "pos_returns": "return_uid",
    "pos_return_lines": "return_line_uid",
    "fin_expenses": "expense_uid",
    "fin_payments": "payment_uid",
    "biz_resources": "resource_uid",
    "inv_stock_movements": "movement_uid",
}

MAX_GRAPH_ROWS = 512


def _uid_col(table: str) -> str:
    return UID_COL_MAP.get(table, "record_uid")


def _client_record_id(scope: dict, kind: str, uid: str) -> str:
    clean = str(uid or "").strip()
    if len(clean) <= 36:
        return clean
    return str(uuid5(NAMESPACE_URL, f"kallah:v2:{kind}:{scope['tid']}:{clean}"))


def _paise_to_decimal(val) -> str:
    n = int(val or 0)
    return f"{Decimal(n) / Decimal(100):.2f}"


def _milli_to_decimal(val) -> str:
    n = int(val or 0)
    return f"{Decimal(n) / Decimal(1000):.3f}"


def _ms_to_utc(ms) -> dt.datetime:
    if ms is None:
        return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    return dt.datetime.fromtimestamp(int(ms) / 1000.0, tz=dt.timezone.utc).replace(tzinfo=None)


def _table_cols(db, table: str) -> set[str]:
    insp = sa_inspect(db)
    if not insp.has_table(table):
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def _get_identity(db, scope: dict, kind: str, uid: str):
    return db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind=:kind AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "kind": kind, "uid": uid}).mappings().first()


def _upsert_identity(db, scope: dict, kind: str, uid: str, host_key: str, rev: int, now_ms: int, existing=None):
    if existing is None:
        existing = _get_identity(db, scope, kind, uid)
    if existing is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, :kind, :uid, :hkey, :rev, 1, :now)
        """), {
            **scope, "ruid": str(uuid4()), "kind": kind, "uid": uid,
            "hkey": str(host_key)[:128], "rev": int(rev), "now": now_ms,
        })
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET host_key=:hkey, server_revision=:rev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind=:kind AND entity_uid=:uid
        """), {
            **scope, "kind": kind, "uid": uid,
            "hkey": str(host_key)[:128], "rev": int(rev), "now": now_ms,
        })


def _extract_entries(domain: str, body_obj: dict) -> list[dict]:
    allowed = DOMAIN_ALLOWED_TABLES.get(domain)
    if not allowed:
        raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Unsupported module domain: {domain}")
    if "canonical_graph" in body_obj:
        graph = body_obj["canonical_graph"]
        if (not isinstance(graph, dict) or graph.get("version") != 1
                or not isinstance(graph.get("rows"), list)
                or not 1 <= len(graph["rows"]) <= MAX_GRAPH_ROWS):
            raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", "Invalid canonical_graph payload")
        entries = []
        seen = set()
        for raw_entry in graph["rows"]:
            if not isinstance(raw_entry, dict):
                raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", "Graph row must be an object")
            table = str(raw_entry.get("table") or "").strip()
            uid_val = str(raw_entry.get("uid_val") or "").strip()
            row = raw_entry.get("row")
            if (table not in allowed or not uid_val or len(uid_val) > 128
                    or not isinstance(row, dict)):
                raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Unregistered graph row: {table}")
            if any(k in FORBIDDEN_LOCAL_KEYS for k in row.keys()):
                raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Physical local ID forbidden in {table}")
            key = f"{table}:{uid_val}"
            if key in seen:
                raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Duplicate graph row: {key}")
            seen.add(key)
            entries.append({
                "table": table,
                "uid_col": _uid_col(table),
                "uid_val": uid_val,
                "row": dict(row),
                "deleted": bool(raw_entry.get("deleted")) or row.get("deleted_at_ms") is not None,
            })
        return entries

    # Single-row envelope fallback (`fields: {table, uid_col, uid_val, row}`)
    fields = body_obj.get("fields")
    if isinstance(fields, dict) and isinstance(fields.get("row"), dict) and fields.get("table") in allowed:
        table = str(fields["table"])
        uid_val = str(fields.get("uid_val") or "").strip()
        row = dict(fields["row"])
        if uid_val and not any(k in FORBIDDEN_LOCAL_KEYS for k in row.keys()):
            return [{
                "table": table,
                "uid_col": _uid_col(table),
                "uid_val": uid_val,
                "row": row,
                "deleted": bool(fields.get("deleted")) or row.get("deleted_at_ms") is not None,
            }]
    raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED",
                   f"Module {domain} requires canonical_graph v1 payload")


def _upsert_native_row(db, scope: dict, table: str, uid_val: str, row: dict, now_ms: int):
    cols = _table_cols(db, table)
    if not cols:
        raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Missing hosting table: {table}")
    # Filter to columns present in MariaDB, excluding PK scope columns we pin explicitly.
    data = {}
    for k, v in row.items():
        if k in ("tenant_id", "branch_id", "record_uid"):
            continue
        if k in cols:
            data[k] = v
    data["record_version"] = int(data.get("record_version") or 1)
    data["modified_at_ms"] = int(data.get("modified_at_ms") or now_ms)
    if "deleted_at_ms" in cols and "deleted_at_ms" not in data:
        data["deleted_at_ms"] = None

    existing = db.execute(text(
        f"SELECT record_version FROM `{table}` WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid"
    ), {"tid": scope["tid"], "bid": scope["bid"], "ruid": uid_val}).first()

    if existing is None:
        insert_cols = ["tenant_id", "branch_id", "record_uid"] + list(data.keys())
        col_sql = ", ".join(f"`{c}`" for c in insert_cols)
        val_sql = ", ".join(f":{c}" for c in insert_cols)
        params = {"tenant_id": scope["tid"], "branch_id": scope["bid"], "record_uid": uid_val, **data}
        db.execute(text(f"INSERT INTO `{table}` ({col_sql}) VALUES ({val_sql})"), params)
    else:
        data["record_version"] = max(int(existing[0] or 0) + 1, int(data["record_version"]))
        set_sql = ", ".join(f"`{c}`=:{c}" for c in data.keys())
        params = {"tid": scope["tid"], "bid": scope["bid"], "ruid": uid_val, **data}
        db.execute(text(
            f"UPDATE `{table}` SET {set_sql} WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid"
        ), params)
    _upsert_identity(db, scope, f"row:{table}", uid_val, uid_val, data["record_version"], now_ms)


def _resolve_product_id(db, scope: dict, item_uid: str | None) -> int | None:
    if not item_uid:
        return None
    ident = _get_identity(db, scope, "inv_product", item_uid)
    if ident and ident["host_key"] and str(ident["host_key"]).isdigit():
        return int(ident["host_key"])
    # Fallback: match by product_code or any branch identity in same tenant
    row = db.execute(text("""
        SELECT host_key FROM syn_replica_identity
        WHERE tenant_id=:tid AND entity_kind='inv_product' AND entity_uid=:uid
        LIMIT 1
    """), {"tid": scope["tid"], "uid": item_uid}).first()
    if row and str(row[0]).isdigit():
        return int(row[0])
    return None


def _resolve_party_id(db, scope: dict, kind: str, party_uid: str | None) -> int | None:
    if not party_uid:
        return None
    ident = _get_identity(db, scope, kind, party_uid)
    if ident and ident["host_key"] and str(ident["host_key"]).isdigit():
        return int(ident["host_key"])
    if kind == "customer":
        row = db.execute(text(
            "SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND client_record_id=:uid LIMIT 1"
        ), {"tid": scope["tid"], "bid": scope["bid"], "uid": _client_record_id(scope, "customer", party_uid)}).first()
        return int(row[0]) if row else None
    if kind == "supplier":
        row = db.execute(text(
            "SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND client_record_id=:uid LIMIT 1"
        ), {"tid": scope["tid"], "uid": _client_record_id(scope, "supplier", party_uid)}).first()
        return int(row[0]) if row else None
    return None


def _upsert_ops_document(db, scope: dict, table: str, uid_val: str, row: dict, now_ms: int, doc_type: str):
    ident = _get_identity(db, scope, f"row:{table}", uid_val)
    doc_id = int(ident["host_key"]) if (ident and str(ident["host_key"]).isdigit()) else None

    raw_status = str(row.get("status") or "DRAFT").strip().upper()
    status_map = {
        "OPEN": "draft",
        "DRAFT": "draft",
        "CONFIRMED": "confirmed",
        "POSTED": "posted",
        "VOID": "cancelled",
        "CANCELLED": "cancelled",
        "RECEIVED": "posted",
        "APPROVED": "confirmed",
    }
    doc_status = status_map.get(raw_status, "draft")
    doc_no = str(row.get("sale_no") or row.get("purchase_no") or row.get("return_no") or uid_val)[:50]
    req_key = f"v2:{table}:{uid_val}"[:80]
    cust_id = _resolve_party_id(db, scope, "customer", row.get("customer_uid"))
    supp_id = _resolve_party_id(db, scope, "supplier", row.get("supplier_uid"))
    subtotal = _paise_to_decimal(row.get("sub_total_paise") or row.get("total_paise") or 0)
    discount = _paise_to_decimal(row.get("discount_paise") or 0)
    tax = _paise_to_decimal(row.get("tax_paise") or 0)
    total = _paise_to_decimal(row.get("total_paise") or 0)
    created_ms = row.get("created_at_ms") or now_ms
    posted_at = _ms_to_utc(row.get("posted_at_ms") or row.get("received_at_ms")) if doc_status == "posted" else None
    doc_at = _ms_to_utc(created_ms)
    res_ref = str(row.get("resource_uid") or "")[:128] or None

    src_doc_id = None
    if table == "pos_returns":
        src_sale = row.get("sale_uid")
        src_pur = row.get("purchase_uid")
        if src_sale:
            si = _get_identity(db, scope, "row:pos_sales", src_sale)
            if si and str(si["host_key"]).isdigit():
                src_doc_id = int(si["host_key"])
        elif src_pur:
            pi = _get_identity(db, scope, "row:pos_purchases", src_pur)
            if pi and str(pi["host_key"]).isdigit():
                src_doc_id = int(pi["host_key"])

    doc_cols = _table_cols(db, "ops_documents")
    if doc_id is None:
        # Check by request_key to stay idempotent
        by_req = db.execute(text(
            "SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND request_key=:rk LIMIT 1"
        ), {"tid": scope["tid"], "bid": scope["bid"], "rk": req_key}).first()
        if by_req:
            doc_id = int(by_req[0])

    if doc_id is None:
        extra_cols = []
        extra_vals = []
        params = {
            "tid": scope["tid"], "bid": scope["bid"], "dtype": doc_type, "dno": doc_no,
            "rkey": req_key, "dstat": doc_status, "src": src_doc_id,
            "cid": cust_id, "sid": supp_id, "uid": scope["uid"],
            "sub": subtotal, "bdisc": discount, "tax": tax, "tot": total,
            "dat": doc_at, "pat": posted_at,
        }
        if "resource_ref" in doc_cols:
            extra_cols.append("resource_ref")
            extra_vals.append(":rref")
            params["rref"] = res_ref
        if "client_created_ms" in doc_cols:
            extra_cols.append("client_created_ms")
            extra_vals.append(":cms")
            params["cms"] = int(created_ms)
        ec_sql = (", " + ", ".join(extra_cols)) if extra_cols else ""
        ev_sql = (", " + ", ".join(extra_vals)) if extra_vals else ""
        doc_id = db.execute(text(f"""
            INSERT INTO ops_documents
            (tenant_id, branch_id, doc_type, doc_number, request_key, doc_status,
             source_document_id, customer_id, supplier_id, created_by_user_id,
             subtotal_amount, item_discount_amount, bill_discount_amount, tax_amount,
             grand_total_amount, document_at, posted_at, record_version{ec_sql})
            VALUES (:tid, :bid, :dtype, :dno, :rkey, :dstat,
                    :src, :cid, :sid, :uid,
                    :sub, '0.00', :bdisc, :tax,
                    :tot, :dat, :pat, 1{ev_sql})
        """), params).lastrowid
        new_rev = 1
    else:
        db.execute(text("""
            UPDATE ops_documents
            SET doc_status=:dstat, customer_id=:cid, supplier_id=:sid,
                subtotal_amount=:sub, bill_discount_amount=:bdisc, tax_amount=:tax,
                grand_total_amount=:tot, posted_at=COALESCE(posted_at, :pat),
                record_version=record_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:did
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "did": doc_id,
            "dstat": doc_status, "cid": cust_id, "sid": supp_id,
            "sub": subtotal, "bdisc": discount, "tax": tax, "tot": total,
            "pat": posted_at,
        })
        new_rev = int((ident["server_revision"] if ident else 0) + 1)
    _upsert_identity(db, scope, f"row:{table}", uid_val, str(doc_id), new_rev, now_ms, ident)


def _upsert_ops_document_item(db, scope: dict, table: str, uid_val: str, row: dict, now_ms: int):
    parent_map = {
        "pos_sale_lines": ("pos_sales", "sale_uid"),
        "pos_purchase_lines": ("pos_purchases", "purchase_uid"),
        "pos_return_lines": ("pos_returns", "return_uid"),
    }
    ptable, pkey = parent_map[table]
    puid = str(row.get(pkey) or "").strip()
    pident = _get_identity(db, scope, f"row:{ptable}", puid)
    if not pident or not str(pident["host_key"]).isdigit():
        raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Missing parent document for {table}")
    doc_id = int(pident["host_key"])
    pid = _resolve_product_id(db, scope, row.get("item_uid"))
    if pid is None:
        raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", f"Missing product identity for {table}")

    line_no = int(row.get("line_no") or 1)
    qty_milli = int(row.get("qty_milli") or 0)
    unit_price_paise = int(
        row.get("unit_price_paise") or row.get("unit_cost_paise") or row.get("refund_unit_price_paise") or 0
    )
    qty = _milli_to_decimal(qty_milli)
    unit_price = _paise_to_decimal(unit_price_paise)
    line_sub = _paise_to_decimal((qty_milli * unit_price_paise + 500) // 1000)
    line_disc = _paise_to_decimal(row.get("discount_paise") or 0)
    line_tax = _paise_to_decimal(row.get("tax_paise") or 0)
    line_tot = _paise_to_decimal(row.get("line_total_paise") or 0)
    from app.modules.sync.replica_contract import _v2_validate_regional_snapshot
    _v2_validate_regional_snapshot(row.get("regional_names_snapshot_json"))
    pname = str(row.get("item_name_snapshot") or "Item")[:180]
    usym = str(row.get("unit_code_snapshot") or "pcs")[:16]
    del_ms = row.get("deleted_at_ms")
    item_cols = _table_cols(db, "ops_document_items")

    ident = _get_identity(db, scope, f"row:{table}", uid_val)
    line_id = int(ident["host_key"]) if (ident and str(ident["host_key"]).isdigit()) else None
    if line_id is None:
        params = {
            "did": doc_id, "tid": scope["tid"], "bid": scope["bid"], "lno": line_no,
            "pid": pid, "pname": pname, "usym": usym, "qty": qty,
            "uprice": unit_price, "lsub": line_sub, "ldisc": line_disc,
            "ltax": line_tax, "ltot": line_tot,
        }
        del_col = ", deleted_at_ms" if "deleted_at_ms" in item_cols else ""
        del_val = ", :delms" if "deleted_at_ms" in item_cols else ""
        if "deleted_at_ms" in item_cols:
            params["delms"] = del_ms
        line_id = db.execute(text(f"""
            INSERT INTO ops_document_items
            (document_id, tenant_id, branch_id, line_number, product_id,
             product_name_snapshot, unit_symbol_snapshot, quantity, unit_price,
             line_subtotal, line_discount_amount, tax_rate_pct, line_tax_amount, line_total{del_col})
            VALUES (:did, :tid, :bid, :lno, :pid,
                    :pname, :usym, :qty, :uprice,
                    :lsub, :ldisc, '0.000', :ltax, :ltot{del_val})
        """), params).lastrowid
        new_rev = 1
    else:
        del_set = ", deleted_at_ms=:delms" if "deleted_at_ms" in item_cols else ""
        params = {
            "tid": scope["tid"], "bid": scope["bid"], "lid": line_id,
            "qty": qty, "uprice": unit_price, "lsub": line_sub,
            "ldisc": line_disc, "ltax": line_tax, "ltot": line_tot,
        }
        if "deleted_at_ms" in item_cols:
            params["delms"] = del_ms
        db.execute(text(f"""
            UPDATE ops_document_items
            SET quantity=:qty, unit_price=:uprice, line_subtotal=:lsub,
                line_discount_amount=:ldisc, line_tax_amount=:ltax, line_total=:ltot{del_set}
            WHERE tenant_id=:tid AND branch_id=:bid AND line_id=:lid
        """), params)
        new_rev = int((ident["server_revision"] if ident else 0) + 1)
    _upsert_identity(db, scope, f"row:{table}", uid_val, str(line_id), new_rev, now_ms, ident)


def _upsert_fin_expense(db, scope: dict, uid_val: str, row: dict, now_ms: int):
    ident = _get_identity(db, scope, "row:fin_expenses", uid_val)
    exp_id = int(ident["host_key"]) if (ident and str(ident["host_key"]).isdigit()) else None
    code = str(row.get("expense_no") or uid_val)[:50]
    cat = str(row.get("category_name") or "GENERAL")[:40]
    name = str(row.get("description") or cat)[:120]
    note = str(row.get("description") or "")[:255] or None
    amount = _paise_to_decimal(row.get("amount_paise") or 0)
    raw_st = str(row.get("status") or "DRAFT").strip().upper()
    st_map = {"DRAFT": "draft", "POSTED": "posted", "VOID": "cancelled", "CANCELLED": "cancelled", "PAID": "posted"}
    est = st_map.get(raw_st, "draft")
    exp_at = _ms_to_utc(row.get("occurred_at_ms") or now_ms)
    party_ref = str(row.get("party_uid") or "")[:128] or None
    cols = _table_cols(db, "fin_expenses")

    if exp_id is None:
        params = {
            "tid": scope["tid"], "bid": scope["bid"], "code": code, "cat": cat,
            "name": name, "note": note, "amt": amount, "st": est, "eat": exp_at,
            "uid": scope["uid"],
        }
        extra_c, extra_v = [], []
        if "party_ref" in cols:
            extra_c.append("party_ref")
            extra_v.append(":pref")
            params["pref"] = party_ref
        if "client_record_id" in cols:
            extra_c.append("client_record_id")
            extra_v.append(":cid")
            params["cid"] = _client_record_id(scope, "expense", uid_val)
        ec = (", " + ", ".join(extra_c)) if extra_c else ""
        ev = (", " + ", ".join(extra_v)) if extra_v else ""
        exp_id = db.execute(text(f"""
            INSERT INTO fin_expenses
            (tenant_id, branch_id, expense_code, category_code, expense_name,
             expense_note, amount, tax_amount, expense_status, expense_at,
             created_by_user_id, record_version{ec})
            VALUES (:tid, :bid, :code, :cat, :name,
                    :note, :amt, '0.00', :st, :eat, :uid, 1{ev})
        """), params).lastrowid
        new_rev = 1
    else:
        db.execute(text("""
            UPDATE fin_expenses
            SET category_code=:cat, expense_name=:name, expense_note=:note,
                amount=:amt, expense_status=:st, record_version=record_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:eid
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "eid": exp_id,
            "cat": cat, "name": name, "note": note, "amt": amount, "st": est,
        })
        new_rev = int((ident["server_revision"] if ident else 0) + 1)
    _upsert_identity(db, scope, "row:fin_expenses", uid_val, str(exp_id), new_rev, now_ms, ident)


def _upsert_biz_resource(db, scope: dict, domain: str, uid_val: str, row: dict, now_ms: int):
    code = str(row.get("resource_code") or uid_val)[:64]
    kind = str(row.get("resource_type") or ("ASSET" if domain == "asset_ops" else "TABLE"))[:64]
    name = str(row.get("name") or code)[:255]
    state = str(row.get("status") or "ACTIVE")[:64]
    details = row.get("metadata_json") if isinstance(row.get("metadata_json"), str) else json.dumps(row.get("metadata_json") or {})
    del_ms = row.get("deleted_at_ms")

    # Always write canonical ops_branch_resources (preserves full portable details_json).
    existing = db.execute(text("""
        SELECT record_version FROM ops_branch_resources
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {"tid": scope["tid"], "bid": scope["bid"], "ruid": uid_val}).first()
    if existing is None:
        db.execute(text("""
            INSERT INTO ops_branch_resources
            (tenant_id, branch_id, record_uid, resource_code, resource_kind, display_name,
             state, details_json, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :code, :kind, :name, :st, :det, 1, :now, :del)
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "ruid": uid_val,
            "code": code, "kind": kind, "name": name, "st": state,
            "det": details, "now": now_ms, "del": del_ms,
        })
        new_rev = 1
    else:
        new_rev = int(existing[0] or 0) + 1
        db.execute(text("""
            UPDATE ops_branch_resources
            SET resource_code=:code, resource_kind=:kind, display_name=:name,
                state=:st, details_json=:det, record_version=:rev,
                modified_at_ms=:now, deleted_at_ms=:del
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "ruid": uid_val,
            "code": code, "kind": kind, "name": name, "st": state,
            "det": details, "rev": new_rev, "now": now_ms, "del": del_ms,
        })
    _upsert_identity(db, scope, "row:biz_resources", uid_val, uid_val, new_rev, now_ms)

    # For asset_ops, also project into ops_assets if table exists.
    if domain == "asset_ops" and sa_inspect(db).has_table("ops_assets"):
        aident = _get_identity(db, scope, "asset_row", uid_val)
        aid = int(aident["host_key"]) if (aident and str(aident["host_key"]).isdigit()) else None
        st_map = {"ACTIVE": "active", "INACTIVE": "retired", "MAINTENANCE": "maintenance", "RETIRED": "retired", "DISPOSED": "retired"}
        ast = st_map.get(state.upper(), "active")
        if aid is None:
            aid = db.execute(text("""
                INSERT INTO ops_assets
                (tenant_id, branch_id, asset_code, asset_name, category_code, asset_status, record_version)
                VALUES (:tid, :bid, :code, :name, :cat, :st, 1)
            """), {
                "tid": scope["tid"], "bid": scope["bid"],
                "code": code[:50], "name": name[:140], "cat": kind[:40], "st": ast,
            }).lastrowid
        else:
            db.execute(text("""
                UPDATE ops_assets
                SET asset_name=:name, asset_status=:st, record_version=record_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:aid
            """), {"tid": scope["tid"], "bid": scope["bid"], "aid": aid, "name": name[:140], "st": ast})
        _upsert_identity(db, scope, "asset_row", uid_val, str(aid), new_rev, now_ms, aident)


def _upsert_asset_job(db, scope: dict, uid_val: str, row: dict, now_ms: int):
    if not sa_inspect(db).has_table("ops_asset_maintenance"):
        return
    res_uid = str(row.get("resource_uid") or "").strip()
    aident = _get_identity(db, scope, "asset_row", res_uid)
    aid = int(aident["host_key"]) if (aident and str(aident["host_key"]).isdigit()) else None
    if aid is None:
        return
    jident = _get_identity(db, scope, "row:ops_asset_jobs", uid_val)
    mid = int(jident["host_key"]) if (jident and str(jident["host_key"]).isdigit()) else None
    raw_type = str(row.get("job_kind") or "PREVENTIVE").upper()
    mtype = "preventive" if "PREVENT" in raw_type else "repair"
    raw_st = str(row.get("state") or "OPEN").upper()
    mst = "completed" if raw_st in ("DONE", "COMPLETED", "CLOSED") else ("in_progress" if raw_st == "IN_PROGRESS" else "scheduled")
    note = str(row.get("note") or "")[:255] or None
    if mid is None:
        mid = db.execute(text("""
            INSERT INTO ops_asset_maintenance
            (tenant_id, branch_id, asset_id, maintenance_type, maintenance_status,
             maintenance_note, work_ref, opened_at_ms)
            VALUES (:tid, :bid, :aid, :mt, :ms, :note, :wref, :oms)
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "aid": aid,
            "mt": mtype, "ms": mst, "note": note, "wref": uid_val[:128],
            "oms": int(row.get("opened_at_ms") or now_ms),
        }).lastrowid
        new_rev = 1
    else:
        db.execute(text("""
            UPDATE ops_asset_maintenance
            SET maintenance_status=:ms, maintenance_note=:note
            WHERE tenant_id=:tid AND branch_id=:bid AND maintenance_id=:mid
        """), {"tid": scope["tid"], "bid": scope["bid"], "mid": mid, "ms": mst, "note": note})
        new_rev = int((jident["server_revision"] if jident else 0) + 1)
    _upsert_identity(db, scope, "row:ops_asset_jobs", uid_val, str(mid), new_rev, now_ms, jident)


def _upsert_staff_profile_or_punch(db, scope: dict, table: str, uid_val: str, row: dict, now_ms: int):
    ident = _get_identity(db, scope, f"row:{table}", uid_val)
    new_rev = int((ident["server_revision"] if ident else 0) + 1)
    # Try linking to org_staff_profiles / org_staff_attendance when numeric user_id resolves in tenant.
    user_uid = str(row.get("user_uid") or "")
    uid_parts = user_uid.split(":")
    user_id = int(uid_parts[-1]) if (uid_parts and uid_parts[-1].isdigit()) else None
    if user_id is not None:
        valid_user = db.execute(text(
            "SELECT user_id FROM org_users WHERE tenant_id=:tid AND user_id=:uid LIMIT 1"
        ), {"tid": scope["tid"], "uid": user_id}).first()
        if not valid_user:
            user_id = None

    if table == "hrm_staff_profiles" and user_id is not None and sa_inspect(db).has_table("org_staff_profiles"):
        disp = str(row.get("display_name") or f"User {user_id}")[:140]
        phone = str(row.get("phone") or "")[:20] or None
        existing = db.execute(text(
            "SELECT user_id FROM org_staff_profiles WHERE tenant_id=:tid AND user_id=:uid"
        ), {"tid": scope["tid"], "uid": user_id}).first()
        if existing is None:
            db.execute(text("""
                INSERT INTO org_staff_profiles (user_id, tenant_id, display_name, phone_e164, employment_type, employment_status)
                VALUES (:uid, :tid, :disp, :ph, 'full_time', 'active')
            """), {"uid": user_id, "tid": scope["tid"], "disp": disp, "ph": phone})
        else:
            db.execute(text("""
                UPDATE org_staff_profiles SET display_name=:disp, phone_e164=COALESCE(:ph, phone_e164)
                WHERE tenant_id=:tid AND user_id=:uid
            """), {"uid": user_id, "tid": scope["tid"], "disp": disp, "ph": phone})
    elif table == "hrm_staff_punches" and user_id is not None and sa_inspect(db).has_table("org_staff_attendance"):
        p_ms = int(row.get("punched_at_ms") or row.get("event_ms") or now_ms)
        p_dt = _ms_to_utc(p_ms)
        if not ident:
            db.execute(text("""
                INSERT INTO org_staff_attendance
                (tenant_id, branch_id, user_id, shift_date, clock_in_at, attendance_status,
                 attendance_note, replica_shift_uid, punch_method)
                VALUES (:tid, :bid, :uid, :sdate, :cin, 'present', :note, :suid, :meth)
            """), {
                "tid": scope["tid"], "bid": scope["bid"], "uid": user_id,
                "sdate": p_dt.date(), "cin": p_dt,
                "note": str(row.get("note") or "")[:255] or None,
                "suid": str(row.get("shift_uid") or uid_val)[:128],
                "meth": str(row.get("method") or "APP")[:64],
            })
    _upsert_identity(db, scope, f"row:{table}", uid_val, uid_val, new_rev, now_ms, ident)


def _upsert_return_payment_or_movement(db, scope: dict, table: str, uid_val: str, row: dict, now_ms: int):
    ident = _get_identity(db, scope, f"row:{table}", uid_val)
    new_rev = int((ident["server_revision"] if ident else 0) + 1)
    if table == "fin_payments":
        pident = _get_identity(db, scope, "row:pos_returns", str(row.get("return_uid") or ""))
        doc_id = int(pident["host_key"]) if (pident and str(pident["host_key"]).isdigit()) else None
        if doc_id is not None and not ident:
            meth = str(row.get("method") or "CASH").lower()
            if meth not in ("cash", "upi", "card", "bank_transfer", "credit", "wallet"):
                meth = "cash"
            db.execute(text("""
                INSERT INTO fin_payments
                (document_id, tenant_id, branch_id, payment_request_key, direction,
                 payment_method, payment_status, amount, payment_reference, payment_at)
                VALUES (:did, :tid, :bid, :rkey, 'out', :meth, 'confirmed', :amt, :ref, :pat)
            """), {
                "did": doc_id, "tid": scope["tid"], "bid": scope["bid"],
                "rkey": f"retpay:{uid_val}"[:80], "meth": meth,
                "amt": _paise_to_decimal(row.get("amount_paise") or 0),
                "ref": str(row.get("reference_code") or "")[:100] or None,
                "pat": _ms_to_utc(row.get("occurred_at_ms") or now_ms),
            })
    elif table == "inv_stock_movements":
        pid = _resolve_product_id(db, scope, row.get("item_uid"))
        if pid is not None and not ident:
            delta_milli = int(row.get("qty_delta_milli") or 0)
            if delta_milli != 0:
                pident = _get_identity(db, scope, "row:pos_returns", str(row.get("return_uid") or ""))
                if not pident:
                    pident = _get_identity(db, scope, "row:pos_purchases", str(row.get("purchase_uid") or ""))
                doc_id = int(pident["host_key"]) if (pident and str(pident["host_key"]).isdigit()) else None
                if doc_id is not None:
                    line = db.execute(text(
                        "SELECT line_id FROM ops_document_items WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:did AND product_id=:pid LIMIT 1"
                    ), {"tid": scope["tid"], "bid": scope["bid"], "did": doc_id, "pid": pid}).first()
                    if line:
                        is_purchase = bool(row.get("purchase_uid") or row.get("purchase_line_uid")) and not row.get("return_uid")
                        if is_purchase:
                            mtype = "purchase_in" if delta_milli > 0 else "purchase_return_out"
                        else:
                            mtype = "sale_return_in" if delta_milli > 0 else "purchase_return_out"
                        db.execute(text("""
                            INSERT INTO inv_stock_movements
                            (document_id, document_line_id, tenant_id, branch_id, product_id,
                             movement_type, quantity_change, client_note)
                            VALUES (:did, :lid, :tid, :bid, :pid, :mtype, :qchg, :note)
                        """), {
                            "did": doc_id, "lid": int(line[0]), "tid": scope["tid"],
                            "bid": scope["bid"], "pid": pid, "mtype": mtype,
                            "qchg": _milli_to_decimal(delta_milli),
                            "note": str(row.get("notes") or "")[:255] or None,
                        })
                        if sa_inspect(db).has_table("inv_stock_balances"):
                            res = db.execute(text("""
                                UPDATE inv_stock_balances
                                SET on_hand_qty = on_hand_qty + :qchg, balance_version=balance_version+1
                                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
                            """), {"tid": scope["tid"], "bid": scope["bid"], "pid": pid, "qchg": _milli_to_decimal(delta_milli)})
                            if (res.rowcount or 0) == 0:
                                db.execute(text("""
                                    INSERT INTO inv_stock_balances
                                    (tenant_id, branch_id, product_id, on_hand_qty, balance_version)
                                    VALUES (:tid, :bid, :pid, :qchg, 1)
                                """), {"tid": scope["tid"], "bid": scope["bid"], "pid": pid, "qchg": _milli_to_decimal(delta_milli)})
    _upsert_identity(db, scope, f"row:{table}", uid_val, uid_val, new_rev, now_ms, ident)


def apply_module_graph(
    db,
    scope: dict,
    domain: str,
    aggregate_uid: str,
    body_obj: dict,
    base_revision: int,
    now_ms: int,
):
    """Validate and apply a canonical_graph v1 payload for any of the 12 extended modules."""
    entries = _extract_entries(domain, body_obj)
    identity = _get_identity(db, scope, domain, aggregate_uid)
    known = int(identity["server_revision"]) if identity is not None else 0
    if base_revision != known:
        return "CONFLICT", None, None, None

    for entry in entries:
        table = entry["table"]
        uid_val = entry["uid_val"]
        row = entry["row"]
        if table in NATIVE_TABLES:
            _upsert_native_row(db, scope, table, uid_val, row, now_ms)
        elif table == "pos_sales":
            _upsert_ops_document(db, scope, table, uid_val, row, now_ms, "order")
        elif table == "pos_purchases":
            _upsert_ops_document(db, scope, table, uid_val, row, now_ms, "purchase")
        elif table == "pos_returns":
            rtype = str(row.get("return_type") or "SALE_RETURN").upper()
            dtype = "purchase_return" if "PURCHASE" in rtype else "sale_return"
            _upsert_ops_document(db, scope, table, uid_val, row, now_ms, dtype)
        elif table in ("pos_sale_lines", "pos_purchase_lines", "pos_return_lines"):
            _upsert_ops_document_item(db, scope, table, uid_val, row, now_ms)
        elif table == "fin_expenses":
            _upsert_fin_expense(db, scope, uid_val, row, now_ms)
        elif table == "biz_resources":
            _upsert_biz_resource(db, scope, domain, uid_val, row, now_ms)
        elif table == "ops_asset_jobs":
            _upsert_asset_job(db, scope, uid_val, row, now_ms)
        elif table in ("hrm_staff_profiles", "hrm_staff_punches"):
            _upsert_staff_profile_or_punch(db, scope, table, uid_val, row, now_ms)
        elif table in ("fin_payments", "inv_stock_movements"):
            _upsert_return_payment_or_movement(db, scope, table, uid_val, row, now_ms)
        elif table == "mst_parties":
            # Supplier party row inside a supplier graph
            sup_cid = _client_record_id(scope, "supplier", uid_val)
            existing_s = db.execute(text(
                "SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND client_record_id=:uid LIMIT 1"
            ), {"tid": scope["tid"], "uid": sup_cid}).first()
            sname = str(row.get("party_name") or "Supplier")[:140]
            phone = str(row.get("phone") or "")[:20] or None
            gstin = str(row.get("tax_number") or "")[:15] or None
            st = "deleted" if entry["deleted"] else ("active" if int(row.get("is_active", 1)) else "disabled")
            if existing_s is None:
                sid = db.execute(text("""
                    INSERT INTO mst_suppliers (tenant_id, supplier_code, supplier_name, phone_e164, gstin, status, client_record_id, record_version)
                    VALUES (:tid, :code, :name, :ph, :gst, :st, :cid, 1)
                """), {
                    "tid": scope["tid"], "code": f"SUP-{uid_val[:12]}"[:50],
                    "name": sname, "ph": phone, "gst": gstin, "st": st,
                    "cid": sup_cid,
                }).lastrowid
            else:
                sid = int(existing_s[0])
                db.execute(text("""
                    UPDATE mst_suppliers SET supplier_name=:name, phone_e164=:ph, gstin=:gst, status=:st, record_version=record_version+1
                    WHERE tenant_id=:tid AND supplier_id=:sid
                """), {"tid": scope["tid"], "sid": sid, "name": sname, "ph": phone, "gst": gstin, "st": st})
            _upsert_identity(db, scope, "supplier", uid_val, str(sid), known + 1, now_ms)

    new_rev = known + 1
    _upsert_identity(db, scope, domain, aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "canonical_graph": {
            "version": 1,
            "rows": entries,
        }
    }
    return "APPLIED", new_rev, aggregate, None
