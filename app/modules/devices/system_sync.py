"""Lightweight hourly device system snapshot; no business/announcement queue.

This is an authenticated read-only projection. It never grants a permission,
modifies a license, accepts a client-controlled scope, or writes financial rows.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from sqlalchemy import inspect, text

from app.core.business_access import load_business_policy
from app.core.database import get_engine
from app.core.errors import ApiError
from app.core.feature_policy import MODULES, module_for_feature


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


def _catalog(decisions):
    # Only effective allowed/denied values from the existing live policy are
    # presented. A cached widget can never become an authorization grant.
    features = []
    enabled = {code: False for code in FLUTTER_MODULE_KEYS}
    for code, decision in sorted(decisions.items()):
        module = module_for_feature({"feature_code": code})
        if module not in FLUTTER_MODULE_KEYS:
            continue
        local_key = FLUTTER_MODULE_KEYS[module]
        feature = {
            "module_key": local_key,
            "feature_key": code,
            "enabled": bool(decision.allowed),
            "reason_code": decision.reason_code,
        }
        features.append(feature)
        if decision.allowed:
            enabled[module] = True
    modules = [{"module_key": FLUTTER_MODULE_KEYS[key], "enabled": enabled[key]}
               for key in sorted(FLUTTER_MODULE_KEYS)]
    return modules, features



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
          AND activation_claimed_at IS NOT NULL
          AND status='active' AND revoked_at IS NULL
        ORDER BY device_id LIMIT :size
    """), {**scope, "size": MAX_BRANCH_DEVICES + 1}).mappings().all()
    if len(devices_rows) > MAX_BRANCH_DEVICES:
        raise ApiError(503, "SYSTEM_ROSTER_TOO_LARGE",
                       "Branch device list exceeds its supported bound")
    devices = [{
        "device_id": int(row["device_id"]),
        "label": (row["device_label"] or "").strip() or f"Device {row['device_id']}",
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


def snapshot(session, *, catalog_revision=None, notices_revision=None, app_version="1.0.0"):
    if not isinstance(session, dict):
        raise ApiError(401, "AUTH_REQUIRED", "Device authentication required")
    known_catalog = _revision(catalog_revision, "catalog_revision")
    known_notices = _revision(notices_revision, "notices_revision")
    version = _version(app_version)

    with get_engine().connect() as db:
        scope, plan, decisions = load_business_policy(db, session)
        row = db.execute(text("""
            SELECT platform,activation_claimed_at,status,revoked_at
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

        modules, features = _catalog(decisions)
        branch_devices, branch_users = _branch_roster(db, scope, now)
        # Share the existing catalog revision request parameter. This keeps
        # the route backwards-compatible and avoids adding a poll/API call.
        catalog_hash = _hash({
            "modules": modules, "features": features,
            "branch_devices": branch_devices, "branch_users": branch_users,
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
        return {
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
            "notices_revision": notices_hash,
            "notices_changed": notices_changed,
            "notices": notices if notices_changed else None,
            "app_updates_configured": configured,
        }
