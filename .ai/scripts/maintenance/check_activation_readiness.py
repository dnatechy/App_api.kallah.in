"""Read-only KALLAH activation prerequisite checks.

Run in the hosting virtualenv from the repo root:
    python .ai/scripts/maintenance/run_tool.py check_activation_readiness

NEVER prints secrets, hashes, SQL data, raw database errors or credential values.
Does not issue tokens, sign leases, activate devices or modify the DB.
"""
from __future__ import annotations

import os
import re
import sys

from sqlalchemy import text

from app.core.config import load_settings
from app.core.database import get_engine

TABLES = (
    "org_tenants", "org_plans", "org_users", "org_user_branches",
    "org_licenses", "org_devices", "org_auth_sessions",
    "org_device_sqlite_keys",
)
COLUMNS = {
    "org_devices": ("activation_claimed_at", "installation_instance_id",
                    "activation_request_id", "install_key_digest", "license_id"),
    "org_device_sqlite_keys": ("device_id", "wrapped_key",
                                "key_fingerprint", "tenant_id", "branch_id"),
    "org_auth_sessions": ("session_id", "current_refresh_hash",
                           "refresh_expires_at", "session_expires_at"),
    "org_licenses": ("license_id", "activation_key_digest",
                      "valid_from", "valid_until", "plan_id"),
}


def _configured(name: str, min_length: int = 1) -> bool:
    value = os.getenv(name, "").strip()
    return bool(value and len(value) >= min_length
                and not value.lower().startswith(("replace", "your_")))


def _secret_hex_ready(name: str) -> bool:
    # Never return/log the actual secret.
    value = os.getenv(name, "")
    return re.fullmatch(r"[0-9a-fA-F]{64}", value or "") is not None


def _report(message: str, status: bool) -> bool:
    print(("OK  " if status else "FAIL  ") + message)
    return status


def main() -> int:
    load_settings()
    ok = True
    print("KALLAH ACTIVATION READINESS — READ-ONLY / NO SECRETS")
    print("Python: %d.%d" % sys.version_info[:2])
    ok = _report("Python 3.10+", sys.version_info >= (3, 10)) and ok
    ok = _report("APP_SECRET_KEY configured (length 32+)",
                 _configured("APP_SECRET_KEY", 32)) and ok
    ok = _report("KALLAH_DEVICE_TEST_ENABLED is true",
                 os.getenv("KALLAH_DEVICE_TEST_ENABLED", "").lower() == "true") and ok
    ok = _report("KALLAH_SQLITE_KEK_HEX configured (32 bytes)",
                 _secret_hex_ready("KALLAH_SQLITE_KEK_HEX")) and ok
    ok = _report("KALLAH_LEASE_PRIVATE_KEY_HEX configured (32 bytes)",
                 _secret_hex_ready("KALLAH_LEASE_PRIVATE_KEY_HEX")) and ok
    for name in ("DB_NAME", "DB_USER", "DB_PASSWORD"):
        ok = _report(name + " configured", _configured(name)) and ok

    try:
        import cryptography
        ok = _report("cryptography installed", bool(cryptography)) and ok
    except ImportError:
        ok = _report("cryptography installed", False) and ok

    try:
        with get_engine().connect() as con:
            con.execute(text("SELECT 1")).scalar_one()
            present = {row[0] for row in con.execute(text("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = DATABASE()
            """)).all()}
            columns = {(row[0], row[1]) for row in con.execute(text("""
                SELECT table_name, column_name FROM information_schema.columns
                WHERE table_schema = DATABASE()
            """)).all()}
            ok = _report("MySQL SELECT 1 connectivity", True) and ok
            for table in TABLES:
                ok = _report("Table exists: " + table, table in present) and ok
            for table, column_names in COLUMNS.items():
                for column in column_names:
                    ok = _report("Column exists: " + table + "." + column,
                                 (table, column) in columns) and ok
            replacement_ready = ('org_devices', 'replaces_device_id') in columns
            print('INFO Device replacement schema: ' + (
                'PRESENT' if replacement_ready else
                'NOT PRESENT; existing activation/read supported, replacement blocked'))
    except Exception as exc:
        # Never print raw DB exception text, SQL, credentials or host details.
        ok = _report("MySQL connection/schema inspection (" +
                     type(exc).__name__ + ")", False) and ok

    print("OVERALL: " + ("READY FOR A CONTROLLED TEST" if ok
                        else "NOT READY — FIX FAILED PREREQUISITES"))
    print("A passing check is not a guarantee that seed records or provider")
    print("permissions are valid; it does not attempt a real device claim.")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
