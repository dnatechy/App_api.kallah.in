"""Lazy SQLAlchemy/MySQL access. No DDL, migrations or queries on app import."""
from __future__ import annotations

import os
import ssl
from contextlib import contextmanager
from functools import lru_cache

from flask import has_request_context, request
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL

from app.core.config import is_local_dev, local_db_host, local_db_tls_required, required

_ALLOWED_ENVS = ("dev", "tst", "prd")


def current_db_env() -> str:
    """Resolve active DB sector (dev / tst / prd) from X-Kallah-Env header or default."""
    pinned = os.getenv("KALLAH_DEPLOY_ENV")
    if pinned:
        if pinned not in _ALLOWED_ENVS:
            raise RuntimeError("Invalid hosting sector")
        return pinned
    default_env = os.getenv("DB_DEFAULT_ENV", "dev").strip().lower()
    if default_env not in _ALLOWED_ENVS:
        default_env = "dev"
    if has_request_context():
        raw = (request.headers.get("X-Kallah-Env") or "").strip().lower()
        if raw in _ALLOWED_ENVS:
            return raw
    return default_env


def _resolve_db_name(env: str) -> str:
    pinned = os.getenv("KALLAH_DEPLOY_ENV")
    if pinned:
        if env != pinned:
            raise RuntimeError("Cross-environment database access denied")
        return required("DB_NAME")
    if env == "dev":
        return (os.getenv("DB_NAME_DEV") or "").strip() or required("DB_NAME")
    if env == "tst":
        return (os.getenv("DB_NAME_TST") or "").strip() or "dnatechy_kallah_tst"
    if env == "prd":
        return (os.getenv("DB_NAME_PRD") or "").strip() or "dnatechy_kallah_prd"
    return required("DB_NAME")


@lru_cache(maxsize=4)
def _get_engine_for_db(db_name: str):
    if os.getenv("DB_PROVIDER", "mysql").lower() != "mysql":
        raise RuntimeError("Only MySQL is implemented; provider switch needs implementation.")
    tz = os.getenv("DB_TIMEZONE", "+00:00")
    if tz not in ("+00:00", "+05:30"):
        raise RuntimeError("DB_TIMEZONE must be an approved offset.")

    url = URL.create(
        "mysql+pymysql",
        username=required("DB_USER"),
        password=required("DB_PASSWORD"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=db_name,
        query={"charset": os.getenv("DB_CHARSET", "utf8mb4")},
    )
    connect_args = {"connect_timeout": 5, "read_timeout": 10, "write_timeout": 10}
    # LOCAL DEV uses verified TLS by default over a LAN. The existing
    # hosted database path remains unchanged; a local-only opt-in may allow
    # non-TLS traffic on a trusted private network.
    local_ca = os.getenv("KALLAH_LOCAL_DEV_DB_CA")
    require_local_tls = local_db_tls_required()
    if is_local_dev():
        local_db_host(url.host)
        if os.getenv("KALLAH_DEPLOY_ENV") != "dev" or db_name != "dnatechy_kallah":
            raise RuntimeError("Local debug database must be DEV")
    if local_ca or require_local_tls:
        if os.getenv("KALLAH_DEPLOY_ENV") != "dev" or db_name != "dnatechy_kallah":
            raise RuntimeError("Local debug database must be DEV")
        connect_args["ssl"] = ssl.create_default_context(cafile=local_ca or None)
    engine = create_engine(
        url,
        pool_size=int(os.getenv("DB_POOL_SIZE", "2")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "1")),
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=5,
        connect_args=connect_args,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def configure_session(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            if require_local_tls:
                cursor.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                row = cursor.fetchone()
                if not row or not row[1]:
                    raise RuntimeError("Local DEV MariaDB TLS is required but not active")
            cursor.execute("SET time_zone = %s", (tz,))
        finally:
            cursor.close()

    return engine


def get_engine():
    """Return the cached SQLAlchemy engine for the request's X-Kallah-Env (dev/tst/prd)."""
    return _get_engine_for_db(_resolve_db_name(current_db_env()))


@contextmanager
def transaction():
    """Use a shared transaction for all writes in one business operation."""
    with get_engine().begin() as connection:
        yield connection


def check_database() -> bool:
    """Read-only probe; never disclose SQL credentials to API consumers."""
    with get_engine().connect() as connection:
        return connection.execute(text("SELECT 1")).scalar_one() == 1
