"""Private DEV store. Identifiers are constants or server-owned keyword arguments."""

import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pymysql
from itsdangerous import BadData, URLSafeTimedSerializer

CORE = "dnatechy_core_dev."
COM = "dnatechy_commerce_dev."
BOOK = "dnatechy_book_dev."
MILK = "dnatechy_dairy_dev."
SCOPE = "tenant_uid=%s AND branch_uid=%s"


class Problem(Exception):
    def __init__(self, code, status=422):
        self.code, self.status = code, status
        super().__init__(code)


def require(ok, code="INVALID_INPUT", status=422):
    if not ok:
        raise Problem(code, status)


def uid():
    return str(uuid4())


def identifier(value):
    try:
        require(str(UUID(value)) == value, "INVALID_ID")
    except (AttributeError, ValueError, TypeError):
        raise Problem("INVALID_ID") from None
    require(value != "00000000-0000-0000-0000-000000000000", "INVALID_ID")
    return value


def number(value, lo=0, hi=10**9):
    require(
        type(value) in (int, float) and lo <= value <= hi and int(value) == value,
        "INVALID_NUMBER",
    )
    return int(value)


def label(value, size=180):
    require(isinstance(value, str) and 0 < len(value.strip()) <= size)
    return value.strip()


def day(value):
    try:
        d = date.fromisoformat(value)
        require(d.isoformat() == value, "INVALID_DATE")
        return d
    except (ValueError, TypeError):
        raise Problem("INVALID_DATE") from None


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def load_hosted_config():
    """Only a server-owned private file can supply the three Dairy values."""
    require(os.getenv("KALLAH_DEPLOY_ENV") == "dev", "DEV_ONLY", 503)
    path = Path.home() / "private" / "kallah-dairy-dev" / "config.json"
    require(
        not path.is_symlink() and not path.stat().st_mode & 0o077,
        "DEV_NOT_CONFIGURED",
        503,
    )
    config = json.loads(path.read_text(encoding="utf-8"))
    keys = ("DAIRY_DEV_DB_USER", "DAIRY_DEV_DB_PASSWORD", "DAIRY_DEV_SECRET")
    require(
        isinstance(config, dict)
        and all(
            isinstance(config.get(k), str) and config[k] and "\0" not in config[k]
            for k in keys
        )
        and len(config["DAIRY_DEV_SECRET"]) >= 32,
        "DEV_NOT_CONFIGURED",
        503,
    )
    os.environ.update({k: config[k] for k in keys})


def demand_dev():
    require(os.environ.get("KALLAH_DEPLOY_ENV") == "dev", "DEV_ONLY", 503)
    require(len(os.getenv("DAIRY_DEV_SECRET", "")) >= 32, "DEV_NOT_CONFIGURED", 503)


def serializer(purpose):
    demand_dev()
    return URLSafeTimedSerializer(
        os.environ["DAIRY_DEV_SECRET"], salt="dairy-dev-v1-" + purpose
    )


@contextmanager
def transaction():
    demand_dev()
    user, pw = os.getenv("DAIRY_DEV_DB_USER"), os.getenv("DAIRY_DEV_DB_PASSWORD")
    require(user and pw, "DEV_NOT_CONFIGURED", 503)
    conn = pymysql.connect(
        host="127.0.0.1",
        port=int(os.getenv("DAIRY_DEV_DB_PORT", "3306")),
        user=user,
        password=pw,
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=4,
        read_timeout=12,
        write_timeout=10,
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SET SESSION time_zone='+00:00', innodb_lock_wait_timeout=4, "
                "sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION,NO_ZERO_DATE'"
            )
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def one(c, sql, args=()):
    c.execute(sql, args)
    return c.fetchone()


def insert(c, table, scope=None, **row):
    if scope:
        row.update(tenant_uid=scope[0], branch_uid=scope[1])
    c.execute(
        f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join(['%s'] * len(row))})",
        tuple(row.values()),
    )


def authorize(c, header, write=False):
    require(
        header.startswith("Bearer ") and len(header) < 2048, "SIGN_IN_REQUIRED", 401
    )
    try:
        identity = serializer("access").loads(header[7:], max_age=86400)
    except BadData:
        raise Problem("INVALID_OR_EXPIRED_TOKEN", 401) from None
    require(
        isinstance(identity, list) and len(identity) in (6, 7), "SIGN_IN_REQUIRED", 401
    )
    epoch = identity.pop() if len(identity) == 7 else None
    row = one(
        c,
        f"""SELECT d.tenant_uid,d.branch_uid,d.installation_uid,d.principal_uid,
        d.licence_uid,d.settings_json,b.display_name,b.timezone_name,b.sync_generation,b.last_change_seq,
        b.report_schedules FROM {CORE}device_licences d
        JOIN {CORE}branch_memberships m USING (tenant_uid,branch_uid,principal_uid)
        JOIN {CORE}principals p USING (principal_uid)
        JOIN {CORE}branches b USING (tenant_uid,branch_uid)
        JOIN {CORE}tenants t USING (tenant_uid)
        WHERE d.licence_uid=%s AND d.term_no=%s AND d.installation_uid=%s
        AND d.principal_uid=%s AND d.tenant_uid=%s AND d.branch_uid=%s
        AND d.active_flag=1 AND d.app_code='dairy' AND d.starts_at<=UTC_TIMESTAMP(6)
        AND d.expires_at>UTC_TIMESTAMP(6) AND m.role_code='owner'
        AND m.revoked_at IS NULL AND p.disabled_at IS NULL AND b.archived_at IS NULL
        AND t.archived_at IS NULL"""
        + (" FOR UPDATE" if write else ""),
        tuple(identity),
    )
    require(row, "DEVICE_OR_LICENCE_INACTIVE", 403)
    require(
        epoch == json.loads(row.pop("settings_json") or "{}").get("session_epoch"),
        "SIGN_IN_REQUIRED",
        401,
    )
    row["scope"] = row["tenant_uid"], row["branch_uid"]
    return row
