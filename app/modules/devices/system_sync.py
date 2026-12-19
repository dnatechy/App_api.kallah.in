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
    """Return the Hosting-owned module master and its feature rows."""
    module_rows = db.execute(text("""
        SELECT module_id,module_code,module_key,module_title,feature_group,
               group_key,icon_key,display_order,status
        FROM org_modules
        ORDER BY display_order,module_key
    """)).mappings().all()
    if not module_rows or len(module_rows) > 1000:
        raise ApiError(503, "SYSTEM_CATALOG_INVALID", "Module catalogue is unavailable")

    modules = {}
    module_codes = set()
    for row in module_rows:
        key, code = row["module_key"], row["module_code"]
        title, group = row["module_title"], row["feature_group"]
        group_key, icon = row["group_key"], row["icon_key"]
        order, status = row["display_order"], row["status"]
        if (type(row["module_id"]) is not int or row["module_id"] <= 0
                or not isinstance(key, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key)
                or not isinstance(code, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code)
                or key in modules or code in module_codes
                or not isinstance(title, str) or not title.strip() or len(title) > 120
                or not isinstance(group, str) or not group.strip() or len(group) > 120
                or group_key not in ("YOUR SHOP", "DAILY OPERATIONS",
                                     "PEOPLE & PARTNERS", "BUSINESS MANAGEMENT")
                or not isinstance(icon, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", icon)
                or type(order) is not int or order < 0 or order > 9999
                or status not in ("active", "disabled")):
            raise ApiError(503, "SYSTEM_CATALOG_INVALID", "Invalid org_modules metadata")
        module_codes.add(code)
        modules[key] = {
            "module_key": key,
            "title": title.strip(),
            "group_key": group_key,
            "icon_key": icon,
            "display_order": order,
            "enabled": False,
            "_module_code": code,
            "_feature_group": group.strip(),
            "_status": status,
        }

    feature_rows = db.execute(text("""
        SELECT f.feature_code,f.feature_name,f.feature_group,
               m.module_code,m.module_key,m.feature_group AS module_feature_group,
               m.status AS module_status
        FROM org_features f
        LEFT JOIN org_modules m
          ON m.module_id=f.module_id
          OR (f.module_id IS NULL AND
              m.feature_group=COALESCE(NULLIF(TRIM(f.feature_group),''),'Uncategorized'))
        ORDER BY f.feature_group,f.feature_code
    """)).mappings().all()
    features = []
    feature_codes = set()
    for row in feature_rows:
        code, module_key = row["feature_code"], row["module_key"]
        group = (row["feature_group"] or "").strip() or "Uncategorized"
        module = modules.get(module_key) if isinstance(module_key, str) else None
        if (not isinstance(code, str) or not code.strip() or len(code) > 255
                or code in feature_codes or module is None
                or row["module_code"] != module["_module_code"]
                or group != module["_feature_group"]):
            raise ApiError(503, "SYSTEM_CATALOG_INVALID",
                           "Feature is not linked to one authoritative module")
        feature_codes.add(code)
        decision = decisions.get(code)
        allowed = bool(decision and getattr(decision, "allowed", False))
        reason_code = getattr(decision, "reason_code", "POLICY_DECISION_MISSING")
        if module["_status"] != "active":
            allowed = False
            reason_code = "MODULE_DISABLED"
        if allowed:
            module["enabled"] = True
        features.append({
            "module_key": module_key,
            "feature_key": code,
            "feature_name": (row["feature_name"] or "").strip() or code,
            "feature_group": group,
            "enabled": allowed,
            "reason_code": reason_code,
        })

    public_modules = [
        {key: value for key, value in item.items() if not key.startswith("_")}
        for item in sorted(modules.values(),
                           key=lambda item: (item["display_order"], item["module_key"]))
    ]
    return public_modules, sorted(features, key=lambda item: item["feature_key"])


def _tenant_business(db, scope):
    """Resolve only the authenticated branch's tenant display name."""
    row = db.execute(text("""
        SELECT tenant_name
        FROM org_tenants
        WHERE tenant_id=:tid AND branch_id=:bid
          AND tenant_status='active' AND branch_status='active'
    """), scope).mappings().first()
    name = row["tenant_name"] if row is not None else None
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        raise ApiError(503, "SYSTEM_BUSINESS_UNAVAILABLE",
                       "Current tenant business name is unavailable")
    return {"tenant_name": name.strip()}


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
    # Confirmed schema only has a device limit. Omitted row-cap keys do not
    # require an online lookup or block local imports. POS checks explicit
    # cached caps against SQLite counts; role/feature/write-lease rules remain.
    limits = {"devices": limit}
    return plan, limits


MAX_BRANCH_DEVICES = 100
MAX_BRANCH_USERS = 300

REPLICABLE_BRANCH_SETTING_KEYS = frozenset({
    "admin.business.tax_defaults",
    "admin.business.financial_period",
    "admin.business.invoice_numbering",
    "admin.business.receipt_template",
    "admin.business.locale_defaults",
    "admin.security.session_policy",
    "inventory.stock_policy",
    "inventory.print_categories",
    "inventory.product_print_rules",
    "ext.feature_config",
})


def _has_table_safe(db, table_name: str) -> bool:
    try:
        return bool(inspect(db).has_table(table_name))
    except Exception:
        return False


def _active_owner_eligible_device_ids(db, scope) -> set[int]:
    """Return active, claimed, non-revoked branch devices bound to an active Owner."""
    eligible: set[int] = set()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if _has_table_safe(db, "org_auth_sessions"):
        try:
            rows = db.execute(text("""
                SELECT DISTINCT d.device_id
                FROM org_devices d
                JOIN org_auth_sessions s
                  ON s.device_id=d.device_id AND s.tenant_id=d.tenant_id
                 AND s.branch_id=d.branch_id AND s.revoked_at IS NULL
                JOIN org_user_branches ub
                  ON ub.user_id=s.user_id AND ub.tenant_id=s.tenant_id
                 AND ub.branch_id=s.branch_id AND ub.status='active'
                 AND ub.role_code='owner'
                 AND ub.access_from<=:now AND (ub.access_until IS NULL OR ub.access_until>:now)
                JOIN org_users u
                  ON u.user_id=s.user_id AND u.tenant_id=s.tenant_id AND u.status='active'
                WHERE d.tenant_id=:tid AND d.branch_id=:bid
                  AND d.status='active' AND d.revoked_at IS NULL
                  AND d.activation_claimed_at IS NOT NULL
            """), {**scope, "now": now}).scalars().all()
            eligible.update(int(r) for r in rows)
        except Exception:
            pass
    # Also check explicit security.device_assignments mapped to an active owner.
    try:
        assignments = read_device_assignments(db, scope)
        if assignments:
            owner_uids = set(int(u) for u in db.execute(text("""
                SELECT ub.user_id FROM org_user_branches ub
                JOIN org_users u ON u.user_id=ub.user_id AND u.tenant_id=ub.tenant_id
                WHERE ub.tenant_id=:tid AND ub.branch_id=:bid
                  AND ub.status='active' AND ub.role_code='owner' AND u.status='active'
                  AND ub.access_from<=:now AND (ub.access_until IS NULL OR ub.access_until>:now)
            """), {**scope, "now": now}).scalars().all())
            owner_assigned_dids = [did for did, uid in assignments.items() if uid in owner_uids]
            if owner_assigned_dids:
                ph = ",".join(f":d{i}" for i in range(len(owner_assigned_dids)))
                dparams = {f"d{i}": did for i, did in enumerate(owner_assigned_dids)}
                active_rows = db.execute(text(f"""
                    SELECT device_id FROM org_devices
                    WHERE tenant_id=:tid AND branch_id=:bid AND device_id IN ({ph})
                      AND status='active' AND revoked_at IS NULL
                      AND activation_claimed_at IS NOT NULL
                """), {**scope, **dparams}).scalars().all()
                eligible.update(int(r) for r in active_rows)
    except Exception:
        pass
    return eligible


def resolve_owner_device_policy(db, scope) -> dict:
    """Resolve effective POS Owner Device Policy for a branch.

    Backward-compatible with legacy `{"device_id": 2023}` (single mode) and
    extended `{"device_id": 2023, "mode": "multiple", "additional_owner_device_ids": [2019]}`.
    Every authorized device is validated against active claimed org_devices in the
    exact tenant+branch AND verified active Owner assignment (never Senior Employee).
    """
    mode = "single"
    primary_id: int | None = None
    raw_additional: list[int] = []
    config_version = 0
    updated_at_ms: int | None = None
    updated_by: str | None = None

    owner_eligible = _active_owner_eligible_device_ids(db, scope)

    if _has_table_safe(db, "ops_branch_settings"):
        try:
            row = db.execute(text("""
                SELECT value_json, config_version, modified_at_ms
                FROM ops_branch_settings
                WHERE tenant_id=:tid AND branch_id=:bid
                  AND owner_scope='BRANCH' AND setting_code='security.owner_device_id'
                  AND deleted_at_ms IS NULL
                LIMIT 1
            """), scope).mappings().first()
            if row and row.get("value_json"):
                config_version = int(row.get("config_version") or 0)
                updated_at_ms = int(row["modified_at_ms"]) if row.get("modified_at_ms") is not None else None
                parsed = json.loads(row["value_json"])
                if isinstance(parsed, dict):
                    cand = parsed.get("device_id")
                    if type(cand) is int and cand > 0:
                        active = db.execute(text("""
                            SELECT device_id FROM org_devices
                            WHERE tenant_id=:tid AND branch_id=:bid AND device_id=:cand
                              AND status='active' AND revoked_at IS NULL
                              AND activation_claimed_at IS NOT NULL
                        """), {**scope, "cand": cand}).mappings().first()
                        if active is not None:
                            # If owner_eligible is known, ensure primary isn't a non-owner device;
                            # allow if no sessions exist yet or device is in owner_eligible.
                            did_int = int(active["device_id"])
                            if not owner_eligible or did_int in owner_eligible:
                                primary_id = did_int
                    raw_mode = str(parsed.get("mode") or "single").strip().lower()
                    if raw_mode == "multiple":
                        mode = "multiple"
                    raw_list = parsed.get("additional_owner_device_ids")
                    if isinstance(raw_list, list):
                        for item in raw_list:
                            if type(item) is int and item > 0:
                                raw_additional.append(item)
                    if isinstance(parsed.get("updated_by"), str) and parsed["updated_by"].strip():
                        updated_by = parsed["updated_by"].strip()
                    if isinstance(parsed.get("updated_at_ms"), int):
                        updated_at_ms = parsed["updated_at_ms"]
        except Exception:
            pass

    if primary_id is None and owner_eligible:
        primary_id = min(owner_eligible)

    valid_additional: list[int] = []
    if mode == "multiple" and primary_id is not None:
        seen = {primary_id}
        for did in sorted(set(raw_additional)):
            if did in seen:
                continue
            if did in owner_eligible:
                valid_additional.append(did)
                seen.add(did)

    authorized_ids = (
        [primary_id, *valid_additional]
        if primary_id is not None
        else []
    )
    return {
        "mode": mode,
        "primary_owner_device_id": primary_id,
        "additional_owner_device_ids": valid_additional,
        "authorized_owner_device_ids": authorized_ids,
        "config_version": config_version,
        "updated_at_ms": updated_at_ms,
        "updated_by": updated_by,
    }


def resolve_owner_device_id(db, scope) -> int | None:
    """Resolve the single designated primary Owner device for a branch."""
    return resolve_owner_device_policy(db, scope)["primary_owner_device_id"]


def read_device_assignments(db, scope) -> dict[int, int]:
    """Return {device_id: assigned_user_id} from ops_branch_settings + active sessions."""
    mapping: dict[int, int] = {}
    if _has_table_safe(db, "org_auth_sessions"):
        try:
            sess_rows = db.execute(text("""
                SELECT device_id, user_id
                FROM org_auth_sessions
                WHERE tenant_id=:tid AND branch_id=:bid AND revoked_at IS NULL
                ORDER BY created_at ASC
            """), scope).mappings().all()
            for r in sess_rows:
                did, uid = r.get("device_id"), r.get("user_id")
                if isinstance(did, int) and isinstance(uid, int):
                    mapping[did] = uid
        except Exception:
            pass
    if _has_table_safe(db, "ops_branch_settings"):
        try:
            row = db.execute(text("""
                SELECT value_json FROM ops_branch_settings
                WHERE tenant_id=:tid AND branch_id=:bid
                  AND owner_scope='BRANCH' AND setting_code='security.device_assignments'
                  AND deleted_at_ms IS NULL
                LIMIT 1
            """), scope).mappings().first()
            if row and row.get("value_json"):
                parsed = json.loads(row["value_json"])
                raw_map = parsed.get("device_users") if isinstance(parsed, dict) else None
                if isinstance(raw_map, dict):
                    for k, v in raw_map.items():
                        if str(k).isdigit() and isinstance(v, int) and v > 0:
                            mapping[int(k)] = v
        except Exception:
            pass
    return mapping


def device_visibility(db, scope, device_id):
    # Never broadcast per-device preferences as a branch-wide setting.
    if not _has_table_safe(db, "ops_branch_settings"):
        return 0, set()
    row = db.execute(text("""
        SELECT record_version,value_json FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid AND owner_scope='BRANCH'
          AND setting_code=:code AND deleted_at_ms IS NULL
    """), {**scope, "code": f"ui.hidden.{device_id}"}).mappings().one_or_none()
    if not row:
        return 0, set()
    try:
        hidden = json.loads(row["value_json"])["hidden"]
        if not isinstance(hidden, list) or not all(isinstance(k, str) for k in hidden):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ApiError(409, "INVALID_VISIBILITY", "Review device module settings") from None
    return int(row["record_version"]), set(hidden)


def apply_visibility(modules, hidden, owner_device):
    for module in modules:
        key = module["module_key"]
        if key == "dashboard" or (owner_device and key in ("admin", "administration")):
            continue
        if key in hidden:
            module["enabled"] = False


def read_branch_settings(db, scope) -> dict[str, dict]:
    """Read approved replicable branch settings from ops_branch_settings."""
    if not _has_table_safe(db, "ops_branch_settings"):
        return {}
    try:
        rows = db.execute(text("""
            SELECT setting_code, value_json
            FROM ops_branch_settings
            WHERE tenant_id=:tid AND branch_id=:bid
              AND owner_scope='BRANCH' AND deleted_at_ms IS NULL
            ORDER BY setting_code ASC
        """), scope).mappings().all()
    except Exception:
        return {}
    result: dict[str, dict] = {}
    for r in rows:
        code = r.get("setting_code")
        if code not in REPLICABLE_BRANCH_SETTING_KEYS:
            continue
        try:
            decoded = json.loads(r["value_json"])
            if isinstance(decoded, dict):
                result[code] = decoded
        except Exception:
            continue
    return result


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
    assignments = read_device_assignments(db, scope)
    devices = []
    for row in devices_rows:
        did = int(row["device_id"])
        item = {
            "device_id": did,
            "label": (row["device_label"] or "").strip() or "POS Device",
            "platform": row["platform"],
            "status": row["status"],
        }
        if did in assignments:
            item["assigned_user_id"] = assignments[did]
        devices.append(item)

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
        business = _tenant_business(db, scope)
        branch_devices, branch_users = _branch_roster(db, scope, now)
        current_user_rows = [
            item for item in branch_users if item["user_id"] == scope["uid"]
        ]
        session_role = str(session.get("role_code") or "").strip().lower()
        branch_roles = {
            str(item["role_code"]).strip().lower() for item in current_user_rows
        }
        if (not current_user_rows or
                session_role not in {"owner", "manager", "senior_employee", "employee"} or
                session_role not in branch_roles):
            raise ApiError(403, "CURRENT_USER_UNAVAILABLE",
                           "Authenticated user is not active in this branch")
        current_user = {"user_id": scope["uid"], "role_code": session_role}
        plan_snapshot, plan_limits = _current_plan(db, plan, expiry)
        owner_policy = resolve_owner_device_policy(db, scope)
        owner_device_id = owner_policy["primary_owner_device_id"]
        is_owner_device = bool(
            session_role == "owner"
            and scope["did"] in owner_policy["authorized_owner_device_ids"]
        )
        _, hidden = device_visibility(db, scope, scope["did"])
        apply_visibility(modules, hidden, is_owner_device)
        branch_settings = read_branch_settings(db, scope)
        signed_write_lease = _maybe_signed_write_lease(
            scope, plan, decisions, row, expiry, now
        )
        # Share the existing catalog revision request parameter. This keeps
        # the route backwards-compatible and avoids adding a poll/API call.
        catalog_hash = _hash({
            "modules": modules, "features": features, "business": business,
            "branch_devices": branch_devices, "branch_users": branch_users,
            "plan": plan_snapshot, "plan_limits": plan_limits,
            "owner_device_id": owner_device_id,
            "owner_device_policy": owner_policy,
            "branch_settings": branch_settings,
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
            "current_user": current_user,
            "owner_device_id": owner_device_id,
            "owner_device_policy": owner_policy,
            "is_owner_device": is_owner_device,
            "license_expires_at": expiry.isoformat(),
            "catalog_revision": catalog_hash,
            "catalog_changed": catalog_changed,
            "modules": modules if catalog_changed else None,
            "features": features if catalog_changed else None,
            "business": business if catalog_changed else None,
            "branch_devices": branch_devices if catalog_changed else None,
            "branch_users": branch_users if catalog_changed else None,
            "branch_settings": branch_settings if catalog_changed else None,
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
