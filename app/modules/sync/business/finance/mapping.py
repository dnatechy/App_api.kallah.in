"""Canonical row validation, field mapping and timestamps."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import text

from app.modules.sync.business.finance.graph import (
    _V2_GRAPH_METADATA,
    _V2_GRAPH_NATIVE,
    _v2_financial_key,
    _v2_graph_actor,
    _v2_graph_host,
    _v2_graph_int,
    _v2_graph_stamp,
)
from app.modules.sync.replica_contract import (
    _v2_projection_required,
    _v2_validate_regional_snapshot,
)
from app.modules.sync.replica_store import (
    _v2_decimal_to_paise,
    _v2_milli_to_decimal_str,
    _v2_paise_to_decimal_str,
    _v2_table_cols,
)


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


def _v2_financial_stamp_ms(actual, source):
    if actual is None:
        return None
    from datetime import datetime, timezone

    value = actual if isinstance(actual, datetime) else datetime.fromisoformat(str(actual))
    milliseconds = int(value.replace(tzinfo=timezone.utc).timestamp()) * 1000
    return (
        source if type(source) is int and source // 1000 == milliseconds // 1000 else milliseconds
    )
