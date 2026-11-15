"""Online visibility snapshot, never a signed offline authorization lease."""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, request

from app.core.business_access import load_business_policy, policy_snapshot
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
    identity, features, revision = policy_snapshot(scope, plan, decisions)
    return success({**identity, 'scope': identity, 'plan_code': plan['plan_code'],
                    'policy_revision': revision, 'features': features,
                    'valid_until': expiry.isoformat(), 'offline_authority': False,
                    # Wire negotiation only. The separately signed policy2
                    # grants cached reads, never server posting or upload.
                    'offline_read_policy_version': 2,
                    'sales_document_number_version': 1})
