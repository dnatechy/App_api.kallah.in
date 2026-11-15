"""Normal read-only synchronization. Never invokes QA or grants posting rights."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import text
from app.core.business_access import load_business_policy, require_business_read, policy_snapshot
from app.core.device_crypto import sign_business_read_lease
from app.core.errors import ApiError
from app.modules.suppliers.access import write_transaction
from app.modules.business_counter.customer import projection
from . import service as sync

MAX_CUSTOMERS = 5000
FIELDS = ('customer_id,client_record_id,customer_code,customer_name,contact_name,'
          'phone_e164,email,address_line,gstin,marketing_opt_in,marketing_opt_in_at,status,record_version')


def _authorize(db, session):
    scope, authorization = require_business_read(db, session, 'customer.view')
    _, plan, decisions = load_business_policy(db, session)
    identity, _, revision = policy_snapshot(scope, plan, decisions)
    return scope, authorization, identity, revision, plan


def _utc(value):
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def lease(session, *, full_policy=False, long_offline=False):
    with write_transaction(sync.get_engine()) as db:
        # Policy refresh must work even when Customer (or every module) is denied.
        # Current session/device/license/assignment validation remains mandatory.
        if full_policy:
            scope, plan, decisions = load_business_policy(db, session)
            identity, features, revision = policy_snapshot(scope, plan, decisions)
        else:
            scope, _, identity, revision, plan = _authorize(db, session)
        row = db.execute(text('SELECT installation_instance_id FROM org_devices WHERE device_id=:did '
                              'AND tenant_id=:tid AND branch_id=:bid'), scope).mappings().one()
        try:
            instance = str(UUID(str(row['installation_instance_id'])))
        except (ValueError, TypeError):
            raise ApiError(403, 'READ_LEASE_UNAVAILABLE', 'Registered installation identity required') from None
        now = datetime.now(timezone.utc)
        if plan['license_valid_until'] is None:
            raise ApiError(403, 'READ_LEASE_UNAVAILABLE', 'A finite license expiry is required')
        license_expiry = _utc(plan['license_valid_until'])
        if long_offline:
            if not full_policy:
                raise ApiError(400, 'INVALID_READ_LEASE', 'Long offline authority requires a full policy')
            # The signed local shell remains usable while disconnected, until
            # the licensed term or this user's branch assignment ends. Server
            # revocation is enforced immediately on the next successful check.
            expiry = min([license_expiry]
                         + [_utc(v) for v in plan['assignment_expiries']])
        else:
            expiry = min([now + timedelta(hours=24), license_expiry,
                          _utc(plan['session_expires_at']), _utc(plan['refresh_expires_at'])]
                         + [_utc(v) for v in plan['assignment_expiries']])
        if int(expiry.timestamp()) <= int(now.timestamp()):
            raise ApiError(403, 'READ_LEASE_EXPIRED', 'Offline read authorization expired')
        payload = dict(v=2 if long_offline else 1,
                       purpose='offline_effective_policy_v2' if long_offline else 'offline_business_read',
                       scope=identity, instance_id=instance,
                       plan_code=plan['plan_code'], policy_revision=revision,
                       issued_at=int(now.timestamp()), expires_at=int(expiry.timestamp()),
                       license_expires_at=int(license_expiry.timestamp()))
        if full_policy:
            if not long_offline:
                payload['purpose'] = 'offline_effective_policy'
            payload['features'] = features
            payload['policy_version'] = 'explicit-grants-v1'
            if not long_offline:
                payload['v'] = 1
            else:
                payload['v'] = 2
        else:
            payload['read_features'] = ['customer.view']
            current_scope, current_plan, current_decisions = load_business_policy(db, session)
            current_revision = policy_snapshot(current_scope, current_plan, current_decisions)[2]
        else:
            current_revision = _authorize(db, session)[3]
        if current_revision != revision:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Permissions changed while issuing local read authorization')
        return {'read_lease': sign_business_read_lease(payload), 'scope': identity,
                'policy_revision': revision, 'expires_at': expiry.isoformat(), 'write_authority': False}


def record(scope, row):
    version, cid, status = int(row['record_version']), int(row['customer_id']), row['status']
    if version <= 0 or cid <= 0 or status not in ('active', 'disabled', 'deleted'):
        raise ApiError(409, 'SYNC_RECONCILIATION_REQUIRED', 'Invalid canonical customer state')
    item = dict(entity_key=cid, record_version=version,
                change_kind='tombstone' if status == 'deleted' else 'upsert',
                record=None if status == 'deleted' else projection(scope, row))
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return {**item, 'sha256': hashlib.sha256(raw).hexdigest()}


def _dataset(db, scope):
    rows = db.execute(text('SELECT ' + FIELDS + ' FROM mst_customers WHERE tenant_id=:tid '
                          'AND branch_id=:bid ORDER BY customer_id LIMIT :bound'),
                      {**scope, 'bound': MAX_CUSTOMERS + 1}).mappings().all()
    if len(rows) > MAX_CUSTOMERS:
        raise ApiError(413, 'SYNC_WINDOW_TOO_LARGE', 'Customer synchronization bound exceeded; no partial dataset')
    records = [record(scope, row) for row in rows]
    fingerprint = ''.join(f"{r['entity_key']}:{r['record_version']}:{r['change_kind']}:{r['sha256']}\n" for r in records)
    return records, hashlib.sha256(fingerprint.encode()).hexdigest()


def read(session, mode, *, after_id='0', limit='100', expected_snapshot=None, expected_cursor=None,
         cursor='0', policy_revision=None):
    after = sync._positive(after_id, 'after_id', allow_zero=True)
    position = sync._positive(cursor, 'cursor', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, authorization, identity, revision, _ = _authorize(db, session)
        branch = sync._branch(db, scope, lock=True, engine=engine)
        _authorize(db, session)
        if policy_revision != revision:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Renew the signed read authorization')
        watermark = int(branch['sync_revision'])
        records, digest = _dataset(db, scope)
        common = dict(contract=1, entity_type='customer', authorization=authorization, scope=identity,
                      policy_revision=revision, snapshot=digest, server_cursor=watermark)
        if mode == 'bootstrap':
            if after and (expected_snapshot is None or expected_cursor is None):
                raise ApiError(400, 'INVALID_SYNC_CHECKPOINT', 'Continuation requires snapshot and high-watermark')
            if ((expected_snapshot is not None and expected_snapshot != digest) or
                    (expected_cursor is not None and sync._positive(expected_cursor, 'expected_cursor', allow_zero=True) != watermark)):
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Source changed; retain local data and restart staging')
            page = [r for r in records if r['entity_key'] > after][:size + 1]
            more = len(page) > size
            shown = page[:size]
            result = dict(**common, after_id=after, records=shown, has_more=more,
                          next_after_id=shown[-1]['entity_key'] if more else None, source_count=len(records))
        elif mode == 'pull':
            if position > watermark:
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Cursor exceeds canonical high-watermark')
            rows = db.execute(text('SELECT change_seq,entity_type,entity_key,record_version FROM ops_sync_changes '
                                   'WHERE tenant_id=:tid AND branch_id=:bid AND change_seq>:cursor '
                                   'AND change_seq<=:watermark ORDER BY change_seq LIMIT :size'),
                              {**scope, 'cursor': position, 'watermark': watermark, 'size': size}).mappings().all()
            next_cursor = position
            changes = []
            by_id = {r['entity_key']: r for r in records}
            for row in rows:
                if int(row['change_seq']) != next_cursor + 1:
                    raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Change history gap; complete snapshot required')
                next_cursor += 1
                if row['entity_type'] == 'customer':
                    current = by_id.get(int(row['entity_key']))
                    if current is None or current['record_version'] < int(row['record_version']):
                        raise ApiError(409, 'SYNC_RECONCILIATION_REQUIRED', 'Customer event lacks canonical state')
                    changes.append({**current, 'change_seq': next_cursor})
            if next_cursor < watermark and len(rows) < size:
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Missing retained changes')
            result = dict(**common, from_cursor=position, next_cursor=next_cursor,
                          has_more=next_cursor < watermark, changes=changes, source_count=len(records))
        else:
            raise ApiError(404, 'SYNC_DOMAIN_UNSUPPORTED', 'Unsupported sync mode')
        if _authorize(db, session)[3] != revision:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Permissions changed during synchronization')
        return result
