"""Transactional financial writes, revision handling and idempotent cancellation."""
from __future__ import annotations

import json

from sqlalchemy import text

from app.modules.sync.business.finance.graph import (
    _V2_GRAPH_NATIVE,
    _v2_actor_matches,
    _v2_financial_graph,
    _v2_graph_host,
)
from app.modules.sync.business.finance.ledger import (
    _v2_cash_balance,
    _v2_validate_financial_ledgers,
)
from app.modules.sync.business.finance.mapping import _v2_graph_mapped_values
from app.modules.sync.business.finance.projection import _v2_financial_projection
from app.modules.sync.business.finance.validation import (
    _v2_validate_financial_authority,
    _v2_validate_sale_graph,
)
from app.modules.sync.replica_contract import _v2_projection_required
from app.modules.sync.replica_store import (
    _v2_decimal_to_milli,
    _v2_get_identity,
    _v2_milli_to_decimal_str,
    _v2_schema_table_cols,
    _v2_upsert_identity,
)


def _v2_financial_apply_row(
    db, scope, entry, now_ms, draft_documents, *, entries=None, allow_bill_discount=False, allow_void_bill=False, allow_edit_posted_bill=False
):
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


def _v2_current_sale_prices(entries, uid, action):
    """Older clients attach every remembered price ever sourced from this bill."""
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


def _v2_same_sale_revision(db, scope, uid, revision, entries, *, void):
    """Acknowledge only identical financial facts, including all stable identities."""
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
            if void and table == "fin_payments" and row.get("payment_status") != "CANCELLED":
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
    if not any(e["table"] == "pos_sales" and e["uid_val"] == uid and e["row"]["status"] == ("VOID" if void else "POSTED")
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
    entries = _v2_financial_graph(body, domain)
    identity = _v2_get_identity(db, scope["bid"], domain, uid)
    known = int(identity["server_revision"]) if identity else 0
    if base_revision != known:
        if (domain == "sales_document" and function_key == "sales.billing.post_bill"
                and body.get("action") in ("void_bill", "EDIT_POSTED_BILL")
                and 0 < base_revision == known - 1):
            _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key)
            void = body["action"] == "void_bill"
            if void:
                entries = _v2_current_sale_prices(entries, uid, "void_bill")
            if _v2_same_sale_revision(db, scope, uid, known, entries, void=void):
                return "ALREADY_APPLIED", known, None, None
        return "CONFLICT", None, None, None
    _v2_validate_financial_authority(db, scope, domain, uid, entries, decisions, function_key)
    allow_edit_posted_bill = domain == "sales_document" and body.get("action") == "EDIT_POSTED_BILL"
    _v2_validate_sale_graph(
        db, scope, entries, decisions, edited_uid=uid if allow_edit_posted_bill else None
    )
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
