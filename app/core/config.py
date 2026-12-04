"""Minimal environment configuration, lazy DB/R2 access and safe defaults."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, load_dotenv

_ROOT = Path(__file__).resolve().parents[2]


_HOSTED_MAP = {
    "dev": ("dnatechy_kallah", "kallah-dev"),
    "tst": ("dnatechy_kallah_tst", "kallah-tst"),
    "prd": ("dnatechy_kallah_prd", "kallah"),
}
_SCOPED_REQUIRED = ['DB_NAME','DB_USER','DB_PASSWORD','R2_BUCKET','R2_ACCESS_KEY_ID','R2_SECRET_ACCESS_KEY','APP_SECRET_KEY','KALLAH_SQLITE_KEK_HEX','KALLAH_LEASE_PRIVATE_KEY_HEX','KALLAH_LICENSE_KEY_KEK_HEX']
_SCOPED_OPTIONAL = {
    "R2_PUBLIC_BASE_URL": "",
    "KALLAH_PLATFORM_ADMIN_ENABLED": "false",
    "KALLAH_ADMIN_CODE_SECRET_HEX": "",
}
_SHARED_DEFAULTS = {
    "DB_PROVIDER": "mysql", "DB_HOST": "localhost", "DB_PORT": "3306",
    "DB_CHARSET": "utf8mb4", "DB_TIMEZONE": "+00:00", "DB_POOL_SIZE": "2",
    "DB_MAX_OVERFLOW": "1", "R2_REGION": "auto", "R2_PRESIGNED_URL_TTL_SECONDS": "300",
    "R2_ENDPOINT_URL": "", "R2_ACCOUNT_ID": "",
}


def _hosted_sector(root: Path) -> str | None:
    # Passenger mounts independently from the approved physical checkout roots.
    if root.parent.name == "api.kallah.in" and root.name in _HOSTED_MAP:
        return root.name
    return None


def _load_hosted_settings(root: Path, sector: str) -> None:
    """Load only selected credentials; no fallback to the legacy live keys."""
    path = root.parent / ".env"
    if not path.is_file():
        raise RuntimeError("Missing private hosting configuration")
    values = dotenv_values(path, interpolate=False)
    suffix = sector.upper()
    selected = {}
    for key in _SCOPED_REQUIRED:
        value = (values.get(f"{key}_{suffix}") or "").strip()
        if not value or value.lower().startswith(("replace_", "replace-", "your_")):
            raise RuntimeError(f"Missing isolated configuration: {key}_{suffix}")
        selected[key] = value
    if (selected["DB_NAME"], selected["R2_BUCKET"]) != _HOSTED_MAP[sector]:
        raise RuntimeError("Isolated database or bucket mapping does not match hosting sector")
    for key in ("KALLAH_SQLITE_KEK_HEX", "KALLAH_LEASE_PRIVATE_KEY_HEX",
                "KALLAH_LICENSE_KEY_KEK_HEX"):
        try:
            valid = len(bytes.fromhex(selected[key])) == 32
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(f"Invalid isolated configuration: {key}_{suffix}")
    if len(selected["APP_SECRET_KEY"]) < 32:
        raise RuntimeError("Isolated application secret is too short")
    for key, default in _SCOPED_OPTIONAL.items():
        selected[key] = (values.get(f"{key}_{suffix}") or default).strip()
    if selected["KALLAH_PLATFORM_ADMIN_ENABLED"].lower() == "true":
        try:
            valid = len(bytes.fromhex(selected["KALLAH_ADMIN_CODE_SECRET_HEX"])) == 32
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError("Missing isolated Admin secret")
    for key, default in _SHARED_DEFAULTS.items():
        selected[key] = (values.get(key) or default).strip()
    if not selected["R2_ENDPOINT_URL"].startswith("https://"):
        raise RuntimeError("Missing isolated R2 HTTPS endpoint")
    # Refuse duplicate credentials across configured sectors. The owner must
    # additionally grant each DB user and R2 token only its own resource.
    for other in _HOSTED_MAP:
        if other == sector:
            continue
        for key in ("DB_USER", "R2_ACCESS_KEY_ID", "APP_SECRET_KEY",
                    "KALLAH_SQLITE_KEK_HEX", "KALLAH_LEASE_PRIVATE_KEY_HEX",
                    "KALLAH_LICENSE_KEY_KEK_HEX"):
            candidate = (values.get(f"{key}_{other.upper()}") or "").strip()
            if candidate and candidate == selected[key]:
                raise RuntimeError(f"Shared isolated credential is not allowed: {key}")
    previous = os.environ.get("KALLAH_DEPLOY_ENV")
    if previous and previous != sector:
        raise RuntimeError("Cannot mix hosting sectors in one process")
    # Preserve production-grade policy for all three environments; do not
    # import legacy pilot or test switches from the parent configuration.
    selected.update({"APP_ENV": "production", "APP_DEBUG": "false",
                     "DB_DEFAULT_ENV": sector, "KALLAH_DEPLOY_ENV": sector})
    os.environ.update(selected)


def load_settings() -> dict:
    sector = _hosted_sector(_ROOT)
    if sector:
        _load_hosted_settings(_ROOT, sector)
    else:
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
