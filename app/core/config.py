"""Minimal environment configuration, lazy DB/R2 access and safe defaults."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[2]


def load_settings() -> dict:
    load_dotenv(dotenv_path=_ROOT / ".env", override=False)
    # Secrets are NEVER returned by an HTTP endpoint or printed in logs.
    return {
        "MAX_CONTENT_LENGTH": 2 * 1024 * 1024,
        # Production remains production. The pilot is exact-scope, default OFF.
        "KALLAH_PHASE01_PILOT_ENABLED": os.getenv("KALLAH_PHASE01_PILOT_ENABLED", "false").lower() == "true",
        "KALLAH_PHASE01_PILOT_POLICY_FILE": os.getenv("KALLAH_PHASE01_PILOT_POLICY_FILE", ""),
        "KALLAH_PHASE01_PILOT_POLICY_SHA256": os.getenv("KALLAH_PHASE01_PILOT_POLICY_SHA256", ""),
        "JSON_SORT_KEYS": False,
        "APP_ENV": os.getenv("APP_ENV", "production"),
        "TESTING": False,
        "PLATFORM_ADMIN_ENABLED": os.getenv("KALLAH_PLATFORM_ADMIN_ENABLED", "false").lower() == "true",
        # Normal feature flags cannot authorize production; a scoped pilot policy is required.
        # Staging also requires a separate schema preflight and authorized sessions.
        "KALLAH_SYNC_PHASE0_ENABLED": os.getenv("KALLAH_SYNC_PHASE0_ENABLED", "false").lower() == "true",
        "KALLAH_PHASE1_INVENTORY_READ_ENABLED": os.getenv(
            "KALLAH_PHASE1_INVENTORY_READ_ENABLED", "false").lower() == "true",
        # Production hard-lock is also enforced by inventory.stock.policy_actor.
        "KALLAH_PHASE1_STOCK_ENABLED": os.getenv("KALLAH_PHASE1_STOCK_ENABLED", "false").lower() == "true",
        "KALLAH_STOCK_ADJUSTMENT_POLICY": {
            "approved": True, "roles": ["owner"], "plans": ["diamond"],
            "conflict": "reject_stale", "allow_negative": False,
        },
        "KALLAH_PHASE1_SUPPLIER_ENABLED": os.getenv("KALLAH_PHASE1_SUPPLIER_ENABLED", "false").lower() == "true",
        "KALLAH_PHASE1_QA_ENABLED": os.getenv("KALLAH_PHASE1_QA_ENABLED", "false").lower() == "true",
        "ADMIN_CODE_SECRET": os.getenv("KALLAH_ADMIN_CODE_SECRET_HEX", ""),
        "ADMIN_ALLOWED_ORIGINS": _admin_origins(),
    }


def required(name: str) -> str:
    """Fail before connecting if a required provider value is still a placeholder."""
    value = os.getenv(name, "").strip()
    if (not value or value.lower().startswith("replace_") or
            value.startswith("YOUR_") or "YOUR_ACCOUNT_ID" in value):
        raise RuntimeError(f"Missing configuration value: {name}")
    if value == "replace-with-a-strong-random-secret":
        raise RuntimeError(f"Missing configuration value: {name}")
    if name == "APP_SECRET_KEY" and len(value) < 32:
        raise RuntimeError("APP_SECRET_KEY must contain at least 32 characters")
    return value


def _admin_origins():
    origins = {'https://admin.kallah.in'}
    if os.getenv('APP_ENV', 'production') != 'development':
        return origins
    for value in os.getenv('KALLAH_ADMIN_DEV_ORIGINS', '').split(','):
        value = value.strip()
        try:
            parsed = urlsplit(value)
            valid = (parsed.hostname in ('localhost', '127.0.0.1')
                     and parsed.scheme in ('http', 'https') and parsed.port
                     and not parsed.username and not parsed.password
                     and not parsed.path and not parsed.query and not parsed.fragment)
        except ValueError:
            valid = False
        if valid:
            origins.add(value)
    return origins
