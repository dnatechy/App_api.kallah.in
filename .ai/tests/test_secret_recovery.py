"""Recovery OTP routes, signed identity and real Admin approval; SQLite only."""
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import insert, select, text, update

import test_platform_admin as admin
from app.modules.auth import service as auth
from app.modules.platform_admin import management as m, tables as t


class SecretRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.f = admin.AdminSecurityTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        env = patch.dict('os.environ', {
            'KALLAH_DEVICE_TEST_ENABLED': 'true', 'APP_SECRET_KEY': 'synthetic-' * 8,
        })
        env.start()
        self.addCleanup(env.stop)
        self.f.mobile()
        now = datetime.now().replace(microsecond=0)
        self.instance = str(uuid4())
        self.sid = str(uuid4())
        with self.f.engine.begin() as db:
            db.connection.driver_connection.create_function(
                'UTC_TIMESTAMP', 0, lambda: now.isoformat(sep=' '))
            db.execute(text("CREATE TABLE org_auth_sessions(session_id TEXT PRIMARY KEY, user_id INTEGER, device_id INTEGER, tenant_id INTEGER, branch_id INTEGER, revoked_at DATETIME, session_expires_at DATETIME, refresh_expires_at DATETIME)"))
            db.execute(insert(m.users).values(user_id=77, tenant_id=1,
                email='synthetic@example.invalid', password_hash='!unusable', status='active'))
            db.execute(insert(m.assignments).values(assignment_id=1, tenant_id=1,
                branch_id=1, user_id=77, role_code='employee', status='active',
                access_from=now-timedelta(days=60)))
            db.execute(insert(m.devices).values(device_id=501, tenant_id=1,
                branch_id=1, license_id=1, install_key_digest=b'x'*32,
                status='active', platform='android', activation_claimed_at=now,
                installation_instance_id=self.instance, updated_at=now))
            db.execute(text("INSERT INTO org_auth_sessions VALUES(:sid,77,501,1,1,:now,:old,:old)"),
                {'sid': self.sid, 'now': now, 'old': now-timedelta(days=2)})
        # Real issuer signature with a timestamp beyond normal access-token TTL.
        with patch('itsdangerous.timed.TimestampSigner.get_timestamp',
                   return_value=int(time.time())-3600):
            self.token = auth._token(self.sid)

    def call(self, action, body=None, token=None, instance=None):
        payload = {'installation_instance_id': instance or self.instance,
                   'purpose': 'secret_page', **(body or {})}
        return self.f.web.post('/api/v1/devices/secret-access/recovery/' + action,
            json=payload, headers={'Authorization': 'Bearer ' + (token or self.token)},
            base_url='https://api.kallah.in')

    def request(self):
        result = self.f.data(self.call('request'))
        self.assertEqual(result['access_mode'], 'recovery')
        self.assertNotIn('code', result)
        self.assertNotIn('access_token', result)
        return result['request_id']

    def confirm(self, rid):
        challenge = self.f.data(self.f.call('/pos-secret-access/' + rid + '/challenge',
            {'decision': 'confirm'}, phone=True))
        with patch('secrets.randbelow', return_value=42):
            response = self.f.data(self.f.call('/pos-secret-access/' + rid + '/confirm',
                self.f.signed(challenge), phone=True))
        return response['code']

    def test_expired_revoked_session_can_recover_only_after_admin_otp(self):
        rid = self.request()
        denied = self.call('verify', {'request_id': rid, 'code': '0042'})
        self.assertEqual(denied.status_code, 409)
        code = self.confirm(rid)
        verified = self.f.data(self.call('verify', {'request_id': rid, 'code': code}))
        self.assertTrue(verified['verified'])
        self.assertNotIn('access_token', verified)
        self.assertEqual(self.call('verify', {'request_id': rid, 'code': code}).status_code, 409)
        with self.f.engine.connect() as db:
            self.assertIsNotNone(db.execute(text('SELECT revoked_at FROM org_auth_sessions')).scalar_one())
            self.assertEqual(db.execute(select(t.pos_secret_access.c.status)).scalar_one(), 'consumed')

    def test_normal_secret_endpoint_still_rejects_expired_token(self):
        response = self.f.web.post('/api/v1/devices/secret-access/request',
            json={'purpose': 'secret_page'}, headers={'Authorization': 'Bearer '+self.token},
            base_url='https://api.kallah.in')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json()['error']['code'], 'INVALID_TOKEN')

    def test_forged_missing_and_unknown_identity_are_denied(self):
        for token in ('forged', self.token + 'tampered', auth._token(str(uuid4()))):
            self.assertEqual(self.call('request', token=token).status_code, 401)
        response = self.f.web.post('/api/v1/devices/secret-access/recovery/request',
            json={'purpose': 'secret_page', 'installation_instance_id': self.instance},
            base_url='https://api.kallah.in')
        self.assertEqual(response.status_code, 401)

    def test_wrong_installation_cannot_request_or_verify(self):
        self.assertEqual(self.call('request', instance=str(uuid4())).status_code, 401)
        rid = self.request()
        code = self.confirm(rid)
        self.assertEqual(self.call('verify', {'request_id': rid, 'code': code},
            instance=str(uuid4())).status_code, 401)

    def test_recovery_and_normal_otp_bindings_are_separate(self):
        rid = self.request()
        code = self.confirm(rid)
        actor = {'session_id': self.sid, 'device_id': 501, 'tenant_id': 1,
                 'branch_id': 1, 'user_id': 77, 'role_code': 'employee'}
        response = self.f.pos_call('/devices/secret-access/verify',
            {'request_id': rid, 'code': code}, actor=actor)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(self.f.data(self.call('verify', {'request_id': rid, 'code': code}))['verified'])

    def test_wrong_otp_locks_after_three_attempts(self):
        rid = self.request()
        code = self.confirm(rid)
        for _ in range(3):
            self.assertEqual(self.call('verify', {'request_id': rid, 'code': '9999'}).status_code, 401)
            self.f.now.return_value += 10
        self.assertEqual(self.call('verify', {'request_id': rid, 'code': code}).status_code, 409)

    def test_expired_otp_never_opens_console(self):
        rid = self.request()
        code = self.confirm(rid)
        self.f.now.return_value += 91
        self.assertEqual(self.call('verify', {'request_id': rid, 'code': code}).status_code, 409)

    def test_revoked_device_is_denied_and_rechecked_before_verify(self):
        rid = self.request()
        code = self.confirm(rid)
        with self.f.engine.begin() as db:
            db.execute(update(m.devices).values(status='revoked', revoked_at=datetime.now()))
        self.assertEqual(self.call('verify', {'request_id': rid, 'code': code}).status_code, 401)
        self.assertEqual(self.call('request').status_code, 401)

    def test_disabled_user_branch_or_assignment_cannot_recover(self):
        for table, change in ((m.users, {'status': 'inactive'}),
                              (m.branches, {'branch_status': 'inactive'}),
                              (m.assignments, {'status': 'inactive'})):
            with self.f.engine.begin() as db:
                db.execute(update(table).values(**change))
            self.assertEqual(self.call('request').status_code, 401)
            with self.f.engine.begin() as db:
                db.execute(update(table).values(**{key: 'active' for key in change}))

    def test_license_date_expiry_does_not_require_business_reactivation(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.licenses).values(valid_until=datetime.now()-timedelta(days=1)))
        rid = self.request()
        code = self.confirm(rid)
        self.assertTrue(self.f.data(self.call('verify', {'request_id': rid, 'code': code}))['verified'])

    def test_admin_feature_disabled_fails_closed(self):
        self.f.app.config['PLATFORM_ADMIN_ENABLED'] = False
        self.assertEqual(self.call('request').status_code, 503)
