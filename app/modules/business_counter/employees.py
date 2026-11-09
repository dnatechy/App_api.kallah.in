"""Staff reference metadata and online self-attendance; never provision accounts."""
import hashlib
import json
import re
from datetime import datetime, timezone
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.sync import service as sync
from app.modules.purchases.service import _timestamp
from .assets import _date

FIELDS = ('display_name', 'phone_e164', 'joined_on', 'employment_type', 'employment_status')


def _user(db, scope, uid, engine=None, *, assigned=False):
    row = db.execute(text('SELECT user_id,status FROM org_users WHERE tenant_id=:tid AND user_id=:user' +
                         (sync._lock_clause(engine) if engine else '')), {**scope, 'user': uid}).mappings().first()
    if row is None or row['status'] not in ('active', 'disabled'):
        raise ApiError(404, 'EMPLOYEE_UNAVAILABLE', 'Employee is outside this tenant')
    if assigned and not db.execute(text("SELECT user_id FROM org_user_branches WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:user AND status='active' AND access_from<=UTC_TIMESTAMP() AND (access_until IS NULL OR access_until>UTC_TIMESTAMP())"), {**scope, 'user': uid}).first():
        raise ApiError(404, 'EMPLOYEE_UNAVAILABLE', 'Employee has no current assignment in this branch')
    return row


def _profile(db, scope, uid):
    row = db.execute(text('SELECT * FROM org_staff_profiles WHERE tenant_id=:tid AND user_id=:user'), {**scope, 'user': uid}).mappings().first()
    profile = None if row is None else {**{k: row[k] for k in FIELDS},
        'joined_on': _timestamp(row['joined_on']), 'updated_at': _timestamp(row['updated_at'])}
    snapshot = hashlib.sha256(json.dumps({'tenant_id': scope['tid'], 'user_id': uid, 'profile': profile}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return profile, snapshot


def profile(session, user_id):
    uid = sync._positive(user_id, 'user_id')
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'employee.profile')
        _user(db, scope, uid, assigned=True)
        record, snapshot = _profile(db, scope, uid)
        return {'authorization': authorization, 'user_id': uid, 'tenant_id': scope['tid'], 'branch_id': scope['bid'],
                'profile': record, 'snapshot': snapshot}


def _fields(raw):
    if not isinstance(raw, dict) or set(raw) != set(FIELDS):
        raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Exact staff reference fields required')
    name, phone = raw['display_name'], raw['phone_e164']
    if not isinstance(name, str) or not name.strip() or len(name) > 140 or any(ord(c) < 32 for c in name):
        raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Staff display name required, at most 140 characters')
    if phone is not None and (not isinstance(phone, str) or not re.fullmatch(r'\+[1-9][0-9]{6,14}', phone)):
        raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Use phone +country-code format')
    if raw['employment_type'] not in ('full_time', 'part_time', 'contract', 'temporary') or raw['employment_status'] not in ('active', 'on_leave', 'inactive'):
        raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Invalid employment reference status/type')
    return {**raw, 'display_name': name.strip(), 'joined_on': _date(raw['joined_on'])}


def change(db, scope, kind, payload, engine, branch_version):
    if kind.startswith('employee_profile_'):
        if set(payload) != {'user_id', 'expected_snapshot', 'fields'}:
            raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Exact staff profile fields required; roles/login are Admin-owned')
        uid = sync._positive(payload['user_id'], 'user_id')
        if not isinstance(payload['expected_snapshot'], str) or not re.fullmatch(r'[a-f0-9]{64}', payload['expected_snapshot']):
            raise ApiError(400, 'INVALID_EMPLOYEE_PROFILE', 'Current profile snapshot required')
        _user(db, scope, uid, engine, assigned=True)  # Tenant-wide coordination lock across branches.
        current, snapshot = _profile(db, scope, uid)
        if payload['expected_snapshot'] != snapshot or ((current is None) != (kind == 'employee_profile_create')):
            raise ApiError(409, 'EMPLOYEE_PROFILE_CONFLICT', 'Employee profile changed; reload before editing')
        fields = _fields(payload['fields'])
        args = {**scope, **fields, 'user': uid}
        if current is None:
            db.execute(text('INSERT INTO org_staff_profiles(user_id,tenant_id,' + ','.join(FIELDS) + ') VALUES(:user,:tid,' + ','.join(':' + f for f in FIELDS) + ')'), args)
        else:
            db.execute(text('UPDATE org_staff_profiles SET ' + ','.join(f + '=:' + f for f in FIELDS) + ',updated_at=UTC_TIMESTAMP() WHERE tenant_id=:tid AND user_id=:user'), args)
        # Change revision is branch-local; the tenant profile snapshot is the CAS authority.
        return uid, branch_version, 'employee_profile'
    expected = {'expected_last_attendance_id'} if kind == 'employee_clock_in' else {'attendance_id'}
    if set(payload) != expected:
        raise ApiError(400, 'INVALID_ATTENDANCE', 'Exact self-attendance fields required; no backdating or actor override')
    uid = scope['uid']
    _user(db, scope, uid, engine, assigned=True)
    stamp = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    if kind == 'employee_clock_in':
        last = sync._positive(payload['expected_last_attendance_id'], 'expected_last_attendance_id', allow_zero=True)
        actual = db.execute(text('SELECT COALESCE(MAX(attendance_id),0) FROM org_staff_attendance WHERE tenant_id=:tid AND user_id=:user'), {**scope, 'user': uid}).scalar()
        if last != actual:
            raise ApiError(409, 'ATTENDANCE_CHANGED', 'Attendance changed; reload the current clock state')
        if db.execute(text("SELECT attendance_id FROM org_staff_attendance WHERE tenant_id=:tid AND user_id=:user AND attendance_status='open' LIMIT 1"), {**scope, 'user': uid}).first():
            raise ApiError(409, 'ATTENDANCE_ALREADY_OPEN', 'An open shift already exists; overlapping attendance is blocked')
        previous_end = db.execute(text("SELECT MAX(clock_out_at) FROM org_staff_attendance WHERE tenant_id=:tid AND user_id=:user AND attendance_status='closed'"), {**scope, 'user': uid}).scalar()
        if isinstance(previous_end, str):
            previous_end = datetime.fromisoformat(previous_end)
        if previous_end is not None and previous_end >= stamp:
            raise ApiError(409, 'ATTENDANCE_CLOCK_CONFLICT', 'Server time must progress beyond previous attendance')
        if _profile(db, scope, uid)[0] is None:
            raise ApiError(409, 'EMPLOYEE_PROFILE_REQUIRED', 'An explicitly created staff profile is required before attendance')
        attendance = db.execute(text("INSERT INTO org_staff_attendance(tenant_id,branch_id,user_id,shift_date,clock_in_at,attendance_status) VALUES(:tid,:bid,:user,:day,:stamp,'open')"),
                                {**scope, 'user': uid, 'day': stamp.date(), 'stamp': stamp}).lastrowid
        return attendance, 1, 'employee_attendance'
    attendance = sync._positive(payload['attendance_id'], 'attendance_id')
    current = db.execute(text('SELECT * FROM org_staff_attendance WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:user AND attendance_id=:id' + sync._lock_clause(engine)), {**scope, 'user': uid, 'id': attendance}).mappings().first()
    if current is None:
        raise ApiError(404, 'ATTENDANCE_UNAVAILABLE', 'Self-attendance is outside this branch')
    if current['attendance_status'] != 'open' or current['clock_out_at'] is not None:
        raise ApiError(409, 'ATTENDANCE_IMMUTABLE', 'Closed/void attendance is immutable')
    started = current['clock_in_at']
    if isinstance(started, str):
        started = datetime.fromisoformat(started)
    if stamp <= started:
        raise ApiError(409, 'ATTENDANCE_CLOCK_CONFLICT', 'Server time has not progressed beyond clock-in')
    db.execute(text("UPDATE org_staff_attendance SET clock_out_at=:stamp,attendance_status='closed' WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:user AND attendance_id=:id"),
               {**scope, 'user': uid, 'id': attendance, 'stamp': stamp})
    return attendance, 2, 'employee_attendance'


def clock(session):
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'employee.clock_in_out')
        require_business_read(db, session, 'employee.attendance')
        _user(db, scope, scope['uid'], assigned=True)
        last = db.execute(text('SELECT COALESCE(MAX(attendance_id),0) FROM org_staff_attendance WHERE tenant_id=:tid AND user_id=:uid'), scope).scalar()
        opened = db.execute(text("SELECT attendance_id,branch_id FROM org_staff_attendance WHERE tenant_id=:tid AND user_id=:uid AND attendance_status='open' ORDER BY attendance_id"), scope).mappings().all()
        return {'authorization': authorization, 'user_id': scope['uid'], 'tenant_id': scope['tid'], 'branch_id': scope['bid'],
                'last_attendance_id': int(last), 'open_attendance_id': int(opened[0]['attendance_id']) if len(opened) == 1 and opened[0]['branch_id'] == scope['bid'] else None,
                'open_elsewhere': any(r['branch_id'] != scope['bid'] for r in opened), 'reconciliation_required': len(opened) > 1,
                'profile_exists': _profile(db, scope, scope['uid'])[0] is not None, 'clock_basis': 'server_utc_at_delivery'}


def attendance(session, user_id, *, before_attendance_id='0', limit='30'):
    uid = sync._positive(user_id, 'user_id')
    before = sync._positive(before_attendance_id, 'before_attendance_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'employee.attendance')
        _user(db, scope, uid)
        rows = db.execute(text('SELECT * FROM org_staff_attendance WHERE tenant_id=:tid AND branch_id=:bid AND user_id=:user AND (:before=0 OR attendance_id<:before) ORDER BY attendance_id DESC LIMIT :size'), {**scope, 'user': uid, 'before': before, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'user_id': uid, 'tenant_id': scope['tid'], 'branch_id': scope['bid'],
                'attendance': [{**{key: r[key] for key in ('attendance_id', 'attendance_status', 'attendance_note')},
                    **{key: _timestamp(r[key]) for key in ('shift_date', 'clock_in_at', 'clock_out_at')}} for r in rows[:size]],
                'next_before_attendance_id': int(rows[size - 1]['attendance_id']) if len(rows) > size else None}
