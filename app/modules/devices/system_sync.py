"""Lightweight hourly device system snapshot; no business/announcement queue.

This is an authenticated read-only projection. It never grants a permission,
modifies a license, accepts a client-controlled scope, or writes financial rows.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect, text

from app.core.business_access import load_business_policy, policy_snapshot
from app.core.database import get_engine
from app.core.device_crypto import lease_key_id, sign_write_lease
from app.core.errors import ApiError
from app.core.feature_policy import MODULES, module_from_group


# Existing Flutter asset IDs differ slightly from canonical permission groups.
FLUTTER_MODULE_KEYS = {
    "dashboard": "dashboard",
    "sales": "sales",
    "purchase": "purchase",
    "supplier": "suppliers",
    "customer": "customers",
    "inventory": "inventory",
    "cash": "cash",
    "assets": "assets",
    "admin": "administration",
    "expense": "expenses",
    "returns": "returns",
    "employee": "employees",
    "orders": "orders",
    "branches": "branches",
    "reports": "reports",
}
assert set(FLUTTER_MODULE_KEYS) == MODULES

REVISION_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$")


def _revision(value, field):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not REVISION_RE.fullmatch(value):
        raise ApiError(400, "INVALID_SYSTEM_SYNC_QUERY", f"Invalid {field}")
    return value


def _version(value):
    if not isinstance(value, str) or not VERSION_RE.fullmatch(value):
        raise ApiError(400, "INVALID_APP_VERSION", "Expected app_version=major.minor.patch")
    return tuple(int(part) for part in value.split("."))


def _utc(value):
    if not isinstance(value, datetime):
        raise ApiError(503, "SYSTEM_SYNC_UNAVAILABLE", "License expiry is unavailable")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _hash(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _catalog(db, decisions):
    """Module catalog = ALL distinct org_features.feature_group values.

    No feature status, plan, role, permission, or group WHERE filter is used
    for discovering module rows. Access policy only supplies enabled=0/1 and
    reason_code; it never decides whether a group exists in the catalog.
    """
    rows = db.execute(text("""
        SELECT feature_code,feature_name,feature_group
        FROM org_features ORDER BY feature_group,feature_code
    """)).mappings().all()

    modules = {}
    features = []
    feature_codes = set()
    for row in rows:
        code = row["feature_code"]
        group = row["feature_group"]
        title = group.strip() if isinstance(group, str) and group.strip() else "Uncategorized"
        canonical = module_from_group(group)
        key = FLUTTER_MODULE_KEYS.get(canonical, canonical)
        if (not isinstance(code, str) or not code.strip() or len(code) > 255
                or code in feature_codes):
            raise ApiError(503, "SYSTEM_CATALOG_INVALID", "Invalid org_features identity")
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
            raise ApiError(503, "SYSTEM_CATALOG_INVALID", "Invalid feature group identity")
        feature_codes.add(code)
        item = modules.get(key)
        if item is None:
            item = {"module_key": key, "title": title, "enabled": False}
            modules[key] = item
        elif item["title"] != title:
            # Never silently coalesce two genuinely different group names.
            raise ApiError(503, "SYSTEM_CATALOG_COLLISION", "Feature groups have colliding keys")

        # The existing policy already enforces plan entitlements, branch
        # overrides, user/role grants and system-owner restrictions.
        decision = decisions.get(code)
        allowed = bool(decision.allowed) if decision is not None else False
        if allowed:
            item["enabled"] = True
        features.append({
            "module_key": key,
            "feature_key": code,
            "feature_name": row["feature_name"],
            "feature_group": title,
            "enabled": allowed,
            "reason_code": decision.reason_code if decision is not None
                           else "POLICY_DECISION_MISSING",
        })
    return (
        [modules[key] for key in sorted(modules)],
        sorted(features, key=lambda item: item["feature_key"]),
    )


def _current_plan(db, policy, expiry):
    """Read only quotas that really exist in org_plans; never invent staff/product limits.

    plan_id comes from load_business_policy() for the authenticated active
    device's active branch/license, not from client-provided parameters.
    """
    plan_id = policy.get("plan_id")
    if type(plan_id) is not int or plan_id <= 0:
        raise ApiError(503, "SYSTEM_PLAN_UNAVAILABLE", "Current plan ID is unavailable")
    row = db.execute(text("""
        SELECT plan_code,plan_name,device_limit,status
        FROM org_plans WHERE plan_id=:pid AND status='active'
    """), {"pid": plan_id}).mappings().first()
    if row is None:
        raise ApiError(503, "SYSTEM_PLAN_UNAVAILABLE", "Current plan is unavailable")
    code, name, status, limit = (
        row["plan_code"], row["plan_name"], row["status"], row["device_limit"]
    )
    if (not isinstance(code, str) or not code.strip()
            or code != policy.get("plan_code")
            or not isinstance(name, str) or not name.strip()
            or status != "active" or type(limit) is not int or limit < 1):
        raise ApiError(503, "SYSTEM_PLAN_UNAVAILABLE", "Invalid current plan data")
    plan = {
        "code": code,
        "name": name,
        "status": "ACTIVE",
        "valid_until": expiry.isoformat(),
    }
    # Confirmed schema only has a device limit. An absent employee/product
    # quota means unknown, NOT zero and NOT unlimited.
    limits = {"devices": limit}
    return plan, limits


MAX_BRANCH_DEVICES = 100
MAX_BRANCH_USERS = 300


def _branch_roster(db, scope, now):
    """Live branch roster. No installation secrets, passwords, phone or email.

    The WHERE clauses are derived exclusively from authenticated session scope.
    Disabled/revoked devices and expired user assignments are not broadcast.
    """
    devices_rows = db.execute(text("""
        SELECT device_id, device_label, platform, status
        FROM org_devices
        WHERE tenant_id=:tid AND branch_id=:bid
          AND status='active' AND revoked_at IS NULL
        ORDER BY device_id LIMIT :size
    """), {**scope, "size": MAX_BRANCH_DEVICES + 1}).mappings().all()
    if len(devices_rows) > MAX_BRANCH_DEVICES:
        raise ApiError(503, "SYSTEM_ROSTER_TOO_LARGE",
                       "Branch device list exceeds its supported bound")
    devices = [{
        "device_id": int(row["device_id"]),
        "label": (row["device_label"] or "").strip() or "POS Device",
        "platform": row["platform"],
        "status": row["status"],
    } for row in devices_rows]

    # Older isolated installations may lack optional staff profile metadata;
    # role/id/status still work without exposing a login email.
    has_profiles = inspect(db).has_table("org_staff_profiles")
    profile_join = ("LEFT JOIN org_staff_profiles p "
                    "ON p.tenant_id=b.tenant_id AND p.user_id=b.user_id"
                    if has_profiles else "")
    profile_name = "p.display_name" if has_profiles else "NULL"
    user_rows = db.execute(text(f"""
        SELECT b.user_id, b.role_code, u.status AS user_status,
               {profile_name} AS display_name
        FROM org_user_branches b
        JOIN org_users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id
        {profile_join}
        WHERE b.tenant_id=:tid AND b.branch_id=:bid
          AND b.status='active'
          AND u.status IN ('active','disabled')
          AND b.access_from<=:now
          AND (b.access_until IS NULL OR b.access_until>:now)
        ORDER BY b.user_id LIMIT :size
    """), {
        **scope, "now": now.replace(tzinfo=None),
        "size": MAX_BRANCH_USERS + 1,
    }).mappings().all()
    if len(user_rows) > MAX_BRANCH_USERS:
        raise ApiError(503, "SYSTEM_ROSTER_TOO_LARGE",
                       "Branch user list exceeds its supported bound")
    users = [{
        "user_id": int(row["user_id"]),
        "display_name": (row["display_name"] or "").strip() or f"User {row['user_id']}",
        "role_code": row["role_code"],
        "status": row["user_status"],
    } for row in user_rows]
    return devices, users


def _app_update_notices(db, *, platform, app_version, now):
    # Migration is additive. Missing optional table does not break activation
    # or module refresh; it is explicitly reported as not configured.
    if not inspect(db).has_table("org_system_notices"):
        return [], False
    rows = db.execute(text("""
        SELECT notice_key,title,message,target_version,dismiss_policy,
               starts_at,ends_at
        FROM org_system_notices
        WHERE notice_type='APP_UPDATE' AND is_active=1
          AND platform IN ('all',:platform)
        ORDER BY notice_id DESC LIMIT 51
    """), {"platform": platform}).mappings().all()
    if len(rows) > 50:
        raise ApiError(503, "SYSTEM_NOTICES_LIMIT", "Too many active system notices")
    items = []
    for row in rows:
        target = row["target_version"]
        target_tuple = _version(target)
        if app_version >= target_tuple:
            continue
        starts, ends = row["starts_at"], row["ends_at"]
        if starts is not None and _utc(starts) > now:
            continue
        if ends is not None and _utc(ends) <= now:
            continue
        items.append({
            "id": f"app-update:{row['notice_key']}:{target}",
            "kind": "app_update",
            "title": row["title"],
            "message": row["message"],
            "dismiss_policy": row["dismiss_policy"],
            "condition": {"until_app_version": target},
        })
    return items, True


def _maybe_signed_write_lease(scope, plan, decisions, device_row, expiry, now):
    installation_uid = device_row.get("installation_instance_id")
    if not isinstance(installation_uid, str) or not installation_uid.strip():
        return None
    _, _, policy_rev = policy_snapshot(scope, plan, decisions)
    assignment_expiries = [
        _utc(v) for v in (plan.get("assignment_expiries") or []) if v is not None
    ]
    lease_expiry = min([now + timedelta(hours=24), expiry] + assignment_expiries)
    if lease_expiry <= now:
        return None
    now_ms = int(now.timestamp() * 1000)
    expires_ms = int(lease_expiry.timestamp() * 1000)
    allowed_functions = sorted(
        code for code, decision in decisions.items() if getattr(decision, "allowed", False)
    )
    try:
        payload = {
            "v": 1,
            "purpose": "business_write",
            "key_id": lease_key_id(),
            "tenant_uid": str(scope["tid"]),
            "branch_uid": str(scope["bid"]),
            "device_uid": str(scope["did"]),
            "installation_uid": installation_uid.strip(),
            "actor_uid": str(scope["uid"]),
            "policy_revision": policy_rev,
            "issued_ms": now_ms,
            "server_time_ms": now_ms,
            "expires_ms": expires_ms,
            "functions": allowed_functions,
        }
        return sign_write_lease(payload)
    except RuntimeError:
        # Lease signing key not configured in this environment.
        return None


def snapshot(session, *, catalog_revision=None, notices_revision=None, app_version="1.0.0"):
    if not isinstance(session, dict):
        raise ApiError(401, "AUTH_REQUIRED", "Device authentication required")
    known_catalog = _revision(catalog_revision, "catalog_revision")
    known_notices = _revision(notices_revision, "notices_revision")
    version = _version(app_version)

    with get_engine().connect() as db:
        scope, plan, decisions = load_business_policy(db, session)
        row = db.execute(text("""
            SELECT platform,activation_claimed_at,status,revoked_at,
                   installation_instance_id
            FROM org_devices
            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:did
        """), scope).mappings().first()
        if (row is None or row["activation_claimed_at"] is None
                or row["status"] != "active" or row["revoked_at"] is not None):
            raise ApiError(403, "DEVICE_DISABLED", "Activated device is unavailable")
        expiry = _utc(plan["license_valid_until"])
        now = datetime.now(timezone.utc)
        if expiry <= now:
            raise ApiError(403, "LICENSE_EXPIRED", "License has expired")
        days_remaining = (expiry - now).days + int((expiry - now).seconds > 0)

        modules, features = _catalog(db, decisions)
        branch_devices, branch_users = _branch_roster(db, scope, now)
        plan_snapshot, plan_limits = _current_plan(db, plan, expiry)
        signed_write_lease = _maybe_signed_write_lease(
            scope, plan, decisions, row, expiry, now
        )
        # Share the existing catalog revision request parameter. This keeps
        # the route backwards-compatible and avoids adding a poll/API call.
        catalog_hash = _hash({
            "modules": modules, "features": features,
            "branch_devices": branch_devices, "branch_users": branch_users,
            "plan": plan_snapshot, "plan_limits": plan_limits,
        })
        platform = row["platform"]
        if platform not in ("android", "windows"):
            platform = "all"
        notices, configured = _app_update_notices(db, platform=platform,
                                                  app_version=version, now=now)
        if 0 < days_remaining <= 30:
            notices.append({
                "id": f"license-renewal:{scope['did']}:{expiry.date().isoformat()}",
                "kind": "license_renewal",
                "title": "License Renewal Reminder",
                "message": f"Your KALLAH license expires in {days_remaining} day(s).",
                "dismiss_policy": "repeat",
                "condition": {
                    "license_expires_at": expiry.isoformat(),
                    "max_days_remaining": 30,
                },
            })
        notices_hash = _hash(notices)

        # A single lightweight request, with optional changed snapshots only.
        catalog_changed = known_catalog != catalog_hash
        notices_changed = known_notices != notices_hash
        result = {
            "contract": 1,
            "activated": True,
            "tenant_id": scope["tid"],
            "branch_id": scope["bid"],
            "device_id": scope["did"],
            "license_expires_at": expiry.isoformat(),
            "catalog_revision": catalog_hash,
            "catalog_changed": catalog_changed,
            "modules": modules if catalog_changed else None,
            "features": features if catalog_changed else None,
            "branch_devices": branch_devices if catalog_changed else None,
            "branch_users": branch_users if catalog_changed else None,
            "plan": plan_snapshot if catalog_changed else None,
            "plan_limits": plan_limits if catalog_changed else None,
            "notices_revision": notices_hash,
            "notices_changed": notices_changed,
            "notices": notices if notices_changed else None,
            "app_updates_configured": configured,
        }
        if signed_write_lease is not None:
            result["signed_write_lease"] = signed_write_lease
        return result
