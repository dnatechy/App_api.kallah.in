"""Normal online business reads: current DB grants, never QA policy overrides.

Permission specificity matches platform_admin.management.effective_permissions:
branch-specific > tenant-wide, then user-specific > role-wide; equal-priority
denials win. Owners have implicit role authority, but still need a plan grant.
No commercial entitlement rows are created by this module.
"""
from sqlalchemy import text

from app.core.errors import ApiError
from app.modules.auth.service import ACTIVE_SESSION_SQL


def require_business_read(db, session, feature):
    scope = {}
    for claim, key in (("tenant_id", "tid"), ("branch_id", "bid"),
                       ("device_id", "did"), ("user_id", "uid")):
        value = session.get(claim)
        if type(value) is not int or value <= 0:
            raise ApiError(401, "INVALID_SESSION", "Current authenticated session required")
        scope[key] = value
    sid = session.get("session_id")
    if not isinstance(sid, str) or not sid:
        raise ApiError(401, "INVALID_SESSION", "Current authenticated session required")
    row = db.execute(text("""SELECT a.*, p.plan_code, f.feature_id
        FROM (""" + str(ACTIVE_SESSION_SQL) + """) a
        JOIN org_users u ON u.user_id=a.user_id AND u.tenant_id=a.tenant_id
        JOIN org_devices d ON d.device_id=a.device_id
        JOIN org_licenses l ON l.license_id=d.license_id
        JOIN org_plans p ON p.plan_id=l.plan_id AND p.status='active'
        JOIN org_plan_entitlements e ON e.plan_id=p.plan_id AND e.is_enabled=1
        JOIN org_features f ON f.feature_id=e.feature_id AND f.status='active'
            AND f.is_system_owner_only=0 AND f.feature_code=:feature
        WHERE a.user_id=:uid AND a.device_id=:did AND a.tenant_id=:tid
            AND a.branch_id=:bid
            AND (u.locked_until IS NULL OR u.locked_until<=UTC_TIMESTAMP())"""),
        {**scope, "sid": sid, "feature": feature}).mappings().first()
    if row is None:
        raise ApiError(403, "BUSINESS_READ_NOT_ALLOWED",
                       "An active session, branch assignment and plan entitlement are required")
    # Use current assignments, never the role in a previously issued token.
    roles = set(db.execute(text("""SELECT role_code FROM org_user_branches
        WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid
          AND status='active' AND access_from<=UTC_TIMESTAMP()
          AND (access_until IS NULL OR access_until>UTC_TIMESTAMP())"""), scope).scalars())
    if "owner" not in roles:
        matches = [dict(r) for r in db.execute(text("""SELECT branch_id,user_id,role_code,is_allowed
            FROM org_tenant_role_permissions WHERE tenant_id=:tid
              AND branch_id IN (0,:bid) AND user_id IN (0,:uid)
              AND feature_id=:fid"""), {**scope, "fid": row["feature_id"]}).mappings()
            if r["role_code"] in roles]
        rank = lambda r: int(r["branch_id"] != 0) * 2 + int(r["user_id"] != 0)
        priority = max((rank(r) for r in matches), default=-1)
        if not matches or not all(r["is_allowed"] == 1 for r in matches if rank(r) == priority):
            raise ApiError(403, "BUSINESS_READ_NOT_ALLOWED", "An explicit current branch role grant is required")
    return scope, {"tenant_id": scope["tid"], "branch_id": scope["bid"],
                   "device_id": scope["did"], "user_id": scope["uid"],
                   "plan": row["plan_code"], "permission": feature}
