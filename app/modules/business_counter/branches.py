"""Activated-branch display metadata; never license, assignment or rebind."""
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.sync import service as sync
from app.modules.suppliers.access import write_transaction


def read(session):
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, 'branches.branch_profile')
        row = db.execute(text('SELECT branch_code,branch_name,branch_status,sync_revision FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid'), scope).mappings().one()
        require_business_read(db, session, 'branches.branch_profile')
        return {'authorization': authorization, 'profile': {'tenant_id': scope['tid'], 'branch_id': scope['bid'],
            **dict(row)}}


def change(db, scope, payload, branch):
    if set(payload) != {'expected_version', 'branch_name'}:
        raise ApiError(400, 'INVALID_BRANCH_PROFILE', 'Only branch display name and current revision are accepted')
    expected = sync._positive(payload['expected_version'], 'expected_version', allow_zero=True)
    name = payload['branch_name']
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or any(ord(c) < 32 for c in name):
        raise ApiError(400, 'INVALID_BRANCH_PROFILE', 'Branch display name required, at most 120 characters')
    if expected != branch['sync_revision']:
        raise ApiError(409, 'BRANCH_PROFILE_CHANGED', 'Branch activity changed; reload before editing')
    db.execute(text('UPDATE org_tenants SET branch_name=:name WHERE tenant_id=:tid AND branch_id=:bid'), {**scope, 'name': name.strip()})
    return scope['bid'], expected + 1
