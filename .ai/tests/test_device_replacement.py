"""Signed Admin replacement -> real activation transaction, ephemeral SQLite.

SQLite adapts FOR UPDATE/datetime only; MariaDB locking needs the opt-in suite.
All credentials, keys and registrations below are newly generated test fixtures.
"""
import unittest
import hashlib
import hmac
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import insert, select, text, update
from werkzeug.security import generate_password_hash

import test_platform_admin as admin
from app.core.device_crypto import wrap_device_key, key_fingerprint
from app.core.errors import ApiError
from app.core.device_schema import has_device_replacement
from app.modules.auth import service as auth
from app.modules.devices import service as devices
from app.modules.platform_admin import management as m


class Rows:
    def __init__(self, result):
        self.result = result

    def mappings(self):
        return self

    def first(self):
        row = self.result.mappings().first()
        if row is None:
            return None
        return {k: datetime.fromisoformat(v) if isinstance(v, str) and
                (k.endswith('_at') or k in ('valid_from', 'valid_until', 'locked_until'))
                else v for k, v in row.items()}

    def scalar_one(self):
        return self.result.scalar_one()

    @property
    def lastrowid(self):
        return self.result.lastrowid


class Engine:
    def __init__(self, engine):
        self.engine = engine

    @contextmanager
    def begin(self):
        with self.engine.begin() as db:
            yield Connection(db)

    @contextmanager
    def connect(self):
        with self.engine.connect() as db:
            yield Connection(db)


class Connection:
    def __init__(self, db):
        self.db = db

    def execute(self, statement, parameters=None):
        sql = str(statement).replace('LEAST(', 'MIN(').replace(
            'UTC_TIMESTAMP()+INTERVAL 15 MINUTE',
            "strftime('%Y-%m-%d %H:%M:%f','now','+15 minutes')"
        ).replace(' FOR UPDATE', '').replace(
            'UTC_TIMESTAMP()', "strftime('%Y-%m-%d %H:%M:%f','now')")
        return Rows(self.db.execute(text(sql), parameters or {}))


class DeviceReplacementTests(unittest.TestCase):
    def setUp(self):
        self.f = admin.AdminSecurityTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.mobile()
        self.environment = patch.dict('os.environ', {
            'KALLAH_DEVICE_TEST_ENABLED': 'true', 'APP_SECRET_KEY': 'test-' * 12,
            'KALLAH_SQLITE_KEK_HEX': 'ab' * 32,
            'KALLAH_LEASE_PRIVATE_KEY_HEX': 'cd' * 32,
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.engine = Engine(self.f.engine)
        probe = patch.object(devices, 'has_device_replacement',
                             side_effect=lambda db: has_device_replacement(db.db))
        probe.start()
        self.addCleanup(probe.stop)
        for module in (auth, devices):
            binding = patch.object(module, 'get_engine', return_value=self.engine)
            binding.start()
            self.addCleanup(binding.stop)
        self.now = devices._utc_now()
        self.old_key = bytes.fromhex('ef' * 32)
        with self.f.engine.begin() as db:
            db.execute(text('ALTER TABLE org_users ADD COLUMN failed_logins INTEGER DEFAULT 0'))
            db.execute(text('CREATE TABLE org_device_sqlite_keys(device_id INTEGER PRIMARY KEY, tenant_id INTEGER, branch_id INTEGER, wrapped_key BLOB, key_fingerprint BLOB)'))
            db.execute(text(
                'CREATE TABLE org_auth_sessions('
                'session_id TEXT PRIMARY KEY, tenant_id INTEGER, branch_id INTEGER, '
                'user_id INTEGER, device_id INTEGER, current_refresh_hash BLOB, '
                'created_at DATETIME, refresh_expires_at DATETIME, '
                'session_expires_at DATETIME, revoked_at DATETIME, '
                "CHECK (datetime(session_expires_at) <= datetime(created_at, '+30 days')), "
                'CHECK (datetime(refresh_expires_at) <= datetime(session_expires_at)))'
            ))
            db.execute(insert(m.users).values(user_id=1, tenant_id=1,
                email='owner@example.invalid', status='active',
                password_hash=generate_password_hash('synthetic-password')))
            db.execute(insert(m.assignments).values(assignment_id=1, tenant_id=1,
                branch_id=1, user_id=1, role_code='owner', status='active',
                access_from=self.now-timedelta(days=1)))
            db.execute(update(m.licenses).values(
                activation_key_digest=devices.normalize_key('K7MP-9XQR-4TBN-6WYZ')))
            db.execute(insert(m.devices).values(device_id=1, tenant_id=1,
                branch_id=1, license_id=1, platform='android', status='active',
                device_label='Synthetic A', install_key_digest=devices.normalize_key('ABCD-EFGH-JKLM-NPQR'),
                activation_claimed_at=self.now-timedelta(days=1),
                installation_instance_id=str(uuid4()), activation_request_id=str(uuid4()),
                updated_at=self.now))
            db.execute(text('INSERT INTO org_device_sqlite_keys VALUES(1,1,1,:key,:fingerprint)'),
                dict(key=wrap_device_key(self.old_key, 1, 1, 1), fingerprint=key_fingerprint(self.old_key)))
            self.sid = str(uuid4())
            self.refresh, digest = auth._refresh(self.sid)
            self.access = auth._token(self.sid)
            db.execute(text('INSERT INTO org_auth_sessions VALUES(:sid,1,1,1,1,:digest,:now,:expiry,:expiry,NULL)'),
                dict(sid=self.sid, digest=digest, now=self.now, expiry=self.now+timedelta(days=1)))

    def refresh_request(self, token=None, *, instance=None, request_id=None):
        token = token or self.refresh
        with self.f.engine.begin() as db:
            cols = {r[1] for r in db.execute(text('PRAGMA table_info(org_auth_sessions)'))}
            if 'last_rotated_at' not in cols:
                db.execute(text('ALTER TABLE org_auth_sessions ADD COLUMN last_rotated_at DATETIME'))
            device = db.execute(select(m.devices).where(m.devices.c.device_id == 1)).mappings().one()
            license_row = db.execute(select(m.licenses).where(m.licenses.c.license_id == 1)).mappings().one()
        instance = instance or device['installation_instance_id']
        request_id = request_id or str(uuid4())
        message = json.dumps(['kallah-device-refresh-v2', '1', instance, request_id, token],
                             separators=(',', ':')).encode()
        return dict(installation_instance_id=instance, refresh_request_id=request_id,
            installation_proof=hmac.new(bytes(device['install_key_digest']), message, hashlib.sha256).hexdigest(),
            license_proof=hmac.new(bytes(license_row['activation_key_digest']), message, hashlib.sha256).hexdigest())

    def test_registered_refresh_survives_lost_reply_and_rotation_is_exactly_once(self):
        request = self.refresh_request()
        first = auth.refresh_session(self.refresh, 1, **request)
        with self.f.engine.connect() as db:
            before = db.execute(text('SELECT * FROM org_auth_sessions WHERE session_id=:sid'), {'sid':self.sid}).mappings().one()
        for _ in range(3):
            retry = auth.refresh_session(self.refresh, 1, **request)
            self.assertEqual(retry['refresh_token'], first['refresh_token'])
        with self.f.engine.connect() as db:
            after = db.execute(text('SELECT * FROM org_auth_sessions WHERE session_id=:sid'), {'sid':self.sid}).mappings().one()
        self.assertEqual(dict(before), dict(after))
        with self.f.engine.begin() as db:
            db.execute(text('UPDATE org_auth_sessions SET refresh_expires_at=:end,session_expires_at=:end WHERE session_id=:sid'),
                       {'sid':self.sid,'end':self.now-timedelta(days=1)})
        resumed = auth.refresh_session(self.refresh, 1, **request)
        self.assertEqual(resumed['refresh_token'], first['refresh_token'])
        self.assertEqual(auth.authenticate_access_token(resumed['access_token'])['device_id'], 1)
        second = auth.refresh_session(first['refresh_token'], 1,
                                     **self.refresh_request(first['refresh_token']))
        self.assertNotEqual(first['refresh_token'], second['refresh_token'])
        with self.assertRaises(ApiError):
            auth.refresh_session(self.refresh, 1, **request)
        with self.assertRaises(ApiError):
            auth.refresh_session(self.refresh, 1)  # Invalid legacy replay also cannot revoke it.
        self.assertEqual(auth.authenticate_access_token(second['access_token'])['device_id'], 1)
        with self.f.engine.connect() as db:
            self.assertIsNone(db.execute(text('SELECT revoked_at FROM org_auth_sessions WHERE session_id=:sid'), {'sid':self.sid}).scalar_one())

    def test_registered_refresh_renews_expired_login_without_changing_activation_or_sqlite_key(self):
        request = self.refresh_request()
        with self.f.engine.begin() as db:
            db.execute(update(m.licenses).values(valid_until=self.now + timedelta(days=365)))
            db.execute(text('UPDATE org_auth_sessions SET created_at=:old,refresh_expires_at=:end,session_expires_at=:end WHERE session_id=:sid'),
                       {'old': self.now - timedelta(days=45), 'end': self.now - timedelta(days=20), 'sid': self.sid})
            before = db.execute(select(m.devices).where(m.devices.c.device_id == 1)).mappings().one()
        result = auth.refresh_session(self.refresh, 1, **request)
        self.assertEqual(auth.authenticate_access_token(result['access_token'])['user_id'], 1)
        with self.f.engine.connect() as db:
            after = db.execute(select(m.devices).where(m.devices.c.device_id == 1)).mappings().one()
            key = db.execute(text('SELECT key_fingerprint FROM org_device_sqlite_keys WHERE device_id=1')).scalar_one()
            sess = db.execute(text('SELECT created_at,refresh_expires_at,session_expires_at FROM org_auth_sessions WHERE session_id=:sid'), {'sid': self.sid}).mappings().one()
        created = datetime.fromisoformat(str(sess['created_at']))
        session_exp = datetime.fromisoformat(str(sess['session_expires_at']))
        refresh_exp = datetime.fromisoformat(str(sess['refresh_expires_at']))
        self.assertLessEqual(session_exp, created + timedelta(days=30))
        self.assertLessEqual(refresh_exp, session_exp)
        self.assertEqual(dict(before), dict(after))
        self.assertEqual(key, key_fingerprint(self.old_key))

    def test_registered_refresh_rejects_wrong_installation_keys_and_explicit_revocation(self):
        request = self.refresh_request()
        for changed in (dict(installation_instance_id=str(uuid4())),
                        dict(installation_proof='00'*32), dict(license_proof='00'*32),
                        dict(refresh_request_id='invalid')):
            with self.subTest(changed=list(changed)):
                with self.assertRaises(ApiError):
                    auth.refresh_session(self.refresh, 1, **{**request, **changed})
        with self.f.engine.begin() as db:
            db.execute(text('UPDATE org_auth_sessions SET revoked_at=:now WHERE session_id=:sid'), {'sid':self.sid, 'now':self.now})
        with self.assertRaises(ApiError):
            auth.refresh_session(self.refresh, 1, **request)

    def test_registered_refresh_rechecks_current_device_license_and_user_grants(self):
        request = self.refresh_request()
        for table, field, value in (('org_devices','status','disabled'),
                                    ('org_licenses','status','revoked'),
                                    ('org_users','status','inactive'),
                                    ('org_user_branches','status','revoked')):
            with self.subTest(table=table):
                with self.f.engine.begin() as db:
                    db.execute(text(f'UPDATE {table} SET {field}=:value'), {'value':value})
                with self.assertRaises(ApiError):
                    auth.refresh_session(self.refresh, 1, **request)
                with self.f.engine.begin() as db:
                    db.execute(text(f'UPDATE {table} SET {field}=\'active\''))
        result = auth.refresh_session(self.refresh, 1, **request)
        self.assertEqual(result['refresh_protocol'], 2)

    def replacement(self):
        request = self.f.stage('replace-device', 'devices', changes={}, phone=True)
        self.assertNotIn('one_time_key', str(request))
        committed = self.f.data(self.f.approve(request))
        return committed['target_id'], committed['one_time_key']['value']

    def payload(self, key):
        return dict(email='owner@example.invalid', password='synthetic-password',
            platform='android', activation_key='K7MP-9XQR-4TBN-6WYZ', installation_key=key,
            installation_instance_id=str(uuid4()), activation_request_id=str(uuid4()))

    def test_signed_replacement_claim_revokes_a_only_after_success_and_retry_is_fixed(self):
        target, key = self.replacement()
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)
        payload = self.payload(key)
        b = devices.activate(payload)
        self.assertEqual(b['device_id'], int(target))
        self.assertNotEqual(bytes.fromhex(b['sqlite_key_hex']), self.old_key)
        retry = devices.activate(payload)
        self.assertEqual(retry['device_id'], b['device_id'])
        self.assertEqual(retry['sqlite_key_hex'], b['sqlite_key_hex'])
        for call in (lambda: auth.authenticate_access_token(self.access),
                     lambda: auth.refresh_session(self.refresh, 1)):
            with self.assertRaises(ApiError):
                call()
        self.assertEqual(auth.authenticate_access_token(b['access_token'])['device_id'], b['device_id'])
        with self.f.engine.connect() as db:
            a = db.execute(select(m.devices).where(m.devices.c.device_id == 1)).mappings().one()
            self.assertEqual(a['status'], 'revoked')
            self.assertIsNotNone(a['installation_instance_id'])
            fingerprint = db.execute(text('SELECT key_fingerprint FROM org_device_sqlite_keys WHERE device_id=1')).scalar_one()
            self.assertEqual(fingerprint, key_fingerprint(self.old_key))
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_devices WHERE status=\'active\' AND activation_claimed_at IS NOT NULL')).scalar_one(), 1)
        with self.assertRaises(ApiError) as denied:
            devices.activate({**payload, 'installation_instance_id': str(uuid4())})
        self.assertEqual(denied.exception.code, 'DEVICE_ALREADY_ACTIVATED')

    def test_key_failure_rolls_back_source_revocation_claim_and_sessions(self):
        target, key = self.replacement()
        with patch.object(devices, 'wrap_device_key', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError):
                devices.activate(self.payload(key))
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)
        with self.f.engine.connect() as db:
            b = db.execute(select(m.devices).where(m.devices.c.device_id == int(target))).mappings().one()
            self.assertIsNone(b['activation_claimed_at'])
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_device_sqlite_keys')).scalar_one(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_auth_sessions')).scalar_one(), 1)

    def test_foreign_registration_wrong_license_wrong_password_and_platform_never_revoke(self):
        _, key = self.replacement()
        original = self.payload(key)
        for change, code in [({'registered_device_id': 1}, 'DEVICE_REGISTRATION_MISMATCH'),
                ({'activation_key': 'ABCD-EFGH-JKLM-NPQR'}, 'INVALID_ACTIVATION'),
                ({'password': 'incorrect'}, 'INVALID_ACTIVATION'),
                ({'platform': 'windows'}, 'PLATFORM_MISMATCH')]:
            with self.subTest(change=list(change)):
                with self.assertRaises(ApiError) as denied:
                    devices.activate({**original, **change})
                self.assertEqual(denied.exception.code, code)
                self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)

    def test_duplicate_pending_and_stale_source_review_fail_closed(self):
        _, key = self.replacement()
        with self.f.engine.connect() as db:
            old = db.execute(select(m.devices).where(m.devices.c.device_id == 1)).mappings().one()
            with self.assertRaises(ApiError):
                m.verify_device_replacement(db, old)
        with self.f.engine.begin() as db:
            db.execute(update(m.devices).where(m.devices.c.device_id == 1).values(status='disabled'))
            b = db.execute(select(m.devices).where(m.devices.c.replaces_device_id == 1)).mappings().one()
        with self.assertRaises(ApiError) as denied:
            devices.activate(self.payload(key))
        self.assertEqual(denied.exception.code, 'REPLACEMENT_SOURCE_INACTIVE')
        self.assertIsNone(b['activation_claimed_at'])

    def test_normal_first_activation_works_before_replacement_migration(self):
        key = 'WXYZ-ABCD-EFGH-JKLM'
        with self.f.engine.begin() as db:
            db.execute(text('ALTER TABLE org_devices DROP COLUMN replaces_device_id'))
            db.execute(update(m.plans).values(device_limit=2))
            db.execute(insert(m.devices).values(device_id=2, tenant_id=1, branch_id=1,
                license_id=1, platform='android', status='active',
                install_key_digest=devices.normalize_key(key)))
        b = devices.activate(self.payload(key))
        self.assertEqual(b['device_id'], 2)
        self.assertNotEqual(bytes.fromhex(b['sqlite_key_hex']), self.old_key)
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)

    def test_employee_four_credentials_preview_and_confirmed_reenrolment(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.assignments).values(role_code='employee'))
        payload = {**self.payload('ABCD-EFGH-JKLM-NPQR'), 'registered_device_id': 999}
        preview = devices.activate(payload, check_only=True)
        self.assertTrue(preview['validated'])
        self.assertEqual(preview['role_code'], 'employee')
        self.assertNotIn('sqlite_key_hex', preview)
        self.assertNotIn('access_token', preview)
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)
        approved = {**payload, 'confirm_reconfigure': True,
                    'confirmation_token': preview['confirmation_token']}
        result = devices.activate(approved)
        self.assertTrue(result['reconfiguration_confirmed'])
        self.assertEqual(result['reconfigured_from_device_id'], 1)
        self.assertNotEqual(result['device_id'], 1)
        self.assertNotEqual(bytes.fromhex(result['sqlite_key_hex']), self.old_key)
        self.assertEqual(result['role_code'], 'employee')
        with self.assertRaises(ApiError):
            auth.authenticate_access_token(self.access)
        retry = devices.activate(approved)
        self.assertEqual(retry['device_id'], result['device_id'])
        self.assertEqual(retry['sqlite_key_hex'], result['sqlite_key_hex'])
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT key_fingerprint FROM org_device_sqlite_keys WHERE device_id=1')).scalar_one(), key_fingerprint(self.old_key))

    def test_confirmation_tampering_and_missing_consent_never_rebind(self):
        payload = {**self.payload('ABCD-EFGH-JKLM-NPQR'), 'registered_device_id': 999}
        preview = devices.activate(payload, check_only=True)
        for change in ({}, {'confirm_reconfigure': True},
                       {'confirm_reconfigure': True, 'confirmation_token': preview['confirmation_token'] + 'x'},
                       {'confirm_reconfigure': True, 'confirmation_token': preview['confirmation_token'],
                        'installation_instance_id': str(uuid4())}):
            with self.subTest(fields=list(change)):
                with self.assertRaises(ApiError):
                    devices.activate({**payload, **change})
                self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)

    def test_confirmed_reenrolment_late_key_failure_restores_old_binding_and_sessions(self):
        payload = self.payload('ABCD-EFGH-JKLM-NPQR')
        preview = devices.activate(payload, check_only=True)
        with patch.object(devices, 'wrap_device_key', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError):
                devices.activate({**payload, 'confirm_reconfigure': True,
                                  'confirmation_token': preview['confirmation_token']})
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_devices')).scalar_one(), 1)

    def test_activation_preview_rejects_bad_credentials_without_claim_or_session(self):
        payload = self.payload('ABCD-EFGH-JKLM-NPQR')
        for changes in ({'password': 'wrong'},
                        {'activation_key': 'WXYZ-ABCD-EFGH-JKLM'},
                        {'installation_key': 'WXYZ-ABCD-EFGH-JKLM'}):
            with self.subTest(fields=list(changes)):
                with self.assertRaises(ApiError) as denied:
                    devices.activate({**payload, **changes}, check_only=True)
                self.assertEqual(denied.exception.code, 'INVALID_ACTIVATION')
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_devices')).scalar_one(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_auth_sessions')).scalar_one(), 1)
            self.assertEqual(db.execute(text('SELECT failed_logins FROM org_users WHERE user_id=1')).scalar_one(), 1)
        self.assertEqual(auth.authenticate_access_token(self.access)['device_id'], 1)

    def test_confirmation_expiry_and_assignment_revocation_retain_previous_device(self):
        payload = self.payload('ABCD-EFGH-JKLM-NPQR')
        preview = devices.activate(payload, check_only=True)
        confirmed = {**payload, 'confirm_reconfigure': True,
                     'confirmation_token': preview['confirmation_token']}
        with patch('itsdangerous.timed.time.time', return_value=__import__('time').time() + 301):
            with self.assertRaises(ApiError) as expired:
                devices.activate(confirmed)
        self.assertEqual(expired.exception.code, 'ACTIVATION_CONFIRMATION_EXPIRED')
        with self.f.engine.begin() as db:
            db.execute(update(m.assignments).values(status='inactive'))
        with self.assertRaises(ApiError) as revoked:
            devices.activate(confirmed)
        self.assertEqual(revoked.exception.code, 'INVALID_ACTIVATION')
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT status FROM org_devices WHERE device_id=1')).scalar_one(), 'active')
            self.assertEqual(db.execute(text('SELECT revoked_at FROM org_auth_sessions')).scalar_one(), None)

