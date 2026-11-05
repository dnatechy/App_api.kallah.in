"""Current server authorization for Supplier actions; never a local role cache."""
from datetime import datetime, timezone, timedelta
from contextlib import contextmanager
from sqlalchemy import text
from app.core.errors import ApiError
from app.modules.sync import service as sync
from app.modules.auth.service import ACTIVE_SESSION_SQL
from flask import current_app
from app.core import pilot


def require_feature(db, session, feature, *, qa=False):
    flag = "KALLAH_PHASE1_QA_ENABLED" if qa else "KALLAH_PHASE1_SUPPLIER_ENABLED"
    authorization = None
    if current_app.config.get("APP_ENV") == "production" and current_app.config.get("KALLAH_PHASE01_PILOT_ENABLED") is True:
        authorization = pilot.recheck(session, feature, db)
    elif not pilot.enabled(flag, session, feature, db):
        raise ApiError(503, "SUPPLIER_DISABLED", "Supplier/QA workflow is disabled for this device")
    scope = sync._actor(session, require_enabled=False)
    if authorization is not None and authorization['authorization_source'] == 'device_qa_override':
        # Fresh live Owner/Diamond/session/license/instance checks above were
        # performed on THIS transaction. Only approved v2 capabilities can
        # replace missing commercial entitlement rows for the fixed QA device.
        return scope, authorization
    sid = session.get("session_id")
    if not isinstance(sid, str) or not sid:
        raise ApiError(401, "INVALID_SESSION", "Current authenticated session required")
    # Recheck the actual session, membership, device and license inside the
    # business transaction, then require an enabled EXISTING plan feature.
    query = text("""SELECT a.user_id,a.device_id,a.tenant_id,a.branch_id,a.role_code,
        a.session_expires_at,a.refresh_expires_at,l.valid_until,p.plan_code
        FROM (""" + str(ACTIVE_SESSION_SQL) + """) a
        JOIN org_devices d ON d.device_id=a.device_id
        JOIN org_licenses l ON l.license_id=d.license_id
        JOIN org_plans p ON p.plan_id=l.plan_id AND p.status='active'
        JOIN org_plan_entitlements e ON e.plan_id=p.plan_id AND e.is_enabled=1
        JOIN org_features f ON f.feature_id=e.feature_id AND f.status='active'
            AND f.is_system_owner_only=0 AND f.feature_code=:feature
        WHERE a.user_id=:uid AND a.device_id=:did AND a.tenant_id=:tid AND a.branch_id=:bid""")
    row = db.execute(query, {**scope, "sid":sid, "feature":feature}).mappings().first()
    if row is None or row["role_code"] != "owner" or row["plan_code"] != "diamond":
        raise ApiError(403, "SUPPLIER_NOT_ALLOWED", "Current owner membership and plan feature required")
    # Owner privileges are implicit in org schema; owner permission rows are
    # prohibited there. Plan entitlements are still mandatory, no plan guessing.
    return scope, dict(row)


def capability(db, session):
    scope, row = require_feature(db, session, "supplier.view")
    manage = True
    try:
        require_feature(db, session, "supplier.manage")
    except ApiError as error:
        if error.status != 403:
            raise
        manage = False
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(minutes=5)
    if 'policy_expires_at' in row:
        expiry = min(expiry, datetime.fromtimestamp(row['policy_expires_at'], timezone.utc))
    return {"tenant_id":scope["tid"], "branch_id":scope["bid"],
        "device_id":scope["did"], "user_id":scope["uid"], "role_code":"owner",
        "can_manage":manage, "plan":row["plan_code"],
        "permissions":["supplier.read"] + (["supplier.manage"] if manage else []),
        "checked_at":now.isoformat(), "expires_at":expiry.isoformat(),
        "offline_posting":False}


@contextmanager
def write_transaction(engine):
    # Current read view after a competing writer releases the coordination lock.
    # Permission SELECTs before that lock must not freeze an old receipt view.
    with engine.connect() as db:
        if engine.dialect.name in ("mysql","mariadb"):
            db=db.execution_options(isolation_level="READ COMMITTED")
        with db.begin():
            yield db
