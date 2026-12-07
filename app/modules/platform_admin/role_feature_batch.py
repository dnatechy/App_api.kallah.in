"""One signed, branch-scoped approval for module/submodule batch toggles or default reset.

Supports:
- Role batch toggle (module_code='all' or specific module, optional submodule_code)
- Branch batch toggle (mode='branch', module_code + optional submodule_code, allows plan override)
- Reset to Plan + Role Defaults (reset_default=True, clears explicit overrides)
"""
import re

from sqlalchemy import delete, insert, select, update

from app.core import feature_policy
from . import crypto as c, management as m


ROLE_CODES = frozenset(('owner', 'manager', 'senior_employee', 'employee'))
RESOURCE = 'role-feature-batch'
_MODULE_CODE_RE = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
_SUBMODULE_CODE_RE = re.compile(r'^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,31}$')
_ALLOWED_FIELDS = {
    'tenant_id', 'branch_id', 'role_code', 'module_code', 'is_allowed',
    'submodule_code', 'mode', 'reset_default',
}


def _parse(changes):
    if not isinstance(changes, dict) or not set(changes) <= _ALLOWED_FIELDS:
        c.fail('INVALID_FIELDS', 400, 'Choose one branch, role, scope and permission value')
    for req in ('tenant_id', 'branch_id'):
        if req not in changes:
            c.fail('INVALID_FIELDS', 400, 'tenant_id and branch_id are required')
    tenant_id = m.number(changes['tenant_id'])
    branch_id = m.number(changes['branch_id'])
    mode = str(changes.get('mode') or 'role').strip().lower()
    if mode not in ('role', 'branch'):
        c.fail('INVALID_INPUT', 400, 'mode must be role or branch')
    reset_default = bool(changes.get('reset_default') is True)
    role = changes.get('role_code', 'all' if reset_default or mode == 'branch' else None)
    if mode == 'role' and not reset_default:
        if not isinstance(role, str) or role not in ROLE_CODES:
            c.fail('INVALID_ROLE', 400, 'Choose a supported branch role')
    else:
        if role not in (None, 'all') and role not in ROLE_CODES:
            c.fail('INVALID_ROLE', 400, 'Choose a supported branch role or all')
    module = str(changes.get('module_code') or 'all').strip().lower()
    if module != 'all' and not _MODULE_CODE_RE.fullmatch(module):
        c.fail('INVALID_MODULE', 400, 'Choose a valid module code or all modules')
    submodule = changes.get('submodule_code')
    if submodule is not None:
        submodule = str(submodule).strip().lower()
        if not _SUBMODULE_CODE_RE.fullmatch(submodule):
            c.fail('INVALID_SUBMODULE', 400, 'Choose a valid submodule code (module.submodule)')
    value = changes.get('is_allowed', False)
    if not reset_default and type(value) is not bool:
        c.fail('INVALID_PERMISSION', 400, 'Permission must be true or false')
    out = {
        'tenant_id': tenant_id,
        'branch_id': branch_id,
        'role_code': role or 'all',
        'module_code': module,
        'is_allowed': bool(value),
    }
    if submodule is not None:
        out['submodule_code'] = submodule
    if mode != 'role':
        out['mode'] = mode
    if reset_default:
        out['reset_default'] = True
    return out


def _grantable(feature, role):
    """Admin can configure any active non-system-owner feature for any role."""
    return not feature_policy.enabled(feature.get('is_system_owner_only'))


def _matches_scope(feature_view, module, submodule):
    code = feature_policy.module_for_feature(feature_view)
    if code is None:
        return False
    if module != 'all' and code != module:
        return False
    if submodule is not None:
        fc = str(feature_view.get('feature_code') or '')
        if fc != submodule and not fc.startswith(submodule + '.'):
            return False
    return True


def _context(db, changes):
    """All reads occur under the existing serialized Admin transaction."""
    scope = _parse(changes)
    tid, bid, role, module = (
        scope['tenant_id'], scope['branch_id'],
        scope['role_code'], scope['module_code'])
    submodule = scope.get('submodule_code')
    mode = scope.get('mode', 'role')
    reset_default = bool(scope.get('reset_default'))

    branch = m.locked(db, m.branches, (
        (m.branches.c.branch_id == bid) & (m.branches.c.tenant_id == tid)))
    if branch['tenant_status'] != 'active' or branch['branch_status'] != 'active':
        c.fail('BRANCH_INACTIVE', 409, 'Active tenant and branch required')
    license_row = db.execute(select(m.licenses).where(
        m.licenses.c.tenant_id == tid, m.licenses.c.branch_id == bid,
        m.licenses.c.status == 'active'
    ).order_by(m.licenses.c.valid_until.desc()).with_for_update()).mappings().first()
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
    role_query = select(m.permissions).where(
        m.permissions.c.tenant_id == tid,
        m.permissions.c.branch_id.in_((0, bid)),
        m.permissions.c.user_id == 0,
    )
    if role != 'all':
        role_query = role_query.where(m.permissions.c.role_code == role)
    role_rows = list(db.execute(
        role_query.order_by(m.permissions.c.branch_id, m.permissions.c.feature_id)
        .with_for_update()
    ).mappings())
    branch_role = {r['feature_id']: r for r in role_rows if r['branch_id'] == bid}
    tenant_role = {r['feature_id']: r for r in role_rows if r['branch_id'] == 0}

    eligible = []
    for feature in catalog:
        feature_view = dict(feature)
        if not feature_view.get('module_code') and feature_view.get('module_id') in module_code_by_id:
            feature_view['module_code'] = module_code_by_id[feature_view['module_id']]
        if not _matches_scope(feature_view, module, submodule):
            continue
        if not _grantable(feature_view, role):
            continue
        if mode == 'branch' or reset_default:
            if feature_view.get('status') == 'active':
                eligible.append(feature['feature_id'])
            continue
        code = feature_policy.module_for_feature(feature_view)
        if not feature_policy.branch_effective_enabled(
            feature_view, plan,
            entitlements.get(feature['feature_id']),
            branch_flags.get(feature['feature_id']),
            module_override=module_flags.get(code),
        ):
            continue
        eligible.append(feature['feature_id'])

    if not eligible and not reset_default:
        c.fail('NO_ELIGIBLE_FEATURES', 409,
               'No currently enabled and eligible features in this branch scope')
    if len(eligible) > 1000:
        c.fail('BULK_LIMIT', 409, 'Role selection exceeds the reviewed feature limit')

    role_defaults = feature_policy.load_role_defaults(db)
    enabled_before = 0
    if mode == 'branch':
        enabled_before = sum(
            1 for fid in eligible
            if feature_policy.enabled(branch_flags.get(fid, entitlements.get(fid, 0)))
        )
    elif role != 'all':
        for fid in eligible:
            row = branch_role.get(fid) or tenant_role.get(fid)
            if row is not None:
                if feature_policy.enabled(row['is_allowed']):
                    enabled_before += 1
            elif role == 'owner' or feature_policy.enabled(role_defaults.get((role, int(fid)), 0)):
                enabled_before += 1

    identity = {
        'tenant_id': str(tid), 'branch_id': str(bid), 'role_code': role,
        'module_code': module, 'submodule_code': submodule or '',
        'mode': mode, 'reset_default': reset_default,
        'plan_id': str(plan['plan_id']),
        'license_id': str(license_row['license_id']),
        'license_until': m.wire(license_row['valid_until']),
        'license_status': license_row['status'],
        'plan_status': plan['status'],
        'eligible_ids': [str(fid) for fid in eligible],
        'role_rows': [{
            'branch_id': str(r['branch_id']), 'role_code': str(r['role_code']),
            'feature_id': str(r['feature_id']), 'is_allowed': r['is_allowed'],
            'updated_at': m.wire(r['updated_at']),
        } for r in role_rows],
    }
    fingerprint = c.digest(c.canonical(identity))
    return scope, eligible, branch_role, enabled_before, fingerprint


def _target_key(changes):
    parts = [
        str(changes['branch_id']),
        changes.get('mode', 'role'),
        changes['role_code'],
        changes['module_code'],
    ]
    if changes.get('submodule_code'):
        parts.append(changes['submodule_code'])
    if changes.get('reset_default'):
        parts.append('reset')
    return '~'.join(parts)


def prepare(db, body):
    if (body.get('resource') != RESOURCE or body.get('operation') != 'create'
            or body.get('target_id') not in (None, '')
            or 'expected_revision' in body):
        c.fail('OPERATION_UNSUPPORTED', 400, 'Bulk grants require a new signed approval')
    reason = body.get('reason')
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 300:
        c.fail('REASON_REQUIRED', 400, 'A reviewed reason is required')
    changes, eligible, _, enabled_before, revision = _context(db, body.get('changes'))
    target = _target_key(changes)
    return {
        'resource': RESOURCE, 'operation': 'create', 'target_id': target,
        'expected_revision': revision, 'reason': reason.strip(),
        'before': {'tenant_id': str(changes['tenant_id']),
                   'branch_id': str(changes['branch_id']),
                   'role_code': changes['role_code'],
                   'module_code': changes['module_code'],
                   'submodule_code': changes.get('submodule_code'),
                   'mode': changes.get('mode', 'role'),
                   'reset_default': bool(changes.get('reset_default')),
                   'eligible_features': len(eligible),
                   'role_allowed_before': enabled_before},
        'changes': changes,
    }


def execute(db, change):
    if change.get('resource') != RESOURCE or change.get('operation') != 'create':
        c.fail('OPERATION_UNSUPPORTED', 400, 'Invalid bulk role change')
    changes, eligible, _, _, revision = _context(db, change.get('changes'))
    target = _target_key(changes)
    if target != change.get('target_id') or revision != change.get('expected_revision'):
        c.fail('STALE_REVISION', 409,
               'Plan, branch or role policy changed after staging; review a new request')
    stamp = m.utc()
    mode = changes.get('mode', 'role')
    reset_default = bool(changes.get('reset_default'))
    tid = changes['tenant_id']
    bid = changes['branch_id']
    role = changes['role_code']
    changed = 0

    if reset_default:
        # Clear explicit overrides so Plan + org_role_default_features take effect cleanly.
        if mode == 'branch' or role == 'all':
            r1 = db.execute(delete(m.branch_features).where(
                m.branch_features.c.tenant_id == tid,
                m.branch_features.c.branch_id == bid,
            ))
            r2 = db.execute(delete(m.branch_modules).where(
                m.branch_modules.c.tenant_id == tid,
                m.branch_modules.c.branch_id == bid,
            ))
            r3 = db.execute(delete(m.permissions).where(
                m.permissions.c.tenant_id == tid,
                m.permissions.c.branch_id == bid,
                m.permissions.c.user_id == 0,
            ))
            changed = (r1.rowcount or 0) + (r2.rowcount or 0) + (r3.rowcount or 0)
        else:
            r3 = db.execute(delete(m.permissions).where(
                m.permissions.c.tenant_id == tid,
                m.permissions.c.branch_id == bid,
                m.permissions.c.user_id == 0,
                m.permissions.c.role_code == role,
            ))
            changed = r3.rowcount or 0
        m.bump(db, 'branch', f'{bid}:policy')
        return {
            'tenant_id': str(tid), 'branch_id': str(bid),
            'role_code': role, 'mode': mode, 'reset_default': True,
            'changed_features': changed, 'updated_at': m.wire(stamp),
        }

    allowed = int(changes['is_allowed'])
    if mode == 'branch':
        for fid in eligible:
            key = (m.branch_features.c.tenant_id == tid) & (
                m.branch_features.c.branch_id == bid) & (
                m.branch_features.c.feature_id == fid)
            existing = db.execute(select(m.branch_features.c.is_enabled).where(
                key).with_for_update()).scalar_one_or_none()
            if existing is None:
                db.execute(insert(m.branch_features).values(
                    tenant_id=tid, branch_id=bid, feature_id=fid,
                    is_enabled=allowed, created_at=stamp, updated_at=stamp))
                changed += 1
            elif int(existing) != allowed:
                db.execute(update(m.branch_features).where(key).values(
                    is_enabled=allowed, updated_at=stamp))
                changed += 1
    else:
        for fid in eligible:
            key = (m.permissions.c.tenant_id == tid) & (
                m.permissions.c.branch_id == bid) & (
                m.permissions.c.user_id == 0) & (
                m.permissions.c.role_code == role) & (
                m.permissions.c.feature_id == fid)
            existing = db.execute(select(m.permissions.c.is_allowed).where(
                key).with_for_update()).scalar_one_or_none()
            if existing is None:
                db.execute(insert(m.permissions).values(
                    tenant_id=tid, branch_id=bid, user_id=0,
                    role_code=role, feature_id=fid,
                    is_allowed=allowed, updated_at=stamp))
                changed += 1
            elif int(existing) != allowed:
                db.execute(update(m.permissions).where(key).values(
                    is_allowed=allowed, updated_at=stamp))
                changed += 1

    m.bump(db, 'branch', f'{bid}:policy')
    return {
        'tenant_id': str(tid), 'branch_id': str(bid),
        'role_code': role, 'module_code': changes['module_code'],
        'submodule_code': changes.get('submodule_code'),
        'mode': mode, 'is_allowed': changes['is_allowed'],
        'eligible_features': len(eligible),
        'changed_features': changed, 'updated_at': m.wire(stamp),
    }
