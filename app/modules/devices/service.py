"""One-time server-verified device activation; never accepts a device ID alone."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4

from sqlalchemy import text
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.security import check_password_hash

from app.core.database import get_engine
from app.core.config import required
from app.core.errors import ApiError
from app.core.device_schema import has_device_replacement
from app.core.device_crypto import (
    wrap_device_key, unwrap_device_key, key_fingerprint, create_offline_lease,
)
from app.modules.auth import service as auth

KEY_RE = re.compile(r"^[A-HJ-NP-Z2-9]{4}(?:-[A-HJ-NP-Z2-9]{4}){3}$")
SUPPORTED_PLATFORMS = {"android", "windows", "web"}


def normalize_key(value):
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_KEY_FORMAT", "Enter XXXX-XXXX-XXXX-XXXX")
    key = value.strip().upper()
    if not KEY_RE.fullmatch(key):
        raise ApiError(400, "INVALID_KEY_FORMAT", "Enter XXXX-XXXX-XXXX-XXXX")
    return hashlib.sha256(key.encode("ascii")).digest()


def _as_uuid(value, field):
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise ApiError(400, "INVALID_INPUT", f"Invalid {field}")


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _time_iso(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat()


CLAIM_SQL = text("""
SELECT d.device_id,d.tenant_id,d.branch_id,d.license_id,d.install_key_digest,d.platform,
       d.status AS device_status,d.revoked_at,d.activation_claimed_at,
       d.installation_instance_id,d.activation_request_id,
       l.status AS license_status,l.valid_from,l.valid_until,
       t.tenant_status,t.branch_status,t.tenant_name,t.branch_name,
       t.branch_code,t.business_type,
       p.plan_code,p.device_limit,
       u.user_id,u.password_hash,u.locked_until,
       ub.role_code
FROM org_devices d
JOIN org_licenses l ON l.license_id=d.license_id
 AND l.branch_id=d.branch_id AND l.tenant_id=d.tenant_id
JOIN org_tenants t ON t.branch_id=d.branch_id AND t.tenant_id=d.tenant_id
JOIN org_plans p ON p.plan_id=l.plan_id
JOIN org_users u ON u.tenant_id=d.tenant_id AND u.email=:email
 AND u.status='active'
JOIN org_user_branches ub ON ub.user_id=u.user_id
 AND ub.tenant_id=d.tenant_id AND ub.branch_id=d.branch_id
WHERE d.install_key_digest=:install_digest
  AND l.activation_key_digest=:license_digest
  AND ub.status='active' AND ub.role_code IN ('owner','manager','senior_employee','employee')
  AND ub.access_from<=UTC_TIMESTAMP()
  AND (ub.access_until IS NULL OR ub.access_until>UTC_TIMESTAMP())
ORDER BY ub.access_from DESC LIMIT 1 FOR UPDATE
""")


def _confirmation_serializer():
    return URLSafeTimedSerializer(required('APP_SECRET_KEY'), salt='kallah-activation-confirm-v1')


def _confirmation_binding(data, actor):
    # A server-keyed digest; never put raw passwords, keys or password hashes in
    # the short-lived confirmation token. Recheck all current grants on commit.
    identity = {k: actor[k] for k in ('tenant_id','branch_id','license_id','user_id','password_hash')}
    identity.update(email=data['email'].strip().lower(), password=data['password'],
        activation=normalize_key(data.get('activation_key')).hex(),
        installation=normalize_key(data.get('installation_key')).hex(),
        instance=str(UUID(str(data.get('installation_instance_id')))),
        request=str(UUID(str(data.get('activation_request_id')))))
    return hmac.new(required('APP_SECRET_KEY').encode(),
                    json.dumps(identity, sort_keys=True, separators=(',', ':')).encode(),
                    hashlib.sha256).hexdigest()


def _confirmed_reconfiguration(data, actor):
    if data.get('confirm_reconfigure') is not True:
        return False
    token = data.get('confirmation_token')
    try:
        if not isinstance(token, str) or len(token) > 4096:
            raise ValueError()
        claims = _confirmation_serializer().loads(token, max_age=300)
        retry = (actor['installation_instance_id'] == data.get('installation_instance_id')
                 and actor['activation_request_id'] == data.get('activation_request_id'))
        if (claims.get('purpose') != 'activation_reconfigure'
                or not hmac.compare_digest(str(claims.get('binding', '')), _confirmation_binding(data, actor))
                or (claims.get('target_device_id') != actor['device_id'] and not retry)):
            raise ValueError()
    except (BadSignature, SignatureExpired, ValueError, TypeError, AttributeError):
        raise ApiError(409, 'ACTIVATION_CONFIRMATION_EXPIRED',
                       'Verify the four sign-in details again before confirming local data replacement')
    return True


def activate(data: dict, *, check_only=False):
    auth.require_test_mode()
    if not isinstance(data, dict):
        raise ApiError(400, "INVALID_JSON", "JSON object required")
    email = data.get("email")
    password = data.get("password")
    platform = data.get("platform")
    if not isinstance(email, str) or not isinstance(password, str):
        raise ApiError(400, "INVALID_INPUT", "Email/password required")
    email = email.strip().lower()
    if len(email) > 191 or not email or not password or len(password) > 1024:
        raise ApiError(400, "INVALID_INPUT", "Invalid email/password")
    if platform not in SUPPORTED_PLATFORMS:
        raise ApiError(400, "INVALID_PLATFORM", "Unsupported platform")
    if platform == "web":
        raise ApiError(403, "NATIVE_REQUIRED", "Encrypted offline setup requires native device")
    install_digest = normalize_key(data.get("installation_key"))
    license_digest = normalize_key(data.get("activation_key"))
    instance_id = _as_uuid(data.get("installation_instance_id"), "installation_instance_id")
    request_id = _as_uuid(data.get("activation_request_id"), "activation_request_id")
    # A returning installation names its stored server device identity. This is
    # optional for first activation, but must never authorize re-binding.
    registered_device_id = data.get("registered_device_id")
    if registered_device_id is not None and (
        type(registered_device_id) is not int
        or registered_device_id <= 0
        or registered_device_id > 9223372036854775807
    ):
        raise ApiError(400, "INVALID_INPUT", "Invalid registered device identity")
    now = _utc_now()

    with get_engine().begin() as db:
        row = db.execute(CLAIM_SQL, {
            "email": email,
            "install_digest": install_digest,
            "license_digest": license_digest,
        }).mappings().first()
        if row is None:
            raise ApiError(401, "INVALID_ACTIVATION", "Invalid credentials or activation keys")
        actor = dict(row)
        if actor["locked_until"] and actor["locked_until"] > now:
            raise ApiError(429, "ACCOUNT_LOCKED", "Account temporarily locked")
        try:
            accepted = check_password_hash(actor["password_hash"], password)
        except (TypeError, ValueError):
            accepted = False
        if not accepted:
            db.execute(text("""
              UPDATE org_users
              SET failed_logins=LEAST(failed_logins+1,65535),
                locked_until=CASE WHEN failed_logins >= 4
                 THEN UTC_TIMESTAMP()+INTERVAL 15 MINUTE ELSE locked_until END
              WHERE user_id=:uid
            """), {"uid": actor["user_id"]})
            # Returning normally is needed to commit the failed-attempt counter.
            outcome = {"error": "INVALID_ACTIVATION"}
        else:
            outcome = None
        if outcome is None:
            if (actor["tenant_status"] != "active" or actor["branch_status"] != "active"
                or actor["device_status"] != "active" or actor["revoked_at"]
                or actor["license_status"] != "active"):
                raise ApiError(403, "ACTIVATION_DISABLED", "Device or license inactive")
            if actor["valid_until"] is None:
                raise ApiError(403, "LICENSE_EXPIRY_REQUIRED", "License must have an expiry date")
            if actor["valid_until"] <= now:
                raise ApiError(403, "LICENSE_EXPIRED", "License has expired")
            if actor["valid_from"] and actor["valid_from"] > now:
                raise ApiError(403, "LICENSE_NOT_STARTED", "License has not started")
            if actor["platform"] != platform:
                raise ApiError(403, "PLATFORM_MISMATCH", "Device platform differs from registration")

            if check_only:
                return {
                    'validated': True, 'device_id': actor['device_id'],
                    'tenant_id': actor['tenant_id'], 'branch_id': actor['branch_id'],
                    'user_id': actor['user_id'], 'role_code': actor['role_code'],
                    'requires_reconfiguration': actor['activation_claimed_at'] is not None and (
                        actor['installation_instance_id'] != instance_id or
                        actor['activation_request_id'] != request_id),
                    'confirmation_token': _confirmation_serializer().dumps({
                        'purpose': 'activation_reconfigure', 'target_device_id': actor['device_id'],
                        'binding': _confirmation_binding(data, actor),
                    }),
                }
            confirmed = _confirmed_reconfiguration(data, actor)
            # Reject foreign keys *before* creating a device claim, session, or
            # SQLite key. Password has already been verified; no ID enumeration.
            if (registered_device_id is not None
                and actor["device_id"] != registered_device_id and not confirmed):
                raise ApiError(
                    409, "DEVICE_REGISTRATION_MISMATCH",
                    "These keys belong to another registered device. "
                    "Use this installation's original keys or request authorized recovery.",
                )
            reconfigured_from = None
            if (confirmed and actor['activation_claimed_at'] is not None and (
                    actor['installation_instance_id'] != instance_id or
                    actor['activation_request_id'] != request_id)):
                reconfigured_from = actor['device_id']
                # Preserve the old registration and fixed encryption key. A
                # confirmed reinstall/transfer receives its own registration/key.
                db.execute(text("""UPDATE org_devices SET status='revoked',revoked_at=:now,
                    updated_at=:now,install_key_digest=:retired WHERE device_id=:did"""),
                    dict(now=now, retired=secrets.token_bytes(32), did=reconfigured_from))
                db.execute(text("""UPDATE org_auth_sessions SET revoked_at=:now
                    WHERE device_id=:did AND tenant_id=:tid AND branch_id=:bid
                      AND revoked_at IS NULL"""), dict(now=now, did=reconfigured_from,
                        tid=actor['tenant_id'], bid=actor['branch_id']))
                created = db.execute(text("""INSERT INTO org_devices
                    (tenant_id,branch_id,license_id,install_key_digest,platform,device_label,
                     status,activated_at,updated_at) VALUES
                    (:tid,:bid,:lid,:digest,:platform,'Confirmed device setup','active',:now,:now)"""),
                    dict(tid=actor['tenant_id'],bid=actor['branch_id'],lid=actor['license_id'],
                         digest=install_digest,platform=platform,now=now))
                actor['device_id'] = created.lastrowid
                actor['activation_claimed_at'] = None
                actor['installation_instance_id'] = None
                actor['activation_request_id'] = None
            claimed = actor["activation_claimed_at"]
            if claimed is not None:
                if actor["installation_instance_id"] != instance_id:
                    raise ApiError(409, "DEVICE_ALREADY_ACTIVATED", "Device already activated")
                # Same enrolled installation can reauthenticate with valid 4 credentials
                # (e.g. after session expiry or license key rotation). Expire prior sessions
                # and record the latest activation_request_id; do not re-deliver SQLite key
                # after the first 10-minute retry window.
                db.execute(text("""
                  UPDATE org_auth_sessions SET revoked_at=:now
                  WHERE device_id=:did AND tenant_id=:tid AND branch_id=:bid
                    AND revoked_at IS NULL
                """), dict(now=now, did=actor["device_id"],
                           tid=actor["tenant_id"], bid=actor["branch_id"]))
                db.execute(text("""
                  UPDATE org_devices SET
                    activation_request_id=:request, last_verified_at=:now, updated_at=:now
                  WHERE device_id=:did
                """), dict(request=request_id, now=now, did=actor["device_id"]))
            else:
                # Serialize device claims under the existing license row lock.
                db.execute(text("SELECT license_id FROM org_licenses "
                                "WHERE license_id=:lid FOR UPDATE"),
                           {"lid": actor["license_id"]})
                # CLAIM_SQL has already locked this table/registration. Only
                # replacement needs the optional additive column; existing
                # activation must keep working before the operator's migration.
                replacement = None
                if has_device_replacement(db):
                    replacement = db.execute(text(
                        'SELECT replaces_device_id FROM org_devices WHERE device_id=:did'
                    ), {'did': actor['device_id']}).scalar_one()
                if replacement is not None:
                    source = db.execute(text("""
                      SELECT device_id FROM org_devices
                      WHERE device_id=:source AND tenant_id=:tid AND branch_id=:bid
                        AND license_id=:lid AND platform=:platform
                        AND status='active' AND revoked_at IS NULL
                        AND activation_claimed_at IS NOT NULL
                        AND installation_instance_id IS NOT NULL
                        AND activation_request_id IS NOT NULL FOR UPDATE
                    """), dict(source=replacement, tid=actor['tenant_id'],
                               bid=actor['branch_id'], lid=actor['license_id'],
                               platform=platform)).mappings().first()
                    if source is None:
                        raise ApiError(409, 'REPLACEMENT_SOURCE_INACTIVE',
                                       'Original registration changed; request administrator review')
                    # Same transaction as B's claim, fresh per-device key and session.
                    # No local data or SQLCipher key from A is touched or copied.
                    db.execute(text("""
                      UPDATE org_devices SET status='revoked',revoked_at=:now,updated_at=:now
                      WHERE device_id=:source AND tenant_id=:tid AND branch_id=:bid
                    """), dict(source=replacement, tid=actor['tenant_id'],
                               bid=actor['branch_id'], now=now))
                    db.execute(text("""
                      UPDATE org_auth_sessions SET revoked_at=:now
                      WHERE device_id=:source AND tenant_id=:tid AND branch_id=:bid
                        AND revoked_at IS NULL
                    """), dict(source=replacement, tid=actor['tenant_id'],
                               bid=actor['branch_id'], now=now))
                used = db.execute(text("""
                  SELECT COUNT(*) FROM org_devices
                  WHERE license_id=:lid AND activation_claimed_at IS NOT NULL
                    AND status='active' AND revoked_at IS NULL
                """), {"lid": actor["license_id"]}).scalar_one()
                if used >= actor["device_limit"]:
                    raise ApiError(403, "DEVICE_LIMIT_REACHED", "Plan device limit reached")
                db.execute(text("""
                  UPDATE org_devices SET
                    activation_claimed_at=:now,installation_instance_id=:instance,
                    activation_request_id=:request,last_verified_at=:now,updated_at=:now
                  WHERE device_id=:did AND activation_claimed_at IS NULL
                """), {"now": now,"instance":instance_id,"request":request_id,
                      "did": actor["device_id"]})
                actor["activation_claimed_at"] = now
                actor["installation_instance_id"] = instance_id

            include_key = confirmed or claimed is None or claimed >= now - timedelta(minutes=10)
            prior = db.execute(text("""
              SELECT wrapped_key,key_fingerprint FROM org_device_sqlite_keys
              WHERE device_id=:did FOR UPDATE
            """), {"did": actor["device_id"]}).mappings().first()
            if prior:
                sqlite_key = unwrap_device_key(
                    prior["wrapped_key"],actor["device_id"],
                    actor["tenant_id"],actor["branch_id"])
                if key_fingerprint(sqlite_key) != prior["key_fingerprint"]:
                    raise RuntimeError("Stored device key integrity mismatch")
            else:
                if claimed is not None:
                    raise ApiError(503, "KEY_RECOVERY_REQUIRED",
                                   "Device key is missing; request administrator recovery")
                sqlite_key = secrets.token_bytes(32)
                db.execute(text("""
                 INSERT INTO org_device_sqlite_keys
                   (device_id,tenant_id,branch_id,wrapped_key,key_fingerprint)
                 VALUES (:did,:tid,:bid,:wrapped,:fingerprint)
                """), {
                    "did":actor["device_id"],"tid":actor["tenant_id"],
                    "bid":actor["branch_id"],
                    "wrapped":wrap_device_key(sqlite_key,actor["device_id"],
                                      actor["tenant_id"],actor["branch_id"]),
                    "fingerprint":key_fingerprint(sqlite_key),
                })

            sid = str(uuid4())
            refresh, digest = auth._refresh(sid)
            session_end = now + timedelta(days=auth.SESSION_ABSOLUTE_DAYS)
            db.execute(text("""
              INSERT INTO org_auth_sessions
              (session_id,tenant_id,branch_id,user_id,device_id,
               current_refresh_hash,created_at,refresh_expires_at,session_expires_at)
              VALUES (:sid,:tid,:bid,:uid,:did,:digest,:now,:refresh_exp,:session_exp)
            """), {"sid":sid,"tid":actor["tenant_id"],"bid":actor["branch_id"],
                "uid":actor["user_id"],"did":actor["device_id"],"digest":digest,
                "now":now,"refresh_exp":now+timedelta(days=7),
                "session_exp":session_end})
            db.execute(text("""
              UPDATE org_users SET failed_logins=0,locked_until=NULL
              WHERE user_id=:uid
            """),{"uid":actor["user_id"]})
            if reconfigured_from is not None and has_device_replacement(db):
                db.execute(text('UPDATE org_devices SET replaces_device_id=:source WHERE device_id=:did'),
                           dict(source=reconfigured_from, did=actor['device_id']))
            result = {
                'user_id': actor['user_id'], 'role_code': actor['role_code'],
                'reconfiguration_confirmed': confirmed,
                'reconfigured_from_device_id': reconfigured_from,
                "activated": True,"device_id":actor["device_id"],
                "tenant_id":actor["tenant_id"],"branch_id":actor["branch_id"],
                "tenant_name":actor["tenant_name"],"branch_name":actor["branch_name"],
                "branch_code":actor["branch_code"],"business_type":actor["business_type"],
                "plan":actor["plan_code"],"license_expires_at":_time_iso(actor["valid_until"]),
                "installation_key_revision":hashlib.sha256(
                    b"kallah-install-key-revision-v1:" + bytes(actor["install_key_digest"])
                ).hexdigest(),
                "access_token":auth._token(sid),"refresh_token":refresh,
                "token_type":"Bearer","expires_in":auth.ACCESS_TTL_SECONDS,
                "sqlite_cipher":"sqlcipher-4",
                **create_offline_lease(actor),
            }
            if include_key:
                result["sqlite_key_hex"] = sqlite_key.hex()
    if outcome is not None:
        raise ApiError(401, "INVALID_ACTIVATION", "Invalid credentials or activation keys")
    return result


STATUS_SQL = text("""
SELECT d.device_id,d.tenant_id,d.branch_id,d.installation_instance_id,d.install_key_digest,
       d.activation_claimed_at,d.revoked_at,d.status AS device_status,
       l.status AS license_status,l.valid_from,l.valid_until,
       t.tenant_status,t.branch_status,t.tenant_name,t.branch_name,
       t.branch_code,t.business_type,p.plan_code
FROM org_devices d
JOIN org_licenses l ON l.license_id=d.license_id
 AND l.tenant_id=d.tenant_id AND l.branch_id=d.branch_id
JOIN org_tenants t ON t.tenant_id=d.tenant_id AND t.branch_id=d.branch_id
JOIN org_plans p ON p.plan_id=l.plan_id
WHERE d.device_id=:did AND d.tenant_id=:tid AND d.branch_id=:bid
""")


def get_status(session: dict):
    auth.require_test_mode()
    with get_engine().connect() as db:
        row = db.execute(STATUS_SQL, {
            "did":session["device_id"],"tid":session["tenant_id"],
            "bid":session["branch_id"]
        }).mappings().first()
    if row is None or row["activation_claimed_at"] is None:
        raise ApiError(403, "ACTIVATION_REQUIRED", "Device not activated")
    actor = dict(row)
    now = _utc_now()
    if actor["valid_until"] is None or actor["valid_until"] <= now:
        raise ApiError(403, "LICENSE_EXPIRED", "License has expired")
    if (actor["device_status"]!="active" or actor["revoked_at"] or
        actor["license_status"]!="active" or actor["tenant_status"]!="active"
        or actor["branch_status"]!="active" or
        (actor["valid_from"] and actor["valid_from"] > now)):
        raise ApiError(403, "DEVICE_DISABLED", "Device or license inactive")
    return {
        "activated":True,"device_id":actor["device_id"],
        "tenant_id":actor["tenant_id"],"branch_id":actor["branch_id"],
        "tenant_name":actor["tenant_name"],"branch_name":actor["branch_name"],
        "branch_code":actor["branch_code"],"business_type":actor["business_type"],
        "plan":actor["plan_code"],"license_expires_at":_time_iso(actor["valid_until"]),
        "installation_key_revision":hashlib.sha256(
            b"kallah-install-key-revision-v1:" + bytes(actor["install_key_digest"])
        ).hexdigest(),
        **create_offline_lease(actor),
    }
