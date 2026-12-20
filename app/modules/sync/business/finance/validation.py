"""Sale invariants and financial role checks."""
from __future__ import annotations

from sqlalchemy import text

from app.modules.sync.business.finance.graph import (
    _V2_GRAPH_NATIVE,
    _v2_actor_matches,
    _v2_financial_permission,
    _v2_graph_actor,
    _v2_graph_host,
    _v2_graph_int,
    _v2_graph_stamp,
    _v2_graph_uid,
)
from app.modules.sync.replica_contract import _v2_projection_required
from app.modules.sync.replica_store import _v2_decimal_to_paise, _v2_get_identity


def _posted_stock_matches(db, scope, uid, sale_lines, entries, tracked, editing):
    """Validate the complete stock history when POS retires posted lines.

    Price edits keep old movements. Increases append only the difference.
    Never infer or generate stock from totals, or consume the same stock twice.
    """
    retired = {key for key, row in sale_lines.items() if row.get("deleted_at_ms") is not None}
    movements = [e for e in entries if e["table"] == "inv_stock_movements"
                 and e["row"].get("sale_line_uid") in sale_lines]
    if not editing and not any(e["row"]["sale_line_uid"] in retired for e in movements):
        return False
    doc = _v2_graph_host(db, scope, "row:pos_sales", uid, "ops_documents", "document_id")
    if doc["doc_status"] != "posted":
        _v2_projection_required("Sale edit requires a previously posted bill")
    params = {**scope, "doc": doc["document_id"]}
    prior = set(db.execute(text("""
        SELECT i.entity_uid FROM inv_stock_movements m
        LEFT JOIN syn_replica_identity i ON i.tenant_id=m.tenant_id AND i.branch_id=m.branch_id
          AND i.entity_kind='row:inv_stock_movements' AND i.host_key=CAST(m.movement_id AS CHAR)
        WHERE m.tenant_id=:tid AND m.branch_id=:bid AND m.document_id=:doc
          AND m.movement_type='sale_out'
    """), params).scalars())
    prior_lines = set(db.execute(text("""
        SELECT i.entity_uid FROM ops_document_items l
        LEFT JOIN syn_replica_identity i ON i.tenant_id=l.tenant_id AND i.branch_id=l.branch_id
          AND i.entity_kind='row:pos_sale_lines' AND i.host_key=CAST(l.line_id AS CHAR)
        WHERE l.tenant_id=:tid AND l.branch_id=:bid AND l.document_id=:doc
    """), params).scalars())
    # Missing identities also fail closed. No relinking by item or bill number.
    if not prior_lines or not prior_lines.issubset(sale_lines):
        _v2_projection_required("Sale edit missing saved lines")

    expected = {}
    for key, line in sale_lines.items():
        item = line["item_uid"]
        if key not in retired and item in tracked:
            expected[item] = expected.get(item, 0) + line["qty_milli"]

    actual = {}
    seen = set()
    for entry in movements:
        row = entry["row"]
        key = row["sale_line_uid"]
        item = row.get("item_uid")
        delta = row.get("qty_delta_milli")
        if (key in seen or item != sale_lines[key]["item_uid"] or row.get("reason") != "SALE"
                or type(delta) is not int or delta >= 0):
            _v2_projection_required("Invalid sale edit stock leg")
        seen.add(key)
        if entry["uid_val"] in prior:
            # The row writer also checks immutable amounts and line references.
            prior.remove(entry["uid_val"])
        elif key in retired or not editing:
            _v2_projection_required("New stock requires an active edited line")
        actual[item] = actual.get(item, 0) - delta
    if prior or actual != expected:
        _v2_projection_required("Sale stock legs must exactly match saved lines")
    return True


def _v2_validate_sale_graph(db, scope, entries, decisions, *, edited_uid=None):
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
            and e["row"].get("deleted_at_ms") is None
        ]
        if not lines:
            _v2_projection_required("Complete saved sale lines required")
        tracked = set()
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
            if product.get("track_stock"):
                tracked.add(line["item_uid"])
        sale_lines = {e["uid_val"]: e["row"] for e in entries
                      if e["table"] == "pos_sale_lines" and e["row"].get("sale_uid") == uid}
        reconciled = sale["status"] == "POSTED" and _posted_stock_matches(
            db, scope, uid, sale_lines, entries, tracked, uid == edited_uid
        )
        if not reconciled and sale["status"] != "VOID":
            for line in lines:
                movements = [e["row"] for e in entries if e["table"] == "inv_stock_movements"
                             and e["row"].get("sale_line_uid") == line["sale_line_uid"]]
                if sale["status"] == "POSTED" and line["item_uid"] in tracked:
                    if (len(movements) != 1
                            or movements[0].get("qty_delta_milli") != -line["qty_milli"]
                            or movements[0].get("item_uid") != line["item_uid"]):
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


def _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key):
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
