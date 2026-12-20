"""Cash and credit ledger checks against the current branch."""
from __future__ import annotations

import json

from sqlalchemy import text

from app.modules.sync.business.finance.graph import _v2_graph_host
from app.modules.sync.replica_contract import _v2_projection_required
from app.modules.sync.replica_store import _v2_decimal_to_paise, _v2_table_cols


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
