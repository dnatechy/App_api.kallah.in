"""Authenticated scope, stream selection and effective feature permissions."""
from __future__ import annotations

from flask import has_request_context, request

from app.core.errors import ApiError
from app.modules.sync.business.finance.graph import _v2_financial_ready
from app.modules.sync.replica_contract import (
    V2_ENABLED_DOMAINS,
    V2_PAGE_DOMAINS,
    V2_REGIONAL_NAME_PARENTS,
)
from app.modules.sync.replica_store import _v2_table_has_columns


def _v2_enabled_domains_for_policy(decisions, db=None) -> list[str]:
    allowed = []
    has_customer_access = any(
        d.allowed and (
            k in ("customer.view", "customer.manage", "customers")
            or k.startswith("customers.")
            or k.startswith("customer.")
        )
        for k, d in decisions.items()
    )
    insp = None
    if db is not None:
        from sqlalchemy import inspect as sa_inspect
        insp = sa_inspect(db)

    if has_customer_access and _v2_table_has_columns(insp, "mst_customers", {
        "tenant_id", "branch_id", "client_record_id", "customer_code",
        "customer_name", "phone_e164", "status", "record_version",
    }):
        allowed.append("customer")

    has_branch_settings = _v2_table_has_columns(insp, "ops_branch_settings", {
        "tenant_id", "branch_id", "record_uid", "setting_code", "owner_scope",
        "config_version", "value_json", "record_version", "modified_at_ms",
        "deleted_at_ms",
    })
    has_work_items = _v2_table_has_columns(insp, "ops_work_items", {
        "tenant_id", "branch_id", "record_uid", "source_kind", "source_uid",
        "action_code", "state", "requested_by", "assignee_uid", "decided_by",
        "reason", "request_key", "record_version", "modified_at_ms",
        "deleted_at_ms",
    })
    has_admin_access = any(
        d.allowed and (k == "admin.view" or k.startswith("admin."))
        for k, d in decisions.items()
    )
    has_inventory_access = any(
        d.allowed and (k == "inventory.view" or k.startswith("inventory."))
        for k, d in decisions.items()
    )

    # Every active branch device needs branch settings (tax, invoice, receipt,
    # session policy, stock policy) for offline billing & POS operation.
    if has_branch_settings:
        allowed.append("branch_settings")
    if has_work_items and (has_admin_access or has_inventory_access):
        allowed.append("work_items")

    if has_inventory_access:
        if _v2_table_has_columns(insp, "mst_units", {
            "unit_id", "unit_code", "unit_name", "unit_symbol",
            "quantity_decimals", "status",
        }):
            allowed.append("inv_unit")
        if _v2_table_has_columns(insp, "mst_categories", {
            "category_id", "category_code", "category_name",
            "parent_category_id", "sort_order", "status",
        }):
            allowed.append("inv_category")
        if (
            _v2_table_has_columns(insp, "mst_products", {
                "product_id", "product_code", "product_name", "product_type",
                "barcode", "description", "category_id", "unit_id",
                "track_stock", "status",
            })
            and "inv_unit" in allowed
            and "inv_category" in allowed
        ):
            allowed.append("inv_product")
        if (
            _v2_table_has_columns(insp, "mst_branch_products", {
                "tenant_id", "branch_id", "product_id", "selling_price",
                "cost_price_paise", "reorder_level_milli", "is_available",
                "record_version",
            })
            and "inv_product" in allowed
        ):
            allowed.append("inv_branch_item")
        if (
            _v2_table_has_columns(insp, "inv_stock_movements", {
                "movement_id", "document_id", "document_line_id", "tenant_id",
                "branch_id", "product_id", "movement_type", "quantity_change",
            })
            and _v2_table_has_columns(insp, "ops_documents", {
                "document_id", "tenant_id", "branch_id", "doc_type",
                "doc_number", "request_key", "doc_status", "created_by_user_id",
            })
            and _v2_table_has_columns(insp, "ops_document_items", {
                "line_id", "document_id", "tenant_id", "branch_id",
                "line_number", "product_id", "product_name_snapshot",
                "unit_symbol_snapshot", "quantity",
            })
            and _v2_table_has_columns(insp, "inv_stock_balances", {
                "tenant_id", "branch_id", "product_id", "on_hand_qty",
                "balance_version",
            })
            and "inv_branch_item" in allowed
        ):
            allowed.append("inv_stock_movement")
        if _v2_table_has_columns(insp, "mst_unit_conversions", {
            "tenant_id", "branch_id", "record_uid", "item_uid",
            "from_unit_uid", "to_unit_uid", "numerator", "denominator",
            "effective_ms", "record_version", "modified_at_ms",
        }):
            allowed.append("inv_unit_conversion")
        if _v2_table_has_columns(insp, "inv_stock_reservations", {
            "tenant_id", "branch_id", "record_uid", "item_uid",
            "source_line_uid", "bucket", "qty_milli", "state",
            "expires_ms", "record_version", "modified_at_ms",
        }):
            allowed.append("inv_stock_reservation")
        if _v2_table_has_columns(insp, "inv_stock_cost_entries", {
            "tenant_id", "branch_id", "record_uid", "movement_uid",
            "layer_ref", "item_uid", "qty_delta_milli",
            "value_delta_paise", "event_ms", "record_version",
            "modified_at_ms",
        }):
            allowed.append("inv_stock_cost")

    if _v2_financial_ready(insp) and any(
        d.allowed and k.startswith("sales.") for k, d in decisions.items()
    ):
        allowed.append("sales_document")
    for domain, prefix, table in [
        ("cash_register", "cash.", "fin_cash_sessions"),
        ("credit_obligation", "credit.", "crd_obligations"),
    ]:
        if (
            _v2_financial_ready(insp, domain)
            and _v2_table_has_columns(insp, table, {"tenant_id", "branch_id"})
            and any(d.allowed and k.startswith(prefix) for k, d in decisions.items())
        ):
            allowed.append(domain)

    # Extended module domains gated by both policy and real hosting table readiness.
    extended_specs = (
        ("supplier", ("suppliers.", "supplier."), "mst_suppliers", {"tenant_id", "supplier_code"}),
        ("supplier_catalog", ("suppliers.", "supplier."), "sup_catalog_lines", {"tenant_id", "branch_id", "record_uid"}),
        ("crm_group", ("customers.", "customer."), "crm_groups", {"tenant_id", "branch_id", "record_uid"}),
        ("crm_engagement", ("customers.", "customer."), "crm_interactions", {"tenant_id", "branch_id", "record_uid"}),
        ("order_document", ("orders.", "order."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("purchase_document", ("purchase.", "purchases."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("return_document", ("returns.", "return."), "ops_documents", {"tenant_id", "branch_id", "doc_type"}),
        ("expense_entry", ("expenses.", "expense."), "fin_expenses", {"tenant_id", "branch_id", "expense_code"}),
        ("staff_hr", ("employees.", "employee.", "staff."), "hrm_staff_leave_entries", {"tenant_id", "branch_id", "record_uid"}),
        ("branch_ops", ("branches.", "branch."), "ops_document_steps", {"tenant_id", "branch_id", "record_uid"}),
        ("asset_ops", ("assets.", "asset."), "ops_branch_resources", {"tenant_id", "branch_id", "record_uid"}),
        ("report_def", ("reports.", "report."), "rpt_definitions", {"tenant_id", "branch_id", "record_uid"}),
    )
    for domain, prefixes, table, req_cols in extended_specs:
        if (
            _v2_table_has_columns(insp, table, req_cols)
            and any(d.allowed and any(k.startswith(p) for p in prefixes) for k, d in decisions.items())
        ):
            allowed.append(domain)

    if (has_request_context() and request.headers.get("X-Kallah-Regional-Names") == "1"
            and _v2_table_has_columns(insp, "mst_regional_names", {
        "tenant_id", "branch_id", "record_uid", "entity_type", "entity_uid",
        "entity_host_key", "name_field", "name", "regional_name", "regional_language",
        "source_name_hash", "translation_origin", "actor_uid", "record_version",
        "modified_at_ms", "deleted_at_ms",
    })):
        allowed.extend(domain for domain, parent in V2_REGIONAL_NAME_PARENTS.items() if parent in allowed)
    return sorted(d for d in set(allowed) if d in V2_ENABLED_DOMAINS)


def _v2_verify_scope(payload: dict, scope: dict, installation_uid: str, epoch: str | None = None):
    if (str(payload.get("tenant_uid", "")) != str(scope["tid"])
            or str(payload.get("branch_uid", "")) != str(scope["bid"])
            or str(payload.get("device_uid", "")) != str(scope["did"])
            or str(payload.get("installation_uid", "")) != installation_uid):
        raise ApiError(403, "SCOPE_MISMATCH", "Request scope does not match authenticated installation")
    if epoch is not None and str(payload.get("epoch", "")) != epoch:
        raise ApiError(410, "REPLICA_EPOCH_MISMATCH", "Replica epoch changed; snapshot recovery required")


def _v2_scope_envelope(scope: dict, installation_uid: str, epoch: str) -> dict:
    return {
        "installation_uid": installation_uid,
        "tenant_uid": str(scope["tid"]),
        "branch_uid": str(scope["bid"]),
        "device_uid": str(scope["did"]),
        "epoch": epoch,
    }


def _v2_stream_domains(stream: str, enabled: list[str]) -> set[str]:
    if not isinstance(stream, str) or not stream or len(stream) > 64:
        raise ApiError(400, "INVALID_STREAM", "Invalid replica stream")
    if stream == "general":
        return set(enabled)
    if stream.startswith("page:"):
        page = stream[5:]
        domains = V2_PAGE_DOMAINS.get(page)
        if not domains:
            raise ApiError(400, "UNSUPPORTED_STREAM", "Unsupported page stream")
        return set(enabled) & set(domains)
    raise ApiError(400, "INVALID_STREAM", "Unsupported replica stream")


def _v2_authorize_module_command(decisions, session, agg_kind: str, fn_key: str) -> bool:
    """Strict Control-First authorization for all 14 business module v2 domains.
    An explicit feature-key deny (allowed == False) ALWAYS blocks — even on the
    Primary Owner device — so plan discounts/feature toggles apply universally."""
    key = (fn_key or "").strip().lower()
    prefixes = {
        "supplier": {"suppliers", "supplier"},
        "supplier_catalog": {"suppliers", "supplier"},
        "crm_group": {"customers", "customer"},
        "crm_engagement": {"customers", "customer"},
        "sales_document": {"sales", "sale"},
        "order_document": {"orders", "order"},
        "purchase_document": {"purchase", "purchases"},
        "return_document": {"returns", "return"},
        "cash_register": {"cash", "sales"},
        "credit_obligation": {"credit", "credit_dues"},
        "expense_entry": {"expenses", "expense"},
        "staff_hr": {"employees", "employee", "staff"},
        "branch_ops": {"branches", "branch"},
        "asset_ops": {"assets", "asset"},
        "report_def": {"reports", "report"},
    }
    if (str(session.get("role_code") or "").lower() not in
            {"owner", "manager", "senior_employee", "employee"}
            or key.split(".", 1)[0] not in prefixes.get(agg_kind, set())):
        return False
    if key in decisions:
        return bool(decisions[key].allowed)
    parts = key.split(".")
    if len(parts) >= 2:
        sub = f"{parts[0]}.{parts[1]}"
        if sub in decisions and not decisions[sub].allowed:
            return False
    mod_prefix = parts[0] if parts else ""
    if mod_prefix and mod_prefix in decisions and not decisions[mod_prefix].allowed:
        return False
    # If canonical 3-part keys for this module are seeded, require an explicit allow.
    canonical_seeded = sum(
        1 for k in decisions.keys()
        if mod_prefix and k.startswith(f"{mod_prefix}.") and k.count(".") >= 2
    )
    if canonical_seeded >= 3:
        return False
    # Legacy catalog fallback when canonical 3-part keys haven't been seeded yet.
    return bool(session and session.get("user_id"))
