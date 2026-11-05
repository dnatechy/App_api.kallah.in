"""Default-off, exact-identity production pilot boundary; never a login grant.

The operator pins a private, reviewed policy file by SHA256. Every production
request still needs live Owner/Diamond membership, license, session and the
EXISTING enabled plan entitlement. No global entitlement is created/overridden.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import UUID

from flask import current_app, g, has_request_context
from sqlalchemy import text
from app.core.errors import ApiError

FEATURES = frozenset(('inventory.view', 'inventory.manage', 'inventory.adjust',
    'supplier.view', 'supplier.manage', 'purchase.view', 'purchase.create',
    'purchase.approve', 'sales.view', 'sales.create', 'cash.view', 'cash.manage'))
IDENTITY = frozenset(('tenant_id', 'branch_id', 'user_id', 'device_id', 'license_id', 'instance_id'))


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError('duplicate field')
        result[key] = value
    return result


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def read_policy():
    expected = current_app.config.get('KALLAH_PHASE01_PILOT_POLICY_SHA256', '')
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('policy pin required')
    path = Path(current_app.config.get('KALLAH_PHASE01_PILOT_POLICY_FILE', ''))
    root = Path(__file__).resolve().parents[2]
    if (not path.is_absolute() or path.is_symlink() or path.resolve().is_relative_to(root)
            or any(part in ('public_html', 'www') for part in path.parts)):
        raise ValueError('private policy required')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(descriptor, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536 or (os.name != 'nt' and info.st_mode & 0o077):
            raise ValueError('private regular policy required')
        raw = source.read(65537)
    if len(raw) > 65536 or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected):
        raise ValueError('policy pin mismatch')
    policy = json.loads(raw, object_pairs_hook=_pairs)
    if (not isinstance(policy, dict) or set(policy) != {'v', 'approval_id', 'issued_at', 'expires_at', 'entries'}
            or type(policy['v']) is not int or policy['v'] != 1 or not _uuid(policy['approval_id'])
            or any(type(policy[k]) is not int for k in ('issued_at', 'expires_at'))
            or not policy['issued_at'] <= int(time.time()) < policy['expires_at']
            or not 0 < policy['expires_at'] - policy['issued_at'] <= 86400
            or not isinstance(policy['entries'], list) or not 1 <= len(policy['entries']) <= 8):
        raise ValueError('invalid policy')
    seen = set()
    for entry in policy['entries']:
        if (not isinstance(entry, dict) or set(entry) != IDENTITY | {'features'}
                or any(type(entry[k]) is not int or entry[k] <= 0 for k in IDENTITY - {'instance_id'})
                or not _uuid(entry['instance_id']) or not isinstance(entry['features'], list)
                or not entry['features'] or any(not isinstance(f, str) or f not in FEATURES for f in entry['features'])
                or len(set(entry['features'])) != len(entry['features'])):
            raise ValueError('invalid entry')
        identity = tuple(entry[k] for k in ('tenant_id','branch_id','user_id','device_id'))
        if identity in seen:
            raise ValueError('duplicate entry')
        seen.add(identity)
    return policy, expected


def _audit(outcome, feature, approval='none', digest='none', identity=None):
    # Fixed/validated values only; never log headers, credentials, payloads,
    # owner details, leases, activation replies or arbitrary exception text.
    request_id = g.get('request_id', 'none') if has_request_context() else 'none'
    current_app.logger.warning('phase01_pilot outcome=%s feature=%s approval=%s policy=%s request_id=%s',
        outcome, feature, approval, digest, request_id)
    if identity is not None:
        current_app.logger.warning('phase01_pilot_identity approval=%s request_id=%s tenant_id=%s branch_id=%s user_id=%s device_id=%s',
            approval, request_id, identity['tenant_id'], identity['branch_id'], identity['user_id'], identity['device_id'])


def _authorize(db, session, feature):
    from app.modules.auth.service import ACTIVE_SESSION_SQL
    policy, digest = read_policy()
    required = ('tenant_id', 'branch_id', 'user_id', 'device_id')
    if (not isinstance(session, dict) or session.get('role_code') != 'owner'
            or any(type(session.get(k)) is not int or session[k] <= 0 for k in required)
            or not _uuid(session.get('session_id'))):
        raise ValueError('authenticated owner required')
    entry = next((e for e in policy['entries'] if all(e[k] == session[k] for k in required)
                  and feature in e['features']), None)
    if entry is None:
        raise ValueError('exact policy entry required')
    query = text('''SELECT d.license_id,d.installation_instance_id
        FROM (''' + str(ACTIVE_SESSION_SQL) + ''') a
        JOIN org_devices d ON d.device_id=a.device_id AND d.tenant_id=a.tenant_id AND d.branch_id=a.branch_id
        JOIN org_licenses l ON l.license_id=d.license_id AND l.branch_id=a.branch_id AND l.tenant_id=a.tenant_id
        JOIN org_tenants t ON t.tenant_id=a.tenant_id AND t.branch_id=a.branch_id
        JOIN org_plans p ON p.plan_id=l.plan_id AND p.status='active' AND p.plan_code='diamond'
        JOIN org_plan_entitlements e ON e.plan_id=p.plan_id AND e.is_enabled=1
        JOIN org_features f ON f.feature_id=e.feature_id AND f.status='active' AND f.is_system_owner_only=0
        WHERE a.user_id=:uid AND a.device_id=:did AND a.tenant_id=:tid AND a.branch_id=:bid
          AND a.role_code='owner' AND l.valid_until IS NOT NULL AND l.valid_until>UTC_TIMESTAMP()
          AND f.feature_code=:feature AND t.tenant_code=:qa_tenant_code AND t.branch_code=:qa_branch_code''')
    row = db.execute(query, {'sid':session['session_id'], 'uid':session['user_id'],
        'did':session['device_id'], 'tid':session['tenant_id'], 'bid':session['branch_id'], 'feature':feature,
        'qa_tenant_code':'QA-PILOT-'+str(session['tenant_id']), 'qa_branch_code':'QA-'+str(session['branch_id'])}).mappings().first()
    if row is None or row['license_id'] != entry['license_id'] or row['installation_instance_id'] != entry['instance_id']:
        raise ValueError('current authorization required')
    _audit('allow', feature, policy['approval_id'], digest, entry)


def enabled(flag, session, feature, db=None):
    environment = current_app.config.get('APP_ENV', 'production')
    if environment in ('development', 'staging'):
        return bool(current_app.config.get(flag, False))
    if environment != 'production' or current_app.config.get('KALLAH_PHASE01_PILOT_ENABLED') is not True:
        return False
    if feature not in FEATURES:
        return False
    try:
        if db is None:
            from app.modules.sync.service import get_engine
            with get_engine().connect() as connection:
                _authorize(connection, session, feature)
        else:
            _authorize(db, session, feature)
    except Exception:
        _audit('deny', feature)
        return False
    return True


def recheck(session, feature, db):
    if current_app.config.get('APP_ENV', 'production') == 'production' and not enabled('', session, feature, db):
        raise ApiError(403, 'PILOT_NOT_AUTHORIZED', 'Current pilot authorization required')
