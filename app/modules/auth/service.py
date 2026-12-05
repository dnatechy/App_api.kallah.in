"""Narrow, one-device sign-in test; never authorizes business writes."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import text
from werkzeug.security import check_password_hash

from app.core.config import required
from app.core.database import get_engine
from app.core.errors import ApiError

ACCESS_TTL_SECONDS = 900
REFRESH_INACTIVE_DAYS = 7
SESSION_ABSOLUTE_DAYS = 30

# Current authorization must always be rechecked against server-side tables.
ACTIVE_SESSION_SQL = text("""
SELECT s.session_id,s.user_id,s.device_id,s.tenant_id,s.branch_id,s.created_at,
       s.refresh_expires_at,s.session_expires_at,s.revoked_at,u.email,ub.role_code,
       t.tenant_code,t.branch_code,d.platform AS registered_platform
FROM org_auth_sessions s
JOIN org_users u ON u.user_id=s.user_id AND u.tenant_id=s.tenant_id
JOIN org_devices d ON d.device_id=s.device_id AND d.branch_id=s.branch_id
                  AND d.tenant_id=s.tenant_id
JOIN org_licenses l ON l.license_id=d.license_id AND l.branch_id=s.branch_id
                   AND l.tenant_id=s.tenant_id
JOIN org_tenants t ON t.branch_id=s.branch_id AND t.tenant_id=s.tenant_id
JOIN org_user_branches ub ON ub.user_id=s.user_id AND ub.tenant_id=s.tenant_id
                          AND ub.branch_id=s.branch_id
WHERE s.session_id=:sid AND s.revoked_at IS NULL
  AND s.session_expires_at>UTC_TIMESTAMP()
  AND s.refresh_expires_at>UTC_TIMESTAMP()
  AND u.status='active' AND d.status='active' AND d.revoked_at IS NULL
  AND d.activation_claimed_at IS NOT NULL
  AND l.status='active' AND t.tenant_status='active' AND t.branch_status='active'
  AND (l.valid_from IS NULL OR l.valid_from<=UTC_TIMESTAMP())
  AND (l.valid_until IS NULL OR l.valid_until>UTC_TIMESTAMP())
  AND ub.status='active' AND ub.access_from<=UTC_TIMESTAMP()
  AND (ub.access_until IS NULL OR ub.access_until>UTC_TIMESTAMP())
ORDER BY ub.access_from DESC LIMIT 1
""")

LOGIN_SQL = text("""
SELECT u.user_id,u.password_hash,u.failed_logins,u.locked_until
FROM org_users u
JOIN org_devices d ON d.tenant_id=u.tenant_id
JOIN org_licenses l ON l.license_id=d.license_id
                   AND l.tenant_id=d.tenant_id AND l.branch_id=d.branch_id
JOIN org_tenants t ON t.branch_id=d.branch_id AND t.tenant_id=d.tenant_id
JOIN org_user_branches ub ON ub.user_id=u.user_id AND ub.tenant_id=u.tenant_id
                          AND ub.branch_id=d.branch_id
WHERE d.device_id=:did AND u.email=:email
  AND u.status='active' AND d.status='active' AND d.revoked_at IS NULL
  AND l.status='active' AND t.tenant_status='active' AND t.branch_status='active'
  AND (l.valid_from IS NULL OR l.valid_from<=UTC_TIMESTAMP())
  AND (l.valid_until IS NULL OR l.valid_until>UTC_TIMESTAMP())
  AND ub.status='active' AND ub.access_from<=UTC_TIMESTAMP()
  AND (ub.access_until IS NULL OR ub.access_until>UTC_TIMESTAMP())
ORDER BY ub.access_from DESC LIMIT 1
""")


def test_mode_enabled() -> bool:
    from os import getenv
    return getenv("KALLAH_DEVICE_TEST_ENABLED", "false").strip().lower() == "true"


def require_test_mode() -> None:
    if not test_mode_enabled():
        raise ApiError(503, "DEVICE_TEST_DISABLED", "Device login testing is disabled")


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(required("APP_SECRET_KEY"), salt="kallah-access-v1")


def _token(sid: str) -> str:
    return _serializer().dumps({"sid": sid})


def _refresh(sid: str) -> tuple[str, bytes]:
    value = f"{sid}.{secrets.token_urlsafe(48)}"
    return value, hashlib.sha256(value.encode("utf-8")).digest()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _bad_login() -> ApiError:
    return ApiError(401, "INVALID_CREDENTIALS", "Invalid credentials or inactive device")


def _valid_device_id(value) -> int:
    if type(value) is not int or value <= 0 or value > 9223372036854775807:
        raise ApiError(400, "INVALID_INPUT", "device_id must be a positive integer")
    return value


def authenticate_access_token(token: str):
    """Validate both the signature and live server-side session/authorization."""
    require_test_mode()
    try:
        sid = _serializer().loads(token, max_age=ACCESS_TTL_SECONDS)["sid"]
        sid = str(UUID(sid))
    except (BadSignature, SignatureExpired, KeyError, ValueError, TypeError):
        raise ApiError(401, "INVALID_TOKEN", "Invalid or expired access token")
    with get_engine().connect() as db:
        actor = db.execute(ACTIVE_SESSION_SQL, {"sid": sid}).mappings().first()
        if actor is None:
            raise_if_expired_license(db, sid)
    if actor is None:
        raise ApiError(401, "INVALID_SESSION", "Session is inactive or expired")
    return dict(actor)


def sign_in(email: str, password: str, device_id):
    require_test_mode()
    did = _valid_device_id(device_id)
    if not isinstance(email, str) or not isinstance(password, str):
        raise ApiError(400, "INVALID_INPUT", "email and password are required")
    email = email.strip().lower()
    if not email or len(email) > 191 or not password or len(password) > 1024:
        raise ApiError(400, "INVALID_INPUT", "Invalid login input")

    engine = get_engine()
    with engine.connect() as db:
        user = db.execute(LOGIN_SQL, {"did": did, "email": email}).mappings().first()
    if user is None:
        raise _bad_login()
    now = _now()
    if user["locked_until"] is not None and user["locked_until"] > now:
        raise _bad_login()
    try:
        valid = check_password_hash(user["password_hash"], password)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        with engine.begin() as db:
            db.execute(text("""
                UPDATE org_users SET
                locked_until=CASE WHEN failed_logins >= 4
                    THEN UTC_TIMESTAMP()+INTERVAL 15 MINUTE
                    ELSE locked_until END,
                failed_logins=LEAST(failed_logins+1,65535)
                WHERE user_id=:uid
            """), {"uid": user["user_id"]})
        raise _bad_login()

    sid = str(uuid4())
    refresh, refresh_hash = _refresh(sid)
    session_expires = now + timedelta(days=SESSION_ABSOLUTE_DAYS)
    with engine.begin() as db:
        db.execute(text("""
            UPDATE org_users SET failed_logins=0,locked_until=NULL
            WHERE user_id=:uid
        """), {"uid": user["user_id"]})
        db.execute(text("""
            INSERT INTO org_auth_sessions (
                session_id,user_id,device_id,tenant_id,branch_id,
                current_refresh_hash,created_at,refresh_expires_at,session_expires_at
            )
            SELECT :sid,u.user_id,d.device_id,d.tenant_id,d.branch_id,
                   :digest,:created,:refresh_exp,:session_exp
            FROM org_users u JOIN org_devices d ON d.tenant_id=u.tenant_id
            WHERE u.user_id=:uid AND d.device_id=:did
              AND d.status='active' AND d.revoked_at IS NULL
        """), {"sid": sid, "uid": user["user_id"], "did": did,
                "digest": refresh_hash, "created": now,
                "refresh_exp": now + timedelta(days=REFRESH_INACTIVE_DAYS),
                "session_exp": session_expires})
        # If device is revoked between lookup and insert, fail closed.
        if db.execute(text("SELECT COUNT(*) FROM org_auth_sessions WHERE session_id=:sid"),
                      {"sid": sid}).scalar_one() != 1:
            raise ApiError(401, "INVALID_DEVICE", "Device is not active")
    return {
        "access_token": _token(sid),
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL_SECONDS,
        "device_id": did,
    }


def refresh_session(refresh_token: str, device_id):
    require_test_mode()
    did = _valid_device_id(device_id)
    if not isinstance(refresh_token, str) or len(refresh_token) > 300:
        raise ApiError(400, "INVALID_INPUT", "refresh_token is required")
    try:
        sid, _ = refresh_token.split(".", 1)
        sid = str(UUID(sid))
    except (ValueError, TypeError):
        raise ApiError(401, "INVALID_TOKEN", "Invalid refresh token")
    new_refresh, new_hash = _refresh(sid)
    now = _now()
    rejected = False
    with get_engine().begin() as db:
        row = db.execute(text("""
            SELECT device_id,current_refresh_hash,refresh_expires_at,
                   session_expires_at,revoked_at
            FROM org_auth_sessions WHERE session_id=:sid FOR UPDATE
        """), {"sid": sid}).mappings().first()
        if row is None or row["device_id"] != did or row["revoked_at"] is not None:
            rejected = True
        elif row["session_expires_at"] <= now or row["refresh_expires_at"] <= now:
            rejected = True
        elif not hmac.compare_digest(row["current_refresh_hash"],
                                     hashlib.sha256(refresh_token.encode()).digest()):
            db.execute(text("UPDATE org_auth_sessions SET revoked_at=UTC_TIMESTAMP() "
                            "WHERE session_id=:sid"), {"sid": sid})
            rejected = True
        elif db.execute(ACTIVE_SESSION_SQL, {"sid": sid}).mappings().first() is None:
            raise_if_expired_license(db, sid)
            rejected = True
        else:
            expires = min(now + timedelta(days=REFRESH_INACTIVE_DAYS),
                          row["session_expires_at"])
            db.execute(text("""
                UPDATE org_auth_sessions
                SET current_refresh_hash=:hash,
                    last_rotated_at=:now,refresh_expires_at=:expires
                WHERE session_id=:sid
            """), {"hash": new_hash, "now": now, "expires": expires, "sid": sid})
    if rejected:
        raise ApiError(401, "INVALID_SESSION", "Session is inactive or invalid")
    return {
        "access_token": _token(sid),
        "refresh_token": new_refresh,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL_SECONDS,
        "device_id": did,
    }


def sign_out(session_id: str) -> None:
    with get_engine().begin() as db:
        db.execute(text("""
            UPDATE org_auth_sessions SET revoked_at=UTC_TIMESTAMP()
            WHERE session_id=:sid AND revoked_at IS NULL
        """), {"sid": session_id})

LICENSE_EXPIRY_SQL = text("""
SELECT l.valid_until,l.status AS license_status
FROM org_auth_sessions s
JOIN org_devices d ON d.device_id=s.device_id
 AND d.branch_id=s.branch_id AND d.tenant_id=s.tenant_id
JOIN org_licenses l ON l.license_id=d.license_id
 AND l.branch_id=d.branch_id AND l.tenant_id=d.tenant_id
WHERE s.session_id=:sid AND s.revoked_at IS NULL
  AND s.session_expires_at > UTC_TIMESTAMP()
  AND s.refresh_expires_at > UTC_TIMESTAMP()
""")


def raise_if_expired_license(db, sid: str):
    """Differentiate expired licenses from invalid sessions for the UI."""
    row = db.execute(LICENSE_EXPIRY_SQL, {"sid": sid}).mappings().first()
    if row and (row["valid_until"] is None
                or row["valid_until"] <= _now()):
        raise ApiError(403, "LICENSE_EXPIRED", "License has expired")
