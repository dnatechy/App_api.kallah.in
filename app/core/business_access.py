"""Current online business policy; no QA overrides or commercial provisioning."""
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.core.errors import ApiError
from app.core import feature_policy
from app.modules.auth.service import ACTIVE_SESSION_SQL


def policy_snapshot(scope, plan, decisions):
    """One policy identity shared by online visibility and signed local reads."""
    import hashlib
    import json
    features = [{'feature_code': code, 'allowed': d.allowed, 'reason_code': d.reason_code}
                for code, d in sorted(decisions.items())]
    identity = dict(tenant_id=scope['tid'], branch_id=scope['bid'],
                    device_id=scope['did'], user_id=scope['uid'])
    policy = dict(scope=identity, plan_code=plan['plan_code'], features=features,
                  policy_version='explicit-grants-v1')
    revision = hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return identity, features, revision


def load_business_policy(db, session):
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
    try:
        return _load_policy(db, scope, sid)
    except (OperationalError, ProgrammingError):
        # No fallback grants if reviewed schema/storage is unavailable.
        raise ApiError(503, "BUSINESS_POLICY_UNAVAILABLE", "Current business permissions are unavailable") from None


def _load_policy(db, scope, sid):
    row = db.execute(text("""SELECT a.*, p.plan_id,p.plan_code,p.status,
        l.valid_until AS license_valid_until
        FROM (""" + str(ACTIVE_SESSION_SQL) + """) a
        JOIN org_users u ON u.user_id=a.user_id AND u.tenant_id=a.tenant_id
        JOIN org_devices d ON d.device_id=a.device_id
        JOIN org_licenses l ON l.license_id=d.license_id
        JOIN org_plans p ON p.plan_id=l.plan_id AND p.status='active'
        WHERE a.user_id=:uid AND a.device_id=:did AND a.tenant_id=:tid
            AND a.branch_id=:bid
            AND (u.locked_until IS NULL OR u.locked_until<=UTC_TIMESTAMP())"""),
        {**scope, "sid": sid}).mappings().first()
    if row is None:
        raise ApiError(403, "BUSINESS_READ_NOT_ALLOWED",
                       "An active licensed session and branch assignment are required")
    # Use current assignments, never the role in a previously issued token.
    assignments = list(db.execute(text("""SELECT role_code,access_until FROM org_user_branches
        WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:uid
          AND status='active' AND access_from<=UTC_TIMESTAMP()
          AND (access_until IS NULL OR access_until>UTC_TIMESTAMP())"""), scope).mappings())
    roles = {a['role_code'] for a in assignments}
    module_join = ""
    module_projection = ", NULL AS module_code, NULL AS module_status"
    try:
        inspector = inspect(db)
        feature_columns = {column['name'] for column in inspector.get_columns('org_features')}
        if inspector.has_table('org_modules') and 'module_id' in feature_columns:
            module_join = "LEFT JOIN org_modules m ON m.module_id=f.module_id"
            module_projection = ", m.module_code AS module_code, m.status AS module_status"
    except Exception:
        # Older isolated schemas retain the deterministic feature_group mapping.
        pass
    features = list(db.execute(text(f"""SELECT f.feature_id,f.feature_code,f.feature_group,f.status,
            f.min_plan_level,f.is_system_owner_only,e.is_enabled AS entitlement,
            b.is_enabled AS branch_override{module_projection}
        FROM org_features f
        {module_join}
        LEFT JOIN org_plan_entitlements e ON e.feature_id=f.feature_id AND e.plan_id=:pid
        LEFT JOIN org_branch_feature_overrides b ON b.feature_id=f.feature_id
            AND b.tenant_id=:tid AND b.branch_id=:bid
        ORDER BY f.feature_code"""), {**scope, 'pid': row['plan_id']}).mappings())
    module_overrides = dict(db.execute(text("""
        SELECT module_code,is_enabled FROM org_branch_module_overrides
        WHERE tenant_id=:tid AND branch_id=:bid
    """), scope).all())
    rules = list(db.execute(text("""SELECT tenant_id,branch_id,user_id,role_code,feature_id,is_allowed
        FROM org_tenant_role_permissions WHERE tenant_id=:tid
          AND branch_id IN (0,:bid) AND user_id IN (0,:uid)"""), scope).mappings())
    role_defaults = feature_policy.load_role_defaults(db)
    decisions = feature_policy.evaluate_catalog(features, row,
        {f['feature_id']: f['entitlement'] for f in features},
        {f['feature_id']: f['branch_override'] for f in features}, roles, rules,
        module_overrides=module_overrides, role_defaults=role_defaults,
        tenant_id=scope['tid'], branch_id=scope['bid'], user_id=scope['uid'])
    row = dict(row)
    row['assignment_expiries'] = [a['access_until'] for a in assignments if a['access_until']]
    return scope, row, decisions


def require_business_read(db, session, feature):
    scope, row, decisions = load_business_policy(db, session)
    decision = decisions.get(feature, feature_policy.Decision(
        False, 'FEATURE_UNREGISTERED', 'Feature is not registered'))
    if not decision.allowed:
        raise ApiError(403, "BUSINESS_READ_NOT_ALLOWED", decision.reason,
                       details={'reason_code': decision.reason_code, 'feature_code': feature})
    return scope, {"tenant_id": scope["tid"], "branch_id": scope["bid"],
                   "device_id": scope["did"], "user_id": scope["uid"],
                   "plan": row["plan_code"], "permission": feature, "offline_posting": False}
