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
from app.core.config import hosted_environment_identity, license_key_environment, license_key_prefix, required
from app.core.errors import ApiError
from app.core.device_schema import has_device_replacement
from app.core.device_crypto import (
    wrap_device_key, unwrap_device_key, key_fingerprint, create_offline_lease,
)
from app.modules.auth import service as auth

# Accept both new prefixed keys (LC-XXXX-XXXX / DA-XXXX-XXXX) and legacy 19-char keys (XXXX-XXXX-XXXX-XXXX).
KEY_RE = re.compile(
    r"^(?:[A-Z]{2}-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}|[A-HJ-NP-Z2-9]{4}(?:-[A-HJ-NP-Z2-9]{4}){3})$"
)
SUPPORTED_PLATFORMS = {"android", "windows", "web"}


def normalize_key(value):
    if not isinstance(value, str):
        raise ApiError(400, "INVALID_KEY_FORMAT", "Enter LC-XXXX-XXXX / DA-XXXX-XXXX")
    key = value.strip().upper()
    if not KEY_RE.fullmatch(key):
        raise ApiError(400, "INVALID_KEY_FORMAT", "Enter LC-XXXX-XXXX / DA-XXXX-XXXX")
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
    license_key = data.get("activation_key")
    license_digest = normalize_key(license_key)
    marked_environment = license_key_environment(license_key)
    if marked_environment and marked_environment != hosted_environment_identity().get("environment"):
        raise ApiError(409, "ENVIRONMENT_MISMATCH", "License belongs to a different environment")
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
            activation_retry = bool(claimed is not None
                and actor["installation_instance_id"] == instance_id
                and actor["activation_request_id"] == request_id
                and claimed >= now - timedelta(minutes=10))
            if claimed is not None:
                if actor["installation_instance_id"] != instance_id:
                    raise ApiError(409, "DEVICE_ALREADY_ACTIVATED", "Device already activated")
                # Same enrolled installation can reauthenticate with valid 4 credentials
                # (e.g. after session expiry or license key rotation). Expire prior sessions
                # and record the latest activation_request_id; do not re-deliver SQLite key
                # after the first 10-minute retry window.
                if activation_retry:
                    retry_user = db.execute(text("""
                        SELECT user_id FROM org_auth_sessions
                        WHERE device_id=:did AND tenant_id=:tid AND branch_id=:bid
                          AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 1
                    """), dict(did=actor["device_id"],tid=actor["tenant_id"],bid=actor["branch_id"])).mappings().first()
                    activation_retry = retry_user is not None and retry_user['user_id'] == actor['user_id']
                if not activation_retry:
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

            prior_session = None
            if activation_retry:
                prior_session = db.execute(text("""
                    SELECT session_id,current_refresh_hash FROM org_auth_sessions
                    WHERE device_id=:did AND tenant_id=:tid AND branch_id=:bid
                      AND user_id=:uid AND revoked_at IS NULL
                      AND session_expires_at>:now AND refresh_expires_at>:now
                    ORDER BY created_at DESC LIMIT 1 FOR UPDATE
                """), dict(did=actor["device_id"],tid=actor["tenant_id"],
                    bid=actor["branch_id"],uid=actor["user_id"],now=now)).mappings().first()
            if prior_session is not None:
                sid = prior_session['session_id']
                refresh, digest = auth._initial_refresh(sid, instance_id, request_id)
                if not hmac.compare_digest(bytes(prior_session['current_refresh_hash']), digest):
                    raise ApiError(409, 'ACTIVATION_ALREADY_COMPLETED',
                                   'Activation session has advanced; use the saved login')
            else:
                sid = str(uuid4())
                refresh, digest = auth._initial_refresh(sid, instance_id, request_id)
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
        owner_policy = None
        if row is not None:
            from app.modules.devices.system_sync import resolve_owner_device_policy
            owner_policy = resolve_owner_device_policy(db, {
                "tid": row["tenant_id"],
                "bid": row["branch_id"],
                "did": row["device_id"],
            })
        owner_device_id = owner_policy["primary_owner_device_id"] if owner_policy else None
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
    user_id = session.get("user_id")
    role_code = str(session.get("role_code") or "").strip().lower()
    current_user = None
    if (type(user_id) is int and user_id > 0 and
            role_code in {"owner", "manager", "senior_employee", "employee"}):
        current_user = {"user_id": user_id, "role_code": role_code}
    authorized_ids = owner_policy["authorized_owner_device_ids"] if owner_policy else []
    result = {
        "activated":True,"device_id":actor["device_id"],
        "tenant_id":actor["tenant_id"],"branch_id":actor["branch_id"],
        "tenant_name":actor["tenant_name"],"branch_name":actor["branch_name"],
        "branch_code":actor["branch_code"],"business_type":actor["business_type"],
        "plan":actor["plan_code"],"license_expires_at":_time_iso(actor["valid_until"]),
        "owner_device_id": owner_device_id,
        "owner_device_policy": owner_policy,
        "is_owner_device": bool(
            role_code == "owner"
            and actor["device_id"] in authorized_ids
        ),
        "installation_key_revision":hashlib.sha256(
            b"kallah-install-key-revision-v1:" + bytes(actor["install_key_digest"])
        ).hexdigest(),
        **create_offline_lease(actor),
    }
    if current_user is not None:
        result["current_user"] = current_user
    return result


# ---------------------------------------------------------------------------
# Authenticated Hosting -> Device read-only data request inbox.
# Fails closed with 503 if ops_device_commands additive migration is pending.
# ---------------------------------------------------------------------------

DEVICE_DATA_QUERIES = {
    "device.queue_summary": {
        "version": 1,
        "purpose": "sync_diagnostics",
        "permission": "device.diagnostics.queue.read",
        "allowed_params": frozenset(),
    },
    "device.replica_status": {
        "version": 1,
        "purpose": "sync_diagnostics",
        "permission": "device.diagnostics.sync.read",
        "allowed_params": frozenset(),
    },
    "device.audit_summary": {
        "version": 1,
        "purpose": "audit_diagnostics",
        "permission": "device.diagnostics.audit.read",
        "allowed_params": frozenset({"since_ms"}),
    },
}
DEVICE_COMMAND_MAX_TTL_MS = 5 * 60 * 1000
DEVICE_COMMAND_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _require_device_commands_table(db):
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(db).has_table("ops_device_commands"):
        raise ApiError(
            503,
            "DEVICE_COMMANDS_SCHEMA_REQUIRED",
            "Device command inbox table ops_device_commands is not installed",
        )


def _validate_query_params(query_id: str, params) -> dict:
    spec = DEVICE_DATA_QUERIES.get(query_id)
    if spec is None:
        raise ApiError(400, "UNSUPPORTED_QUERY", "Unregistered device diagnostic query")
    if params is None:
        params = {}
    if not isinstance(params, dict) or not set(params).issubset(spec["allowed_params"]):
        raise ApiError(400, "INVALID_PARAMETERS", "Unsupported device query parameters")
    cleaned = {}
    for k, v in params.items():
        if k == "since_ms":
            if type(v) is not int or v < 0:
                raise ApiError(400, "INVALID_PARAMETERS", "since_ms must be a non-negative integer")
            cleaned[k] = v
    return cleaned


def create_device_data_request(session: dict, body: dict) -> dict:
    from app.core.business_access import load_business_policy, policy_snapshot
    from app.core.device_crypto import sign_device_command
    target_device_id = body.get("device_id")
    query_id = body.get("query_id")
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "device_id must be a positive integer")
    if not isinstance(query_id, str) or query_id not in DEVICE_DATA_QUERIES:
        raise ApiError(400, "UNSUPPORTED_QUERY", "Unregistered device diagnostic query")
    spec = DEVICE_DATA_QUERIES[query_id]
    params = _validate_query_params(query_id, body.get("parameters"))
    ttl_seconds = body.get("ttl_seconds", 300)
    if type(ttl_seconds) is not int or not 10 <= ttl_seconds <= 300:
        raise ApiError(400, "INVALID_INPUT", "ttl_seconds must be between 10 and 300")

    engine = get_engine()
    with engine.begin() as db:
        _require_device_commands_table(db)
        scope, plan, decisions = load_business_policy(db, session)
        admin_decisions = [d for k, d in decisions.items() if k.startswith("admin.")]
        if admin_decisions and not any(d.allowed for d in admin_decisions):
            raise ApiError(403, "NOT_ALLOWED", "Admin feature access required for device data requests")
        _, _, policy_rev = policy_snapshot(scope, plan, decisions)
        target = db.execute(text("""
            SELECT device_id, installation_instance_id, status, revoked_at, activation_claimed_at
            FROM org_devices
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:target_did
        """), {**scope, "target_did": target_device_id}).mappings().first()
        if (target is None or target["activation_claimed_at"] is None
                or target["status"] != "active" or target["revoked_at"] is not None):
            raise ApiError(404, "DEVICE_UNAVAILABLE", "Target device is not active in this branch")
        installation_uid = (target["installation_instance_id"] or "").strip()
        if not installation_uid:
            raise ApiError(409, "INSTALLATION_REQUIRED", "Target device lacks installation identity")

        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        expires_ms = now_ms + min(ttl_seconds * 1000, DEVICE_COMMAND_MAX_TTL_MS)
        request_uid = str(uuid4())
        command_uid = str(uuid4())
        claim = {
            "request_uid": request_uid,
            "command_uid": command_uid,
            "installation_uid": installation_uid,
            "tenant_uid": str(scope["tid"]),
            "branch_uid": str(scope["bid"]),
            "device_uid": str(target_device_id),
            "query_id": query_id,
            "query_version": spec["version"],
            "requester": f"user_{scope['uid']}",
            "purpose": spec["purpose"],
            "permission": spec["permission"],
            "parameters": params,
            "policy_revision": policy_rev,
            "created_ms": now_ms,
            "expires_ms": expires_ms,
        }
        try:
            signed_envelope = sign_device_command(claim)
        except RuntimeError as exc:
            raise ApiError(503, "COMMAND_SIGNING_UNAVAILABLE", "Command signing key unavailable") from exc

        db.execute(text("""
            INSERT INTO ops_device_commands
            (tenant_id,branch_id,device_id,installation_uid,request_uid,command_uid,
             requester_user_id,query_id,query_version,purpose,permission,policy_revision,
             parameters_json,signed_envelope,status,created_ms,expires_ms,modified_at_ms)
            VALUES (:tid,:bid,:did,:inst,:ruid,:cuid,:uid,:qid,:qver,:purpose,:perm,:pol,
                    :pjson,:env,'PENDING',:now,:exp,:now)
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "did": target_device_id,
            "inst": installation_uid, "ruid": request_uid, "cuid": command_uid,
            "uid": scope["uid"], "qid": query_id, "qver": spec["version"],
            "purpose": spec["purpose"], "perm": spec["permission"],
            "pol": policy_rev,
            "pjson": json.dumps(params, sort_keys=True, separators=(",", ":")),
            "env": signed_envelope, "now": now_ms, "exp": expires_ms,
        })
    return {
        "request_uid": request_uid,
        "command_uid": command_uid,
        "device_id": target_device_id,
        "query_id": query_id,
        "status": "PENDING",
        "created_ms": now_ms,
        "expires_ms": expires_ms,
    }


def get_device_data_request(session: dict, request_uid: str) -> dict:
    from app.core.business_access import load_business_policy
    if not isinstance(request_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(request_uid):
        raise ApiError(400, "INVALID_INPUT", "Invalid request_uid")
    with get_engine().connect() as db:
        _require_device_commands_table(db)
        scope, _, _ = load_business_policy(db, session)
        row = db.execute(text("""
            SELECT request_uid, command_uid, device_id, query_id, query_version,
                   status, reason, result_json, created_ms, expires_ms, completed_ms
            FROM ops_device_commands
            WHERE tenant_id=:tid AND branch_id=:bid AND request_uid=:ruid
        """), {**scope, "ruid": request_uid}).mappings().first()
    if row is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", "Device data request not found")
    return {
        "request_uid": row["request_uid"],
        "command_uid": row["command_uid"],
        "device_id": int(row["device_id"]),
        "query_id": row["query_id"],
        "query_version": int(row["query_version"]),
        "status": row["status"],
        "reason": row["reason"],
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "created_ms": int(row["created_ms"]),
        "expires_ms": int(row["expires_ms"]),
        "completed_ms": int(row["completed_ms"]) if row["completed_ms"] is not None else None,
    }


def _command_time_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def claim_device_commands(session: dict, args) -> dict:
    from app.core.business_access import load_business_policy
    installation_uid = (args.get("installation_uid") or "").strip()
    if not installation_uid:
        raise ApiError(400, "INVALID_INPUT", "installation_uid is required")
    limit_raw = args.get("limit", "1")
    if limit_raw not in ("1", 1):
        raise ApiError(400, "INVALID_INPUT", "limit must be 1")
    engine = get_engine()
    with engine.begin() as db:
        _require_device_commands_table(db)
        scope, _, _ = load_business_policy(db, session)
        dev = db.execute(text("""
            SELECT installation_instance_id, status, revoked_at, activation_claimed_at
            FROM org_devices
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
        """), scope).mappings().first()
        if (dev is None or dev["activation_claimed_at"] is None
                or dev["status"] != "active" or dev["revoked_at"] is not None
                or (dev["installation_instance_id"] or "").strip() != installation_uid):
            raise ApiError(403, "SCOPE_MISMATCH", "Installation does not match authenticated device")
        lock = "" if engine.dialect.name == "sqlite" else " FOR UPDATE"
        row = db.execute(text(f"""
            SELECT command_uid, signed_envelope, created_ms, expires_ms
            FROM ops_device_commands
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
              AND installation_uid=:inst AND status='PENDING' AND expires_ms>:now
            ORDER BY created_ms ASC LIMIT 1{lock}
        """), {**scope, "inst": installation_uid, "now": _command_time_ms()}).mappings().first()
        if row is None:
            return {"commands": []}
        # The poll may predate the insert or wait on a lock. Keep FIFO and let
        # slightly slower device clocks reach the signed creation time. Never
        # backdate a signature, extend its expiry or sleep inside the transaction.
        now_ms = _command_time_ms()
        if not int(row["created_ms"]) + 3000 <= now_ms < int(row["expires_ms"]):
            return {"commands": []}
        updated = db.execute(text("""
            UPDATE ops_device_commands
            SET status='CLAIMED', claimed_ms=:now, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
              AND command_uid=:cuid AND status='PENDING'
        """), {**scope, "cuid": row["command_uid"], "now": now_ms})
        if updated.rowcount != 1:
            return {"commands": []}
        return {"commands": [{"signed_envelope": row["signed_envelope"]}]}


def submit_device_command_result(session: dict, command_uid: str, body: dict) -> dict:
    from app.core.business_access import load_business_policy
    if not isinstance(command_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(command_uid):
        raise ApiError(400, "INVALID_INPUT", "Invalid command_uid")
    request_uid = body.get("request_uid")
    installation_uid = body.get("installation_uid")
    status = body.get("status")
    if (body.get("command_uid") != command_uid
            or not isinstance(request_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(request_uid)
            or not isinstance(installation_uid, str) or not installation_uid.strip()
            or status not in ("COMPLETED", "REJECTED")):
        raise ApiError(400, "INVALID_RESULT", "Invalid device command result payload")
    engine = get_engine()
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    with engine.begin() as db:
        _require_device_commands_table(db)
        scope, _, _ = load_business_policy(db, session)
        if (str(body.get("tenant_uid", "")) != str(scope["tid"])
                or str(body.get("branch_uid", "")) != str(scope["bid"])
                or str(body.get("device_uid", "")) != str(scope["did"])):
            raise ApiError(403, "SCOPE_MISMATCH", "Result scope does not match authenticated session")
        row = db.execute(text("""
            SELECT command_uid, request_uid, installation_uid, status, expires_ms
            FROM ops_device_commands
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
              AND command_uid=:cuid AND request_uid=:ruid AND installation_uid=:inst
        """), {
            **scope, "cuid": command_uid, "ruid": request_uid, "inst": installation_uid,
        }).mappings().first()
        if row is None:
            raise ApiError(404, "COMMAND_NOT_FOUND", "Device command not found")
        if row["status"] in ("COMPLETED", "REJECTED"):
            return {
                "command_uid": command_uid,
                "request_uid": request_uid,
                "installation_uid": installation_uid,
                "accepted": True,
            }
        if int(row["expires_ms"]) <= now_ms and status == "COMPLETED":
            status = "REJECTED"
            reason = "EXPIRED"
            result_json = None
        else:
            reason = body.get("reason") if status == "REJECTED" else None
            if reason is not None and (not isinstance(reason, str) or len(reason) > 64):
                reason = "POLICY_DENIED"
            result_json = json.dumps({
                "query_id": body.get("query_id"),
                "query_version": body.get("query_version"),
                "executed_ms": body.get("executed_ms"),
                "fields": body.get("fields"),
                "row_count": body.get("row_count"),
                "truncated": body.get("truncated"),
                "rows": body.get("rows"),
            }, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if status == "COMPLETED" else None
        db.execute(text("""
            UPDATE ops_device_commands
            SET status=:status, reason=:reason, result_json=:rjson,
                completed_ms=:now, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
              AND command_uid=:cuid AND status IN ('PENDING','CLAIMED')
        """), {
            **scope, "cuid": command_uid, "status": status, "reason": reason,
            "rjson": result_json, "now": now_ms,
        })
    return {
        "command_uid": command_uid,
        "request_uid": request_uid,
        "installation_uid": installation_uid,
        "accepted": True,
    }


# ---------------------------------------------------------------------------
# Platform-Admin-only targeted per-device SQLite repair command inbox.
# Reuses ops_device_commands + Ed25519 cmd1. signed envelopes so ONLY the
# exact targeted (tenant_id, branch_id, device_id, installation_uid) executes
# the atomic SQLite repair transaction and reports results back.
# ---------------------------------------------------------------------------

DEVICE_SQLITE_REPAIR_SPEC = {
    "query_id": "device.sqlite_repair",
    "version": 1,
    "purpose": "platform_sqlite_repair",
    "permission": "platform.device.sqlite.repair",
    "max_ttl_seconds": 24 * 60 * 60,
    "default_ttl_seconds": 60 * 60,
    "max_statements": 25,
    "max_sql_length": 4000,
    "max_args_per_statement": 100,
}
_REPAIR_ALLOWED_PREFIXES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
_REPAIR_FORBIDDEN_TOKEN_RE = re.compile(
    r"\b(?:DROP|ALTER|ATTACH|DETACH|PRAGMA|CREATE|VACUUM|REINDEX|TRIGGER|SQLITE_MASTER|SQLITE_TEMP_MASTER)\b",
    re.IGNORECASE,
)


def _strip_sql_single_quoted(sql: str) -> str:
    """Replace single-quoted string literals with empty quotes for safe token checks."""
    out = []
    i = 0
    n = len(sql)
    in_quote = False
    while i < n:
        ch = sql[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
                out.append("'")
            i += 1
        else:
            if ch == "'":
                in_quote = True
                out.append("'")
            else:
                out.append(ch)
            i += 1
    if in_quote:
        raise ApiError(400, "INVALID_SQL", "Unterminated SQL string literal")
    return "".join(out)


def _validate_sqlite_repair_sql(sql_raw) -> str:
    if not isinstance(sql_raw, str):
        raise ApiError(400, "INVALID_SQL", "Each SQL statement must be a string")
    sql = sql_raw.strip()
    if sql.endswith(";"):
        sql = sql[:-1].strip()
    if not sql or len(sql) > DEVICE_SQLITE_REPAIR_SPEC["max_sql_length"]:
        raise ApiError(400, "INVALID_SQL", "SQL statement is empty or exceeds max length")
    unquoted = _strip_sql_single_quoted(sql)
    if ";" in unquoted or "--" in unquoted or "/*" in unquoted or "*/" in unquoted:
        raise ApiError(400, "INVALID_SQL", "Multiple statements and SQL comments are not allowed")
    first_token = unquoted.split(None, 1)[0].upper() if unquoted.split(None, 1) else ""
    if first_token not in _REPAIR_ALLOWED_PREFIXES:
        raise ApiError(400, "INVALID_SQL", "Only SELECT, INSERT, UPDATE, or DELETE statements are allowed")
    if _REPAIR_FORBIDDEN_TOKEN_RE.search(unquoted):
        raise ApiError(400, "INVALID_SQL", "DDL, PRAGMA, ATTACH, and system catalog statements are not allowed")
    return sql


def _validate_sqlite_repair_params(body: dict) -> dict:
    raw_statements = body.get("statements")
    if (not isinstance(raw_statements, list)
            or not 1 <= len(raw_statements) <= DEVICE_SQLITE_REPAIR_SPEC["max_statements"]):
        raise ApiError(
            400,
            "INVALID_PARAMETERS",
            f"statements must be a list of 1 to {DEVICE_SQLITE_REPAIR_SPEC['max_statements']} SQL operations",
        )
    cleaned_statements = []
    for item in raw_statements:
        if isinstance(item, str):
            sql = _validate_sqlite_repair_sql(item)
            args = []
        elif isinstance(item, dict):
            sql = _validate_sqlite_repair_sql(item.get("sql"))
            raw_args = item.get("args", [])
            if not isinstance(raw_args, list) or len(raw_args) > DEVICE_SQLITE_REPAIR_SPEC["max_args_per_statement"]:
                raise ApiError(400, "INVALID_PARAMETERS", "Statement args must be a bounded list")
            args = []
            for v in raw_args:
                if v is not None and not isinstance(v, (bool, int, float, str)):
                    raise ApiError(400, "INVALID_PARAMETERS", "Statement args must be JSON primitives")
                args.append(v)
        else:
            raise ApiError(400, "INVALID_PARAMETERS", "Each statement must be a SQL string or {sql, args} object")
        cleaned_statements.append({"sql": sql, "args": args})

    trigger_sync = body.get("trigger_sync", True)
    reset_checkpoints = body.get("reset_checkpoints", False)
    reason = (body.get("reason") or "").strip()
    if type(trigger_sync) is not bool or type(reset_checkpoints) is not bool:
        raise ApiError(400, "INVALID_PARAMETERS", "trigger_sync and reset_checkpoints must be booleans")
    if len(reason) > 200:
        raise ApiError(400, "INVALID_PARAMETERS", "reason must be at most 200 characters")
    return {
        "statements": cleaned_statements,
        "trigger_sync": trigger_sync,
        "reset_checkpoints": reset_checkpoints,
        "reason": reason,
    }


def admin_create_device_sqlite_repair(db, actor: dict, target_device_id: int, body: dict) -> dict:
    from app.core.device_crypto import sign_device_command
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "device_id must be a positive integer")
    params = _validate_sqlite_repair_params(body)
    ttl_seconds = body.get("ttl_seconds", DEVICE_SQLITE_REPAIR_SPEC["default_ttl_seconds"])
    if (type(ttl_seconds) is not int
            or not 60 <= ttl_seconds <= DEVICE_SQLITE_REPAIR_SPEC["max_ttl_seconds"]):
        raise ApiError(400, "INVALID_INPUT", "ttl_seconds must be between 60 and 86400")

    _require_device_commands_table(db)
    target = db.execute(text("""
        SELECT tenant_id, branch_id, device_id, installation_instance_id,
               status, revoked_at, activation_claimed_at
        FROM org_devices
        WHERE device_id = :target_did
    """), {"target_did": target_device_id}).mappings().first()
    if (target is None or target["activation_claimed_at"] is None
            or target["status"] != "active" or target["revoked_at"] is not None):
        raise ApiError(404, "DEVICE_UNAVAILABLE", "Target device is not active")
    installation_uid = (target["installation_instance_id"] or "").strip()
    if not installation_uid:
        raise ApiError(409, "INSTALLATION_REQUIRED", "Target device lacks installation identity")

    tenant_id = int(target["tenant_id"])
    branch_id = int(target["branch_id"])
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    expires_ms = now_ms + ttl_seconds * 1000
    request_uid = str(uuid4())
    command_uid = str(uuid4())
    raw_actor = re.sub(r"[^A-Za-z0-9_-]+", "_", str(actor.get("installation_id") or "admin")).strip("_") or "admin"
    requester = f"platform_admin_{raw_actor}"[:128]
    policy_rev = "platform_admin_repair_v1"

    claim = {
        "request_uid": request_uid,
        "command_uid": command_uid,
        "installation_uid": installation_uid,
        "tenant_uid": str(tenant_id),
        "branch_uid": str(branch_id),
        "device_uid": str(target_device_id),
        "query_id": DEVICE_SQLITE_REPAIR_SPEC["query_id"],
        "query_version": DEVICE_SQLITE_REPAIR_SPEC["version"],
        "requester": requester,
        "purpose": DEVICE_SQLITE_REPAIR_SPEC["purpose"],
        "permission": DEVICE_SQLITE_REPAIR_SPEC["permission"],
        "parameters": params,
        "policy_revision": policy_rev,
        "created_ms": now_ms,
        "expires_ms": expires_ms,
    }
    try:
        signed_envelope = sign_device_command(claim)
    except RuntimeError as exc:
        raise ApiError(503, "COMMAND_SIGNING_UNAVAILABLE", "Command signing key unavailable") from exc

    db.execute(text("""
        INSERT INTO ops_device_commands
        (tenant_id,branch_id,device_id,installation_uid,request_uid,command_uid,
         requester_user_id,query_id,query_version,purpose,permission,policy_revision,
         parameters_json,signed_envelope,status,created_ms,expires_ms,modified_at_ms)
        VALUES (:tid,:bid,:did,:inst,:ruid,:cuid,0,:qid,:qver,:purpose,:perm,:pol,
                :pjson,:env,'PENDING',:now,:exp,:now)
    """), {
        "tid": tenant_id,
        "bid": branch_id,
        "did": target_device_id,
        "inst": installation_uid,
        "ruid": request_uid,
        "cuid": command_uid,
        "qid": DEVICE_SQLITE_REPAIR_SPEC["query_id"],
        "qver": DEVICE_SQLITE_REPAIR_SPEC["version"],
        "purpose": DEVICE_SQLITE_REPAIR_SPEC["purpose"],
        "perm": DEVICE_SQLITE_REPAIR_SPEC["permission"],
        "pol": policy_rev,
        "pjson": json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        "env": signed_envelope,
        "now": now_ms,
        "exp": expires_ms,
    })
    return {
        "request_uid": request_uid,
        "command_uid": command_uid,
        "tenant_id": tenant_id,
        "branch_id": branch_id,
        "device_id": target_device_id,
        "installation_uid": installation_uid,
        "query_id": DEVICE_SQLITE_REPAIR_SPEC["query_id"],
        "statement_count": len(params["statements"]),
        "trigger_sync": params["trigger_sync"],
        "reset_checkpoints": params["reset_checkpoints"],
        "status": "PENDING",
        "created_ms": now_ms,
        "expires_ms": expires_ms,
    }


def admin_get_device_command(db, request_uid: str) -> dict:
    if not isinstance(request_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(request_uid):
        raise ApiError(400, "INVALID_INPUT", "Invalid request_uid")
    _require_device_commands_table(db)
    row = db.execute(text("""
        SELECT tenant_id, branch_id, device_id, installation_uid,
               request_uid, command_uid, query_id, query_version,
               purpose, status, reason, parameters_json, result_json,
               created_ms, expires_ms, claimed_ms, completed_ms
        FROM ops_device_commands
        WHERE request_uid = :ruid
        LIMIT 1
    """), {"ruid": request_uid}).mappings().first()
    if row is None:
        raise ApiError(404, "REQUEST_NOT_FOUND", "Device command request not found")
    return {
        "tenant_id": int(row["tenant_id"]),
        "branch_id": int(row["branch_id"]),
        "device_id": int(row["device_id"]),
        "installation_uid": row["installation_uid"],
        "request_uid": row["request_uid"],
        "command_uid": row["command_uid"],
        "query_id": row["query_id"],
        "query_version": int(row["query_version"]),
        "purpose": row["purpose"],
        "status": row["status"],
        "reason": row["reason"],
        "parameters": json.loads(row["parameters_json"]) if row["parameters_json"] else None,
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "created_ms": int(row["created_ms"]),
        "expires_ms": int(row["expires_ms"]),
        "claimed_ms": int(row["claimed_ms"]) if row["claimed_ms"] is not None else None,
        "completed_ms": int(row["completed_ms"]) if row["completed_ms"] is not None else None,
        **_snapshot_download_urls(row["query_id"], row["status"], row["result_json"]),
    }


DEVICE_DB_SNAPSHOT_SPEC = {
    "query_id": "device.upload_db_snapshot",
    "version": 1,
    "purpose": "platform_db_snapshot",
    "permission": "platform.device.db_snapshot.upload",
    "default_ttl_seconds": 60 * 60,
    "max_ttl_seconds": 24 * 60 * 60,
    "max_file_bytes": 100 * 1024 * 1024,
}


def _snapshot_download_urls(query_id: str, status: str, result_json: str | None) -> dict:
    if query_id != DEVICE_DB_SNAPSHOT_SPEC["query_id"] or status != "COMPLETED" or not result_json:
        return {}
    try:
        parsed = json.loads(result_json)
        rows = parsed.get("rows") if isinstance(parsed, dict) else None
        first = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
        if not first:
            return {}
        db_key = first.get("db_r2_key")
        backup_key = first.get("backup_r2_key")
        if not db_key and not backup_key:
            return {}
        from app.integrations.r2 import bucket_name, get_r2_client
        r2 = get_r2_client()
        bucket = first.get("bucket") or bucket_name()
        urls = {"bucket": bucket, "folder_prefix": first.get("folder_prefix")}
        if isinstance(db_key, str) and db_key:
            urls["db_r2_key"] = db_key
            urls["db_download_url"] = r2.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": db_key},
                ExpiresIn=600,
            )
        if isinstance(backup_key, str) and backup_key:
            urls["backup_r2_key"] = backup_key
            urls["backup_download_url"] = r2.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": backup_key},
                ExpiresIn=600,
            )
        return {"snapshot": urls}
    except Exception:
        return {}


def admin_create_device_db_snapshot(db, actor: dict, target_device_id: int, body: dict) -> dict:
    from app.core.device_crypto import sign_device_command
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "device_id must be a positive integer")
    ttl_seconds = body.get("ttl_seconds", DEVICE_DB_SNAPSHOT_SPEC["default_ttl_seconds"])
    if (type(ttl_seconds) is not int
            or not 60 <= ttl_seconds <= DEVICE_DB_SNAPSHOT_SPEC["max_ttl_seconds"]):
        raise ApiError(400, "INVALID_INPUT", "ttl_seconds must be between 60 and 86400")
    include_raw_db = body.get("include_raw_db", True)
    include_backup = body.get("include_backup", True)
    reason = (body.get("reason") or "").strip()
    if type(include_raw_db) is not bool or type(include_backup) is not bool or (not include_raw_db and not include_backup):
        raise ApiError(400, "INVALID_PARAMETERS", "At least one of include_raw_db or include_backup must be true")
    if len(reason) > 200:
        raise ApiError(400, "INVALID_PARAMETERS", "reason must be at most 200 characters")
    params = {
        "include_raw_db": include_raw_db,
        "include_backup": include_backup,
        "reason": reason,
    }

    _require_device_commands_table(db)
    target = db.execute(text("""
        SELECT tenant_id, branch_id, device_id, installation_instance_id,
               status, revoked_at, activation_claimed_at
        FROM org_devices
        WHERE device_id = :target_did
    """), {"target_did": target_device_id}).mappings().first()
    if (target is None or target["activation_claimed_at"] is None
            or target["status"] != "active" or target["revoked_at"] is not None):
        raise ApiError(404, "DEVICE_UNAVAILABLE", "Target device is not active")
    installation_uid = (target["installation_instance_id"] or "").strip()
    if not installation_uid:
        raise ApiError(409, "INSTALLATION_REQUIRED", "Target device lacks installation identity")

    tenant_id = int(target["tenant_id"])
    branch_id = int(target["branch_id"])
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    expires_ms = now_ms + ttl_seconds * 1000
    request_uid = str(uuid4())
    command_uid = str(uuid4())
    raw_actor = re.sub(r"[^A-Za-z0-9_-]+", "_", str(actor.get("installation_id") or "admin")).strip("_") or "admin"
    requester = f"platform_admin_{raw_actor}"[:128]
    policy_rev = "platform_admin_snapshot_v1"

    claim = {
        "request_uid": request_uid,
        "command_uid": command_uid,
        "installation_uid": installation_uid,
        "tenant_uid": str(tenant_id),
        "branch_uid": str(branch_id),
        "device_uid": str(target_device_id),
        "query_id": DEVICE_DB_SNAPSHOT_SPEC["query_id"],
        "query_version": DEVICE_DB_SNAPSHOT_SPEC["version"],
        "requester": requester,
        "purpose": DEVICE_DB_SNAPSHOT_SPEC["purpose"],
        "permission": DEVICE_DB_SNAPSHOT_SPEC["permission"],
        "parameters": params,
        "policy_revision": policy_rev,
        "created_ms": now_ms,
        "expires_ms": expires_ms,
    }
    try:
        signed_envelope = sign_device_command(claim)
    except RuntimeError as exc:
        raise ApiError(503, "COMMAND_SIGNING_UNAVAILABLE", "Command signing key unavailable") from exc

    db.execute(text("""
        INSERT INTO ops_device_commands
        (tenant_id,branch_id,device_id,installation_uid,request_uid,command_uid,
         requester_user_id,query_id,query_version,purpose,permission,policy_revision,
         parameters_json,signed_envelope,status,created_ms,expires_ms,modified_at_ms)
        VALUES (:tid,:bid,:did,:inst,:ruid,:cuid,0,:qid,:qver,:purpose,:perm,:pol,
                :pjson,:env,'PENDING',:now,:exp,:now)
    """), {
        "tid": tenant_id,
        "bid": branch_id,
        "did": target_device_id,
        "inst": installation_uid,
        "ruid": request_uid,
        "cuid": command_uid,
        "qid": DEVICE_DB_SNAPSHOT_SPEC["query_id"],
        "qver": DEVICE_DB_SNAPSHOT_SPEC["version"],
        "purpose": DEVICE_DB_SNAPSHOT_SPEC["purpose"],
        "perm": DEVICE_DB_SNAPSHOT_SPEC["permission"],
        "pol": policy_rev,
        "pjson": json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        "env": signed_envelope,
        "now": now_ms,
        "exp": expires_ms,
    })
    return {
        "request_uid": request_uid,
        "command_uid": command_uid,
        "tenant_id": tenant_id,
        "branch_id": branch_id,
        "device_id": target_device_id,
        "installation_uid": installation_uid,
        "query_id": DEVICE_DB_SNAPSHOT_SPEC["query_id"],
        "status": "PENDING",
        "created_ms": now_ms,
        "expires_ms": expires_ms,
    }


SNAPSHOT_RELAY_MAX = 8 * 1024 * 1024
# Keep signed JSON envelopes below the shared gateway limit. The private
# spool is bounded to one encrypted backup per authorized command.
SNAPSHOT_PART = 512 * 1024


def relay_backup_part(session, command_uid, part):
    import base64
    import time
    from pathlib import Path
    from app.integrations.r2 import bucket_name

    total, offset = part.get("size_bytes"), part.get("offset")
    digest, encoded = part.get("sha256"), part.get("data")
    if (type(total) is not int or not 0 < total <= SNAPSHOT_RELAY_MAX or
            type(offset) is not int or not 0 <= offset < total or offset % SNAPSHOT_PART or
            not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest) or
            not isinstance(part.get("installation_uid"), str) or not isinstance(encoded, str) or
            len(encoded) != 4 * ((min(total - offset, SNAPSHOT_PART) + 2) // 3)):
        raise ApiError(400, "INVALID_PART", "Invalid backup part")
    _, _, key = _snapshot_target(session, command_uid, part, relay=True)
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ApiError(400, "INVALID_PART", "Invalid backup encoding") from None
    if len(data) != min(total - offset, SNAPSHOT_PART):
        raise ApiError(400, "INVALID_PART", "Unexpected part size")
    if total <= SNAPSHOT_PART:
        return relay_device_backup(session, command_uid, part, data)

    private = Path.home() / ".kallah-private"
    prefix = "backup-part-" + hashlib.sha256(bucket_name().encode()).hexdigest()[:16] + "-"
    identity = json.dumps([key, command_uid, part["request_uid"], part["installation_uid"]])
    spool = private / (prefix + hashlib.sha256(identity.encode()).hexdigest())
    end = offset + len(data)
    try:
        if not private.is_dir() or private.is_symlink() or spool.is_symlink():
            raise OSError
        if offset == 0:
            for old in private.glob(prefix + "*"):
                if (re.fullmatch(prefix + "[a-f0-9]{64}", old.name) and
                        old.is_file() and not old.is_symlink() and old.stat().st_mtime < time.time() - 1800):
                    old.unlink(missing_ok=True)
            spool.unlink(missing_ok=True)
            spool.touch(mode=0o600, exist_ok=False)
        if not spool.is_file() or spool.stat().st_size < offset:
            raise ApiError(409, "MISSING_PART", "Restart the backup transfer")
        with spool.open("r+b") as stream:
            stream.seek(offset)
            stream.write(data)
            stream.truncate()
            if end < total:
                return {"next_offset": end, "sha256": digest}
            stream.seek(0)
            blob = stream.read(total + 1)
        spool.unlink(missing_ok=True)
    except OSError:
        raise ApiError(503, "STAGING_UNAVAILABLE", "Backup staging unavailable") from None
    # Recheck the claim at completion, then verify the entire digest before R2.
    if len(blob) != total:
        raise ApiError(400, "INVALID_SIZE", "Incomplete backup")
    return relay_device_backup(session, command_uid, part, blob)



def _snapshot_target(session, command_uid, body, *, relay=False):
    from app.core.business_access import load_business_policy
    from app.integrations.r2 import mutable_object_key
    if not isinstance(command_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(command_uid):
        raise ApiError(400, "INVALID_INPUT", "Invalid command_uid")
    request_uid = body.get("request_uid")
    installation_uid = (body.get("installation_uid") or "").strip()
    if not isinstance(request_uid, str) or not DEVICE_COMMAND_ID_RE.fullmatch(request_uid) or not installation_uid:
        raise ApiError(400, "INVALID_INPUT", "request_uid and installation_uid are required")
    db_size = body.get("db_size_bytes")
    backup_size = body.get("backup_size_bytes")
    max_bytes = DEVICE_DB_SNAPSHOT_SPEC["max_file_bytes"]
    for val in (db_size, backup_size):
        if val is not None and (type(val) is not int or val <= 0 or val > max_bytes):
            raise ApiError(400, "INVALID_SIZE", f"Snapshot file size must be between 1 and {max_bytes} bytes")

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    with get_engine().connect() as db:
        _require_device_commands_table(db)
        scope, _, _ = load_business_policy(db, session)
        row = db.execute(text("""
            SELECT command_uid, request_uid, query_id, status, expires_ms, created_ms, parameters_json
            FROM ops_device_commands
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
              AND command_uid=:cuid AND request_uid=:ruid AND installation_uid=:inst
        """), {
            **scope, "cuid": command_uid, "ruid": request_uid, "inst": installation_uid,
        }).mappings().first()
        if row is None or row["query_id"] != DEVICE_DB_SNAPSHOT_SPEC["query_id"]:
            raise ApiError(404, "COMMAND_NOT_FOUND", "Snapshot command not found")
        if row["status"] not in ("PENDING", "CLAIMED") or int(row["expires_ms"]) <= now_ms:
            raise ApiError(409, "COMMAND_EXPIRED", "Snapshot command is no longer active")

    if relay and (row["status"] != "CLAIMED" or
                  json.loads(row["parameters_json"]).get("include_backup") is not True):
        raise ApiError(403, "SNAPSHOT_NOT_ALLOWED", "Backup not authorized")
    # One deterministic key per issued command, even after an ambiguous PUT.
    now = datetime.fromtimestamp(int(row["created_ms"]) / 1000, timezone.utc)
    month_part = now.strftime("%Y-%m")
    ts_part = now.strftime("%Y%m%d_%H%M%S")
    short8 = re.sub(r"[^A-Za-z0-9]", "", request_uid)[:8] or "snap"
    tenant_code = re.sub(r"[^A-Za-z0-9_-]+", "-", str(session.get("tenant_code") or f"T{scope['tid']}")).strip("-") or f"T{scope['tid']}"
    branch_code = re.sub(r"[^A-Za-z0-9_-]+", "-", str(session.get("branch_code") or f"B{scope['bid']}")).strip("-") or f"B{scope['bid']}"
    folder_prefix = mutable_object_key(
        f"tenants/{tenant_code}-{branch_code}/device-db-snapshots/{month_part}/{ts_part}_DEV-{scope['did']}_{short8}"
    )
    db_r2_key = f"{folder_prefix}/device_{scope['did']}.db"
    backup_r2_key = f"{folder_prefix}/device_{scope['did']}.kallahbackup"

    return folder_prefix, db_r2_key, backup_r2_key


def relay_device_backup(session, command_uid, metadata, data):
    from app.integrations.r2 import bucket_name, get_r2_client
    if not 0 < len(data) <= SNAPSHOT_RELAY_MAX:
        raise ApiError(413, "INVALID_SIZE", "Backup outside relay limit")
    _, _, key = _snapshot_target(session, command_uid, metadata, relay=True)
    digest = hashlib.sha256(data).hexdigest()
    if metadata.get("sha256") != digest:
        raise ApiError(400, "INVALID_DIGEST", "Backup digest mismatch")
    try:
        get_r2_client().put_object(Bucket=bucket_name(), Key=key, Body=data,
                                   ContentType="application/octet-stream")
    except Exception:
        raise ApiError(503, "SNAPSHOT_STORAGE_UNAVAILABLE", "Backup upload unavailable") from None
    return {"backup_r2_key": key, "sha256": digest, "size_bytes": len(data)}


def create_device_snapshot_upload_urls(session: dict, command_uid: str, body: dict) -> dict:
    from app.integrations.r2 import bucket_name, get_r2_client
    folder_prefix, db_r2_key, backup_r2_key = _snapshot_target(session, command_uid, body)
    try:
        r2 = get_r2_client()
        bucket = bucket_name()
        db_upload_url = r2.generate_presigned_url(
            "put_object",
            Params={"Bucket": bucket, "Key": db_r2_key, "ContentType": "application/octet-stream"},
            ExpiresIn=600,
        )
        backup_upload_url = r2.generate_presigned_url(
            "put_object",
            Params={"Bucket": bucket, "Key": backup_r2_key, "ContentType": "application/octet-stream"},
            ExpiresIn=600,
        )
    except Exception:
        raise ApiError(503, "SNAPSHOT_STORAGE_UNAVAILABLE", "R2 snapshot storage is unavailable") from None

    return {
        "bucket": bucket,
        "folder_prefix": folder_prefix,
        "db_r2_key": db_r2_key,
        "db_upload_url": db_upload_url,
        "backup_r2_key": backup_r2_key,
        "backup_upload_url": backup_upload_url,
        "backup_relay_max_bytes": SNAPSHOT_RELAY_MAX,
        "backup_part_bytes": SNAPSHOT_PART,
        "content_type": "application/octet-stream",
        "expires_in": 600,
    }


def admin_list_device_commands(db, target_device_id: int, limit: int = 20) -> dict:
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "device_id must be a positive integer")
    bounded_limit = max(1, min(int(limit), 50))
    _require_device_commands_table(db)
    rows = db.execute(text("""
        SELECT tenant_id, branch_id, device_id, installation_uid,
               request_uid, command_uid, query_id, query_version,
               purpose, status, reason, result_json,
               created_ms, expires_ms, claimed_ms, completed_ms
        FROM ops_device_commands
        WHERE device_id = :did
        ORDER BY created_ms DESC
        LIMIT :lim
    """), {"did": target_device_id, "lim": bounded_limit}).mappings().all()
    return {
        "device_id": target_device_id,
        "commands": [
            {
                "tenant_id": int(r["tenant_id"]),
                "branch_id": int(r["branch_id"]),
                "device_id": int(r["device_id"]),
                "installation_uid": r["installation_uid"],
                "request_uid": r["request_uid"],
                "command_uid": r["command_uid"],
                "query_id": r["query_id"],
                "query_version": int(r["query_version"]),
                "purpose": r["purpose"],
                "status": r["status"],
                "reason": r["reason"],
                "result": json.loads(r["result_json"]) if r["result_json"] else None,
                "created_ms": int(r["created_ms"]),
                "expires_ms": int(r["expires_ms"]),
                "claimed_ms": int(r["claimed_ms"]) if r["claimed_ms"] is not None else None,
                "completed_ms": int(r["completed_ms"]) if r["completed_ms"] is not None else None,
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------------------
# POS Owner Device Management, Branch Permissions, Branch Settings & Work Items
# Reuses existing Hosting tables only (org_devices, org_licenses, org_plans,
# org_users, org_user_branches, org_tenant_role_permissions, ops_branch_settings,
# ops_work_items, ops_replica_log, ops_revision_audit, org_audit_logs).
# ---------------------------------------------------------------------------

OWNER_STAFF_ROLES = frozenset({"employee", "senior_employee", "manager"})


def _lock_sql(engine) -> str:
    return "" if engine.dialect.name == "sqlite" else " FOR UPDATE"


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _as_naive_utc(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    return None


def _new_activation_key(prefix="LC") -> tuple[str, bytes]:
    symbols = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(symbols) for _ in range(8))
    value = f"{prefix}-{raw[:4]}-{raw[4:]}"
    return value, hashlib.sha256(value.encode("ascii")).digest()


def _write_org_audit(db, scope, event_code: str, outcome: str, reason_code: str | None = None):
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(db).has_table("org_audit_logs"):
        return
    db.execute(text("""
        INSERT INTO org_audit_logs
        (tenant_id, branch_id, actor_user_id, device_id, event_code, outcome, reason_code)
        VALUES (:tid, :bid, :uid, :did, :ev, :out, :rc)
    """), {
        "tid": scope["tid"], "bid": scope["bid"],
        "uid": scope["uid"], "did": scope["did"],
        "ev": event_code[:40], "out": outcome[:12],
        "rc": reason_code[:32] if reason_code else None,
    })


def _upsert_ops_branch_setting(db, scope, setting_code: str, value_dict: dict, now_ms: int) -> tuple[str, int]:
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(db).has_table("ops_branch_settings"):
        raise ApiError(503, "BRANCH_SETTINGS_SCHEMA_REQUIRED",
                       "ops_branch_settings table is not installed")
    encoded = json.dumps(value_dict, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    existing = db.execute(text("""
        SELECT record_uid, config_version, record_version
        FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid
          AND owner_scope='BRANCH' AND setting_code=:code
        LIMIT 1
    """), {**scope, "code": setting_code}).mappings().first()
    if existing is None:
        record_uid = f"bset:{scope['bid']}:{setting_code}"[:128]
        db.execute(text("""
            INSERT INTO ops_branch_settings
            (tenant_id, branch_id, record_uid, setting_code, owner_scope,
             config_version, value_json, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :code, 'BRANCH', 1, :vjson, 1, :now, NULL)
        """), {**scope, "ruid": record_uid, "code": setting_code, "vjson": encoded, "now": now_ms})
        return record_uid, 1
    new_cfg_ver = int(existing["config_version"]) + 1
    db.execute(text("""
        UPDATE ops_branch_settings
        SET value_json=:vjson, config_version=:cver,
            record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=NULL
        WHERE branch_id=:bid AND record_uid=:ruid
    """), {
        "vjson": encoded, "cver": new_cfg_ver, "now": now_ms,
        "bid": scope["bid"], "ruid": existing["record_uid"],
    })
    return str(existing["record_uid"]), new_cfg_ver


def _record_ops_work_item(
    db, scope, *, source_kind: str, source_uid: str, action_code: str,
    state: str, reason: str, assignee_uid: str | None = None,
    now_ms: int | None = None,
) -> str | None:
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(db).has_table("ops_work_items"):
        return None
    ts = now_ms if now_ms is not None else _now_ms()
    record_uid = f"owi:{uuid4().hex}"
    req_key = f"{action_code.lower()}:{scope['bid']}:{ts}:{uuid4().hex[:8]}"[:128]
    db.execute(text("""
        INSERT INTO ops_work_items
        (tenant_id, branch_id, record_uid, source_kind, source_uid, action_code,
         state, requested_by, assignee_uid, reason, request_key,
         record_version, modified_at_ms)
        VALUES (:tid, :bid, :ruid, :skind, :suid, :acode, :state, :reqby,
                :assign, :reason, :rkey, 1, :now)
    """), {
        "tid": scope["tid"], "bid": scope["bid"], "ruid": record_uid,
        "skind": source_kind[:64], "suid": source_uid[:128],
        "acode": action_code[:64], "state": state[:64],
        "reqby": f"user:{scope['uid']}", "assign": assignee_uid,
        "reason": reason.strip()[:250] if reason else None,
        "rkey": req_key, "now": ts,
    })
    return record_uid


def _require_designated_owner_device(db, session: dict, feature_candidates: tuple[str, ...]):
    from app.core.business_access import load_business_policy
    from app.modules.devices.system_sync import resolve_owner_device_policy

    scope, plan, decisions = load_business_policy(db, session)
    # Confirm active branch assignment in DB; feature permissions govern access
    # regardless of role_code.
    now = _utc_now()
    active_assign = db.execute(text("""
        SELECT role_code FROM org_user_branches
        WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid
          AND status='active'
          AND access_from<=:now AND (access_until IS NULL OR access_until>:now)
        LIMIT 1
    """), {**scope, "now": now}).first()
    if active_assign is None:
        _write_org_audit(db, scope, "OWNER_ACTION_DENIED", "denied", "ASSIGNMENT_INACTIVE")
        raise ApiError(403, "OWNER_DEVICE_REQUIRED", "Active branch assignment required")

    owner_policy = resolve_owner_device_policy(db, scope)
    owner_device_id = owner_policy["primary_owner_device_id"]
    authorized_ids = owner_policy["authorized_owner_device_ids"]
    if owner_device_id is None:
        # First verified active owner device claims explicit designation safely.
        now_ms = _now_ms()
        from sqlalchemy import inspect as sa_inspect
        if sa_inspect(db).has_table("ops_branch_settings"):
            _upsert_ops_branch_setting(db, scope, "security.owner_device_id", {
                "device_id": scope["did"],
                "mode": "single",
                "additional_owner_device_ids": [],
                "designated_by_user_id": scope["uid"],
                "designated_at_ms": now_ms,
            }, now_ms)
        owner_device_id = scope["did"]
        authorized_ids = [scope["did"]]
        owner_policy["primary_owner_device_id"] = owner_device_id
        owner_policy["authorized_owner_device_ids"] = authorized_ids
    if scope["did"] not in authorized_ids:
        _write_org_audit(db, scope, "OWNER_ACTION_DENIED", "denied", "UNAUTHORIZED_OWNER_DEVICE")
        raise ApiError(
            403, "OWNER_DEVICE_REQUIRED",
            "Only an authorized Owner device can manage branch devices and permissions",
        )

    # Check canonical feature permission (never fall back to read-only admin.view for writes).
    matched_any = False
    for code in feature_candidates:
        dec = decisions.get(code)
        if dec is not None:
            matched_any = True
            if dec.allowed:
                return scope, plan, decisions, owner_policy
    if matched_any:
        _write_org_audit(db, scope, "OWNER_ACTION_DENIED", "denied", "FEATURE_DENIED")
        raise ApiError(403, "FEATURE_DENIED",
                       "Required administration permission is not enabled for this branch")
    # If canonical 3-part admin.* features exist in this catalog, a missing
    # canonical write feature must fail closed rather than silently succeeding.
    has_canonical_admin = any(
        isinstance(k, str) and k.startswith("admin.") and k.count(".") == 2
        for k in decisions.keys()
    )
    if has_canonical_admin:
        _write_org_audit(db, scope, "OWNER_ACTION_DENIED", "denied", "FEATURE_UNGRANTED")
        raise ApiError(403, "FEATURE_DENIED",
                       "Required canonical administration permission is not granted")
    return scope, plan, decisions, owner_policy


def _load_device_assignments_map(db, scope) -> dict[str, int]:
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(db).has_table("ops_branch_settings"):
        return {}
    row = db.execute(text("""
        SELECT value_json FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid
          AND owner_scope='BRANCH' AND setting_code='security.device_assignments'
          AND deleted_at_ms IS NULL
        LIMIT 1
    """), scope).mappings().first()
    if not row or not row.get("value_json"):
        return {}
    try:
        parsed = json.loads(row["value_json"])
        raw = parsed.get("device_users") if isinstance(parsed, dict) else None
        if isinstance(raw, dict):
            return {str(k): int(v) for k, v in raw.items() if str(k).isdigit() and isinstance(v, int) and v > 0}
    except Exception:
        pass
    return {}


def _check_branch_feature_ceiling(db, scope, plan, feature_ids: list[int]) -> dict[int, dict]:
    """Return {feature_id: feature_row} verified against the Owner's effective access:
    Plan + Admin branch overrides - module overrides - Owner role/user restrictions.
    The Owner can only grant staff features that the Owner themselves can access."""
    from app.core import feature_policy
    if not feature_ids:
        return {}
    ph = ",".join(f":f{i}" for i in range(len(feature_ids)))
    fparams = {f"f{i}": fid for i, fid in enumerate(feature_ids)}
    rows = db.execute(text(f"""
        SELECT f.feature_id, f.feature_code, f.feature_group, f.status,
               f.min_plan_level, f.is_system_owner_only,
               e.is_enabled AS entitlement, b.is_enabled AS branch_override
        FROM org_features f
        LEFT JOIN org_plan_entitlements e
          ON e.feature_id=f.feature_id AND e.plan_id=:pid
        LEFT JOIN org_branch_feature_overrides b
          ON b.feature_id=f.feature_id AND b.tenant_id=:tid AND b.branch_id=:bid
        WHERE f.feature_id IN ({ph})
    """), {**scope, "pid": plan["plan_id"], **fparams}).mappings().all()
    mod_overrides = dict(db.execute(text("""
        SELECT module_code, is_enabled FROM org_branch_module_overrides
        WHERE tenant_id=:tid AND branch_id=:bid
    """), scope).all())
    owner_rules = [
        dict(r, tenant_id=scope["tid"])
        for r in db.execute(text("""
            SELECT branch_id, user_id, role_code, feature_id, is_allowed
            FROM org_tenant_role_permissions
            WHERE tenant_id=:tid AND branch_id IN (0, :bid)
              AND user_id IN (0, :uid) AND role_code='owner'
        """), scope).mappings().all()
    ]
    by_id = {}
    for r in rows:
        f = dict(r)
        mod_code = feature_policy.module_for_feature(f)
        owner_dec = feature_policy.evaluate(
            f, plan, f.get("entitlement"), f.get("branch_override"),
            {"owner"}, owner_rules,
            tenant_id=scope["tid"], branch_id=scope["bid"],
            user_id=scope["uid"], module_override=mod_overrides.get(mod_code),
        )
        if not owner_dec.allowed:
            raise ApiError(
                403, owner_dec.reason_code,
                f"Owner does not have access to {f['feature_code']}: {owner_dec.reason}",
            )
        by_id[int(f["feature_id"])] = f
    return by_id


def owner_enroll_device(session: dict, body: dict) -> dict:
    """Designated Owner Device prepares an additional staff device within dynamic plan quota."""
    label = str(body.get("device_label") or "").strip()
    platform = str(body.get("platform") or "").strip().lower()
    staff_user_id = body.get("staff_user_id")
    role_code = str(body.get("role_code") or "").strip().lower()
    allowed_modules = body.get("allowed_modules")
    reason = str(body.get("reason") or "Owner enrolled staff device").strip()

    if not label or len(label) > 80:
        raise ApiError(400, "INVALID_INPUT", "device_label must be 1 to 80 characters")
    if platform not in ("android", "windows"):
        raise ApiError(400, "INVALID_PLATFORM", "platform must be android or windows")
    if type(staff_user_id) is not int or staff_user_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "Valid staff_user_id is required")
    if role_code not in OWNER_STAFF_ROLES:
        raise ApiError(400, "INVALID_ROLE", "role_code must be employee, senior_employee, or manager")
    if allowed_modules is not None and (
        not isinstance(allowed_modules, list)
        or not all(isinstance(m, str) and m.strip() for m in allowed_modules)
    ):
        raise ApiError(400, "INVALID_INPUT", "allowed_modules must be a list of module keys")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    lock = _lock_sql(engine)
    with engine.begin() as db:
        scope, plan, _, _ = _require_designated_owner_device(
            db, session,
            ("admin.license_devices.device_reassignment_request", "admin.manage"),
        )
        lic = db.execute(text(f"""
            SELECT l.license_id, l.plan_id, l.status, l.valid_from, l.valid_until,
                   p.device_limit, p.plan_code, p.plan_name, p.status AS plan_status
            FROM org_licenses l
            JOIN org_plans p ON p.plan_id=l.plan_id
            WHERE l.tenant_id=:tid AND l.branch_id=:bid AND l.status='active'
            ORDER BY l.license_id DESC LIMIT 1{lock}
        """), scope).mappings().first()
        lic_until = _as_naive_utc(lic["valid_until"]) if lic else None
        lic_from = _as_naive_utc(lic["valid_from"]) if lic else None
        if (lic is None or lic["plan_status"] != "active"
                or lic_until is None or lic_until <= now
                or (lic_from is not None and lic_from > now)):
            raise ApiError(403, "LICENSE_INACTIVE", "Active branch license required")
        device_limit = int(lic["device_limit"])
        used_count = int(db.execute(text("""
            SELECT COUNT(*) FROM org_devices
            WHERE license_id=:lid AND status='active' AND revoked_at IS NULL
        """), {"lid": lic["license_id"]}).scalar_one())
        if used_count >= device_limit:
            _write_org_audit(db, scope, "OWNER_ENROLL_DEVICE", "denied", "DEVICE_LIMIT_REACHED")
            raise ApiError(
                403, "DEVICE_LIMIT_REACHED",
                f"Device quota reached ({used_count}/{device_limit} allowed by {lic['plan_name']} plan)",
                details={"used": used_count, "limit": device_limit, "plan_code": lic["plan_code"]},
            )

        # Verify target staff member belongs to this active branch.
        staff = db.execute(text("""
            SELECT ub.assignment_id, ub.role_code, u.user_id, u.status AS user_status
            FROM org_user_branches ub
            JOIN org_users u ON u.user_id=ub.user_id AND u.tenant_id=ub.tenant_id
            WHERE ub.tenant_id=:tid AND ub.branch_id=:bid AND ub.user_id=:suid
              AND ub.status='active' AND u.status='active'
              AND ub.access_from<=:now AND (ub.access_until IS NULL OR ub.access_until>:now)
            LIMIT 1
        """), {**scope, "suid": staff_user_id, "now": now}).mappings().first()
        if staff is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "Selected staff member is not active in this branch")

        # Validate allowed_modules against active plan/branch modules if provided.
        if allowed_modules:
            from app.core import feature_policy
            mod_overrides = dict(db.execute(text("""
                SELECT module_code, is_enabled FROM org_branch_module_overrides
                WHERE tenant_id=:tid AND branch_id=:bid
            """), scope).all())
            all_features = db.execute(text("""
                SELECT f.feature_id, f.feature_code, f.feature_group, f.status,
                       f.min_plan_level, f.is_system_owner_only,
                       e.is_enabled AS entitlement, b.is_enabled AS branch_override
                FROM org_features f
                LEFT JOIN org_plan_entitlements e
                  ON e.feature_id=f.feature_id AND e.plan_id=:pid
                LEFT JOIN org_branch_feature_overrides b
                  ON b.feature_id=f.feature_id AND b.tenant_id=:tid AND b.branch_id=:bid
            """), {**scope, "pid": plan["plan_id"]}).mappings().all()
            alias_map = {
                "administration": "admin",
                "customers": "customer",
                "suppliers": "supplier",
                "expenses": "expense",
                "employees": "employee",
            }
            normalized_mods = {alias_map.get(m.strip().lower(), m.strip().lower()) for m in allowed_modules}
            eligible_by_mod: dict[str, list[int]] = {}
            for f in all_features:
                mc = feature_policy.module_for_feature(f)
                if (mc in mod_overrides and not feature_policy.enabled(mod_overrides[mc])):
                    continue
                if (f.get("branch_override") is not None
                        and not feature_policy.enabled(f["branch_override"])):
                    continue
                if feature_policy.plan_feature_enabled(f, plan, f.get("entitlement")):
                    eligible_by_mod.setdefault(mc, []).append(int(f["feature_id"]))
            unavailable = sorted(m for m in normalized_mods if m not in eligible_by_mod)
            if unavailable:
                raise ApiError(
                    403, "PLAN_DENIED",
                    f"Modules unavailable on this branch plan: {', '.join(unavailable)}",
                )

        install_key, install_digest = _new_activation_key()
        created = db.execute(text("""
            INSERT INTO org_devices
            (tenant_id, branch_id, license_id, install_key_digest, platform,
             device_label, status, activated_at, updated_at)
            VALUES (:tid, :bid, :lid, :digest, :platform, :label, 'active', :now, :now)
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "lid": lic["license_id"],
            "digest": install_digest, "platform": platform, "label": label, "now": now,
        })
        new_device_id = int(created.lastrowid)

        # Persist staff assignment mapping in ops_branch_settings.
        from sqlalchemy import inspect as sa_inspect
        if sa_inspect(db).has_table("ops_branch_settings"):
            amap = _load_device_assignments_map(db, scope)
            amap[str(new_device_id)] = staff_user_id
            _upsert_ops_branch_setting(
                db, scope, "security.device_assignments", {"device_users": amap}, now_ms
            )

        # Update non-owner staff role in org_user_branches if different.
        if staff["role_code"] != "owner" and staff["role_code"] != role_code:
            db.execute(text("""
                UPDATE org_user_branches SET role_code=:role, updated_at=:now
                WHERE assignment_id=:aid AND tenant_id=:tid AND branch_id=:bid
            """), {"role": role_code, "now": now, "aid": staff["assignment_id"],
                   "tid": scope["tid"], "bid": scope["bid"]})

        work_uid = _record_ops_work_item(
            db, scope, source_kind="DEVICE_ENROLLMENT",
            source_uid=f"device:{new_device_id}", action_code="PREPARE_STAFF_DEVICE",
            state="COMPLETED", reason=reason, assignee_uid=f"user:{staff_user_id}",
            now_ms=now_ms,
        )
        _write_org_audit(db, scope, "OWNER_ENROLL_DEVICE", "success", "ENROLLED")

    return {
        "device_id": new_device_id,
        "device_label": label,
        "platform": platform,
        "status": "active",
        "staff_user_id": staff_user_id,
        "role_code": role_code,
        "one_time_install_key": install_key,
        "work_item_uid": work_uid,
        "quota": {"used": used_count + 1, "limit": device_limit},
    }


def owner_assign_device(session: dict, target_device_id: int, body: dict) -> dict:
    """Designated Owner Device reassigns a non-owner branch device to another active staff member."""
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "Valid device_id required")
    staff_user_id = body.get("staff_user_id")
    role_code = str(body.get("role_code") or "").strip().lower()
    new_label = body.get("device_label")
    reason = str(body.get("reason") or "Owner device reassignment").strip()
    if type(staff_user_id) is not int or staff_user_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "Valid staff_user_id required")
    if role_code not in OWNER_STAFF_ROLES:
        raise ApiError(400, "INVALID_ROLE", "role_code must be employee, senior_employee, or manager")
    if new_label is not None:
        new_label = str(new_label).strip()
        if not new_label or len(new_label) > 80:
            raise ApiError(400, "INVALID_INPUT", "device_label must be 1 to 80 characters")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    with engine.begin() as db:
        scope, _, _, owner_policy = _require_designated_owner_device(
            db, session,
            ("admin.license_devices.device_reassignment_request", "admin.manage"),
        )
        if target_device_id in owner_policy["authorized_owner_device_ids"]:
            raise ApiError(409, "OWNER_DEVICE_PROTECTED",
                           "Cannot reassign an authorized Owner device locally; remove Owner authorization in Admin first")
        target = db.execute(text("""
            SELECT device_id, device_label, status, revoked_at
            FROM org_devices
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:tdid
        """), {**scope, "tdid": target_device_id}).mappings().first()
        if target is None or target["status"] != "active" or target["revoked_at"] is not None:
            raise ApiError(404, "DEVICE_UNAVAILABLE", "Target device is not active in this branch")

        staff = db.execute(text("""
            SELECT ub.assignment_id, ub.role_code
            FROM org_user_branches ub
            JOIN org_users u ON u.user_id=ub.user_id AND u.tenant_id=ub.tenant_id
            WHERE ub.tenant_id=:tid AND ub.branch_id=:bid AND ub.user_id=:suid
              AND ub.status='active' AND u.status='active'
              AND ub.access_from<=:now AND (ub.access_until IS NULL OR ub.access_until>:now)
            LIMIT 1
        """), {**scope, "suid": staff_user_id, "now": now}).mappings().first()
        if staff is None:
            raise ApiError(404, "STAFF_NOT_FOUND", "Selected staff member is not active in this branch")

        if new_label:
            db.execute(text("""
                UPDATE org_devices SET device_label=:label, updated_at=:now
                WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:tdid
            """), {"label": new_label, "now": now, "tid": scope["tid"],
                   "bid": scope["bid"], "tdid": target_device_id})
        if staff["role_code"] != "owner" and staff["role_code"] != role_code:
            db.execute(text("""
                UPDATE org_user_branches SET role_code=:role, updated_at=:now
                WHERE assignment_id=:aid AND tenant_id=:tid AND branch_id=:bid
            """), {"role": role_code, "now": now, "aid": staff["assignment_id"],
                   "tid": scope["tid"], "bid": scope["bid"]})

        from sqlalchemy import inspect as sa_inspect
        if sa_inspect(db).has_table("ops_branch_settings"):
            amap = _load_device_assignments_map(db, scope)
            amap[str(target_device_id)] = staff_user_id
            _upsert_ops_branch_setting(
                db, scope, "security.device_assignments", {"device_users": amap}, now_ms
            )
        work_uid = _record_ops_work_item(
            db, scope, source_kind="DEVICE_REASSIGNMENT",
            source_uid=f"device:{target_device_id}", action_code="REASSIGN_DEVICE",
            state="COMPLETED", reason=reason, assignee_uid=f"user:{staff_user_id}",
            now_ms=now_ms,
        )
        _write_org_audit(db, scope, "OWNER_ASSIGN_DEVICE", "success", "REASSIGNED")

    return {
        "device_id": target_device_id,
        "device_label": new_label or target["device_label"],
        "staff_user_id": staff_user_id,
        "role_code": role_code,
        "work_item_uid": work_uid,
    }


def owner_revoke_device(session: dict, target_device_id: int, body: dict) -> dict:
    """Designated Owner Device revokes a non-owner branch device and all its active sessions."""
    if type(target_device_id) is not int or target_device_id <= 0:
        raise ApiError(400, "INVALID_INPUT", "Valid device_id required")
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > 240:
        raise ApiError(400, "REASON_REQUIRED", "Provide a revocation reason (1 to 240 characters)")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    with engine.begin() as db:
        scope, _, _, owner_policy = _require_designated_owner_device(
            db, session,
            ("admin.license_devices.device_reassignment_request", "admin.manage"),
        )
        if target_device_id in owner_policy["authorized_owner_device_ids"]:
            raise ApiError(409, "OWNER_DEVICE_PROTECTED",
                           "Cannot revoke an authorized Owner device locally; remove Owner authorization in Admin first")
        target = db.execute(text("""
            SELECT device_id, device_label, status, revoked_at
            FROM org_devices
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:tdid
        """), {**scope, "tdid": target_device_id}).mappings().first()
        if target is None:
            raise ApiError(404, "DEVICE_NOT_FOUND", "Target device not found in this branch")
        if target["status"] == "revoked" or target["revoked_at"] is not None:
            raise ApiError(409, "ALREADY_REVOKED", "Target device is already revoked")

        db.execute(text("""
            UPDATE org_devices
            SET status='revoked', revoked_at=:now, updated_at=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:tdid
        """), {**scope, "tdid": target_device_id, "now": now})
        revoked_sessions = db.execute(text("""
            UPDATE org_auth_sessions
            SET revoked_at=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:tdid
              AND revoked_at IS NULL
        """), {**scope, "tdid": target_device_id, "now": now}).rowcount

        from sqlalchemy import inspect as sa_inspect
        if sa_inspect(db).has_table("ops_branch_settings"):
            amap = _load_device_assignments_map(db, scope)
            if amap.pop(str(target_device_id), None) is not None:
                _upsert_ops_branch_setting(
                    db, scope, "security.device_assignments", {"device_users": amap}, now_ms
                )
        work_uid = _record_ops_work_item(
            db, scope, source_kind="DEVICE_REVOCATION",
            source_uid=f"device:{target_device_id}", action_code="REVOKE_DEVICE",
            state="COMPLETED", reason=reason, now_ms=now_ms,
        )
        _write_org_audit(db, scope, "OWNER_REVOKE_DEVICE", "success", "REVOKED")

    return {
        "device_id": target_device_id,
        "status": "revoked",
        "revoked_sessions": int(revoked_sessions or 0),
        "work_item_uid": work_uid,
    }


def owner_rotate_license(session: dict, body: dict) -> dict:
    """Designated Owner Device rotates the active branch license activation key."""
    reason = str(body.get("reason") or "").strip()
    if not reason or len(reason) > 240:
        raise ApiError(400, "REASON_REQUIRED", "Provide a reason for license key rotation")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    lock = _lock_sql(engine)
    with engine.begin() as db:
        scope, _, _, _ = _require_designated_owner_device(
            db, session,
            ("admin.license_devices.device_reassignment_request", "admin.manage"),
        )
        lic = db.execute(text(f"""
            SELECT license_id, status, valid_until
            FROM org_licenses
            WHERE tenant_id=:tid AND branch_id=:bid AND status='active'
            ORDER BY license_id DESC LIMIT 1{lock}
        """), scope).mappings().first()
        lic_until = _as_naive_utc(lic["valid_until"]) if lic else None
        if lic is None or lic_until is None or lic_until <= now:
            raise ApiError(403, "LICENSE_INACTIVE", "Active current branch license required")

        new_key, key_digest = _new_activation_key(license_key_prefix())
        wrapped = None
        try:
            from app.modules.platform_admin import license_key_vault as vault
            wrapped = vault.wrap_license_key(new_key, lic["license_id"], scope["tid"], scope["bid"])
        except RuntimeError:
            wrapped = None

        from sqlalchemy import inspect as sa_inspect
        lic_cols = {c["name"] for c in sa_inspect(db).get_columns("org_licenses")}
        if wrapped is not None and "activation_key_wrapped" in lic_cols:
            db.execute(text("""
                UPDATE org_licenses
                SET activation_key_digest=:digest, activation_key_wrapped=:wrapped, updated_at=:now
                WHERE license_id=:lid AND tenant_id=:tid AND branch_id=:bid
            """), {"digest": key_digest, "wrapped": wrapped, "now": now,
                   "lid": lic["license_id"], "tid": scope["tid"], "bid": scope["bid"]})
        else:
            db.execute(text("""
                UPDATE org_licenses
                SET activation_key_digest=:digest, updated_at=:now
                WHERE license_id=:lid AND tenant_id=:tid AND branch_id=:bid
            """), {"digest": key_digest, "now": now,
                   "lid": lic["license_id"], "tid": scope["tid"], "bid": scope["bid"]})

        work_uid = _record_ops_work_item(
            db, scope, source_kind="LICENSE_ROTATION",
            source_uid=f"license:{lic['license_id']}", action_code="ROTATE_LICENSE_KEY",
            state="COMPLETED", reason=reason, now_ms=now_ms,
        )
        _write_org_audit(db, scope, "OWNER_ROTATE_LICENSE", "success", "ROTATED")

    return {
        "license_id": int(lic["license_id"]),
        "one_time_activation_key": new_key,
        "rotated_at": _time_iso(now),
        "work_item_uid": work_uid,
    }


def owner_module_visibility(session, raw_id, body):
    """Menu visibility only. Never grant permissions or change replica filters."""
    from app.modules.devices.system_sync import device_visibility
    if not isinstance(raw_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", raw_id) or int(raw_id) >= 2**63:
        raise ApiError(400, "INVALID_DEVICE", "Choose an active branch device")
    target = int(raw_id)
    with get_engine().begin() as db:
        scope, _, decisions, owners = _require_designated_owner_device(
            db, session, ("admin.access_security.function_permission_policy",))
        gate = decisions.get("admin.access_security.function_permission_policy")
        if (str(session.get("role_code", "")).lower() != "owner"
                or scope["did"] not in owners["authorized_owner_device_ids"]
                or not gate or not gate.allowed):
            raise ApiError(403, "OWNER_DEVICE_REQUIRED", "Owner permission required")
        params = {**scope, "target": target, "code": f"ui.hidden.{target}"}
        lock = " FOR UPDATE" if db.dialect.name == "mysql" else ""
        if not db.execute(text("""
            SELECT device_id FROM org_devices WHERE tenant_id=:tid AND branch_id=:bid
              AND device_id=:target AND status='active' AND revoked_at IS NULL
        """ + lock), params).first():
            raise ApiError(404, "DEVICE_NOT_FOUND", "Choose an active branch device")
        protected = {"dashboard"}
        if target in owners["authorized_owner_device_ids"]:
            protected.update(("administration", "admin"))
        choices = {r.module_key: r.module_title for r in db.execute(text("""
            SELECT module_key,module_title FROM org_modules
            WHERE status='active' ORDER BY display_order,module_key
        """)) if r.module_key not in protected}
        version, hidden = device_visibility(db, scope, target)
        if body is None:
            return {"version": version, "modules": choices, "hidden": sorted(hidden & choices.keys())}
        keys = body.get("hidden")
        if (type(body.get("version")) is not int or not isinstance(keys, list)
                or len(keys) > len(choices) or any(not isinstance(k, str) or k not in choices for k in keys)):
            raise ApiError(400, "INVALID_MODULES", "Review the available modules")
        if body["version"] != version:
            raise ApiError(409, "VISIBILITY_CHANGED", "Reload device settings before saving")
        params.update(version=version, now=_now_ms(),
                      value=json.dumps({"hidden": sorted(set(keys))}))
        if version:
            changed = db.execute(text("""
                UPDATE ops_branch_settings SET value_json=:value,modified_at_ms=:now,
                  record_version=record_version+1,config_version=config_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND setting_code=:code
                  AND owner_scope='BRANCH' AND deleted_at_ms IS NULL AND record_version=:version
            """), params)
            if changed.rowcount != 1:
                raise ApiError(409, "VISIBILITY_CHANGED", "Reload device settings before saving")
        else:
            db.execute(text("""
                INSERT INTO ops_branch_settings
                (tenant_id,branch_id,record_uid,setting_code,owner_scope,config_version,
                 value_json,record_version,modified_at_ms,deleted_at_ms)
                VALUES (:tid,:bid,:uid_record,:code,'BRANCH',1,:value,1,:now,NULL)
            """), {**params, "uid_record": uuid4().hex})
        _write_org_audit(db, scope, "DEVICE_MODULE_VISIBILITY", "success", f"DEVICE_{target}")
        return {"version": version + 1}


def owner_list_permissions(session: dict, args) -> dict:
    """Return branch role/user permission grants and plan eligibility for Owner management UI."""
    target_role = str(args.get("role_code") or "senior_employee").strip().lower()
    if target_role not in OWNER_STAFF_ROLES:
        raise ApiError(400, "INVALID_ROLE", "role_code must be employee, senior_employee, or manager")
    raw_uid = args.get("user_id", "0")
    try:
        target_user_id = int(raw_uid)
    except (TypeError, ValueError):
        raise ApiError(400, "INVALID_INPUT", "Invalid user_id") from None
    if target_user_id < 0:
        raise ApiError(400, "INVALID_INPUT", "Invalid user_id")

    from app.core import feature_policy
    with get_engine().connect() as db:
        scope, plan, _, _ = _require_designated_owner_device(
            db, session,
            ("admin.access_security.role_permission_matrix", "admin.view"),
        )
        features = db.execute(text("""
            SELECT f.feature_id, f.feature_code, f.feature_name, f.feature_group,
                   f.status, f.min_plan_level, f.is_system_owner_only,
                   e.is_enabled AS entitlement, b.is_enabled AS branch_override
            FROM org_features f
            LEFT JOIN org_plan_entitlements e
              ON e.feature_id=f.feature_id AND e.plan_id=:pid
            LEFT JOIN org_branch_feature_overrides b
              ON b.feature_id=f.feature_id AND b.tenant_id=:tid AND b.branch_id=:bid
            ORDER BY f.feature_code ASC
        """), {**scope, "pid": plan["plan_id"]}).mappings().all()
        mod_overrides = dict(db.execute(text("""
            SELECT module_code, is_enabled FROM org_branch_module_overrides
            WHERE tenant_id=:tid AND branch_id=:bid
        """), scope).all())
        rules = db.execute(text("""
            SELECT branch_id, user_id, role_code, feature_id, is_allowed
            FROM org_tenant_role_permissions
            WHERE tenant_id=:tid AND branch_id IN (0, :bid)
              AND user_id IN (0, :tuid) AND role_code=:role
        """), {**scope, "tuid": target_user_id, "role": target_role}).mappings().all()
        rule_list = [dict(r, tenant_id=scope["tid"]) for r in rules]
        owner_rules = [
            dict(r, tenant_id=scope["tid"])
            for r in db.execute(text("""
                SELECT branch_id, user_id, role_code, feature_id, is_allowed
                FROM org_tenant_role_permissions
                WHERE tenant_id=:tid AND branch_id IN (0, :bid)
                  AND user_id IN (0, :uid) AND role_code='owner'
            """), scope).mappings().all()
        ]
        role_defaults = feature_policy.load_role_defaults(db)

        items = []
        for f in features:
            fd = dict(f)
            mc = feature_policy.module_for_feature(fd)
            owner_dec = feature_policy.evaluate(
                fd, plan, fd.get("entitlement"), fd.get("branch_override"),
                {"owner"}, owner_rules,
                tenant_id=scope["tid"], branch_id=scope["bid"],
                user_id=scope["uid"], module_override=mod_overrides.get(mc),
                role_defaults=role_defaults,
            )
            dec = feature_policy.evaluate(
                fd, plan, fd.get("entitlement"), fd.get("branch_override"),
                {target_role}, rule_list,
                tenant_id=scope["tid"], branch_id=scope["bid"],
                user_id=target_user_id, module_override=mod_overrides.get(mc),
                role_defaults=role_defaults,
            )
            # Owner can only grant/modify features that Owner themselves can access.
            items.append({
                "feature_id": int(fd["feature_id"]),
                "feature_code": fd["feature_code"],
                "feature_name": fd["feature_name"] or fd["feature_code"],
                "feature_group": fd["feature_group"] or mc,
                "module_code": mc,
                "eligible": bool(owner_dec.allowed),
                "allowed": bool(dec.allowed and owner_dec.allowed),
                "reason_code": dec.reason_code if owner_dec.allowed else owner_dec.reason_code,
            })
    return {
        "tenant_id": scope["tid"],
        "branch_id": scope["bid"],
        "role_code": target_role,
        "user_id": target_user_id,
        "features": items,
    }


def owner_update_permissions(session: dict, body: dict) -> dict:
    """Designated Owner Device updates org_tenant_role_permissions within branch plan ceiling."""
    target_role = str(body.get("target_role") or "").strip().lower()
    target_user_id = body.get("target_user_id", 0)
    grants = body.get("grants")
    reason = str(body.get("reason") or "").strip()

    if target_role not in OWNER_STAFF_ROLES:
        raise ApiError(400, "INVALID_ROLE", "target_role must be employee, senior_employee, or manager")
    if target_user_id is None:
        target_user_id = 0
    if type(target_user_id) is not int or target_user_id < 0:
        raise ApiError(400, "INVALID_INPUT", "target_user_id must be 0 or a valid branch user ID")
    if not isinstance(grants, dict) or not grants or len(grants) > 200:
        raise ApiError(400, "INVALID_INPUT", "Provide 1 to 200 feature grants")
    if not reason or len(reason) > 240:
        raise ApiError(400, "REASON_REQUIRED", "Provide a reason (1 to 240 characters)")
    for k, v in grants.items():
        if not isinstance(k, str) or not k.strip() or type(v) is not bool:
            raise ApiError(400, "INVALID_INPUT", "Each grant must map feature_code -> boolean")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    with engine.begin() as db:
        scope, plan, _, _ = _require_designated_owner_device(
            db, session,
            ("admin.access_security.function_permission_policy", "admin.manage"),
        )
        if target_user_id > 0:
            member = db.execute(text("""
                SELECT u.user_id FROM org_user_branches ub
                JOIN org_users u ON u.user_id=ub.user_id AND u.tenant_id=ub.tenant_id
                WHERE ub.tenant_id=:tid AND ub.branch_id=:bid AND ub.user_id=:tuid
                  AND ub.status='active' AND u.status='active'
                  AND ub.access_from<=:now AND (ub.access_until IS NULL OR ub.access_until>:now)
                LIMIT 1
            """), {**scope, "tuid": target_user_id, "now": now}).first()
            if member is None:
                raise ApiError(404, "STAFF_NOT_FOUND", "Target staff user is not active in this branch")

        codes = sorted(grants.keys())
        ph = ",".join(f":c{i}" for i in range(len(codes)))
        cparams = {f"c{i}": code for i, code in enumerate(codes)}
        frows = db.execute(text(f"""
            SELECT feature_id, feature_code FROM org_features
            WHERE feature_code IN ({ph})
        """), cparams).mappings().all()
        code_to_id = {r["feature_code"]: int(r["feature_id"]) for r in frows}
        unknown = [c for c in codes if c not in code_to_id]
        if unknown:
            raise ApiError(400, "UNKNOWN_FEATURE", f"Unregistered feature code(s): {', '.join(unknown[:5])}")

        # Enforce strict plan/branch/module ceiling for every grant=True.
        grant_true_ids = [code_to_id[c] for c, val in grants.items() if val is True]
        _check_branch_feature_ceiling(db, scope, plan, grant_true_ids)

        updated_count = 0
        for code, allowed_bool in grants.items():
            fid = code_to_id[code]
            allowed_int = 1 if allowed_bool else 0
            existing = db.execute(text("""
                SELECT is_allowed FROM org_tenant_role_permissions
                WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:tuid
                  AND role_code=:role AND feature_id=:fid
            """), {
                "tid": scope["tid"], "bid": scope["bid"], "tuid": target_user_id,
                "role": target_role, "fid": fid,
            }).mappings().first()
            if existing is None:
                db.execute(text("""
                    INSERT INTO org_tenant_role_permissions
                    (tenant_id, branch_id, user_id, role_code, feature_id, is_allowed, updated_at)
                    VALUES (:tid, :bid, :tuid, :role, :fid, :allowed, :now)
                """), {
                    "tid": scope["tid"], "bid": scope["bid"], "tuid": target_user_id,
                    "role": target_role, "fid": fid, "allowed": allowed_int, "now": now,
                })
                updated_count += 1
            elif int(existing["is_allowed"]) != allowed_int:
                db.execute(text("""
                    UPDATE org_tenant_role_permissions
                    SET is_allowed=:allowed, updated_at=:now
                    WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:tuid
                      AND role_code=:role AND feature_id=:fid
                """), {
                    "allowed": allowed_int, "now": now, "tid": scope["tid"],
                    "bid": scope["bid"], "tuid": target_user_id,
                    "role": target_role, "fid": fid,
                })
                updated_count += 1

        work_uid = _record_ops_work_item(
            db, scope, source_kind="POLICY_CHANGE",
            source_uid=f"user:{target_user_id}" if target_user_id else f"role:{target_role}",
            action_code="UPDATE_ROLE_PERMISSIONS", state="COMPLETED",
            reason=reason,
            assignee_uid=f"user:{target_user_id}" if target_user_id else None,
            now_ms=now_ms,
        )
        _write_org_audit(db, scope, "OWNER_UPDATE_PERMISSIONS", "success", "UPDATED")

    return {
        "target_role": target_role,
        "target_user_id": target_user_id,
        "updated_count": updated_count,
        "requested_count": len(grants),
        "work_item_uid": work_uid,
    }


def get_branch_settings(session: dict) -> dict:
    """Read branch-scoped replicated settings from ops_branch_settings."""
    from app.core.business_access import load_business_policy
    from app.modules.devices.system_sync import read_branch_settings
    with get_engine().connect() as db:
        scope, _, _ = load_business_policy(db, session)
        settings = read_branch_settings(db, scope)
    return {
        "tenant_id": scope["tid"],
        "branch_id": scope["bid"],
        "settings": settings,
    }


def put_branch_settings(session: dict, body: dict) -> dict:
    """Persist approved branch settings to ops_branch_settings and emit v2 replica log."""
    from app.core.business_access import load_business_policy
    from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
    from app.modules.sync import service as sync_service

    setting_code = str(body.get("setting_code") or "").strip()
    value = body.get("value")
    if setting_code not in REPLICABLE_BRANCH_SETTING_KEYS:
        raise ApiError(
            400, "UNSUPPORTED_SETTING",
            "Only approved replicable branch settings can be synced (device-local printers stay local)",
        )
    if not isinstance(value, dict):
        raise ApiError(400, "INVALID_INPUT", "value must be a JSON object")

    engine = get_engine()
    now = _utc_now()
    now_ms = _now_ms()
    setting_feature_map = {
        "admin.business.tax_defaults": ("admin.business_settings.tax_defaults", "admin.manage"),
        "admin.business.financial_period": ("admin.business_settings.financial_period", "admin.manage"),
        "admin.business.invoice_numbering": ("admin.business_settings.invoice_numbering", "admin.manage"),
        "admin.business.receipt_template": ("admin.business_settings.receipt_template", "admin.manage"),
        "admin.business.locale_defaults": ("admin.business_settings.settings_validation", "admin.manage"),
        "admin.security.session_policy": ("admin.access_security.session_timeout_policy", "admin.manage"),
        "inventory.stock_policy": (
            "inventory.stock_balance.open",
            "inventory.manage",
            "admin.business_settings.settings_validation",
            "admin.manage",
        ),
    }
    with engine.begin() as db:
        scope, _, decisions = load_business_policy(db, session)
        assign = db.execute(text("""
            SELECT role_code FROM org_user_branches
            WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid
              AND status='active'
              AND access_from<=:now AND (access_until IS NULL OR access_until>:now)
            LIMIT 1
        """), {**scope, "now": now}).first()
        if assign is None:
            _write_org_audit(db, scope, "UPDATE_BRANCH_SETTINGS", "denied", "ASSIGNMENT_INACTIVE")
            raise ApiError(403, "ROLE_DENIED", "Active branch assignment required")
        candidates = setting_feature_map.get(setting_code, ("admin.manage",))
        matched_any = False
        allowed_write = False
        for code in candidates:
            dec = decisions.get(code)
            if dec is not None:
                matched_any = True
                if dec.allowed:
                    allowed_write = True
                    break
        has_canonical_admin = any(
            isinstance(k, str) and k.startswith("admin.") and k.count(".") == 2
            for k in decisions.keys()
        )
        if (matched_any and not allowed_write) or (not matched_any and has_canonical_admin):
            _write_org_audit(db, scope, "UPDATE_BRANCH_SETTINGS", "denied", "FEATURE_DENIED")
            raise ApiError(403, "FEATURE_DENIED",
                           f"Write permission required for {setting_code}")
        record_uid, cfg_ver = _upsert_ops_branch_setting(db, scope, setting_code, value, now_ms)
        # Also mirror into Business Sync v2 change log when v2 schema is installed
        # so counterpart devices using v2 pull receive the exact same revision.
        sync_service.record_direct_branch_setting_change(
            db, scope, setting_code, value, cfg_ver, now_ms, engine=engine
        )
        _write_org_audit(db, scope, "UPDATE_BRANCH_SETTINGS", "success", "SAVED")

    return {
        "tenant_id": scope["tid"],
        "branch_id": scope["bid"],
        "record_uid": record_uid,
        "setting_code": setting_code,
        "config_version": cfg_ver,
        "value": value,
    }


def owner_create_work_item(session: dict, body: dict) -> dict:
    """Stage/record an Owner-governed administrative work item (e.g. CATALOG_CHANGE)."""
    source_kind = str(body.get("source_kind") or "").strip().upper()
    source_uid = str(body.get("source_uid") or "").strip()
    action_code = str(body.get("action_code") or "").strip().upper()
    reason = str(body.get("reason") or "").strip()
    if source_kind not in ("CATALOG_CHANGE", "POLICY_CHANGE", "LICENSE_ROTATION"):
        raise ApiError(400, "INVALID_INPUT", "Unsupported work item source_kind")
    if not source_uid or len(source_uid) > 128 or not action_code or len(action_code) > 64:
        raise ApiError(400, "INVALID_INPUT", "Valid source_uid and action_code required")
    if not reason or len(reason) > 240:
        raise ApiError(400, "REASON_REQUIRED", "Provide a reason (1 to 240 characters)")

    now_ms = _now_ms()
    with get_engine().begin() as db:
        scope, _, _, _ = _require_designated_owner_device(
            db, session,
            ("admin.system_maintenance.safe_cache_cleanup", "admin.manage"),
        )
        work_uid = _record_ops_work_item(
            db, scope, source_kind=source_kind, source_uid=source_uid,
            action_code=action_code, state="PENDING_REVIEW", reason=reason,
            now_ms=now_ms,
        )
        if work_uid is None:
            raise ApiError(503, "WORK_ITEMS_SCHEMA_REQUIRED", "ops_work_items table is not installed")
        _write_org_audit(db, scope, "OWNER_WORK_ITEM", "success", "CREATED")

    return {
        "record_uid": work_uid,
        "source_kind": source_kind,
        "source_uid": source_uid,
        "action_code": action_code,
        "state": "PENDING_REVIEW",
    }
