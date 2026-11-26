"""One signed, branch-scoped approval for a role's eligible feature grants.

No new policy table, no global entitlement edit, and no user-specific override.
The exact eligible set and scoped policy snapshot are rechecked at commit.
"""
import re

from sqlalchemy import select, insert, update

from app.core import feature_policy
from . import crypto as c, management as m


ROLE_CODES = frozenset(('owner', 'manager', 'senior_employee', 'employee'))
RESOURCE = 'role-feature-batch'
_MODULE_CODE_RE = re.compile(r'^[a-z][a-z0-9_]{0,63}$')


def _parse(changes):
    if not isinstance(changes, dict) or set(changes) != {
            'tenant_id', 'branch_id', 'role_code', 'module_code', 'is_allowed'}:
        c.fail('INVALID_FIELDS', 400, 'Choose one branch, role, scope and permission value')
    tenant_id = m.number(changes['tenant_id'])
    branch_id = m.number(changes['branch_id'])
    role = changes['role_code']
    module = changes['module_code']
    value = changes['is_allowed']
    if not isinstance(role, str) or role not in ROLE_CODES:
        c.fail('INVALID_ROLE', 400, 'Choose a supported branch role')
    if not isinstance(module, str) or (module != 'all' and not _MODULE_CODE_RE.fullmatch(module)):
        c.fail('INVALID_MODULE', 400, 'Choose a valid module code or all modules')
    if type(value) is not bool:
        c.fail('INVALID_PERMISSION', 400, 'Permission must be true or false')
    return {'tenant_id': tenant_id, 'branch_id': branch_id,
            'role_code': role, 'module_code': module, 'is_allowed': value}


def _grantable(feature, role):
    """Never imply staff access to actions prohibited by separate API policy."""
    code = feature['feature_code']
    if role != 'owner' and code == 'purchase.receive_post':
        return False
    if role == 'employee' and code in (
            'purchase.create', 'purchase.draft_edit', 'purchase.draft_cancel'):
        return False
    return True


def _context(db, changes):
    """All reads occur under the existing serialized Admin transaction."""
    scope = _parse(changes)
    tid, bid, role, module = (
        scope['tenant_id'], scope['branch_id'],
        scope['role_code'], scope['module_code'])
    branch = m.locked(db, m.branches, (
        (m.branches.c.branch_id == bid) & (m.branches.c.tenant_id == tid)))
    if branch['tenant_status'] != 'active' or branch['branch_status'] != 'active':
        c.fail('BRANCH_INACTIVE', 409, 'Active tenant and branch required')
    license_row = db.execute(select(m.licenses).where(
        m.licenses.c.tenant_id == tid, m.licenses.c.branch_id == bid
    ).with_for_update()).mappings().first()
    now = m.utc()
    if (not license_row or license_row['status'] != 'active'
            or not license_row['valid_until'] or license_row['valid_until'] <= now
            or (license_row['valid_from'] and license_row['valid_from'] > now)):
        c.fail('LICENSE_INACTIVE', 409, 'An active current branch license is required')
    plan = m.locked(db, m.plans, m.plans.c.plan_id == license_row['plan_id'])
    if plan['status'] != 'active':
        c.fail('PLAN_DISABLED', 409, 'Active licensed plan required')

    module_rows = list(db.execute(select(
        m.modules.c.module_id, m.modules.c.module_code, m.modules.c.status
    )).mappings())
    module_code_by_id = {r['module_id']: r['module_code'] for r in module_rows}
    active_db_modules = {
        r['module_code'] for r in module_rows if r['status'] == 'active'
    }
    if module != 'all' and module not in (active_db_modules | feature_policy.MODULES):
        c.fail('INVALID_MODULE', 400, 'Choose an active business module or all modules')

    catalog = list(db.execute(select(m.features).order_by(
        m.features.c.feature_id).with_for_update()).mappings())
    entitlements = dict(db.execute(select(
        m.entitlements.c.feature_id, m.entitlements.c.is_enabled).where(
            m.entitlements.c.plan_id == plan['plan_id']
        ).with_for_update()).all())
    branch_flags = dict(db.execute(select(
        m.branch_features.c.feature_id, m.branch_features.c.is_enabled).where(
            m.branch_features.c.tenant_id == tid,
            m.branch_features.c.branch_id == bid
        ).with_for_update()).all())
    module_flags = dict(db.execute(select(
        m.branch_modules.c.module_code, m.branch_modules.c.is_enabled).where(
            m.branch_modules.c.tenant_id == tid,
            m.branch_modules.c.branch_id == bid
        ).with_for_update()).all())
    role_rows = list(db.execute(select(m.permissions).where(
        m.permissions.c.tenant_id == tid,
        m.permissions.c.branch_id.in_((0, bid)),
        m.permissions.c.user_id == 0,
        m.permissions.c.role_code == role
    ).order_by(m.permissions.c.branch_id, m.permissions.c.feature_id
    ).with_for_update()).mappings())
    branch_role = {r['feature_id']: r for r in role_rows if r['branch_id'] == bid}
    tenant_role = {r['feature_id']: r for r in role_rows if r['branch_id'] == 0}

    eligible = []
    for feature in catalog:
        feature_view = dict(feature)
        if not feature_view.get('module_code') and feature_view.get('module_id') in module_code_by_id:
            feature_view['module_code'] = module_code_by_id[feature_view['module_id']]
        code = feature_policy.module_for_feature(feature_view)
        if (code is None or (module != 'all' and code != module)
                or not _grantable(feature, role)
                or not feature_policy.plan_feature_enabled(
                    feature, plan, entitlements.get(feature['feature_id']))
                or not feature_policy.enabled(module_flags.get(code, 1))
                or not feature_policy.enabled(
                    branch_flags.get(feature['feature_id'], 1))):
            continue
        eligible.append(feature['feature_id'])
    if not eligible:
        c.fail('NO_ELIGIBLE_FEATURES', 409,
               'No currently enabled and eligible features in this branch scope')
    if len(eligible) > 1000:
        c.fail('BULK_LIMIT', 409, 'Role selection exceeds the reviewed feature limit')

    enabled_before = sum(
        feature_policy.enabled((branch_role.get(fid) or tenant_role.get(fid))['is_allowed'])
        if (branch_role.get(fid) or tenant_role.get(fid)) else role == 'owner'
        for fid in eligible)
    identity = {
        'tenant_id': str(tid), 'branch_id': str(bid), 'role_code': role,
        'module_code': module, 'plan_id': str(plan['plan_id']),
        'license_id': str(license_row['license_id']),
        'license_until': m.wire(license_row['valid_until']),
        'license_status': license_row['status'],
        'plan_status': plan['status'],
        'eligible_ids': [str(fid) for fid in eligible],
        'role_rows': [{
            'branch_id': str(r['branch_id']), 'feature_id': str(r['feature_id']),
            'is_allowed': r['is_allowed'], 'updated_at': m.wire(r['updated_at']),
        } for r in role_rows],
    }
    fingerprint = c.digest(c.canonical(identity))
    return scope, eligible, branch_role, enabled_before, fingerprint


def prepare(db, body):
    if (body.get('resource') != RESOURCE or body.get('operation') != 'create'
            or body.get('target_id') not in (None, '')
            or 'expected_revision' in body):
        c.fail('OPERATION_UNSUPPORTED', 400, 'Bulk grants require a new signed approval')
    reason = body.get('reason')
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 300:
        c.fail('REASON_REQUIRED', 400, 'A reviewed reason is required')
    changes, eligible, _, enabled_before, revision = _context(db, body.get('changes'))
    target = f"{changes['branch_id']}~{changes['role_code']}~{changes['module_code']}"
    return {
        'resource': RESOURCE, 'operation': 'create', 'target_id': target,
        'expected_revision': revision, 'reason': reason.strip(),
        'before': {'tenant_id': str(changes['tenant_id']),
                   'branch_id': str(changes['branch_id']),
                   'role_code': changes['role_code'],
                   'module_code': changes['module_code'],
                   'eligible_features': len(eligible),
                   'role_allowed_before': enabled_before},
        'changes': changes,
    }


def execute(db, change):
    if change.get('resource') != RESOURCE or change.get('operation') != 'create':
        c.fail('OPERATION_UNSUPPORTED', 400, 'Invalid bulk role change')
    changes, eligible, _, _, revision = _context(db, change.get('changes'))
    target = f"{changes['branch_id']}~{changes['role_code']}~{changes['module_code']}"
    if target != change.get('target_id') or revision != change.get('expected_revision'):
        c.fail('STALE_REVISION', 409,
               'Plan, branch or role policy changed after staging; review a new request')
    stamp = m.utc()
    allowed = int(changes['is_allowed'])
    changed = 0
    for fid in eligible:
        key = (m.permissions.c.tenant_id == changes['tenant_id']) & (
            m.permissions.c.branch_id == changes['branch_id']) & (
            m.permissions.c.user_id == 0) & (
            m.permissions.c.role_code == changes['role_code']) & (
            m.permissions.c.feature_id == fid)
        existing = db.execute(select(m.permissions.c.is_allowed).where(
            key).with_for_update()).scalar_one_or_none()
        if existing is None:
            db.execute(insert(m.permissions).values(
                tenant_id=changes['tenant_id'], branch_id=changes['branch_id'],
                user_id=0, role_code=changes['role_code'], feature_id=fid,
                is_allowed=allowed, updated_at=stamp))
        elif existing != allowed:
            db.execute(update(m.permissions).where(key).values(
                is_allowed=allowed, updated_at=stamp))
        else:
            continue
        changed += 1
        m.bump(db, 'permissions',
               f"{changes['tenant_id']}~{changes['branch_id']}~0~{changes['role_code']}~{fid}")
    return {'resource': RESOURCE, 'target_id': target,
            'role_code': changes['role_code'], 'module_code': changes['module_code'],
            'is_allowed': changes['is_allowed'], 'eligible_features': len(eligible),
            'changed_features': changed}
