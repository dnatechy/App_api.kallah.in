"""Online visibility snapshot, never a signed offline authorization lease."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, request

from app.core.business_access import load_business_policy
from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.sync import service as sync

blueprint = Blueprint('business_capabilities', __name__)


@blueprint.get('/business/capabilities')
@require_authentication
def capabilities():
    if request.args:
        raise ApiError(400, 'INVALID_CAPABILITY_QUERY', 'Capabilities use the current session scope')
    with sync.get_engine().connect() as db:
        scope, plan, decisions = load_business_policy(db, g.auth_session)
    stamp = datetime.now(timezone.utc)
    expiry = stamp + timedelta(seconds=60)
    for value in (plan['license_valid_until'], plan['session_expires_at'],
                  plan['refresh_expires_at'], *plan['assignment_expiries']):
        if value is not None:
            bound = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
            if bound.tzinfo is None:
                bound = bound.replace(tzinfo=timezone.utc)
            expiry = min(expiry, bound)
    features = [{'feature_code': code, 'allowed': d.allowed, 'reason_code': d.reason_code}
                for code, d in sorted(decisions.items())]
    identity = dict(tenant_id=scope['tid'], branch_id=scope['bid'],
                    device_id=scope['did'], user_id=scope['uid'])
    policy = dict(scope=identity, plan_code=plan['plan_code'], features=features,
                  policy_version='explicit-grants-v1')
    revision = hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return success({**identity, 'scope': identity, 'plan_code': plan['plan_code'],
                    'policy_revision': revision, 'features': features,
                    'valid_until': expiry.isoformat(), 'offline_authority': False})
