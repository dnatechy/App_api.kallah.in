"""Read the canonical hosting rows for signed snapshots and record checks."""
from __future__ import annotations

from sqlalchemy import text

from app.modules.sync.business.finance.graph import _V2_GRAPH_NATIVE, _v2_graph_host
from app.modules.sync.business.finance.mapping import (
    _v2_financial_stamp_ms,
    _v2_graph_mapped_values,
)
from app.modules.sync.replica_contract import _v2_projection_required
from app.modules.sync.replica_store import _v2_decimal_to_milli, _v2_decimal_to_paise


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
