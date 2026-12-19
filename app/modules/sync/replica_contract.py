"""Stream membership, protocol limits, identifiers and regional name rules."""
from __future__ import annotations

import json
import re

from app.core.errors import ApiError


# ---------------------------------------------------------------------------
# Sync v2: Authenticated business replication (commands, changes, checkpoints,
# signed snapshot recovery). Unsupported domains remain disabled.
# ---------------------------------------------------------------------------

V2_CONTRACT_VERSION = 2
V2_SCHEMA_MIN = 7
V2_SCHEMA_MAX = 11
V2_FILTER_VERSION = 1
V2_MAX_COMMANDS = 20
V2_MAX_CHANGES = 50
V2_MAX_SNAPSHOT_ITEMS = 5000

# Only validated, domain-owned adapters are enabled.
V2_INVENTORY_DOMAINS = frozenset({
    "inv_unit",
    "inv_category",
    "inv_product",
    "inv_branch_item",
    "inv_stock_movement",
    "inv_unit_conversion",
    "inv_stock_reservation",
    "inv_stock_cost",
})
V2_MODULE_DOMAINS = frozenset({
    "supplier",
    "supplier_catalog",
    "crm_group",
    "crm_engagement",
    "sales_document",
    "order_document",
    "purchase_document",
    "return_document",
    "cash_register",
    "credit_obligation",
    "expense_entry",
    "staff_hr",
    "branch_ops",
    "asset_ops",
    "report_def",
})
V2_ENABLED_DOMAINS = (
    frozenset({"customer", "branch_settings", "work_items"})
    | V2_INVENTORY_DOMAINS
    | V2_MODULE_DOMAINS
)
V2_PAGE_DOMAINS = {
    "customers": frozenset({"customer", "crm_group", "crm_engagement", "credit_obligation", "sales_document"}),
    "people": frozenset({"customer", "supplier", "staff_hr"}),
    "suppliers": frozenset({"supplier", "supplier_catalog", "purchase_document", "credit_obligation"}),
    "sales": frozenset({
        "customer", "branch_settings", "sales_document", "cash_register",
        "credit_obligation", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement",
        "inv_stock_reservation",
    }),
    "orders": frozenset({
        "customer", "branch_settings", "order_document", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement", "inv_stock_reservation",
    }),
    "purchase": frozenset({
        "supplier", "supplier_catalog", "purchase_document",
        "branch_settings", "work_items", "inv_unit", "inv_category",
        "inv_product", "inv_branch_item", "inv_stock_movement",
        "inv_unit_conversion", "inv_stock_cost",
    }),
    "returns": frozenset({
        "customer", "supplier", "return_document", "sales_document", "cash_register",
        "branch_settings", "work_items", "inv_unit", "inv_category", "inv_product",
        "inv_branch_item", "inv_stock_movement", "inv_stock_reservation",
        "inv_stock_cost",
    }),
    "cash": frozenset({
        "cash_register", "sales_document", "expense_entry", "credit_obligation", "branch_settings",
    }),
    "credit": frozenset({
        "customer", "supplier", "credit_obligation", "cash_register", "sales_document",
    }),
    "credit_dues": frozenset({
        "customer", "supplier", "credit_obligation", "cash_register", "sales_document",
    }),
    "expenses": frozenset({
        "expense_entry", "cash_register", "work_items", "branch_settings",
    }),
    "employees": frozenset({
        "staff_hr", "work_items", "branch_settings",
    }),
    "branches": frozenset({
        "branch_ops", "branch_settings", "work_items", "inv_stock_movement",
    }),
    "assets": frozenset({
        "asset_ops", "work_items", "branch_settings",
    }),
    "reports": frozenset({
        "report_def", "sales_document", "purchase_document", "expense_entry",
        "cash_register", "credit_obligation", "inv_product", "inv_branch_item",
        "inv_stock_movement", "inv_stock_cost",
    }),
    "dashboard": frozenset({
        "customer", "supplier", "sales_document", "order_document", "purchase_document",
        "cash_register", "credit_obligation", "expense_entry",
        "branch_settings", "work_items", "inv_unit", "inv_category", "inv_product",
        "inv_branch_item", "inv_stock_movement", "inv_stock_cost",
    }),
    "administration": frozenset({"branch_settings", "work_items"}),
    "inventory": V2_INVENTORY_DOMAINS | frozenset({"work_items", "branch_settings"}),
}
# One polymorphic table, with parent-owned read filters to avoid exposing
# customer/supplier names to devices that only have inventory access.
V2_REGIONAL_NAME_PARENTS = {
    "regional_name_product": "inv_product",
    "regional_name_category": "inv_category",
    "regional_name_customer": "customer",
    "regional_name_supplier": "supplier",
}
V2_REGIONAL_NAME_DOMAINS = frozenset(V2_REGIONAL_NAME_PARENTS)
V2_ENABLED_DOMAINS = V2_ENABLED_DOMAINS | V2_REGIONAL_NAME_DOMAINS
V2_PAGE_DOMAINS["administration"] = V2_PAGE_DOMAINS["administration"] | {
    "inv_unit", "inv_category", "inv_product", "customer", "supplier",
}
V2_PAGE_DOMAINS = {
    page: kinds | {name for name, parent in V2_REGIONAL_NAME_PARENTS.items() if parent in kinds}
    for page, kinds in V2_PAGE_DOMAINS.items()
}

V2_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
V2_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


_REGIONAL_ENTITIES = {
    "PRODUCT": ("inv_product", "mst_products", "product_id", "product_name", "inventory.products.create_product"),
    "CATEGORY": ("inv_category", "mst_categories", "category_id", "category_name", "inventory.categories_units.list_categories"),
    "CUSTOMER": ("customer", "mst_customers", "customer_id", "customer_name", "customers.customer_directory.add_customer"),
    "SUPPLIER": ("supplier", "mst_suppliers", "supplier_id", "supplier_name", "suppliers.supplier_directory.create_supplier"),
}
_REGIONAL_LANGUAGES = frozenset({"ta", "hi", "ml", "te", "kn", "mr", "bn"})


def _v2_validate_regional_snapshot(value):
    if value is None:
        return
    if not isinstance(value, str) or len(value.encode('utf-8')) > 8192:
        _v2_projection_required("Invalid regional name snapshot")
    try:
        names = json.loads(value)
    except (ValueError, TypeError):
        _v2_projection_required("Invalid regional name snapshot")
    if (not isinstance(names, dict) or not set(names).issubset(_REGIONAL_LANGUAGES)
            or any(not isinstance(name, str) or not 1 <= len(name) <= 180
                   or re.search(r"[\x00-\x1f\x7f]", name) for name in names.values())):
        _v2_projection_required("Invalid regional name snapshot")


def _v2_projection_required(message="Complete canonical business data is required"):
    # A repairable contract hold must not become an immutable REJECTED receipt.
    raise ApiError(409, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED", message)
