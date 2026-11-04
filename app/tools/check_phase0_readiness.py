"""Read-only Phase-0 schema inventory. Do NOT run migrations here.

Usage: python -m app.tools.check_phase0_readiness
Exits nonzero for missing schema. Outputs only table/column/index names,
never database rows, customer records, keys or environment secrets.
"""
from __future__ import annotations

import sys

from sqlalchemy import text
from app.core.database import get_engine

REQUIRED = {
    "org_tenants": {"tenant_id", "branch_id", "tenant_name", "branch_name",
                    "tenant_status", "branch_status", "sync_revision"},
    "org_devices": {"device_id", "tenant_id", "branch_id", "license_id"},
    "org_auth_sessions": {"session_id", "tenant_id", "branch_id", "device_id"},
    "org_licenses": {"license_id", "tenant_id", "branch_id", "plan_id"},
    "org_plans": {"plan_id", "plan_code"},
    "mst_products": {"product_id", "product_code", "product_name", "category_id",
                     "unit_id", "product_type", "track_stock", "status"},
    "mst_branch_products": {"branch_id", "tenant_id", "product_id",
                            "selling_price", "record_version"},
    "mst_categories": {"category_id", "category_name", "status"},
    "mst_units": {"unit_id", "unit_symbol", "quantity_decimals", "status"},
    "ops_sync_operations": {"tenant_id", "branch_id", "device_id", "user_id",
                            "operation_id", "local_sequence", "request_sha256",
                            "process_status", "result_code", "last_change_seq"},
    "ops_sync_changes": {"tenant_id", "branch_id", "change_seq",
                         "entity_type", "entity_key", "change_kind",
                         "origin_operation_id"},
}
REQUIRED_INDEX = {
    ("ops_sync_operations", "uq_ops_sync_op_branch_id"),
    ("ops_sync_operations", "uq_ops_sync_op_device_seq"),
    ("ops_sync_changes", "PRIMARY"),
    ("org_tenants", "uq_org_branch_tenant"),
}

def check():
    engine = get_engine()
    with engine.connect() as db:
        found = {}
        for row in db.execute(text("""
            SELECT table_name,column_name
            FROM information_schema.columns
            WHERE table_schema=DATABASE()
        """)).mappings():
            found.setdefault(row["table_name"], set()).add(row["column_name"])
        indices = {
            (row["table_name"], row["index_name"])
            for row in db.execute(text("""
                SELECT DISTINCT table_name,index_name
                FROM information_schema.statistics
                WHERE table_schema=DATABASE()
            """)).mappings()
        }
        timezone = db.execute(text("SELECT @@session.time_zone")).scalar()
    for table, fields in REQUIRED.items():
        missing = sorted(fields - found.get(table, set()))
        print(f"{table}: {'MISSING '+','.join(missing) if missing else 'OK'}")
    missing_indexes = sorted(REQUIRED_INDEX - indices)
    for table, index in missing_indexes:
        print(f"MISSING INDEX {table}.{index}")
    print(f"DB session timezone: {timezone}")
    return not missing_indexes and all(
        fields <= found.get(table, set()) for table, fields in REQUIRED.items())

if __name__ == "__main__":
    try:
        ok = check()
    except Exception:
        # No raw driver/connection error details, which may contain secrets.
        print("SCHEMA_CHECK_UNAVAILABLE", file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if ok else 1)
