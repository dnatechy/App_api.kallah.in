"""Allowlisted SQL projections and approved changes against the existing POS schema.

No reflection, arbitrary SQL identifiers, hard deletes, password reads or SQLite keys.
All admin writes serialize on the singleton admin row; target/dependency rows are
also locked to coordinate with POS activation. Revisions include full row state.
"""
import hashlib
import re
import secrets
from werkzeug.security import generate_password_hash
from datetime import datetime, timezone, timedelta
from sqlalchemy import (MetaData, Table, Column as C, Integer, BigInteger, String,
                        DateTime, LargeBinary, select, update, insert, func, and_, or_, literal, text)
from . import crypto as c, tables as a
from . import license_key_vault as vault
from app.core import feature_policy
from app.core.config import license_key_prefix
from app.core.device_schema import has_device_replacement

meta = MetaData()

# Built-in commercial tiers; live rows remain authoritative if they already exist.
# Missing tiers may be provisioned only as part of an explicitly signed license
# plan change; the selected code is preserved in the immutable approval payload.
BUILTIN_PLAN_TIERS = {
    'mini': ('Mini', 1),
    'silver': ('Silver', 2),
    'gold': ('Gold', 4),
    'diamond': ('Diamond', 6),
}

def table(name, fields, pk):
    cols = []
    for field in fields.split():
        if field.endswith('_at') or field in ('valid_from', 'valid_until', 'access_from', 'access_until', 'locked_until'):
            kind = DateTime
        elif field.endswith('_digest'):
            kind = LargeBinary(32)
        elif field.endswith('_wrapped'):
            kind = LargeBinary(128)
        elif field in ('installation_instance_id', 'activation_request_id'):
            kind = String(36)
        elif field.endswith('_id') or field.endswith('_bytes') or field in ('display_order', 'device_limit', 'media_file_limit', 'media_file_count', 'is_allowed', 'is_enabled', 'is_system_owner_only', 'sync_revision'):
            kind = BigInteger if field != pk else Integer
        else:
            kind = String(255)
        cols.append(C(field, kind, primary_key=field == pk))
    return Table(name, meta, *cols)

branches = table('org_tenants', 'branch_id tenant_id tenant_code tenant_name business_type tenant_status branch_code branch_name branch_status timezone_name created_at updated_at sync_revision', 'branch_id')
users = table('org_users', 'user_id tenant_id email password_hash status locked_until created_at updated_at', 'user_id')
assignments = table('org_user_branches', 'assignment_id user_id tenant_id branch_id role_code status access_from access_until created_at updated_at', 'assignment_id')
plans = table('org_plans', 'plan_id plan_code plan_name device_limit db_storage_limit_bytes media_storage_limit_bytes media_file_limit status created_at updated_at', 'plan_id')
features = table('org_features', 'feature_id module_id feature_code feature_name feature_group min_plan_level is_system_owner_only status updated_at', 'feature_id')
modules = table('org_modules', 'module_id module_code module_key module_title feature_group group_key icon_key display_order status created_at updated_at', 'module_id')
entitlements = table('org_plan_entitlements', 'plan_id feature_id is_enabled updated_at', None)
role_defaults = table('org_role_default_features', 'role_code feature_id is_allowed updated_at', None)
permissions = table('org_tenant_role_permissions', 'tenant_id branch_id user_id role_code feature_id is_allowed updated_at', None)
branch_features = table('org_branch_feature_overrides', 'tenant_id branch_id feature_id is_enabled created_at updated_at', None)
branch_modules = table('org_branch_module_overrides', 'tenant_id branch_id module_code is_enabled created_at updated_at', None)
licenses = table('org_licenses', 'license_id tenant_id branch_id plan_id activation_key_digest activation_key_wrapped status valid_from valid_until created_at updated_at', 'license_id')
devices = table('org_devices', 'device_id tenant_id branch_id license_id install_key_digest platform device_label status activated_at last_verified_at revoked_at activation_claimed_at installation_instance_id activation_request_id replaces_device_id updated_at', 'device_id')
usage = table('org_branch_usage', 'branch_id tenant_id db_used_bytes media_used_bytes media_file_count measured_at updated_at', 'branch_id')

RESOURCES = {
 'tenants': (branches, 'tenant_id', {'tenant_name', 'business_type', 'tenant_status'}),
 'branches': (branches, 'branch_id', {'branch_name', 'branch_code', 'branch_status', 'timezone_name'}),
 'users': (users, 'user_id', {'email', 'status'}),
 'assignments': (assignments, 'assignment_id', {'role_code', 'status', 'access_from', 'access_until'}),
 'plans': (plans, 'plan_id', {'plan_name', 'device_limit', 'db_storage_limit_bytes', 'media_storage_limit_bytes', 'media_file_limit', 'status', 'enabled_features'}),
 'features': (features, 'feature_id', set()),
 'modules': (modules, 'module_id', {'module_title', 'group_key', 'icon_key', 'display_order', 'status'}),
 'entitlements': (entitlements, ('plan_id', 'feature_id'), {'is_enabled'}),
 'role-defaults': (role_defaults, ('role_code', 'feature_id'), {'is_allowed'}),
 'permissions': (permissions, ('tenant_id', 'branch_id', 'user_id', 'role_code', 'feature_id'), {'is_allowed'}),
 'branch-features': (branch_features, ('branch_id', 'feature_id'), {'is_enabled'}),
 'branch-modules': (branch_modules, ('branch_id', 'module_code'), {'is_enabled'}),
 'licenses': (licenses, 'license_id', {'plan_id', 'plan_code', 'status', 'valid_from', 'valid_until'}),
 'devices': (devices, 'device_id', {'device_label', 'status'}),
 'usage': (usage, 'branch_id', set()),
}
HIDDEN = {'password_hash', 'activation_key_digest', 'activation_key_wrapped', 'install_key_digest'}
STATUSES = {
 'tenant_status': {'pending', 'active', 'disabled', 'suspended', 'deleted'},
 'branch_status': {'active', 'disabled', 'deleted'},
 'users': {'invited', 'active', 'suspended', 'disabled', 'deleted'},
 'assignments': {'active', 'disabled', 'deleted'}, 'plans': {'active', 'disabled', 'deleted'},
 'licenses': {'draft', 'active', 'suspended', 'expired', 'revoked', 'deleted'},
 'modules': {'active', 'disabled'},
 'devices': {'active', 'disabled', 'revoked', 'deleted'},
}


# Tier eligibility is a ceiling, not a commercial grant. DEC-011's current
# implementation baseline requires explicit plan and staff grants.
PLAN_LEVELS = feature_policy.PLAN_LEVELS


def eligible_for_plan(feature, plan):
    return feature_policy.eligible_for_plan(feature, plan)


def plan_feature_enabled(db, plan, feature):
    if plan['status'] != 'active' or not eligible_for_plan(feature, plan):
        return False
    explicit = db.execute(select(entitlements.c.is_enabled).where(
        entitlements.c.plan_id == plan['plan_id'],
        entitlements.c.feature_id == feature['feature_id'])).scalar_one_or_none()
    return feature_policy.plan_feature_enabled(feature, plan, explicit)


def branch_feature_enabled(db, branch_id, feature_id):
    """Branch-specific business-feature gate; no row means inherited plan default."""
    value = db.execute(select(branch_features.c.is_enabled).where(
        branch_features.c.branch_id == branch_id,
        branch_features.c.feature_id == feature_id)).scalar_one_or_none()
    return value != 0


def utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def wire(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc).isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, int):
        return str(value)  # Preserve unsigned BIGINT across Flutter Web JSON.
    return value


def resource(name):
    if name not in RESOURCES:
        c.fail('NOT_FOUND', 404, 'Unknown management resource')
    return RESOURCES[name]


def number(value, zero=False):
    if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,19}', str(value)):
        c.fail('INVALID_INPUT', 400, 'Expected a numeric identifier or limit')
    result = int(value)
    if result < (0 if zero else 1) or result > 2 ** 63 - 1:
        c.fail('INVALID_INPUT', 400, 'Number is out of range')
    return result


def condition(name, target):
    tbl, pk, _ = resource(name)
    keys = (pk,) if isinstance(pk, str) else pk
    values = str(target).split('~')
    if len(keys) != len(values):
        c.fail('INVALID_INPUT', 400, 'Invalid resource identifier')
    clauses = []
    for key, value in zip(keys, values):
        if key == 'role_code':
            if value not in ('owner', 'manager', 'senior_employee', 'employee'):
                c.fail('INVALID_INPUT', 400, 'Unknown branch role')
        elif key == 'module_code':
            if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', value):
                c.fail('INVALID_INPUT', 400, 'Unknown business module')
        else:
            value = number(value, zero=key in ('branch_id', 'user_id') and name == 'permissions')
        clauses.append(tbl.c[key] == value)
    return and_(*clauses)


def target_id(name, row):
    _, pk, _ = resource(name)
    keys = (pk,) if isinstance(pk, str) else pk
    return '~'.join(str(row[key]) for key in keys)


def read_columns(db, name, tbl):
    if name != 'devices':
        return list(tbl.c)
    # Open the table in this transaction before inspecting its optional column.
    # MySQL retains the metadata lock, so ALTER cannot race a legacy projection.
    db.execute(select(tbl.c.device_id).limit(0))
    replacement_ready = has_device_replacement(db)
    return [column if column.name != 'replaces_device_id' or replacement_ready
            else literal(None, type_=column.type).label(column.name) for column in tbl.c]


def snapshot(db, name, target):
    tbl, pk, _ = resource(name)
    ordering = [tbl.c[key] for key in ((pk,) if isinstance(pk, str) else pk)]
    if name == 'tenants':
        ordering.append(tbl.c.branch_id)
    rows = [dict(r) for r in db.execute(select(*read_columns(db, name, tbl)).where(condition(name, target)).order_by(*ordering).with_for_update()).mappings()]
    if name == 'plans' and rows:
        rows[0]['enabled_features'] = list(db.execute(select(entitlements.c.feature_id).where(entitlements.c.plan_id == rows[0]['plan_id'], entitlements.c.is_enabled == 1).order_by(entitlements.c.feature_id).with_for_update()).scalars())
    return rows


def revision(db, name, target, rows, *, version=None):
    # A paginated read may supply the version from its batched lookup.
    # Signed write/snapshot paths keep the existing authoritative lookup.
    if version is None:
        key = name + ':' + str(target)
        version = db.execute(select(a.versions.c.revision).where(a.versions.c.resource_key == key)).scalar_one_or_none() or 0
    return c.digest(c.canonical({'version': version, 'rows': [{k: wire(v) for k, v in r.items()} for r in rows]}))


def project(db, name, row, rows=None, *, version=None):
    target = target_id(name, row)
    if name == 'plans' and rows is None:
        rows = snapshot(db, name, target)
        row = rows[0]
    result = {k: wire(v) for k, v in row.items() if k not in HIDDEN}
    if name == 'tenants':
        result = {k: result[k] for k in ('tenant_id', 'tenant_code', 'tenant_name', 'business_type', 'tenant_status', 'created_at', 'updated_at')}
        result['branch_count'] = len(rows or [])
        # Tenant contact comes from a currently assigned owner (not a made-up
        # phone/contact field). Only authenticated Platform Admin can see this.
        now_at = utc()
        result['contact_email'] = db.execute(
            select(users.c.email).select_from(
                users.join(assignments, assignments.c.user_id == users.c.user_id)
            ).where(users.c.tenant_id == row['tenant_id'],
                    users.c.status.notin_(['disabled', 'deleted']),
                    assignments.c.role_code == 'owner',
                    assignments.c.status == 'active',
                    assignments.c.access_from <= now_at,
                    or_(assignments.c.access_until.is_(None),
                        assignments.c.access_until > now_at))
            .order_by(users.c.user_id).limit(1)).scalar_one_or_none()
    result['id'] = target
    result['revision'] = revision(db, name, target, rows or [row], version=version)
    if name in ('licenses', 'devices'):
        result['key_present'] = True
    return result


def listing(db, name, params):
    tbl, pk, _ = resource(name)
    columns = read_columns(db, name, tbl)
    page = number(params.get('page', 1))
    size = min(number(params.get('page_size', 20)), 50)
    if page > 10000:
        c.fail('INVALID_INPUT', 400, 'Page out of range')
    clauses = []
    # Soft-deleted records are kept in SQL for audit/recovery but never returned
    # by the normal Admin directory (even if the client supplies status=deleted).
    if name == 'tenants':
        clauses.append(tbl.c.tenant_status != 'deleted')
    elif name == 'branches':
        clauses.extend((tbl.c.branch_status != 'deleted',
                        tbl.c.tenant_status != 'deleted'))
    elif 'status' in tbl.c and name not in ('audit',):
        clauses.append(tbl.c.status != 'deleted')
    if name == 'assignments':
        clauses.append(tbl.c.user_id.in_(select(users.c.user_id).where(
            users.c.status != 'deleted')))
    if name not in ('tenants', 'branches') and 'tenant_id' in tbl.c:
        clauses.append(tbl.c.tenant_id.in_(
            select(branches.c.tenant_id).where(
                branches.c.tenant_status != 'deleted')))
    if name in ('licenses', 'devices', 'assignments', 'usage', 'branch-features', 'branch-modules'):
        clauses.append(tbl.c.branch_id.in_(select(branches.c.branch_id).where(
            branches.c.branch_status != 'deleted',
            branches.c.tenant_status != 'deleted')))
    # Branch People are determined by the CURRENT access window, not tenant
    # membership. Moving staff out of A must immediately hide them from A.
    if name == 'users' and params.get('branch_id'):
        bid = number(params['branch_id'])
        at = utc()
        clauses.append(users.c.user_id.in_(select(assignments.c.user_id).where(
            assignments.c.branch_id == bid,
            assignments.c.status == 'active',
            assignments.c.access_from <= at,
            or_(assignments.c.access_until.is_(None),
                assignments.c.access_until > at))))
    if name == 'assignments' and params.get('effective_only') == '1':
        at = utc()
        clauses.extend((assignments.c.status == 'active',
                        assignments.c.access_from <= at,
                        or_(assignments.c.access_until.is_(None),
                            assignments.c.access_until > at)))
    for key in ('tenant_id', 'branch_id', 'plan_id', 'user_id'):
        if params.get(key) and key in tbl.c:
            clauses.append(tbl.c[key] == number(params[key], zero=name == 'permissions' and key in ('branch_id', 'user_id')))
    if name == 'tenants' and params.get('business_type'):
        clauses.append(tbl.c.business_type == str(params['business_type'])[:40])
    status_field = 'tenant_status' if name == 'tenants' else 'branch_status' if name == 'branches' else 'status'
    if params.get('status') and status_field in tbl.c:
        clauses.append(tbl.c[status_field] == str(params['status'])[:20])
    if params.get('q'):
        query = str(params['q'])[:100].replace('!', '!!').replace('%', '!%').replace('_', '!_')
        searchable = [col for col in columns if col.name.endswith(('_name', '_code'))
                      or col.name in ('email', 'device_label', 'role_code', 'feature_group', 'module_code', 'module_title', 'group_key', 'icon_key', 'timezone_name', 'platform')]
        matches = [col.like('%' + query + '%', escape='!') for col in searchable]
        # Exact numeric matches retain BIGINT precision and never interpolate SQL.
        raw_query = str(params['q'])[:100].strip()
        if re.fullmatch(r'[0-9]{1,19}', raw_query) and 0 <= int(raw_query) <= 2 ** 63 - 1:
            matches.extend(col == int(raw_query) for col in columns if col.name.endswith('_id'))
        if matches:
            clauses.append(or_(*matches))
    order = pk if isinstance(pk, str) else pk[0]
    allowed_sort = {order, 'created_at', status_field, 'tenant_name', 'branch_name', 'email', 'plan_name', 'device_label', 'feature_name', 'module_title', 'display_order'}
    sort = str(params.get('sort', order))
    if sort not in allowed_sort or sort not in tbl.c:
        c.fail('INVALID_INPUT', 400, 'Unsupported sort field')
    sort_col = tbl.c[sort].desc() if params.get('direction') == 'desc' else tbl.c[sort].asc()
    if name == 'tenants':
        count = db.execute(select(func.count(func.distinct(tbl.c.tenant_id))).where(*clauses)).scalar_one()
        ids = db.execute(select(tbl.c.tenant_id).where(*clauses).group_by(tbl.c.tenant_id)
            .order_by((func.min(tbl.c[sort]).desc() if params.get('direction') == 'desc' else func.min(tbl.c[sort]).asc()), tbl.c.tenant_id)
            .limit(size).offset((page - 1) * size)).scalars().all()
        items = []
        for tid in ids:
            rows = snapshot(db, name, tid)
            items.append(project(db, name, rows[0], rows))
    else:
        count = db.execute(select(func.count()).select_from(tbl).where(*clauses)).scalar_one()
        rows = db.execute(select(*columns).where(*clauses).order_by(
            sort_col, *(tbl.c[k] for k in ((pk,) if isinstance(pk, str) else pk))
        ).limit(size).offset((page - 1) * size)).mappings()
        # Only simple permission-related directory records use this path.
        # Plans/tenants have multi-row snapshots and retain their old projection.
        if name in ('features', 'entitlements', 'branch-features', 'modules',
                    'branch-modules', 'permissions', 'role-defaults', 'licenses'):
            records = [dict(row) for row in rows]
            keys = [name + ':' + target_id(name, row) for row in records]
            versions = dict(db.execute(
                select(a.versions.c.resource_key, a.versions.c.revision)
                .where(a.versions.c.resource_key.in_(keys))
            ).tuples().all()) if keys else {}
            items = [project(db, name, row, version=versions.get(key, 0))
                     for key, row in zip(keys, records)]
        else:
            items = [project(db, name, dict(row)) for row in rows]
    return {'items': items, 'page': page, 'page_size': size, 'total': count, 'fetched_at': utc().replace(tzinfo=timezone.utc).isoformat()}



def next_tenant_code(db):
    """Server-only monotonic human-readable tenant reference, never the numeric tenant_id.

    Only tenant creation commits allocate the value; preview is informational.
    The platform-admin singleton row serializes all approved writes.
    """
    numbers = []
    for value in db.execute(select(branches.c.tenant_code).where(
            branches.c.tenant_code.like('KAL-%')).distinct()).scalars():
        match = re.fullmatch(r'KAL-([0-9]{1,12})', value or '')
        if match:
            numbers.append(int(match.group(1)))
    return 'KAL-' + str(max([2000, *numbers]) + 1).zfill(6)


def ensure_commercial_plan(db, code, stamp, source_plan_id=None):
    """Resolve or provision a selected standard tier within the approved transaction."""
    found = db.execute(select(plans).where(
        plans.c.plan_code == code).with_for_update()).mappings().first()
    if found:
        if found['status'] != 'active':
            c.fail('PLAN_DISABLED', 409, 'Selected plan is inactive')
        return found['plan_id']
    if code not in BUILTIN_PLAN_TIERS:
        c.fail('INVALID_PLAN', 400, 'Choose Mini, Silver, Gold or Diamond')
    label, cap = BUILTIN_PLAN_TIERS[code]
    new_id = db.execute(insert(plans).values(
        plan_code=code, plan_name=label, device_limit=cap,
        status='active', created_at=stamp, updated_at=stamp)).inserted_primary_key[0]
    # Copy Mini entitlements as current defaults for newly configured tiers;
    # if Mini has not yet been configured, the new plan is DENY by default.
    mini_id = source_plan_id or db.execute(select(plans.c.plan_id).where(
        plans.c.plan_code == 'mini')).scalar_one_or_none()
    if mini_id and mini_id != new_id:
        for feature_id, enabled in db.execute(select(
                entitlements.c.feature_id, entitlements.c.is_enabled).where(
                entitlements.c.plan_id == mini_id)).all():
            db.execute(insert(entitlements).values(
                plan_id=new_id, feature_id=feature_id,
                is_enabled=enabled, updated_at=stamp))
    bump(db, 'plans', str(new_id))
    return new_id


def commercial_plan_overview(db):
    """Authenticated global plan catalog, including tiers not yet in SQL.

    Counts are computed server-side from the FULL licensed/device tables, not
    from paginated Flutter lists. No monetary price is invented.
    """
    result = []
    for code, (label, default_cap) in BUILTIN_PLAN_TIERS.items():
        row = db.execute(select(plans).where(
            plans.c.plan_code == code)).mappings().first()
        if row is None:
            result.append(dict(code=code, name=label, configured=False,
                               status='not_created', device_limit=default_cap,
                               plan_id=None, branch_count=0, active_devices=0,
                               claimed_devices=0, price=None))
            continue
        pid = row['plan_id']
        licensed = db.execute(select(func.count()).select_from(licenses).where(
            licenses.c.plan_id == pid, licenses.c.status != 'deleted')).scalar_one()
        live_devices = db.execute(select(func.count()).select_from(
            devices.join(licenses, devices.c.license_id == licenses.c.license_id)
        ).where(licenses.c.plan_id == pid,
                licenses.c.status != 'deleted',
                devices.c.status == 'active')).scalar_one()
        claimed = db.execute(select(func.count()).select_from(
            devices.join(licenses, devices.c.license_id == licenses.c.license_id)
        ).where(licenses.c.plan_id == pid, licenses.c.status != 'deleted',
                devices.c.status == 'active',
                devices.c.activation_claimed_at.is_not(None))).scalar_one()
        result.append(dict(code=code, name=row['plan_name'], configured=True,
                           plan_id=str(pid), status=row['status'],
                           device_limit=int(row['device_limit']),
                           branch_count=int(licensed),
                           active_devices=int(live_devices),
                           claimed_devices=int(claimed), price=None))
    return {'items': result, 'total': len(result)}



def detail(db, name, target):
    rows = snapshot(db, name, target)
    if not rows:
        c.fail('NOT_FOUND', 404, 'Record not found')
    return project(db, name, rows[0], rows)


def normalize(name, changes, create=False):
    tbl, _, editable = resource(name)
    allowed = set(editable)
    if create:
        allowed |= {
          'tenants': {'branch_code', 'branch_name', 'timezone_name', 'owner_email', 'plan_id', 'plan_code'},
          'branches': {'tenant_id'}, 'users': {'tenant_id', 'branch_id', 'role_code', 'access_from'},
          'plans': {'plan_code'},
          'assignments': {'tenant_id', 'branch_id', 'user_id', 'additional_branch_ids'},
          'licenses': {'tenant_id', 'branch_id'},
          'devices': {'tenant_id', 'branch_id', 'license_id', 'platform'},
          'permissions': {'tenant_id', 'branch_id', 'user_id', 'role_code', 'feature_id'},
          'branch-features': {'tenant_id', 'branch_id', 'feature_id'},
          'branch-modules': {'tenant_id', 'branch_id', 'module_code'},
          'entitlements': {'plan_id', 'feature_id'},
        }.get(name, set())
    if not isinstance(changes, dict) or not changes or set(changes) - allowed:
        c.fail('INVALID_FIELDS', 400, 'Unknown, immutable or empty change fields')
    result = {}
    for key, value in changes.items():
        if key in ('enabled_features', 'additional_branch_ids'):
            if not isinstance(value, list) or len(value) > (100 if key == 'enabled_features' else 20):
                c.fail('INVALID_INPUT', 400, 'Invalid bounded ID list')
            result[key] = sorted(set(number(item) for item in value))
        elif key == 'plan_code' and name in ('licenses', 'tenants'):
            if not isinstance(value, str) or value not in BUILTIN_PLAN_TIERS:
                c.fail('INVALID_INPUT', 400, 'Select Mini, Silver, Gold or Diamond')
            if 'plan_id' in changes:
                c.fail('INVALID_FIELDS', 400, 'Choose a plan code or an existing plan ID, not both')
            result[key] = value
        elif key == 'display_order':
            if (isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,4}', str(value))
                    or int(value) > 9999):
                c.fail('INVALID_INPUT', 400, 'Display order must be a whole number from 0 to 9999')
            result[key] = int(value)
        elif key == 'device_limit':
            if (isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,19}', str(value))
                    or not 1 <= int(value) <= 100):
                c.fail('INVALID_LIMIT', 400, 'Active registered POS device cap must be a whole number from 1 to 100')
            result[key] = int(value)
        elif key.endswith('_id') or key.endswith('_bytes') or key == 'media_file_limit':
            if value is None and key in ('db_storage_limit_bytes', 'media_storage_limit_bytes', 'media_file_limit'):
                result[key] = None
            else:
                result[key] = number(value, zero=key in ('branch_id', 'user_id') and name == 'permissions' or key.endswith('_bytes') or key == 'media_file_limit')
        elif key in ('is_allowed', 'is_enabled'):
            if value not in (True, False, 0, 1, '0', '1'):
                c.fail('INVALID_INPUT', 400, 'A boolean permission is required')
            result[key] = int(value)
        elif key in ('valid_from', 'valid_until', 'access_from', 'access_until', 'locked_until'):
            if value is None and key.endswith('until'):
                result[key] = None
            else:
                try:
                    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if parsed.tzinfo is None:
                        raise ValueError()
                    result[key] = parsed.astimezone(timezone.utc).isoformat()
                except (ValueError, TypeError, AttributeError):
                    c.fail('INVALID_INPUT', 400, 'Use an ISO 8601 timestamp with timezone')
        else:
            maximum = {'tenant_name':120, 'branch_name':120, 'device_label':80, 'email':191,
                       'owner_email':191, 'timezone_name':64, 'plan_name':40,
                       'plan_code':20, 'module_title':120, 'group_key':48, 'icon_key':64}.get(key, 40)
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum or any(ord(ch) < 32 for ch in value):
                c.fail('INVALID_INPUT', 400, 'Invalid ' + key)
            value = value.strip()
            if key in ('email', 'owner_email'):
                value = value.lower()
                if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
                    c.fail('INVALID_INPUT', 400, 'Invalid email address')
            if key in ('tenant_status', 'branch_status') or key == 'status':
                if value not in STATUSES.get(name if key == 'status' else key, set()):
                    c.fail('INVALID_INPUT', 400, 'Unsupported status')
            if key == 'role_code' and value not in ('owner', 'manager', 'senior_employee', 'employee'):
                c.fail('INVALID_INPUT', 400, 'Unsupported role')
            if key == 'platform' and value not in ('android', 'windows'):
                c.fail('INVALID_INPUT', 400, 'Unsupported POS platform')
            if key == 'icon_key' and not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', value):
                c.fail('INVALID_INPUT', 400, 'Unsupported icon key')
            if key == 'group_key' and value not in ('YOUR SHOP', 'DAILY OPERATIONS', 'PEOPLE & PARTNERS', 'BUSINESS MANAGEMENT'):
                c.fail('INVALID_INPUT', 400, 'Unsupported module menu group')
            if key == 'timezone_name':
                from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
                try:
                    ZoneInfo(value)
                except ZoneInfoNotFoundError:
                    c.fail('INVALID_INPUT', 400, 'Unknown timezone')
            result[key] = value
    return result


def db_values(values):
    return {k: datetime.fromisoformat(v).replace(tzinfo=None) if k in ('valid_from', 'valid_until', 'access_from', 'access_until', 'locked_until') and isinstance(v, str) else v for k, v in values.items()}


def required(values, *keys):
    if any(k not in values or values[k] is None for k in keys):
        c.fail('INVALID_INPUT', 400, 'Required fields: ' + ', '.join(keys))


def locked(db, tbl, clause):
    row = db.execute(select(tbl).where(clause).with_for_update()).mappings().first()
    if not row:
        c.fail('DEPENDENCY_MISSING', 409, 'Required related record is missing')
    return dict(row)


def device_limit_error(plan, license_row, active_count, proposed=None):
    # Only authorized, transactionally read business values. No SQL/provider text.
    name = str(plan.get('plan_name') or plan.get('plan_code') or 'Selected plan')[:40]
    limit = int(plan['device_limit'])
    details = {'plan_id': str(plan['plan_id']), 'plan_name': name,
               'device_limit': limit, 'active_registered': str(active_count),
               'license_id': str(license_row['license_id']), 'branch_id': str(license_row['branch_id'])}
    message = (f'Plan {name} allows {limit} active registered POS devices; '
               f'this license currently has {active_count}. ')
    if proposed is not None:
        details['proposed_device_limit'] = int(proposed)
        message += f'The proposed cap {proposed} would exclude existing registrations. '
    message += 'Disable/revoke an active POS registration or select an active plan with a sufficient device cap.'
    c.fail('DEVICE_LIMIT', 409, message, details=details)



def active_branch_user_count(db, branch_id):
    # Active assignments reserve a user seat, including future access windows.
    # Expired access is no longer a reserved seat. Future active assignments
    # still reserve capacity so an upcoming shift cannot overbook a branch.
    return db.execute(select(func.count(func.distinct(assignments.c.user_id)))
        .where(assignments.c.branch_id == branch_id,
               assignments.c.status == 'active',
               or_(assignments.c.access_until.is_(None),
                   assignments.c.access_until > utc()))).scalar_one()


def tenant_user_count(db, tenant_id):
    # Invited identities reserve a seat; disabling an identity releases it.
    return db.execute(select(func.count()).select_from(users).where(
        users.c.tenant_id == tenant_id, users.c.status.notin_(['disabled', 'deleted']))).scalar_one()


def licensed_user_capacity(db, tenant_id, *, license_override=None, plan_override=None):
    # Licensing is branch-scoped; for multi-branch tenants, total identity seats
    # equal the sum of licensed branch capacities. Never use a global seed limit.
    rows = db.execute(select(licenses.c.license_id, licenses.c.plan_id,
        licenses.c.status.label('license_status'), plans.c.plan_name,
        plans.c.device_limit, plans.c.status.label('plan_status'))
        .select_from(licenses.join(plans, licenses.c.plan_id == plans.c.plan_id))
        .where(licenses.c.tenant_id == tenant_id).with_for_update()).mappings()
    limit = 0
    names = []
    for row in rows:
        if row['license_status'] in ('revoked', 'deleted'):
            continue
        target_plan = (license_override
                       if license_override and row['license_id'] == license_override['license_id']
                       else None)
        plan_status = target_plan['status'] if target_plan else row['plan_status']
        if plan_status != 'active':
            continue
        cap = (target_plan['device_limit'] if target_plan else
               plan_override['device_limit'] if plan_override and row['plan_id'] == plan_override['plan_id']
               else row['device_limit'])
        limit += int(cap)
        names.append(str(target_plan['plan_name'] if target_plan else row['plan_name'])[:40])
    return limit, names


def user_limit_error(limit, registered, names, *, scope='tenant'):
    label = ', '.join(dict.fromkeys(names))[:100] or 'current licensed plan'
    details = {'plan_name': label, 'user_limit': int(limit),
               'registered_users': str(registered), 'scope': scope}
    c.fail('USER_LIMIT', 409,
           f'{label} allows {limit} registered user(s) for this {scope}; '
           f'{registered} already occupy seats. Disable an unused identity or '
           'upgrade the affected branch license plan before adding another user/role.',
           details=details)



def validate_new_user_branch(db, values):
    """Validate a branch-scoped identity invitation before the user row exists.

    The actual role insert is independently validated inside the commit transaction.
    """
    if not values.get('branch_id'):
        if 'role_code' in values or 'access_from' in values:
            c.fail('INVALID_FIELDS', 400, 'Branch role requires a branch')
        return
    required(values, 'tenant_id', 'branch_id', 'role_code', 'access_from')
    if values['role_code'] not in ('employee', 'senior_employee', 'manager', 'owner'):
        c.fail('INVALID_INPUT', 400, 'Unsupported branch role')
    branch = locked(db, branches, and_(
        branches.c.branch_id == values['branch_id'],
        branches.c.tenant_id == values['tenant_id']))
    if branch['branch_status'] != 'active' or branch['tenant_status'] != 'active':
        c.fail('BRANCH_INACTIVE', 409, 'An active tenant and branch are required')
    lic = locked(db, licenses, and_(
        licenses.c.branch_id == values['branch_id'],
        licenses.c.tenant_id == values['tenant_id']))
    plan = locked(db, plans, plans.c.plan_id == lic['plan_id'])
    if lic['status'] != 'active' or plan['status'] != 'active' or (
            lic['valid_until'] is None or lic['valid_until'] <= utc() or
            (lic['valid_from'] is not None and lic['valid_from'] > utc())):
        c.fail('LICENSE_INACTIVE', 409, 'An active branch license is required')
    count = active_branch_user_count(db, values['branch_id'])
    if count >= plan['device_limit']:
        user_limit_error(plan['device_limit'], count, [plan['plan_name']], scope='branch')


def validate(db, name, values, old=None):
    old = old or {}
    merged = {**old, **db_values(values)}
    status_key = ('tenant_status' if name == 'tenants' else
                  'branch_status' if name == 'branches' else 'status')
    if old and old.get(status_key) == 'deleted':
        c.fail('RECORD_DELETED', 409,
               'This record is archived. Restoration requires an authorized database recovery procedure.')
    if status_key in values and values[status_key] == 'deleted':
        if not old or set(values) != {status_key}:
            c.fail('INVALID_FIELDS', 400, 'Archive only an existing record; change no other fields')
        if name == 'plans':
            active_links = db.execute(select(licenses.c.license_id).where(
                licenses.c.plan_id == old['plan_id'],
                licenses.c.status != 'deleted').with_for_update()).first()
            if active_links:
                c.fail('PLAN_IN_USE', 409,
                       'This plan is linked to branch licenses. Move those licenses before archiving the plan.')
        if name == 'users':
            # Do not leave an active shop without its only branch owner.
            owner_branches = db.execute(select(assignments.c.branch_id).where(
                assignments.c.user_id == old['user_id'],
                assignments.c.status == 'active',
                assignments.c.role_code == 'owner').with_for_update()).scalars().all()
            for bid in owner_branches:
                replacement_owner = db.execute(select(assignments.c.user_id)
                    .select_from(assignments.join(users,
                        assignments.c.user_id == users.c.user_id))
                    .where(assignments.c.branch_id == bid,
                           assignments.c.user_id != old['user_id'],
                           assignments.c.role_code == 'owner',
                           assignments.c.status == 'active',
                           users.c.status.notin_(['disabled', 'deleted']))
                    .with_for_update()).first()
                if replacement_owner is None:
                    c.fail('LAST_OWNER', 409,
                           'Assign a different branch owner before archiving this user.')
        return merged
    if name in ('branches', 'users', 'assignments', 'licenses', 'devices', 'permissions', 'branch-features', 'branch-modules'):
        required(merged, 'tenant_id')
        tenant = locked(db, branches, branches.c.tenant_id == merged['tenant_id'])
        if tenant['tenant_status'] == 'deleted':
            c.fail('TENANT_DELETED', 409, 'Archived tenants cannot receive new records or changes')
        if merged.get('branch_id'):
            branch = locked(db, branches, and_(branches.c.tenant_id == merged['tenant_id'], branches.c.branch_id == merged['branch_id']))
            if branch['branch_status'] == 'deleted':
                c.fail('BRANCH_DELETED', 409, 'Archived branches cannot receive new records or changes')
    if name == 'users':
        required(merged, 'email')
        if not old and not merged.get('_password_hash'):
            c.fail('PASSWORD_REQUIRED', 400, 'Set a password before activating this user')
        if old and old.get('status') == 'invited' and merged.get('status') == 'active' and not merged.get('_password_hash'):
            c.fail('PASSWORD_REQUIRED', 409, 'Set an Admin-approved password before activating this invited user')
        clash = db.execute(select(users.c.user_id).where(users.c.tenant_id == merged['tenant_id'], users.c.email == merged['email'], users.c.user_id != old.get('user_id', 0))).first()
        if clash:
            c.fail('DUPLICATE_EMAIL', 409, 'Email already belongs to this tenant')
        if not old:
            validate_new_user_branch(db, merged)
        # New identities are active after an approved password setup. Never
        # let a disabled-status draft bypass licensed tenant seat limits.
        if not old or (old.get('status') == 'disabled' and merged.get('status') != 'disabled'):
            limit, names = licensed_user_capacity(db, merged['tenant_id'])
            registered = tenant_user_count(db, merged['tenant_id'])
            if registered >= limit:
                user_limit_error(limit, registered, names)
    if name == 'branches' and not old:
        required(merged, 'branch_name')
    if name == 'assignments':
        required(merged, 'user_id', 'branch_id', 'role_code', 'access_from')
        target_user = locked(db, users, and_(users.c.user_id == merged['user_id'], users.c.tenant_id == merged['tenant_id']))
        if target_user['status'] == 'deleted':
            c.fail('USER_DELETED', 409, 'Archived people cannot receive branch roles')
        start, end = merged['access_from'], merged.get('access_until')
        if end and end <= start:
            c.fail('INVALID_WINDOW', 400, 'Access end must follow start')
        if merged.get('status', 'active') == 'active':
            overlap = db.execute(select(assignments.c.assignment_id).where(
                assignments.c.user_id == merged['user_id'], assignments.c.branch_id == merged['branch_id'],
                assignments.c.status == 'active', assignments.c.assignment_id != old.get('assignment_id', 0),
                or_(assignments.c.access_until.is_(None), assignments.c.access_until > start),
                assignments.c.access_from < (end or datetime.max)).with_for_update()).first()
            if overlap:
                c.fail('ROLE_OVERLAP', 409, 'Role access windows overlap')
            if not old or old.get('status') != 'active':
                # One user can have multiple non-overlapping assignments, but
                # each different active user consumes one branch seat.
                already = db.execute(select(assignments.c.assignment_id).where(
                    assignments.c.branch_id == merged['branch_id'],
                    assignments.c.user_id == merged['user_id'],
                    assignments.c.status == 'active').with_for_update()).first()
                lic = locked(db, licenses, licenses.c.branch_id == merged['branch_id'])
                plan = locked(db, plans, plans.c.plan_id == lic['plan_id'])
                current = active_branch_user_count(db, merged['branch_id'])
                if (plan['status'] != 'active' or lic['status'] == 'revoked'):
                    c.fail('PLAN_DISABLED', 409, 'An active branch plan is required for role access')
                if not already and current >= plan['device_limit']:
                    user_limit_error(plan['device_limit'], current, [plan['plan_name']], scope='branch')
    if name in ('licenses', 'entitlements'):
        required(merged, 'plan_id')
        if name == 'licenses' and 'plan_code' in values:
            code = values['plan_code']
            found = db.execute(select(plans).where(
                plans.c.plan_code == code).with_for_update()).mappings().first()
            if found:
                plan = dict(found)
            else:
                label, cap = BUILTIN_PLAN_TIERS[code]
                # Synthetic for staging/commit validation; insertion only at commit.
                plan = {'plan_id': -1, 'plan_code': code,
                        'plan_name': label, 'device_limit': cap, 'status': 'active'}
        else:
            plan = locked(db, plans, plans.c.plan_id == merged['plan_id'])
        if plan['status'] != 'active':
            c.fail('PLAN_DISABLED', 409, 'Plan is inactive')
    if name == 'licenses':
        required(merged, 'branch_id')
        if old.get('status') == 'revoked' and merged.get('status') != 'revoked':
            c.fail('RECOVERY_REQUIRED', 409, 'Revoked license cannot be reactivated here')
        if merged.get('status') == 'active':
            required(merged, 'valid_from', 'valid_until')
            if merged['valid_until'] <= max(merged['valid_from'], utc()):
                c.fail('INVALID_LICENSE_WINDOW', 400, 'Active license must have a future expiry')
        if old:
            count = db.execute(select(func.count()).select_from(devices).where(devices.c.license_id == old['license_id'], devices.c.status == 'active')).scalar_one()
            if count > plan['device_limit']:
                device_limit_error(plan, old, count)
            if old['plan_id'] != plan['plan_id']:
                branch_users = active_branch_user_count(db, old['branch_id'])
                if branch_users > plan['device_limit']:
                    user_limit_error(plan['device_limit'], branch_users, [plan['plan_name']], scope='branch')
                capacity, names = licensed_user_capacity(db, old['tenant_id'],
                    license_override={'license_id': old['license_id'], **plan})
                registered = tenant_user_count(db, old['tenant_id'])
                if registered > capacity:
                    user_limit_error(capacity, registered, names)
    if name == 'plans':
        if not old:
            required(merged, 'plan_code', 'plan_name', 'device_limit', 'status')
            duplicate = db.execute(select(plans.c.plan_id)
                .where(plans.c.plan_code == merged['plan_code'])
                .with_for_update()).first()
            if duplicate:
                c.fail('DUPLICATE_PLAN', 409,
                       'Plan code already exists. Edit the existing plan instead.')
        for fid in values.get('enabled_features', []):
            feature = locked(db, features, features.c.feature_id == fid)
            if feature['is_system_owner_only'] or feature['status'] != 'active':
                c.fail('INVALID_ENTITLEMENT', 400, 'Only active non-owner features can be granted')
            if PLAN_LEVELS.get(merged.get('plan_code'), 0) < int(feature['min_plan_level'] or 1):
                c.fail('PLAN_DENIED', 409, 'Feature is above this commercial plan tier')
        cap = merged.get('device_limit', 1)
        if cap < 1 or cap > 100:
            c.fail('INVALID_LIMIT', 400, 'Device cap must be between 1 and 100')
        if old:
            for lic in db.execute(select(licenses.c.license_id, licenses.c.branch_id).where(licenses.c.plan_id == old['plan_id']).with_for_update()).mappings():
                count = db.execute(select(func.count()).select_from(devices).where(devices.c.license_id == lic['license_id'], devices.c.status == 'active')).scalar_one()
                if count > cap:
                    device_limit_error(old, lic, count, proposed=cap)
                if cap < old['device_limit']:
                    branch_users = active_branch_user_count(db, lic['branch_id'])
                    if branch_users > cap:
                        user_limit_error(cap, branch_users, [old['plan_name']], scope='branch')
                measured = db.execute(select(usage).where(usage.c.branch_id == lic['branch_id'])).mappings().first()
                for limit, used in [('db_storage_limit_bytes','db_used_bytes'), ('media_storage_limit_bytes','media_used_bytes'), ('media_file_limit','media_file_count')]:
                    if measured and merged.get(limit) is not None and measured[used] > merged[limit]:
                        c.fail('QUOTA_BELOW_USAGE', 409, 'Proposed quota is below measured usage')
            if cap < old['device_limit']:
                tenant_ids = db.execute(select(licenses.c.tenant_id)
                    .where(licenses.c.plan_id == old['plan_id']).distinct()).scalars()
                for tid in tenant_ids:
                    capacity, names = licensed_user_capacity(db, tid,
                        plan_override={'plan_id': old['plan_id'], 'device_limit': cap})
                    registered = tenant_user_count(db, tid)
                    if registered > capacity:
                        user_limit_error(capacity, registered, names)
    if name == 'devices':
        required(merged, 'license_id')
        lic = locked(db, licenses, and_(licenses.c.license_id == merged['license_id'], licenses.c.tenant_id == merged['tenant_id'], licenses.c.branch_id == merged['branch_id']))
        plan = locked(db, plans, plans.c.plan_id == lic['plan_id'])
        if not old or merged.get('status') == 'active':
            if plan['status'] != 'active':
                c.fail('PLAN_DISABLED', 409, 'Select an active plan before registering or enabling a POS device')
            if lic['status'] != 'active' or not lic['valid_until'] or lic['valid_until'] <= utc() or (lic['valid_from'] and lic['valid_from'] > utc()):
                c.fail('LICENSE_INACTIVE', 409, 'Active current license required')
            count = db.execute(select(func.count()).select_from(devices).where(devices.c.license_id == lic['license_id'], devices.c.status == 'active', devices.c.device_id != old.get('device_id', 0))).scalar_one()
            if count >= plan['device_limit']:
                device_limit_error(plan, lic, count + int(old.get('status') == 'active'))
        if old.get('revoked_at') and merged.get('status') != 'revoked':
            c.fail('RECOVERY_REQUIRED', 409, 'Revoked device needs a separately reviewed recovery procedure')
    if name == 'modules':
        if not old:
            c.fail('MODULE_CREATE_UNSUPPORTED', 400, 'Module identities are provisioned by the reviewed catalogue migration')
        required(merged, 'module_title', 'group_key', 'icon_key', 'display_order', 'status')
        if merged['status'] not in ('active', 'disabled'):
            c.fail('INVALID_INPUT', 400, 'Unsupported module status')
    if name == 'branch-modules':
        required(merged, 'tenant_id', 'branch_id', 'module_code', 'is_enabled')
        exists = db.execute(select(modules.c.module_id).where(
            modules.c.module_code == merged['module_code'])).first()
        if exists is None and merged['module_code'] not in feature_policy.MODULES:
            c.fail('INVALID_MODULE', 400, 'Unknown business module')
        if not old:
            duplicate = db.execute(select(branch_modules.c.module_code).where(
                branch_modules.c.branch_id == merged['branch_id'],
                branch_modules.c.module_code == merged['module_code']).with_for_update()).first()
            if duplicate:
                c.fail('ALREADY_EXISTS', 409, 'Branch module setting already exists; refresh and update')
    if name in ('permissions', 'entitlements', 'branch-features'):
        required(merged, 'feature_id')
        feature = locked(db, features, features.c.feature_id == merged['feature_id'])
        if name == 'entitlements':
            required(merged, 'plan_id', 'is_enabled')
            if merged['is_enabled'] and not eligible_for_plan(feature, plan):
                c.fail('PLAN_DENIED', 409, 'Feature is not available within this plan tier')
        if name == 'branch-features':
            required(merged, 'tenant_id', 'branch_id', 'feature_id', 'is_enabled')
            if feature['is_system_owner_only']:
                c.fail('OWNER_IMPLICIT', 400, 'System-owner recovery features cannot be overridden')
            if not old:
                duplicate = db.execute(select(branch_features.c.feature_id).where(
                    branch_features.c.branch_id == merged['branch_id'],
                    branch_features.c.feature_id == merged['feature_id']).with_for_update()).first()
                if duplicate:
                    c.fail('ALREADY_EXISTS', 409, 'Branch feature setting already exists; refresh and update')
            if merged['is_enabled']:
                lic = locked(db, licenses, and_(
                    licenses.c.branch_id == merged['branch_id'],
                    licenses.c.tenant_id == merged['tenant_id']))
                if (lic['status'] != 'active' or not lic['valid_until'] or
                        lic['valid_until'] <= utc() or
                        (lic['valid_from'] and lic['valid_from'] > utc())):
                    c.fail('LICENSE_INACTIVE', 409, 'Current active branch license is required')
                locked(db, plans, plans.c.plan_id == lic['plan_id'])
                # Admin is explicitly allowed to override plan tier via branch_features=1.
        if name == 'permissions':
            required(merged, 'branch_id', 'user_id', 'role_code', 'is_allowed')
            if feature['is_system_owner_only']:
                c.fail('OWNER_IMPLICIT', 400, 'Owner-only permissions cannot be overridden')
            if merged['user_id']:
                locked(db, users, and_(users.c.user_id == merged['user_id'], users.c.tenant_id == merged['tenant_id']))
            if merged['is_allowed']:
                scope = select(branches.c.branch_id).where(
                    branches.c.tenant_id == merged['tenant_id'],
                    branches.c.tenant_status == 'active',
                    branches.c.branch_status == 'active')
                if merged['branch_id']:
                    scope = scope.where(branches.c.branch_id == merged['branch_id'])
                for bid in db.execute(scope).scalars():
                    lic = db.execute(select(licenses).where(
                        licenses.c.branch_id == bid, licenses.c.status == 'active')).mappings().first()
                    if not lic:
                        c.fail('PLAN_DENIED', 409, 'A current active branch plan is required')
                    scoped_plan = locked(db, plans, plans.c.plan_id == lic['plan_id'])
                    bf_row = db.execute(select(branch_features.c.is_enabled).where(
                        branch_features.c.branch_id == bid,
                        branch_features.c.feature_id == feature['feature_id'],
                    )).scalar_one_or_none()
                    if bf_row is not None:
                        if not feature_policy.enabled(bf_row):
                            c.fail('BRANCH_DENIED', 409, 'Feature is disabled for this branch')
                    elif not plan_feature_enabled(db, scoped_plan, feature):
                        c.fail('PLAN_DENIED', 409, 'Feature is disabled for this branch plan')
    return merged



def normalize_transfer(changes):
    if not isinstance(changes, dict) or set(changes) != {
        'destination_branch_id', 'starts_at', 'ends_at', 'mode'
    }:
        c.fail('INVALID_FIELDS', 400, 'Transfer needs destination, start, end and mode')
    mode = changes['mode']
    if mode not in ('permanent', 'temporary'):
        c.fail('INVALID_INPUT', 400, 'Choose full-time or temporary transfer')
    branch_id = number(changes['destination_branch_id'])
    def instant(value, allow_none=False):
        if allow_none and value is None:
            return None
        if not isinstance(value, str) or len(value) > 45:
            c.fail('INVALID_DATE', 400, 'Choose a valid date and time')
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('Missing timezone')
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, TypeError, OverflowError):
            c.fail('INVALID_DATE', 400, 'Transfer dates must include a timezone')
    start = instant(changes['starts_at'])
    end = instant(changes['ends_at'], allow_none=True)
    if (mode == 'temporary') != (end is not None):
        c.fail('INVALID_WINDOW', 400, 'Temporary transfers need an end; full-time transfers do not')
    if end and end <= start:
        c.fail('INVALID_WINDOW', 400, 'Return must be after transfer start')
    return dict(destination_branch_id=branch_id, starts_at=wire(start),
                ends_at=wire(end) if end else None, mode=mode)


def validate_transfer(db, source, values):
    if source['status'] != 'active' or source['role_code'] == 'owner':
        c.fail('TRANSFER_NOT_ALLOWED', 409,
               'Only non-owner active branch roles can transfer. Assign a replacement owner separately.')
    start = datetime.fromisoformat(values['starts_at']).replace(tzinfo=None)
    end = (datetime.fromisoformat(values['ends_at']).replace(tzinfo=None)
           if values['ends_at'] else None)
    if start < utc() - timedelta(minutes=5):
        c.fail('INVALID_WINDOW', 409, 'Select a current or future transfer start')
    if start <= source['access_from'] or (source['access_until'] and
            (start >= source['access_until'] or
             (end and end > source['access_until']))):
        c.fail('INVALID_WINDOW', 409, 'Transfer must fit inside current source access window')
    member = locked(db, users, and_(
        users.c.user_id == source['user_id'],
        users.c.tenant_id == source['tenant_id']))
    if member['status'] in ('disabled', 'suspended', 'deleted'):
        c.fail('USER_INACTIVE', 409, 'Staff identity must be enabled before transfer')
    bid = values['destination_branch_id']
    if bid == source['branch_id']:
        c.fail('INVALID_BRANCH', 400, 'Select a different destination branch')
    destination = locked(db, branches, and_(
        branches.c.branch_id == bid, branches.c.tenant_id == source['tenant_id']))
    if destination['branch_status'] != 'active' or destination['tenant_status'] != 'active':
        c.fail('BRANCH_INACTIVE', 409, 'Destination branch must be active')
    license_row = locked(db, licenses, and_(
        licenses.c.branch_id == bid,
        licenses.c.tenant_id == source['tenant_id']))
    if license_row['status'] != 'active' or (
        license_row['valid_from'] and license_row['valid_from'] > start
    ) or (not license_row['valid_until']) or (
        license_row['valid_until'] <= (end or start)):
        c.fail('LICENSE_INACTIVE', 409,
               'Destination license must be active for the full transfer window')
    candidate = dict(tenant_id=source['tenant_id'], branch_id=bid,
                     user_id=source['user_id'], role_code=source['role_code'],
                     status='active', access_from=start, access_until=end)
    validate(db, 'assignments', candidate)
    return candidate



def prepare(db, body):
    name, operation = body.get('resource'), body.get('operation')
    if name == 'role-feature-batch':
        from .role_feature_batch import prepare as prepare_batch
        return prepare_batch(db, body)
    if name == 'owner-device-policy':
        return prepare_owner_device_policy(db, body)
    resource(name)
    if operation not in ('create', 'update', 'rotate-key', 'replace-device', 'transfer') or name in ('features', 'usage') or (name == 'modules' and operation != 'update'):
        c.fail('OPERATION_UNSUPPORTED', 400, 'Use a supported soft-change operation')
    if operation == 'transfer' and name != 'assignments':
        c.fail('OPERATION_UNSUPPORTED', 400, 'Use a supported soft-change operation')
    target = str(body.get('target_id', ''))
    reason = body.get('reason', '')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
        c.fail('REASON_REQUIRED', 400, 'A change reason of at most 300 characters is required')
    before, expected = None, None
    if operation != 'create':
        before = detail(db, name, target)
        expected = body.get('expected_revision')
        if expected != before['revision']:
            c.fail('STALE_REVISION', 409, 'Refresh this record before staging a change')
    if operation == 'transfer':
        changes = normalize_transfer(body.get('changes'))
        validate_transfer(db, snapshot(db, name, target)[0], changes)
    elif operation == 'replace-device':
        if name != 'devices' or body.get('changes') not in (None, {}):
            c.fail('INVALID_REPLACEMENT', 400, 'Select a claimed device without editable fields')
        verify_device_replacement(db, snapshot(db, name, target)[0])
        changes = {}
    elif operation == 'rotate-key':
        if name not in ('licenses', 'devices') or body.get('changes') not in (None, {}):
            c.fail('INVALID_ROTATION', 400, 'Select a license or device key')
        if name == 'devices':
            verify_device_key_rotation(snapshot(db, name, target)[0])
        changes = {}
    else:
        submitted = body.get('changes')
        password_hash = None
        if name in ('tenants', 'users') and (
                operation == 'create' or (name == 'users' and
                operation == 'update' and isinstance(submitted, dict) and
                'password' in submitted)):
            if not isinstance(submitted, dict):
                c.fail('INVALID_INPUT', 400, 'Change fields are required')
            password = submitted.get('password')
            if (not isinstance(password, str) or not 10 <= len(password) <= 128
                    or not password.strip() or any(ord(ch) < 32 for ch in password)):
                c.fail('PASSWORD_REQUIRED', 400, 'Enter a password of 10–128 characters')
            password_hash = generate_password_hash(password, method='scrypt')
            submitted = {k: v for k, v in submitted.items() if k != 'password'}
        # Password is a virtual, write-only user field. An existing user's
        # password-only reset legitimately has no ordinary editable columns.
        # Do not relax the allowlist for any other empty or immutable draft.
        if name == 'users' and operation == 'update' and password_hash is not None and not submitted:
            changes = {}
        else:
            changes = normalize(name, submitted, operation == 'create')
        if password_hash is not None:
            changes['_password_hash'] = password_hash
            if name == 'users' and operation == 'create':
                changes['status'] = 'active'
        if name == 'devices' and operation == 'create':
            required(changes, 'platform', 'branch_id', 'license_id', 'tenant_id')
        if name == 'tenants' and operation == 'create':
            required(changes, 'tenant_name', 'branch_name', 'owner_email', '_password_hash')
            if ('plan_code' in changes) == ('plan_id' in changes):
                c.fail('INVALID_PLAN', 400, 'Choose exactly one commercial plan')
            if 'plan_id' in changes:
                plan = locked(db, plans, plans.c.plan_id == changes['plan_id'])
                if plan['status'] != 'active':
                    c.fail('PLAN_DISABLED', 409, 'Selected plan is inactive')
            elif changes['plan_code'] in BUILTIN_PLAN_TIERS:
                existing = db.execute(select(plans).where(
                    plans.c.plan_code == changes['plan_code'])).mappings().first()
                if existing and existing['status'] != 'active':
                    c.fail('PLAN_DISABLED', 409, 'Selected plan is inactive')
        else:
            prior = snapshot(db, name, target)[0] if before else None
            validate(db, name, changes, prior)
            if name == 'assignments' and operation == 'create':
                for bid in changes.get('additional_branch_ids', []):
                    if bid == changes['branch_id']:
                        c.fail('DUPLICATE_BRANCH', 400, 'Primary branch is already included')
                    validate(db, name, {**changes, 'branch_id': bid})
    # Change payload is generated server-side; client cannot supply a false before/diff.
    return dict(resource=name, operation=operation, target_id=target if before else None,
                expected_revision=expected, reason=reason.strip(), before=before, changes=changes)



def verify_device_key_rotation(record):
    """Rotate a credential, never a claimed device binding or fixed SQLite key.

    For a claimed active device the *same* installation identity and activation
    request remain necessary for future sign-in. A lost/replaced installation
    still requires a separate authorized recovery, not this rotation.
    """
    if record['status'] != 'active' or record['revoked_at'] is not None:
        c.fail('RECOVERY_REQUIRED', 409,
               'Inactive or revoked devices require a separate reviewed recovery')
    claimed = record['activation_claimed_at'] is not None
    bound = bool(record['installation_instance_id'])
    if claimed != bound:
        c.fail('RECOVERY_REQUIRED', 409,
               'Incomplete installation binding requires authorized recovery')


def verify_device_replacement(db, record):
    """A signed replacement preserves A and creates an unclaimed registration B."""
    if not has_device_replacement(db):
        c.fail('DEVICE_REPLACEMENT_SCHEMA_REQUIRED', 503,
               'Device replacement requires the reviewed additive database migration')
    verify_device_key_rotation(record)
    if (record['activation_claimed_at'] is None
            or not record.get('activation_request_id')):
        c.fail('RECOVERY_REQUIRED', 409, 'A complete claimed source device is required')
    pending = db.execute(select(devices.c.device_id).where(
        devices.c.replaces_device_id == record['device_id'],
        devices.c.activation_claimed_at.is_(None),
        devices.c.status == 'active', devices.c.revoked_at.is_(None)
    ).with_for_update()).first()
    if pending:
        c.fail('REPLACEMENT_PENDING', 409,
               'An active replacement key already exists; revoke that unclaimed registration before replacing it')


def bump(db, name, target):
    key = name + ':' + str(target)
    exists = db.execute(select(a.versions.c.revision).where(a.versions.c.resource_key == key)).scalar_one_or_none()
    if exists is None:
        db.execute(insert(a.versions).values(resource_key=key, revision=1))
    else:
        db.execute(update(a.versions).where(a.versions.c.resource_key == key).values(revision=exists + 1))


def new_key(prefix='LC'):
    symbols = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    raw = ''.join(secrets.choice(symbols) for _ in range(8))
    value = f'{prefix}-{raw[:4]}-{raw[4:]}'
    # Matches the existing POS normalize_key: hash uppercase HYPHENATED text.
    return value, hashlib.sha256(value.encode('ascii')).digest()


def execute(db, change):
    name, operation, target = change['resource'], change['operation'], change['target_id']
    if name == 'role-feature-batch':
        from .role_feature_batch import execute as execute_batch
        return execute_batch(db, change)
    if name == 'owner-device-policy':
        return execute_owner_device_policy(db, change)
    tbl, pk, _ = resource(name)
    values = db_values(change['changes'])
    stamp = utc()
    old = None
    if operation != 'create':
        rows = snapshot(db, name, target)
        if not rows or revision(db, name, target, rows) != change['expected_revision']:
            c.fail('STALE_REVISION', 409, 'Record changed after approval was staged')
        old = rows[0]
    one_time = None
    if operation == 'transfer':
        # One signed approval, one ACID transaction. Source A is shortened,
        # destination B receives the transfer, and temporary A resumes later.
        candidate = validate_transfer(db, old, change['changes'])
        start = candidate['access_from']
        end = candidate['access_until']
        db.execute(update(assignments).where(
            assignments.c.assignment_id == old['assignment_id']).values(
                access_until=start, updated_at=stamp))
        # Re-check destination inside the committing transaction.
        validate(db, 'assignments', candidate)
        new_id = db.execute(insert(assignments).values(
            **candidate, created_at=stamp, updated_at=stamp)).inserted_primary_key[0]
        bump(db, 'assignments', str(new_id))
        if end is not None:
            resume = dict(tenant_id=old['tenant_id'],
                          branch_id=old['branch_id'], user_id=old['user_id'],
                          role_code=old['role_code'], status='active',
                          access_from=end, access_until=old['access_until'])
            validate(db, 'assignments', resume)
            resumed_id = db.execute(insert(assignments).values(
                **resume, created_at=stamp, updated_at=stamp)).inserted_primary_key[0]
            bump(db, 'assignments', str(resumed_id))
    elif operation == 'replace-device':
        verify_device_replacement(db, old)
        one_time, key_digest = new_key('DA')
        replacement_label = (old['device_label'] or 'POS device')[:66] + ' (replacement)'
        replacement_id = db.execute(insert(devices).values(
            tenant_id=old['tenant_id'], branch_id=old['branch_id'],
            license_id=old['license_id'], platform=old['platform'],
            device_label=replacement_label, status='active',
            install_key_digest=key_digest, replaces_device_id=old['device_id'],
            activated_at=stamp, updated_at=stamp)).inserted_primary_key[0]
        # Include the source in version locking without changing its claim/key.
        bump(db, 'devices', target)
        target = str(replacement_id)
        values['device_label'] = replacement_label
    elif operation == 'rotate-key':
        if name == 'devices':
            # Re-check under the committing transaction, not only at staging.
            # Rotating a device installation key revokes prior active sessions
            # and clears the claim so the rotated key can re-activate once while
            # preserving the existing per-device key in org_device_sqlite_keys.
            verify_device_key_rotation(old)
        elif old.get('status') == 'revoked':
            c.fail('RECOVERY_REQUIRED', 409, 'Revoked records cannot rotate keys')
        one_time, key_digest = new_key(license_key_prefix() if name == 'licenses' else 'DA')
        field = 'activation_key_digest' if name == 'licenses' else 'install_key_digest'
        new_values = {field: key_digest, 'updated_at': stamp}
        if name == 'licenses':
            new_values['activation_key_wrapped'] = vault.wrap_license_key(
                one_time, old['license_id'], old['tenant_id'], old['branch_id'])
        elif name == 'devices':
            new_values['activation_claimed_at'] = None
            new_values['installation_instance_id'] = None
            new_values['activation_request_id'] = None
        db.execute(update(tbl).where(condition(name, target)).values(**new_values))
        if name == 'devices':
            db.execute(text(
                "UPDATE org_auth_sessions SET revoked_at=:now "
                "WHERE device_id=:did AND tenant_id=:tid AND branch_id=:bid "
                "AND revoked_at IS NULL"
            ), dict(now=stamp, did=old['device_id'], tid=old['tenant_id'], bid=old['branch_id']))
    elif operation == 'update':
        validate(db, name, values, old)
        if name == 'plans' and 'enabled_features' in values:
            enabled = values.pop('enabled_features')
            prior = db.execute(select(entitlements).where(entitlements.c.plan_id == old['plan_id']).with_for_update()).mappings().all()
            existing = {r['feature_id'] for r in prior}
            for fid in existing | set(enabled):
                entry = dict(is_enabled=int(fid in enabled), updated_at=stamp)
                if fid in existing:
                    db.execute(update(entitlements).where(entitlements.c.plan_id == old['plan_id'], entitlements.c.feature_id == fid).values(**entry))
                else:
                    db.execute(insert(entitlements).values(plan_id=old['plan_id'], feature_id=fid, **entry))
        if name == 'users' and '_password_hash' in values:
            values['password_hash'] = values.pop('_password_hash')
        if name == 'licenses' and 'plan_code' in values:
            code = values.pop('plan_code')
            values['plan_id'] = ensure_commercial_plan(
                db, code, stamp, source_plan_id=old['plan_id'])
        if name == 'devices' and values.get('status') == 'revoked':
            values['revoked_at'] = stamp
        db.execute(update(tbl).where(condition(name, target)).values(**values, updated_at=stamp))
    elif name == 'tenants':
        required(values, 'tenant_name', 'branch_name', 'owner_email', '_password_hash')
        if 'plan_code' in values:
            values['plan_id'] = ensure_commercial_plan(db, values.pop('plan_code'), stamp)
        required(values, 'plan_id')
        # Leave tenant_code / branch_code empty when omitted so MariaDB BEFORE INSERT
        # trigger auto-generates K+5 and B+2 short random codes.
        values['tenant_code'] = values.get('tenant_code') or ''
        values['branch_code'] = values.get('branch_code') or ''
        owner_password_hash = values.pop('_password_hash')
        tid = secrets.randbelow(2 ** 63 - 1) + 1
        if db.execute(select(branches.c.tenant_id).where(branches.c.tenant_id == tid)).first():
            c.fail('ID_CONFLICT', 409, 'Retry with a new reviewed request')
        plan = locked(db, plans, plans.c.plan_id == values['plan_id'])
        if plan['status'] != 'active':
            c.fail('PLAN_DISABLED', 409, 'Plan is inactive')
        branch = {k: v for k, v in values.items() if k in branches.c}
        branch.update(tenant_id=tid, tenant_status=values.get('tenant_status', 'pending'), branch_status='active', timezone_name=values.get('timezone_name','Asia/Kolkata'), created_at=stamp, updated_at=stamp, sync_revision=0)
        bid = db.execute(insert(branches).values(**branch)).inserted_primary_key[0]
        user = db.execute(insert(users).values(tenant_id=tid, email=values['owner_email'], password_hash=owner_password_hash, status='active', created_at=stamp, updated_at=stamp)).inserted_primary_key[0]
        db.execute(insert(assignments).values(tenant_id=tid, branch_id=bid, user_id=user, role_code='owner', status='active', access_from=stamp, created_at=stamp, updated_at=stamp))
        initial_key, key_digest = new_key(license_key_prefix())
        new_lic_id = db.execute(insert(licenses).values(
            tenant_id=tid, branch_id=bid, plan_id=values['plan_id'],
            status='draft', activation_key_digest=key_digest,
            created_at=stamp, updated_at=stamp)).inserted_primary_key[0]
        db.execute(update(licenses).where(licenses.c.license_id == new_lic_id).values(
            activation_key_wrapped=vault.wrap_license_key(initial_key, new_lic_id, tid, bid)))
        target = str(tid)
    else:
        validate(db, name, values)
        if name == 'branches':
            tenant = locked(db, branches, branches.c.tenant_id == values['tenant_id'])
            for field in ('tenant_code', 'tenant_name', 'business_type', 'tenant_status'):
                values[field] = tenant[field]
            values['branch_code'] = values.get('branch_code') or ''
            values.setdefault('branch_status', 'active')
            values.setdefault('timezone_name', 'Asia/Kolkata')
            values['sync_revision'] = 0
        branch_invite = None
        if name == 'users':
            if values.get('branch_id'):
                branch_invite = {
                    'tenant_id': values['tenant_id'], 'branch_id': values.pop('branch_id'),
                    'role_code': values.pop('role_code'),
                    'access_from': values.pop('access_from'),
                }
            values.update(status='active', password_hash=values.pop('_password_hash'))
        if name in ('devices', 'licenses'):
            one_time, key_digest = new_key(license_key_prefix() if name == 'licenses' else 'DA')
            values['install_key_digest' if name == 'devices' else 'activation_key_digest'] = key_digest
            values.setdefault('status', 'active' if name == 'devices' else 'draft')
            if name == 'devices':
                required(values, 'platform')
                values['activated_at'] = stamp  # Historical registration timestamp, NOT a claim.
        if name == 'assignments':
            values.setdefault('status', 'active')
        if name == 'plans':
            values.setdefault('status', 'active')
            selected_features = values.pop('enabled_features', [])
        if 'created_at' in tbl.c:
            values['created_at'] = stamp
        values['updated_at'] = stamp
        additional = values.pop('additional_branch_ids', [])
        if name == 'assignments':
            for bid in additional:
                validate(db, name, {**values, 'branch_id': bid})
        result = db.execute(insert(tbl).values(**values))
        if name == 'users' and branch_invite:
            assignment = {**branch_invite, 'user_id': result.inserted_primary_key[0],
                          'status': 'active'}
            validate(db, 'assignments', assignment)
            db.execute(insert(assignments).values(
                **assignment, created_at=stamp, updated_at=stamp))
        if name == 'licenses':
            created_license_id = result.inserted_primary_key[0]
            db.execute(update(licenses).where(
                licenses.c.license_id == created_license_id).values(
                activation_key_wrapped=vault.wrap_license_key(
                    one_time, created_license_id, values['tenant_id'],
                    values['branch_id'])))
        if name == 'plans':
            created_plan_id = result.inserted_primary_key[0]
            for fid in selected_features:
                db.execute(insert(entitlements).values(
                    plan_id=created_plan_id, feature_id=fid,
                    is_enabled=1, updated_at=stamp))
        if name == 'assignments':
            for bid in additional:
                db.execute(insert(tbl).values(**{**values, 'branch_id': bid}))
        target = str(result.inserted_primary_key[0]) if isinstance(pk, str) else target_id(name, values)
    bump(db, name, target)
    result = {'resource': name, 'target_id': target, 'record': detail(db, name, target)}
    if name in ('users', 'tenants') and operation == 'create':
        result['credential_setup'] = 'password_configured_active_no_email_sent'
    if one_time:
        result['one_time_key'] = {'type': 'license_activation' if name == 'licenses' else 'device_installation', 'value': one_time, 'display_seconds': 60}
        if name == 'devices':
            context = db.execute(select(branches).where(
                branches.c.branch_id == values.get('branch_id', old['branch_id'] if old else None))).mappings().first()
            result['share_context'] = {
                'tenant_name': context['tenant_name'] if context else 'Tenant',
                'branch_name': context['branch_name'] if context else 'Branch',
                'device_label': values.get('device_label', old['device_label'] if old else 'POS device')}
    return result


def dashboard(db):
    visible_tenants = select(branches.c.tenant_id).where(
        branches.c.tenant_status != 'deleted').distinct()
    visible_branches = select(branches.c.branch_id).where(
        branches.c.tenant_status != 'deleted',
        branches.c.branch_status != 'deleted')
    return {'tenants': db.execute(select(func.count(func.distinct(branches.c.tenant_id))).where(
                branches.c.tenant_status != 'deleted')).scalar_one(),
            'branches': db.execute(select(func.count()).select_from(branches).where(
                branches.c.tenant_status != 'deleted',
                branches.c.branch_status != 'deleted')).scalar_one(),
            'users': db.execute(select(func.count()).select_from(users).where(
                users.c.status != 'deleted',
                users.c.tenant_id.in_(visible_tenants))).scalar_one(),
            'devices': db.execute(select(func.count()).select_from(devices).where(
                devices.c.status != 'deleted',
                devices.c.branch_id.in_(visible_branches))).scalar_one(),
            'pending_approvals': db.execute(select(func.count()).select_from(a.approvals).where(a.approvals.c.status.in_(['pending', 'confirmed']), a.approvals.c.expires_at > c.now())).scalar_one(),
            'fetched_at': utc().replace(tzinfo=timezone.utc).isoformat()}



def effective_permissions(db, params):
    bid, user_id = number(params.get('branch_id')), number(params.get('user_id'))
    branch = locked(db, branches, branches.c.branch_id == bid)
    user = locked(db, users, and_(users.c.user_id == user_id, users.c.tenant_id == branch['tenant_id']))
    stamp = utc()
    roles = list(db.execute(select(assignments.c.role_code).where(
        assignments.c.tenant_id == branch['tenant_id'],
        assignments.c.branch_id == bid, assignments.c.user_id == user_id,
        assignments.c.status == 'active', assignments.c.access_from <= stamp,
        or_(assignments.c.access_until.is_(None), assignments.c.access_until > stamp))).scalars())
    lic = db.execute(select(licenses).where(licenses.c.branch_id == bid,
        licenses.c.tenant_id == branch['tenant_id'])).mappings().first()
    scope_active = (branch['tenant_status'] == 'active' and branch['branch_status'] == 'active'
                    and user['status'] == 'active'
                    and (not user['locked_until'] or user['locked_until'] <= stamp) and bool(roles))
    plan = None
    if (lic and lic['status'] == 'active' and lic['valid_until']
            and lic['valid_until'] > stamp
            and (not lic['valid_from'] or lic['valid_from'] <= stamp)):
        current = locked(db, plans, plans.c.plan_id == lic['plan_id'])
        if current['status'] == 'active':
            plan = current
    explicit = {}
    if plan:
        explicit = dict(db.execute(select(
            entitlements.c.feature_id, entitlements.c.is_enabled
        ).where(entitlements.c.plan_id == plan['plan_id'])).all())
    branch_switches = dict(db.execute(select(
        branch_features.c.feature_id, branch_features.c.is_enabled
    ).where(branch_features.c.tenant_id == branch['tenant_id'],
            branch_features.c.branch_id == bid)).all())
    module_switches = dict(db.execute(select(
        branch_modules.c.module_code, branch_modules.c.is_enabled
    ).where(branch_modules.c.tenant_id == branch['tenant_id'],
            branch_modules.c.branch_id == bid)).all())
    overrides = list(db.execute(select(permissions).where(
        permissions.c.tenant_id == branch['tenant_id'],
        permissions.c.branch_id.in_([0, bid]),
        permissions.c.user_id.in_([0, user_id]))).mappings())
    result = []
    catalog_columns = (features.c.feature_id, features.c.feature_code,
        features.c.feature_name, features.c.feature_group, features.c.status,
        features.c.min_plan_level, features.c.is_system_owner_only)
    catalog = [dict(row) for row in db.execute(
        select(*catalog_columns).order_by(features.c.feature_id)).mappings()]
    try:
        from sqlalchemy import inspect as sa_inspect
        inspector = sa_inspect(db)
        feature_columns = {column['name'] for column in inspector.get_columns('org_features')}
        if inspector.has_table('org_modules') and 'module_id' in feature_columns:
            linked = db.execute(text("""SELECT f.feature_id,m.module_code,
                m.status AS module_status FROM org_features f
                LEFT JOIN org_modules m ON m.module_id=f.module_id""")).mappings()
            by_feature = {row['feature_id']: row for row in linked}
            for feature in catalog:
                module = by_feature.get(feature['feature_id'])
                if module:
                    feature['module_code'] = module['module_code']
                    feature['module_status'] = module['module_status']
    except Exception:
        # Legacy isolated schemas retain the deterministic feature_group mapping.
        pass
    role_defaults = feature_policy.load_role_defaults(db)
    decisions = feature_policy.evaluate_catalog(catalog, plan, explicit, branch_switches,
        roles, overrides, module_overrides=module_switches,
        role_defaults=role_defaults,
        tenant_id=branch['tenant_id'], branch_id=bid,
        user_id=user_id, scope_active=scope_active)
    for feature in catalog:
        decision = decisions[feature['feature_code']]
        # Existing tenant Owner recovery is a separate Admin preview, never a
        # commercial POS grant and never controlled by branch feature switches.
        if (scope_active and feature['status'] == 'active'
                and feature_policy.enabled(feature['is_system_owner_only'])):
            decision = feature_policy.Decision('owner' in roles, 'SYSTEM_OWNER_CONTROL',
                                               'Tenant Owner system control')
        result.append({'feature_id':str(feature['feature_id']), 'feature_name':feature['feature_name'],
                       'feature_code':feature['feature_code'], 'feature_group':feature['feature_group'],
                       'allowed':decision.allowed, 'reason':decision.reason,
                       'reason_code':decision.reason_code})
    return {'items': result, 'roles': roles, 'branch_id': str(bid),
            'user_id': str(user_id), 'calculated_at': wire(stamp)}


# ---------------------------------------------------------------------------
# POS Owner Device Policy (Single / Multiple Owner Devices per Tenant & Branch)
# Stored backward-compatibly in ops_branch_settings (security.owner_device_id).
# ---------------------------------------------------------------------------

def _owner_policy_revision(db, branch_id: int, policy: dict) -> str:
    key = 'owner-device-policy:' + str(branch_id)
    version = db.execute(
        select(a.versions.c.revision).where(a.versions.c.resource_key == key)
    ).scalar_one_or_none() or 0
    return c.digest(c.canonical({
        'version': version,
        'branch_id': branch_id,
        'mode': policy['mode'],
        'primary_owner_device_id': policy['primary_owner_device_id'],
        'additional_owner_device_ids': policy['additional_owner_device_ids'],
        'config_version': policy['config_version'],
    }))


def get_owner_device_policy(db, branch_id_raw) -> dict:
    from app.modules.devices.system_sync import (
        resolve_owner_device_policy,
        read_device_assignments,
        _active_owner_eligible_device_ids,
    )
    bid = number(branch_id_raw)
    branch = locked(db, branches, branches.c.branch_id == bid)
    if branch['branch_status'] == 'deleted' or branch['tenant_status'] == 'deleted':
        c.fail('NOT_FOUND', 404, 'Branch not found')
    tid = int(branch['tenant_id'])
    scope = {'tid': tid, 'bid': bid}
    policy = resolve_owner_device_policy(db, scope)
    owner_eligible = _active_owner_eligible_device_ids(db, scope)
    assign_map = read_device_assignments(db, scope)

    stamp = utc()
    role_rows = db.execute(select(
        assignments.c.user_id, assignments.c.role_code
    ).where(
        assignments.c.tenant_id == tid,
        assignments.c.branch_id == bid,
        assignments.c.status == 'active',
        assignments.c.access_from <= stamp,
        or_(assignments.c.access_until.is_(None), assignments.c.access_until > stamp),
    )).mappings().all()
    user_roles: dict[int, str] = {}
    for rr in role_rows:
        uid = int(rr['user_id'])
        rc = str(rr['role_code']).strip().lower()
        if uid not in user_roles or rc == 'owner':
            user_roles[uid] = rc

    lic = db.execute(select(licenses.c.license_id, licenses.c.plan_id).where(
        licenses.c.tenant_id == tid,
        licenses.c.branch_id == bid,
        licenses.c.status == 'active',
    ).order_by(licenses.c.license_id.desc()).limit(1)).mappings().first()
    device_limit = None
    if lic is not None:
        plan_row = db.execute(select(plans.c.device_limit).where(
            plans.c.plan_id == lic['plan_id'],
            plans.c.status == 'active',
        )).first()
        if plan_row is not None:
            device_limit = int(plan_row[0])

    dev_rows = db.execute(select(
        devices.c.device_id, devices.c.device_label, devices.c.platform,
        devices.c.status, devices.c.revoked_at, devices.c.activation_claimed_at,
    ).where(
        devices.c.tenant_id == tid,
        devices.c.branch_id == bid,
        devices.c.status != 'deleted',
    ).order_by(devices.c.device_id.asc())).mappings().all()

    device_items = []
    for d in dev_rows:
        did = int(d['device_id'])
        assigned_uid = assign_map.get(did)
        assigned_role = user_roles.get(assigned_uid) if assigned_uid is not None else None
        claimed = d['activation_claimed_at'] is not None
        active = d['status'] == 'active' and d['revoked_at'] is None
        is_eligible = did in owner_eligible
        if not active:
            ineligible_reason = f"Device status is {d['status']}"
        elif not claimed:
            ineligible_reason = 'Device has not completed POS activation claim'
        elif not is_eligible:
            ineligible_reason = (
                f"Assigned role is {assigned_role or 'unassigned'} (Owner assignment required)"
            )
        else:
            ineligible_reason = None
        device_items.append({
            'device_id': did,
            'device_label': (d['device_label'] or '').strip() or f'Device #{did}',
            'platform': d['platform'],
            'status': d['status'],
            'claimed': claimed,
            'assigned_user_id': assigned_uid,
            'assigned_role': assigned_role,
            'is_owner_eligible': is_eligible,
            'ineligible_reason': ineligible_reason,
            'is_primary_owner': did == policy['primary_owner_device_id'],
            'is_authorized_owner': did in policy['authorized_owner_device_ids'],
        })

    last_audit_row = db.execute(
        select(a.audit.c.event, a.audit.c.outcome, a.audit.c.installation_id, a.audit.c.created_at)
        .where(a.audit.c.event == 'branch.owner_device_policy.update',
               a.audit.c.target_id == str(bid))
        .order_by(a.audit.c.created_at.desc(), a.audit.c.audit_id.desc())
        .limit(1)
    ).mappings().first()
    last_audit = None
    if last_audit_row is not None:
        last_audit = {
            'event': last_audit_row['event'],
            'outcome': last_audit_row['outcome'],
            'actor': last_audit_row['installation_id'] or 'platform_admin',
            'created_at': datetime.fromtimestamp(
                int(last_audit_row['created_at']), tz=timezone.utc
            ).isoformat(),
        }

    return {
        'tenant_id': str(tid),
        'tenant_name': branch['tenant_name'],
        'branch_id': str(bid),
        'branch_name': branch['branch_name'],
        'branch_code': branch['branch_code'],
        'device_limit': device_limit,
        'mode': policy['mode'],
        'primary_owner_device_id': policy['primary_owner_device_id'],
        'additional_owner_device_ids': policy['additional_owner_device_ids'],
        'authorized_owner_device_ids': policy['authorized_owner_device_ids'],
        'config_version': policy['config_version'],
        'updated_at_ms': policy['updated_at_ms'],
        'updated_by': policy['updated_by'],
        'revision': _owner_policy_revision(db, bid, policy),
        'last_audit': last_audit,
        'devices': device_items,
    }


def _validate_owner_device_policy_changes(db, branch_id_raw, changes, expected_revision):
    from app.modules.devices.system_sync import (
        resolve_owner_device_policy,
        _active_owner_eligible_device_ids,
    )
    bid = number(branch_id_raw)
    branch = locked(db, branches, branches.c.branch_id == bid)
    if branch['branch_status'] != 'active' or branch['tenant_status'] != 'active':
        c.fail('BRANCH_INACTIVE', 409, 'Active tenant and branch are required')
    tid = int(branch['tenant_id'])
    scope = {'tid': tid, 'bid': bid}
    current = resolve_owner_device_policy(db, scope)
    current_rev = _owner_policy_revision(db, bid, current)
    if expected_revision and expected_revision != current_rev:
        c.fail('STALE_REVISION', 409, 'Owner device policy changed; refresh before saving')

    if not isinstance(changes, dict):
        c.fail('INVALID_INPUT', 400, 'Policy changes object is required')
    mode = str(changes.get('mode') or '').strip().lower()
    if mode not in ('single', 'multiple'):
        c.fail('INVALID_MODE', 400, 'mode must be single or multiple')

    owner_eligible = _active_owner_eligible_device_ids(db, scope)

    raw_primary = changes.get('primary_owner_device_id')
    if raw_primary is None:
        primary_id = current['primary_owner_device_id']
    else:
        primary_id = number(raw_primary)
    if primary_id is None:
        c.fail('PRIMARY_OWNER_REQUIRED', 400, 'Select an active claimed Owner device as Primary Owner')

    # Validate primary device belongs to exact tenant+branch, active, claimed, not revoked, Owner-bound.
    primary_row = db.execute(select(
        devices.c.device_id, devices.c.status, devices.c.revoked_at, devices.c.activation_claimed_at
    ).where(
        devices.c.tenant_id == tid,
        devices.c.branch_id == bid,
        devices.c.device_id == primary_id,
    ).with_for_update()).mappings().first()
    if (primary_row is None or primary_row['status'] != 'active'
            or primary_row['revoked_at'] is not None
            or primary_row['activation_claimed_at'] is None):
        c.fail('INVALID_OWNER_DEVICE', 409,
               f'Primary device #{primary_id} is not an active claimed device in this branch')
    if primary_id not in owner_eligible:
        c.fail('NON_OWNER_DEVICE_DENIED', 403,
               f'Device #{primary_id} does not have an active verified Owner assignment')

    raw_additional = changes.get('additional_owner_device_ids')
    if raw_additional is None:
        raw_additional = []
    if not isinstance(raw_additional, list):
        c.fail('INVALID_INPUT', 400, 'additional_owner_device_ids must be a list')

    additional_ids: list[int] = []
    if mode == 'single':
        if len(raw_additional) > 0:
            c.fail('INVALID_SINGLE_MODE', 400,
                   'Single Owner Device mode cannot include additional_owner_device_ids')
    else:
        seen = {primary_id}
        for item in raw_additional:
            did = number(item)
            if did in seen:
                continue
            dev_row = db.execute(select(
                devices.c.device_id, devices.c.status, devices.c.revoked_at, devices.c.activation_claimed_at
            ).where(
                devices.c.tenant_id == tid,
                devices.c.branch_id == bid,
                devices.c.device_id == did,
            ).with_for_update()).mappings().first()
            if (dev_row is None or dev_row['status'] != 'active'
                    or dev_row['revoked_at'] is not None
                    or dev_row['activation_claimed_at'] is None):
                c.fail('INVALID_OWNER_DEVICE', 409,
                       f'Device #{did} is not an active claimed device in this branch')
            if did not in owner_eligible:
                c.fail('NON_OWNER_DEVICE_DENIED', 403,
                       f'Device #{did} is not an active Owner device (non-Owner staff devices cannot be authorized)')
            additional_ids.append(did)
            seen.add(did)
        additional_ids.sort()

    # Validate total authorized owner devices against active branch license device_limit.
    lic = db.execute(select(licenses.c.license_id, licenses.c.plan_id).where(
        licenses.c.tenant_id == tid,
        licenses.c.branch_id == bid,
        licenses.c.status == 'active',
    ).order_by(licenses.c.license_id.desc()).limit(1).with_for_update()).mappings().first()
    if lic is not None:
        plan_row = db.execute(select(plans.c.device_limit, plans.c.plan_name).where(
            plans.c.plan_id == lic['plan_id'],
            plans.c.status == 'active',
        )).mappings().first()
        if plan_row is not None and (1 + len(additional_ids)) > int(plan_row['device_limit']):
            c.fail('DEVICE_LIMIT_EXCEEDED', 409,
                   f"Authorized Owner devices exceed {plan_row['plan_name']} plan limit ({plan_row['device_limit']})")

    return {
        'tenant_id': tid,
        'branch_id': bid,
        'before': {
            'mode': current['mode'],
            'primary_owner_device_id': current['primary_owner_device_id'],
            'additional_owner_device_ids': current['additional_owner_device_ids'],
            'revision': current_rev,
        },
        'normalized': {
            'mode': mode,
            'primary_owner_device_id': primary_id,
            'additional_owner_device_ids': additional_ids,
        },
    }


def prepare_owner_device_policy(db, body: dict) -> dict:
    if body.get('operation') != 'update':
        c.fail('OPERATION_UNSUPPORTED', 400, 'Owner device policy only supports update')
    reason = body.get('reason', '')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 300:
        c.fail('REASON_REQUIRED', 400, 'A change reason of at most 300 characters is required')
    target = str(body.get('target_id') or '')
    expected = body.get('expected_revision')
    if not expected or not isinstance(expected, str):
        c.fail('STALE_REVISION', 409, 'expected_revision is required; refresh before saving')
    checked = _validate_owner_device_policy_changes(db, target, body.get('changes'), expected)
    return {
        'resource': 'owner-device-policy',
        'operation': 'update',
        'target_id': str(checked['branch_id']),
        'expected_revision': expected,
        'reason': reason.strip(),
        'before': checked['before'],
        'changes': checked['normalized'],
    }


def execute_owner_device_policy(db, change: dict, *, actor_label: str = 'platform_admin') -> dict:
    from app.modules.devices.service import _upsert_ops_branch_setting, _write_org_audit
    target = str(change['target_id'])
    expected = change.get('expected_revision')
    checked = _validate_owner_device_policy_changes(db, target, change['changes'], expected)
    tid, bid = checked['tenant_id'], checked['branch_id']
    norm = checked['normalized']
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    value_dict = {
        'device_id': norm['primary_owner_device_id'],
        'mode': norm['mode'],
        'additional_owner_device_ids': norm['additional_owner_device_ids'],
        'updated_by': actor_label,
        'updated_at_ms': now_ms,
        'reason': str(change.get('reason') or 'Platform Admin policy update')[:240],
    }
    scope = {'tid': tid, 'bid': bid, 'uid': None, 'did': norm['primary_owner_device_id']}
    _upsert_ops_branch_setting(db, scope, 'security.owner_device_id', value_dict, now_ms)
    bump(db, 'owner-device-policy', str(bid))
    _write_org_audit(db, scope, 'OWNER_POLICY_UPDATED', 'success', norm['mode'].upper())
    return {
        'resource': 'owner-device-policy',
        'target_id': str(bid),
        'record': get_owner_device_policy(db, bid),
    }
