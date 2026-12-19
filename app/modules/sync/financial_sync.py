"""Canonical sales, cash and credit projections for the v2 replication service."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import text
from app.core.errors import ApiError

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
    from .service import (
        V2_IDENTIFIER_RE,
        _v2_projection_required,
    )
    if not isinstance(value, str) or not V2_IDENTIFIER_RE.fullmatch(value):
        _v2_projection_required("Invalid stable financial identity")
    return value


def _v2_graph_int(row, key, *, minimum=0, nullable=False):
    from .service import (
        _v2_projection_required,
    )
    value = row.get(key)
    if nullable and value is None:
        return None
    if type(value) is not int or not minimum <= value <= 99999999999999:
        _v2_projection_required("Invalid financial integer: " + key)
    return value


def _v2_graph_stamp(value):
    from .service import (
        _v2_projection_required,
    )
    from datetime import datetime, timezone

    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 253402300799000:
        _v2_projection_required("Invalid financial timestamp")
    return datetime.fromtimestamp(value // 1000, timezone.utc).replace(tzinfo=None)


def _v2_graph_host(db, scope, kind, uid, table, idcol):
    from .service import (
        _v2_get_identity,
        _v2_projection_required,
    )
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
    from .service import (
        _v2_projection_required,
    )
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
    from .service import (
        _v2_table_has_columns,
    )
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
    from .service import (
        _v2_projection_required,
    )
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
    from .service import (
        _v2_projection_required,
    )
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
    from .service import (
        _v2_milli_to_decimal_str,
        _v2_paise_to_decimal_str,
        _v2_projection_required,
        _v2_table_cols,
        _v2_validate_regional_snapshot,
    )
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
    from .service import (
        _v2_decimal_to_paise,
        _v2_get_identity,
        _v2_projection_required,
    )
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
    from .service import (
        _v2_decimal_to_paise,
        _v2_projection_required,
    )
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
    from .service import (
        _v2_decimal_to_paise,
    )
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
    from .service import (
        _v2_decimal_to_paise,
        _v2_projection_required,
        _v2_table_cols,
    )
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
    from .service import (
        _v2_decimal_to_milli,
        _v2_get_identity,
        _v2_milli_to_decimal_str,
        _v2_projection_required,
        _v2_schema_table_cols,
        _v2_upsert_identity,
    )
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
    from .service import (
        _v2_projection_required,
    )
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
    from .service import (
        _v2_decimal_to_milli,
        _v2_decimal_to_paise,
    )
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
    from .service import (
        _v2_projection_required,
    )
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
    from .service import (
        _v2_get_identity,
        _v2_upsert_identity,
    )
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
