"""Minimal environment configuration, lazy DB/R2 access and safe defaults."""
from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, load_dotenv

_ROOT = Path(__file__).resolve().parents[2]


_HOSTED_MAP = {
    "dev": ("dnatechy_kallah", "kallah-dev"),
    "tst": ("dnatechy_kallah_tst", "kallah-tst"),
    "prd": ("dnatechy_kallah_prd", "kallah"),
}
_LICENSE_PREFIXES = {"dev": "LD", "tst": "LT", "prd": "LP"}
_SCOPED_REQUIRED = (
    "DB_NAME",
    "DB_USER",
    "DB_PASSWORD",
    "R2_BUCKET",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "APP_SECRET_KEY",
    "KALLAH_SQLITE_KEK_HEX",
    "KALLAH_LEASE_PRIVATE_KEY_HEX",
    "KALLAH_LICENSE_KEY_KEK_HEX",
)
_SCOPED_OPTIONAL = {
    "R2_PUBLIC_BASE_URL": "",
    "KALLAH_PLATFORM_ADMIN_ENABLED": "false",
    "KALLAH_ADMIN_CODE_SECRET_HEX": "",
}
_CHECK_SETTINGS = ("CHECK_USERNAME", "CHECK_PASSWORD_HASH", "CHECK_SESSION_SECRET")
_SHARED_DEFAULTS = {
    "DB_PROVIDER": "mysql", "DB_HOST": "localhost", "DB_PORT": "3306",
    "DB_CHARSET": "utf8mb4", "DB_TIMEZONE": "+00:00", "DB_POOL_SIZE": "2",
    "DB_MAX_OVERFLOW": "1", "R2_REGION": "auto", "R2_PRESIGNED_URL_TTL_SECONDS": "300",
    "R2_ENDPOINT_URL": "", "R2_ACCOUNT_ID": "",
}


# Process-private configuration, set only by the Windows local launcher.
# It cannot be activated by a request header or .env flag on hosting.
_LOCAL_DEV_SETTINGS: dict | None = None
_LOCAL_DEV_IDENTITY = "https://local-dev.kallah.invalid/dev"


def local_db_host(value: str) -> str:
    """Only IPv4 loopback or RFC1918 LAN addresses; no DNS/public fallback."""
    try:
        address = ipaddress.IPv4Address((value or "").strip())
    except (ValueError, AttributeError) as exc:
        raise RuntimeError("Local DEV database requires 127.0.0.1 or a private LAN IPv4") from exc
    networks = tuple(ipaddress.IPv4Network(n) for n in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"
    ))
    if address != ipaddress.IPv4Address("127.0.0.1") and not any(address in n for n in networks):
        raise RuntimeError("Local DEV database requires 127.0.0.1 or a private LAN IPv4")
    if address != ipaddress.IPv4Address("127.0.0.1") and address.packed[-1] in (0, 255):
        raise RuntimeError("Local DEV database requires a specific LAN host IPv4")
    return str(address)


def configure_local_dev(values: dict) -> None:
    global _LOCAL_DEV_SETTINGS
    if os.name != "nt" or _hosted_sector(_ROOT) != "dev":
        raise RuntimeError("Local DEV launcher requires Windows DEV checkout")
    if os.environ.get("KALLAH_DEPLOY_ENV") not in (None, "", "dev"):
        raise RuntimeError("Different sector already loaded")
    host = local_db_host(values.get("KALLAH_LOCAL_DB_HOST"))
    allow_plaintext = (values.get("KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN") or "false").strip().lower()
    if allow_plaintext not in ("true", "false"):
        raise RuntimeError("Invalid local DB plaintext opt-in; use true or false")
    ca = (values.get("KALLAH_LOCAL_DB_SSL_CA") or "").strip()
    if ca and allow_plaintext == "true":
        raise RuntimeError("Local DEV DB CA and plaintext opt-in cannot be combined")
    if ca:
        path = Path(ca).expanduser()
        if not path.is_absolute():
            path = _ROOT.parent / path
        if not path.is_file():
            raise RuntimeError("Missing local DB SSL CA file")
        ca = str(path)
    tls_required = bool(ca) or (host != "127.0.0.1" and allow_plaintext != "true")
    selected = {}
    for key in _SCOPED_REQUIRED:
        # Owner-approved: share hosted DEV R2, but never its database or
        # activation/lease/session secrets. Ignore obsolete LOCAL R2 keys.
        source = f"{key}_DEV" if key.startswith("R2_") else "KALLAH_LOCAL_" + key
        value = (values.get(source) or "").strip()
        if not value or value.lower().startswith(("replace_", "replace-", "your_")):
            raise RuntimeError("Missing " + source)
        selected[key] = value
    if selected["DB_NAME"] != "dnatechy_kallah" or selected["R2_BUCKET"] != "kallah-dev":
        raise RuntimeError("Local DEV requires local MariaDB and existing kallah-dev bucket")
    for key in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        for suffix in ("_TST", "_PRD"):
            if selected[key] == (values.get(key + suffix) or "").strip():
                raise RuntimeError("DEV R2 credentials must not be shared with TST or PRD")
    if selected["DB_USER"].lower() == "root":
        raise RuntimeError("Use a dedicated local database user, not root")
    selected["KALLAH_PLATFORM_ADMIN_ENABLED"] = "true"
    selected["KALLAH_ADMIN_CODE_SECRET_HEX"] = (values.get("KALLAH_LOCAL_KALLAH_ADMIN_CODE_SECRET_HEX") or "").strip()
    keys = ("KALLAH_SQLITE_KEK_HEX", "KALLAH_LEASE_PRIVATE_KEY_HEX",
            "KALLAH_LICENSE_KEY_KEK_HEX", "KALLAH_ADMIN_CODE_SECRET_HEX")
    for key in keys:
        try:
            valid = len(bytes.fromhex(selected[key])) == 32
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError("Invalid KALLAH_LOCAL_" + key)
    if len(selected["APP_SECRET_KEY"]) < 32:
        raise RuntimeError("Local application secret is too short")
    for key in (*keys, "APP_SECRET_KEY"):
        for suffix in ("", "_DEV", "_TST", "_PRD"):
            if selected[key] == values.get(key + suffix):
                raise RuntimeError("Local credentials must differ from hosted credentials")
    if len({selected[key] for key in keys}) != len(keys):
        raise RuntimeError("Local cryptographic secrets must differ")
    for key, default in _SHARED_DEFAULTS.items():
        selected[key] = default
    selected["DB_HOST"] = host
    selected["DB_PORT"] = (values.get("KALLAH_LOCAL_DB_PORT") or "3306").strip()
    if not selected["DB_PORT"].isdigit() or not 1 <= int(selected["DB_PORT"]) <= 65535:
        raise RuntimeError("Invalid local DB port")
    for key in ("R2_REGION", "R2_PRESIGNED_URL_TTL_SECONDS", "R2_ACCOUNT_ID"):
        selected[key] = (values.get(key) or _SHARED_DEFAULTS[key]).strip()
    endpoint = urlsplit((values.get("R2_ENDPOINT_URL") or "").strip())
    if (endpoint.scheme != "https" or not endpoint.hostname
            or not endpoint.hostname.endswith(".r2.cloudflarestorage.com")
            or endpoint.username or endpoint.password or endpoint.query
            or endpoint.fragment or endpoint.path not in ("", "/")):
        raise RuntimeError("Invalid local R2 endpoint")
    selected["R2_ENDPOINT_URL"] = endpoint.geturl()
    selected.update({
        "R2_PUBLIC_BASE_URL": "", "APP_ENV": "production", "APP_DEBUG": "false",
        "DB_DEFAULT_ENV": "dev", "KALLAH_DEPLOY_ENV": "dev",
        "KALLAH_DEVICE_TEST_ENABLED": "true",
        "KALLAH_PHASE01_PILOT_ENABLED": "false",
        "KALLAH_PHASE01_PILOT_POLICY_FILE": "",
        "KALLAH_PHASE01_PILOT_POLICY_SHA256": "",
        "KALLAH_SYNC_PHASE0_ENABLED": "false",
        "KALLAH_PHASE1_INVENTORY_READ_ENABLED": "false",
        "KALLAH_PHASE1_STOCK_ENABLED": "false",
        "KALLAH_PHASE1_SUPPLIER_ENABLED": "false",
        "KALLAH_PHASE1_QA_ENABLED": "false",
        "KALLAH_LOCAL_DEV_DB_CA": ca,
        "KALLAH_LOCAL_DB_TLS_REQUIRED": "true" if tls_required else "false",
        **{key: "" for key in _CHECK_SETTINGS},
    })
    _LOCAL_DEV_SETTINGS = selected


def is_local_dev() -> bool:
    """Process-private marker; never derived from headers or .env."""
    return _LOCAL_DEV_SETTINGS is not None


def local_db_tls_required() -> bool:
    return bool(_LOCAL_DEV_SETTINGS and
                _LOCAL_DEV_SETTINGS.get("KALLAH_LOCAL_DB_TLS_REQUIRED") == "true")


def _hosted_sector(root: Path) -> str | None:
    # Passenger mounts independently from the approved physical checkout roots.
    if root.parent.name == "api.kallah.in" and root.name in _HOSTED_MAP:
        return root.name
    return None


def _load_hosted_settings(root: Path, sector: str) -> None:
    """Load only this checkout's credentials from the single private parent .env."""
    if sector not in _HOSTED_MAP:
        raise RuntimeError("Unknown hosting sector")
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

    database_name, bucket = _HOSTED_MAP[sector]
    # Keep legacy DB_NAME_DEV/TST intact when the live root still uses them.
    override = (values.get(f"DB_NAME_ISOLATED_{suffix}") or "").strip()
    if override and sector != "prd":
        if not re.fullmatch(r"dnatechy_[A-Za-z0-9_]{1,55}", override):
            raise RuntimeError(f"Invalid isolated configuration: DB_NAME_ISOLATED_{suffix}")
        database_name = override
        selected["DB_NAME"] = override
        for other, (other_default, _) in _HOSTED_MAP.items():
            if other == sector:
                continue
            other_suffix = other.upper()
            other_override = (
                (values.get(f"DB_NAME_ISOLATED_{other_suffix}") or "").strip()
                if other != "prd" else ""
            )
            if database_name in {other_override or other_default, other_default}:
                raise RuntimeError("Isolated database is assigned to another environment")
    if selected["DB_NAME"] != database_name or selected["R2_BUCKET"] != bucket:
        raise RuntimeError("Isolated database or bucket mapping does not match hosting sector")

    if sector != "prd":
        active = (values.get("DB_DEFAULT_ENV") or "dev").strip().lower()
        if active not in _HOSTED_MAP:
            active = "dev"
        legacy_default = values.get("DB_NAME") if active == "dev" else _HOSTED_MAP[active][0]
        live_name = (values.get(f"DB_NAME_{active.upper()}") or "").strip()
        live_name = live_name or (legacy_default or "").strip()
        if not live_name or "$" in live_name:
            raise RuntimeError("Could not determine the legacy root database from the shared .env")
        if database_name.casefold() == live_name.casefold():
            # Owner confirmed the existing default database and unscoped
            # security keys belong to DEV. Only that exact legacy binding may
            # coexist with /dev. Other overlaps remain forbidden.
            if sector != "dev" or active != "dev" or override:
                raise RuntimeError(f"Isolated database overlaps the legacy root default: DB_NAME_ISOLATED_{suffix}")
            for key in ("APP_SECRET_KEY", "KALLAH_SQLITE_KEK_HEX",
                        "KALLAH_LEASE_PRIVATE_KEY_HEX", "KALLAH_LICENSE_KEY_KEK_HEX"):
                if selected[key] != (values.get(key) or "").strip():
                    raise RuntimeError(f"DEV legacy key mismatch: {key}")

    for key in (
        "KALLAH_SQLITE_KEK_HEX",
        "KALLAH_LEASE_PRIVATE_KEY_HEX",
        "KALLAH_LICENSE_KEY_KEK_HEX",
    ):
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

    if selected["KALLAH_PLATFORM_ADMIN_ENABLED"].lower() not in ("true", "false"):
        raise RuntimeError(f"KALLAH_PLATFORM_ADMIN_ENABLED_{suffix} must be true or false")

    if selected["KALLAH_PLATFORM_ADMIN_ENABLED"].lower() == "true":
        try:
            valid = len(bytes.fromhex(selected["KALLAH_ADMIN_CODE_SECRET_HEX"])) == 32
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError("Missing or invalid isolated Admin secret")

    # Legacy name: this switch gates REAL activation, login, refresh and
    # authenticated sync. Preserve the owner's existing explicit enable/disable
    # setting in every sector; it does not bypass credential validation.
    device_test = (values.get("KALLAH_DEVICE_TEST_ENABLED") or "false").strip().lower()
    if device_test not in ("true", "false"):
        raise RuntimeError("KALLAH_DEVICE_TEST_ENABLED must be true or false")
    selected["KALLAH_DEVICE_TEST_ENABLED"] = device_test

    for key, default in _SHARED_DEFAULTS.items():
        selected[key] = (values.get(key) or default).strip()

    if selected["DB_PROVIDER"].lower() != "mysql":
        raise RuntimeError("Only the configured MySQL database provider is supported")
    if not selected["DB_HOST"]:
        raise RuntimeError("DB_HOST is required")
    try:
        db_port = int(selected["DB_PORT"])
        pool_size = int(selected["DB_POOL_SIZE"])
        max_overflow = int(selected["DB_MAX_OVERFLOW"])
    except ValueError as exc:
        raise RuntimeError("DB_PORT, DB_POOL_SIZE and DB_MAX_OVERFLOW must be integers") from exc
    if not 1 <= db_port <= 65535 or pool_size < 1 or max_overflow < 0:
        raise RuntimeError("Invalid database port or connection-pool limits")

    endpoint = urlsplit(selected["R2_ENDPOINT_URL"])
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
        or endpoint.path not in ("", "/")
    ):
        raise RuntimeError("R2_ENDPOINT_URL must be a valid HTTPS R2 endpoint")

    public_url = selected["R2_PUBLIC_BASE_URL"]
    if public_url:
        parsed_public_url = urlsplit(public_url)
        if parsed_public_url.scheme != "https" or not parsed_public_url.hostname:
            raise RuntimeError("R2_PUBLIC_BASE_URL must be HTTPS")

    # Owner-approved temporary shared MySQL account across all three sectors.
    # DB selection is still pinned; distinct DB grants require separate users.
    # Only R2 and cryptographic credentials must be unique across sectors.
    unique_credentials = (
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "APP_SECRET_KEY",
        "KALLAH_SQLITE_KEK_HEX",
        "KALLAH_LEASE_PRIVATE_KEY_HEX",
        "KALLAH_LICENSE_KEY_KEK_HEX",
        "KALLAH_ADMIN_CODE_SECRET_HEX",
    )
    for other in _HOSTED_MAP:
        if other == sector:
            continue
        other_suffix = other.upper()
        for key in unique_credentials:
            candidate = (values.get(f"{key}_{other_suffix}") or "").strip()
            if candidate and candidate == selected.get(key, ""):
                raise RuntimeError(f"Shared isolated credential is not allowed: {key}")

    previous = os.environ.get("KALLAH_DEPLOY_ENV")
    if previous and previous != sector:
        raise RuntimeError("Cannot mix hosting sectors in one process")

    # Keep all hosted environments production-hardened. Feature pilots stay OFF
    # until separately approved and explicitly configured in a later phase.
    selected.update({
        "APP_ENV": "production",
        "APP_DEBUG": "false",
        "DB_DEFAULT_ENV": sector,
        "KALLAH_DEPLOY_ENV": sector,
        "KALLAH_PHASE01_PILOT_ENABLED": "false",
        "KALLAH_PHASE01_PILOT_POLICY_FILE": "",
        "KALLAH_PHASE01_PILOT_POLICY_SHA256": "",
        "KALLAH_SYNC_PHASE0_ENABLED": "false",
        "KALLAH_PHASE1_INVENTORY_READ_ENABLED": "false",
        "KALLAH_PHASE1_STOCK_ENABLED": "false",
        "KALLAH_PHASE1_SUPPLIER_ENABLED": "false",
        "KALLAH_PHASE1_QA_ENABLED": "false",
    })
    for key in _CHECK_SETTINGS:
        selected[key] = (values.get(key) or "").strip()
    os.environ.update(selected)

def license_key_prefix() -> str:
    """Issue marked keys on pinned mounts and preserve legacy LC issuance elsewhere."""
    return _LICENSE_PREFIXES.get(os.getenv("KALLAH_DEPLOY_ENV"), "LC")


def license_key_environment(key: str) -> str | None:
    prefix = key.strip().upper().partition("-")[0]
    return next((env for env, marker in _LICENSE_PREFIXES.items() if marker == prefix), None)


def hosted_environment_identity() -> dict:
    """Public routing identity only for server-pinned API instances."""
    sector = os.getenv("KALLAH_DEPLOY_ENV")
    if sector not in _HOSTED_MAP:
        return {}
    return {"environment": sector, "api_base_url": _LOCAL_DEV_IDENTITY if _LOCAL_DEV_SETTINGS is not None else f"https://api.kallah.in/{sector}"}


def load_settings() -> dict:
    sector = _hosted_sector(_ROOT)
    if _LOCAL_DEV_SETTINGS is not None:
        if sector != "dev":
            raise RuntimeError("Local DEV checkout required")
        os.environ.update(_LOCAL_DEV_SETTINGS)
    elif sector:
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
