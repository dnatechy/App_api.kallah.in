"""Read-only Phase-0 schema inventory. Do NOT run migrations here.

Usage: python .ai/scripts/maintenance/run_tool.py check_phase0_readiness
Exit 0: required metadata visible; 1: observed gaps; 2: diagnosis unavailable.
Outputs only approved table/column/index names and sanitized diagnostics,
never database rows, customer records, keys or environment secrets.
"""
from __future__ import annotations

import os
import re
import sys

from app.core import config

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


class DiagnosticRequired(Exception):
    def __init__(self, category, stage, *, driver_code=None, field=None):
        super().__init__(category)
        self.category, self.stage = category, stage
        self.driver_code, self.field = driver_code, field


ERROR_CODES = {
    1044: "DB_PERMISSION_DENIED", 1142: "DB_PERMISSION_DENIED",
    1143: "DB_PERMISSION_DENIED", 1227: "DB_PERMISSION_DENIED",
    1045: "DB_AUTHENTICATION_FAILED", 1698: "DB_AUTHENTICATION_FAILED",
    1049: "DB_DATABASE_UNAVAILABLE", 1046: "DB_DATABASE_UNAVAILABLE",
    1040: "DB_CONNECTION_LIMIT", 1203: "DB_CONNECTION_LIMIT",
    1042: "DB_NETWORK_UNAVAILABLE", 2002: "DB_NETWORK_UNAVAILABLE",
    2003: "DB_NETWORK_UNAVAILABLE", 2005: "DB_NETWORK_UNAVAILABLE",
    2006: "DB_CONNECTION_LOST", 2013: "DB_CONNECTION_LOST",
    2026: "DB_TLS_FAILED", 1064: "DB_SQL_COMPATIBILITY",
    1193: "DB_SQL_COMPATIBILITY", 1235: "DB_SQL_COMPATIBILITY",
    1109: "DB_METADATA_QUERY_UNAVAILABLE", 1146: "DB_METADATA_QUERY_UNAVAILABLE",
    1205: "DB_BUSY_RETRY_READ", 1213: "DB_BUSY_RETRY_READ",
}


def _safe_failure(error, stage):
    if isinstance(error, DiagnosticRequired):
        return error
    # Never stringify an exception: SQLAlchemy errors contain URLs, SQL and
    # parameter values; driver messages can include usernames/hosts/passwords.
    original = getattr(error, "orig", error)
    if isinstance(original, PermissionError):
        category = "CONFIG_FILE_UNREADABLE" if stage == "CONFIG" else "DB_PERMISSION_DENIED"
        return DiagnosticRequired(category, stage)
    if isinstance(original, TimeoutError):
        return DiagnosticRequired("DB_CONNECTION_TIMEOUT", stage)
    if isinstance(original, OSError):
        category = "CONFIG_FILE_UNREADABLE" if stage == "CONFIG" else "DB_NETWORK_UNAVAILABLE"
        return DiagnosticRequired(category, stage)
    args = getattr(original, "args", ())
    code = args[0] if args and type(args[0]) is int and 0 < args[0] < 65536 else None
    if code is not None:
        return DiagnosticRequired(ERROR_CODES.get(code, "DB_DRIVER_ERROR"), stage, driver_code=code)
    if isinstance(error, PermissionError):
        category = "CONFIG_FILE_UNREADABLE" if stage == "CONFIG" else "DB_PERMISSION_DENIED"
    elif isinstance(error, ImportError):
        category = "DEPENDENCY_UNAVAILABLE"
    elif isinstance(error, TimeoutError):
        category = "DB_CONNECTION_TIMEOUT"
    elif isinstance(error, (KeyError, TypeError)):
        category = "METADATA_FORMAT_UNEXPECTED"
    elif isinstance(error, (ValueError, RuntimeError)) and stage in ("CONFIG", "ENGINE"):
        category = "CONFIG_INVALID"
    else:
        category = "UNEXPECTED_ERROR"
    return DiagnosticRequired(category, stage)


def _configuration():
    # Match Flask startup: resolve the repo .env without overriding already
    # exported cPanel settings. No values are printed and no file is changed.
    config.load_settings()
    for name in ("DB_NAME", "DB_USER", "DB_PASSWORD"):
        try:
            config.required(name)
        except RuntimeError:
            raise DiagnosticRequired("CONFIG_MISSING_OR_PLACEHOLDER", "CONFIG", field=name) from None
    if os.getenv("DB_PROVIDER", "mysql").lower() != "mysql":
        raise DiagnosticRequired("CONFIG_PROVIDER_UNSUPPORTED", "CONFIG", field="DB_PROVIDER")
    if os.getenv("DB_TIMEZONE", "+00:00") not in ("+00:00", "+05:30"):
        raise DiagnosticRequired("CONFIG_TIMEZONE_UNSUPPORTED", "CONFIG", field="DB_TIMEZONE")
    try:
        port = int(os.getenv("DB_PORT", "3306"))
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise DiagnosticRequired("CONFIG_INVALID", "CONFIG", field="DB_PORT") from None


def check(required_columns=None, required_indexes=None):
    required_columns = REQUIRED if required_columns is None else required_columns
    required_indexes = REQUIRED_INDEX if required_indexes is None else required_indexes
    stage = "CONFIG"
    try:
        _configuration()
        print("CHECK configuration OK (values hidden)")
        stage = "ENGINE"
        engine = get_engine()
        stage = "CONNECT"
        with engine.connect() as db:
            stage = "PROBE"
            if db.execute(text("SELECT 1")).scalar_one() != 1:
                raise DiagnosticRequired("DB_PROBE_UNEXPECTED", stage)
            print("CHECK connection OK")
            stage = "DATABASE_CONTEXT"
            if not db.execute(text("SELECT DATABASE()")).scalar_one():
                raise DiagnosticRequired("DB_DATABASE_UNAVAILABLE", stage)
            print("CHECK database_context OK (name hidden)")
            stage = "SERVER_INFO"
            version = db.execute(text("SELECT VERSION()")).scalar_one()
            family = "MariaDB" if isinstance(version, str) and "mariadb" in version.lower() else "MySQL-compatible"
            # Only a numeric version prefix, never an arbitrary server banner.
            match = re.match(r"(?:5\.5\.5-)?([0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?)", version or "")
            print("CHECK server family=" + family + " version=" + (match.group(1) if match else "unreported"))
            stage = "COLUMNS"
            found = {}
            for row in db.execute(text("""
                SELECT TABLE_NAME AS table_name, COLUMN_NAME AS column_name
                FROM information_schema.columns
                WHERE TABLE_SCHEMA=DATABASE()
            """)).mappings():
                table, column = row["table_name"], row["column_name"]
                if not isinstance(table, str) or not isinstance(column, str):
                    raise DiagnosticRequired("METADATA_FORMAT_UNEXPECTED", stage)
                found.setdefault(table, set()).add(column)
            stage = "INDEXES"
            indices = {
                (row["table_name"], row["index_name"])
                for row in db.execute(text("""
                    SELECT DISTINCT TABLE_NAME AS table_name, INDEX_NAME AS index_name
                    FROM information_schema.statistics
                    WHERE TABLE_SCHEMA=DATABASE()
                """)).mappings()
            }
            stage = "TIMEZONE"
            timezone = db.execute(text("SELECT @@session.time_zone AS session_timezone")).scalar_one()
            timezone = timezone if timezone in ("+00:00", "+05:30", "SYSTEM", "UTC") else "OTHER"
        if not set(found).intersection(required_columns):
            raise DiagnosticRequired("METADATA_VISIBILITY_UNVERIFIED", "COLUMNS")
        # Report gaps only after ALL read-only queries complete. Metadata may be
        # privilege-filtered: an absent row alone is not proof a table is absent.
        for table, fields in required_columns.items():
            missing = sorted(fields - found.get(table, set()))
            print(f"{table}: {'NOT_VISIBLE_OR_ABSENT '+','.join(missing) if missing else 'OK'}")
        missing_indexes = sorted(required_indexes - indices)
        for table, index in missing_indexes:
            print(f"NOT_VISIBLE_OR_ABSENT INDEX {table}.{index}")
        print("DB session timezone: " + timezone)
        return not missing_indexes and all(
            fields <= found.get(table, set()) for table, fields in required_columns.items())
    except Exception as error:
        raise _safe_failure(error, stage) from None


def main():
    print("KALLAH PHASE0 READINESS - READ-ONLY; NO CREDENTIALS OR RECORDS")
    try:
        ok = check()
    except DiagnosticRequired as error:
        details = f"category={error.category} stage={error.stage}"
        if error.driver_code is not None:
            details += f" driver_code={error.driver_code}"
        if error.field is not None:
            details += f" field={error.field}"
        print("SCHEMA_CHECK_UNAVAILABLE " + details, file=sys.stderr)
        print("FAILED / DIAGNOSTIC_REQUIRED - schema is UNKNOWN; do not infer missing tables.", file=sys.stderr)
        print("Review existing configuration, connectivity and read permissions privately; share only this safe output.", file=sys.stderr)
        return 2
    print("SCHEMA_METADATA_READY" if ok else "SCHEMA_GAPS_DETECTED (absent or not visible; review privileges/schema)")
    print("No DDL executed. Metadata presence does not verify backup, recovery, staging or production acceptance.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
