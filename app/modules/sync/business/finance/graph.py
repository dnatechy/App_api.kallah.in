"""Canonical row types, graph parsing, actor and host identity validation."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import text

from app.core.errors import ApiError
from app.modules.sync.replica_contract import V2_IDENTIFIER_RE, _v2_projection_required
from app.modules.sync.replica_store import _v2_get_identity, _v2_table_has_columns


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
    if not isinstance(value, str) or not V2_IDENTIFIER_RE.fullmatch(value):
        _v2_projection_required("Invalid stable financial identity")
    return value


def _v2_graph_int(row, key, *, minimum=0, nullable=False):
    value = row.get(key)
    if nullable and value is None:
        return None
    if type(value) is not int or not minimum <= value <= 99999999999999:
        _v2_projection_required("Invalid financial integer: " + key)
    return value


def _v2_graph_stamp(value):
    from datetime import datetime, timezone

    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 253402300799000:
        _v2_projection_required("Invalid financial timestamp")
    return datetime.fromtimestamp(value // 1000, timezone.utc).replace(tzinfo=None)


def _v2_graph_host(db, scope, kind, uid, table, idcol):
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


def _v2_financial_key(kind, uid):
    return "v2-" + kind + ":" + hashlib.sha256(uid.encode()).hexdigest()


def _v2_financial_permission(decisions, key):
    decision = (decisions or {}).get(key)
    if decision is None or not decision.allowed:
        raise ApiError(
            403, "FEATURE_DENIED", "Financial action is outside current write permissions"
        )
