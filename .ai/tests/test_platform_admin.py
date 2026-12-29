"""Focused local tests. Ephemeral SQL double; NEVER connects to MySQL.

Exercises real Flask routes, real P-256 signatures and transaction decisions.
SQLite is only a test double; MySQL locking/migration acceptance remains manual.
"""
import base64
import hashlib
import json
import unittest
from unittest.mock import patch
from datetime import timedelta
from sqlalchemy import create_engine, insert, select, update
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from app import create_app
from app.modules.platform_admin import tables as t, management as m, crypto as c


class AdminSecurityTests(unittest.TestCase):
    def setUp(self):
        self.vault_env = patch.dict('os.environ', {'KALLAH_LICENSE_KEY_KEK_HEX': 'cd' * 32})
        self.vault_env.start()
        self.engine = create_engine('sqlite://')
        t.metadata.create_all(self.engine)
        m.meta.create_all(self.engine)
        self.clock = patch.object(c, 'now', return_value=1800000000)
        self.now = self.clock.start()
        self.app = create_app({'TESTING': True, 'PLATFORM_ADMIN_ENABLED': True,
            'ADMIN_CODE_SECRET': 'ab' * 32, 'ADMIN_TEST_ENGINE': self.engine})
        self.web = self.app.test_client()
        self.phone = self.app.test_client()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.phone_id = c.uid()
        raw = self.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        with self.engine.begin() as db:
            db.execute(insert(t.admins).values(admin_id=1, status='active', schema_version=5, created_at=c.now()))
            db.execute(insert(t.devices).values(installation_id=self.phone_id, admin_id=1, public_key=raw,
                fingerprint=hashlib.sha256(raw).hexdigest(), label='Test phone', status='active', created_at=c.now()))
            db.execute(insert(m.plans).values(plan_id=1, plan_code='mini', plan_name='Mini', device_limit=1, status='active', created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.branches).values(branch_id=1, tenant_id=1, tenant_code='T1', tenant_name='Test Tenant', business_type='retail', tenant_status='active', branch_code='B1', branch_name='Main', branch_status='active', timezone_name='UTC', sync_revision=0, created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.licenses).values(license_id=1, tenant_id=1, branch_id=1, plan_id=1, status='active', activation_key_digest=b'x'*32, valid_from=m.utc()-timedelta(days=1), valid_until=m.utc()+timedelta(days=30), created_at=m.utc(), updated_at=m.utc()))
        self.auth = {}
        self.csrf = ''
        self.pos_session_id = c.uid()

    def tearDown(self):
        self.vault_env.stop()
        self.clock.stop()
        self.engine.dispose()

    def call(self, path, data=None, phone=False, method='POST', headers=None):
        extra = self.auth.copy() if phone else {'Origin': 'https://admin.kallah.in', 'X-CSRF-Token': self.csrf}
        extra.update(headers or {})
        return (self.phone if phone else self.web).open('/api/v1/admin'+path, method=method,
            json=data, headers=extra, base_url='https://api.kallah.in')

    def pos_call(self, path, data=None, method='POST', actor=None):
        pos_actor = actor or {
            'session_id': self.pos_session_id,
            'user_id': 77,
            'device_id': 501,
            'tenant_id': 1,
            'branch_id': 1,
            'role_code': 'owner',
        }
        with patch('app.modules.auth.service.authenticate_access_token',
                   return_value=pos_actor):
            return self.web.open('/api/v1' + path, method=method, json=data,
                headers={'Authorization': 'Bearer test-pos-session'},
                base_url='https://api.kallah.in')

    def data(self, response):
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()['data']

    def signed(self, challenge):
        return {'challenge_id': challenge['challenge_id'], 'signature': base64.b64encode(
            self.key.sign(challenge['signing_payload'].encode(), ec.ECDSA(hashes.SHA256()))).decode()}

    def mobile(self):
        value = self.data(self.call('/mobile/challenge', {'installation_id': self.phone_id}, phone=True))
        result = self.data(self.call('/mobile/session', {'installation_id':self.phone_id, **self.signed(value)}, phone=True))
        self.auth = {'Authorization': 'Bearer '+result['token']}
        return result

    def browser(self, headers=None):
        start = self.data(self.call('/browser-login/start', {}, headers=headers))
        self.csrf = start['csrf_token']
        lid = start['login_id']
        challenge = self.data(self.call('/browser-login/'+lid+'/challenge', {'decision':'confirm'}, phone=True))
        with patch('secrets.randbelow', return_value=42):
            confirmed = self.data(self.call('/browser-login/'+lid+'/confirm', self.signed(challenge), phone=True))
        self.assertEqual(confirmed['code'], '0042')
        response = self.call('/browser-login/verify', {'login_id':lid,'code':'0042'}, headers=headers)
        result = self.data(response)
        self.assertNotIn('token', result)
        self.assertIn('HttpOnly', response.headers['Set-Cookie'])
        self.assertIn('Secure', response.headers['Set-Cookie'])
        self.csrf = result['csrf_token']
        return result

    def stage(self, operation='update', resource='plans', target='1', changes=None, phone=False):
        record = self.data(self.call('/'+resource+'/'+target, method='GET', phone=phone))
        return self.data(self.call('/approvals', {'idempotency_key':c.uid(), 'resource':resource,
            'operation':operation, 'target_id':target, 'expected_revision':record['revision'],
            'reason':'Reviewed test change', 'changes': changes if changes is not None else {'plan_name':'Revised'}}, phone=phone))

    def approve(self, row):
        aid = row['approval_id']
        body = {'decision':'approve','reason':'Reviewed exact diff'}
        challenge = self.data(self.call('/approvals/'+aid+'/challenge', body, phone=True))
        return self.call('/approvals/'+aid+'/decide', {**body, **self.signed(challenge)}, phone=True)

    def test_mobile_step_up_is_fixed_session_bound_and_otp_requires_fresh_key(self):
        temporary = ec.generate_private_key(ec.SECP256R1())
        key = base64.b64encode(temporary.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        request = {'installation_id': self.phone_id, 'step_up_public_key': key}
        challenge = self.data(self.call('/mobile/challenge', request, phone=True))
        logged = self.data(self.call('/mobile/session', {**request, **self.signed(challenge)}, phone=True))
        self.auth = {'Authorization': 'Bearer ' + logged['token']}
        grant = logged['step_up_grant']
        self.assertEqual(grant['expires_at'], c.now() + 60)

        def delegated(challenge, current=grant):
            return {'challenge_id': challenge['challenge_id'], 'step_up_grant': current,
                    'signature': base64.b64encode(temporary.sign(
                        challenge['signing_payload'].encode(), ec.ECDSA(hashes.SHA256()))).decode()}

        def staged(name):
            row = self.stage(phone=True, changes={'plan_name': name})
            aid = row['approval_id']
            data = {'decision': 'approve', 'reason': 'Reviewed exact diff'}
            path = '/approvals/' + aid
            challenge = self.data(self.call(path + '/challenge', data, phone=True))
            return path, data, challenge

        path, data, challenge = staged('First')
        signed = {**data, **delegated(challenge)}
        tampered = {**grant, 'mac': '0' * 64}
        self.assertEqual(self.call(path + '/decide', {**data, **delegated(challenge, tampered)}, phone=True).status_code, 403)
        self.data(self.call(path + '/decide', signed, phone=True))
        self.assertEqual(self.call(path + '/decide', signed, phone=True).status_code, 409)
        self.now.return_value += 30
        path, data, challenge = staged('Second')
        self.data(self.call(path + '/decide', {**data, **delegated(challenge)}, phone=True))
        self.assertEqual(grant['expires_at'], c.now() + 30)

        # Browser OTP cannot be issued by the temporary key, even within window.
        start = self.data(self.call('/browser-login/start', {}))
        lid = start['login_id']
        login = self.data(self.call('/browser-login/' + lid + '/challenge', {'decision': 'confirm'}, phone=True))
        self.assertEqual(self.call('/browser-login/' + lid + '/confirm', delegated(login), phone=True).status_code, 403)
        self.data(self.call('/browser-login/' + lid + '/confirm', self.signed(login), phone=True))

        self.now.return_value += 30
        path, data, challenge = staged('Third')
        self.assertEqual(self.call(path + '/decide', {**data, **delegated(challenge)}, phone=True).status_code, 403)
        refresh = self.data(self.call('/mobile/step-up/challenge', {'step_up_public_key': key}, phone=True))
        self.assertEqual(self.call('/mobile/step-up', {'step_up_public_key': key, **delegated(refresh)}, phone=True).status_code, 403)
        renewed = self.data(self.call('/mobile/step-up', {'step_up_public_key': key, **self.signed(refresh)}, phone=True))['step_up_grant']
        self.assertEqual(renewed['expires_at'], c.now() + 60)
        self.data(self.call(path + '/decide', {**data, **delegated(challenge, renewed)}, phone=True))

        # Same enrolled phone but a different login cannot use the old grant.
        self.mobile()
        path, data, challenge = staged('Fourth')
        self.assertEqual(self.call(path + '/decide', {**data, **delegated(challenge, renewed)}, phone=True).status_code, 403)

    def test_01_default_off_missing_schema_and_pos_routes(self):
        self.app.config['PLATFORM_ADMIN_ENABLED'] = False
        self.assertEqual(self.call('/dashboard', method='GET').status_code, 503)
        public = self.web.get('/api/v1/health')
        self.assertEqual(public.status_code, 200)
        routes = {r.rule for r in self.app.url_map.iter_rules()}
        for route in ('/api/v1/devices/activate','/api/v1/devices/status','/api/v1/auth/refresh','/api/v1/diagnostics/connections'):
            self.assertIn(route, routes)
        self.app.config['PLATFORM_ADMIN_ENABLED'] = True
        t.metadata.drop_all(self.engine)
        self.assertEqual(self.call('/dashboard', method='GET').status_code, 503)
        self.assertEqual(self.web.get('/api/v1/health').status_code, 200)

    def test_02_owner_spoof_unsigned_wrong_and_replayed_phone_proof(self):
        self.assertEqual(self.call('/me', method='GET', headers={'Authorization':'Bearer tenant-owner-token'}).status_code,401)
        self.assertEqual(self.call('/mobile/challenge', {'installation_id':c.uid()}, phone=True).status_code,401)
        value = self.data(self.call('/mobile/challenge', {'installation_id':self.phone_id}, phone=True))
        self.assertEqual(self.call('/mobile/session', {'installation_id':self.phone_id, 'challenge_id':value['challenge_id'], 'biometric_success':True}, phone=True).status_code,401)
        signed = self.signed(value)
        signed['signature'] = base64.b64encode(b'not a signature').decode()
        self.assertEqual(self.call('/mobile/session', {'installation_id':self.phone_id, **signed}, phone=True).status_code,401)
        signed = self.signed(value)
        self.data(self.call('/mobile/session', {'installation_id':self.phone_id, **signed}, phone=True))
        self.assertEqual(self.call('/mobile/session', {'installation_id':self.phone_id, **signed}, phone=True).status_code,409)

    def test_03_four_digit_requires_signed_phone_browser_binding_and_leading_zero(self):
        self.mobile()
        start = self.data(self.call('/browser-login/start', {}))
        self.csrf = start['csrf_token']
        self.assertNotIn('code', start)
        self.assertEqual(self.call('/browser-login/verify', {'login_id':start['login_id'],'code':'0042'}).status_code,409)
        self.browser()
        self.assertEqual(self.data(self.call('/me',method='GET'))['role'], 'platform_admin')
        self.assertEqual(self.call('/approvals/'+c.uid()+'/challenge', {'decision':'approve'}).status_code,403)
        self.assertNotIn('code_hash', self.data(self.call('/browser-login/pending',method='GET',phone=True)))

    def test_04_three_guesses_expiry_and_rate_budget_persist(self):
        self.mobile()
        start = self.data(self.call('/browser-login/start', {}))
        self.csrf = start['csrf_token']
        lid = start['login_id']
        value = self.data(self.call('/browser-login/'+lid+'/challenge', {'decision':'confirm'},phone=True))
        code = self.data(self.call('/browser-login/'+lid+'/confirm', self.signed(value),phone=True))['code']
        bad = '9999' if code != '9999' else '0000'
        for i in range(3):
            self.assertEqual(self.call('/browser-login/verify', {'login_id':lid,'code':bad}).status_code,401)
            self.now.return_value += 10
        self.assertEqual(self.call('/browser-login/verify', {'login_id':lid,'code':code}).status_code,409)
        with self.engine.connect() as db:
            row = db.execute(select(t.logins).where(t.logins.c.login_id==lid)).mappings().one()
            self.assertEqual(row['attempts'],3)
            self.assertEqual(row['status'],'locked')
        value = self.data(self.call('/mobile/challenge', {'installation_id':self.phone_id},phone=True))
        self.now.return_value += 61
        self.assertEqual(self.call('/mobile/session', {'installation_id':self.phone_id,**self.signed(value)},phone=True).status_code,409)
        for _ in range(12):
            result = self.call('/mobile/challenge', {'installation_id':c.uid()},phone=True)
        self.assertEqual(result.status_code,429)

    def test_05_csrf_origin_and_revoked_phone_invalidate_browser(self):
        self.mobile()
        self.browser()
        self.assertEqual(self.call('/logout', {}, headers={'X-CSRF-Token':'bad'}).status_code,403)
        self.assertEqual(self.call('/me',method='GET',headers={'Origin':'https://evil.example'}).status_code,403)
        with self.engine.begin() as db:
            db.execute(update(t.devices).where(t.devices.c.installation_id==self.phone_id).values(status='revoked',revoked_at=c.now()))
        self.assertEqual(self.call('/me',method='GET').status_code,401)
        self.assertEqual(self.call('/me',method='GET',phone=True).status_code,401)

    @patch.dict('os.environ', {'KALLAH_DEPLOY_ENV':'dev', 'R2_BUCKET':'kallah-dev'})
    def test_print_template_only_uses_scoped_session_and_retains_audit(self):
        headers = {'X-Kallah-Env':'dev', 'X-Kallah-Admin-UI':'scoped'}
        path = '/vcard-shop/print/template'
        target = 'a' * 32
        data = dict(target_id=target, expected_revision=0, changes={'png':'fixture'})
        self.assertEqual(self.call(path, data, headers=headers).status_code, 401)
        self.mobile()
        self.browser(headers)
        self.assertEqual(self.call(path, data, phone=True, headers=headers).status_code, 403)
        self.assertEqual(self.call(path, data, headers={**headers, 'X-CSRF-Token':'bad'}).status_code, 403)
        self.assertEqual(self.call(path, data, headers={**headers, 'Origin':'https://example.invalid'}).status_code, 403)
        for extra in ({'resource':'vcard-batch'}, {'operation':'create'}, {'changes':{'delete':True}},
                      {'changes':{'png':'data','chunks':[]}}, {'expected_revision':True},
                      {'changes':{'delete':True, 'png':'data'}, 'expected_revision':1}):
            self.assertEqual(self.call(path, {**data, **extra}, headers=headers).status_code, 400)
        # VCard is an external overlay. Exercise the full Admin stack up to its boundary.
        with patch('app.modules.platform_admin.service.vcard_shop') as shop:
            for rev in range(3):
                data['expected_revision'] = rev
                if rev == 2:
                    data['changes'] = {'delete':True}
                prepared = {'resource':'vcard-template', 'target_id':target, 'changes':{'ticket':'fixture'}}
                done = dict(target_id=target, revision=rev+1)
                shop.side_effect = [prepared, done]
                self.assertEqual(self.data(self.call(path, data, headers=headers)), done)
                prepare, execute = shop.call_args_list[-2:]
                self.assertEqual(prepare.args[1:], ('prepare', dict(data, resource='vcard-template',
                                  operation='update' if rev else 'create')))
                self.assertEqual(execute.args[1:3], ('execute', prepared))
                self.assertEqual(prepare.args[0]['session_id'], execute.args[0]['session_id'])
        with self.engine.connect() as db:
            self.assertIsNone(db.execute(select(t.approvals)).first())
            events = db.execute(select(t.audit.c.event).where(t.audit.c.target_id==target)).scalars()
            self.assertCountEqual(events, ['vcard.template.created','vcard.template.updated','vcard.template.archived'])
        self.now.return_value += 1201
        self.assertEqual(self.call(path, data, headers=headers).status_code, 401)

    def test_06_browser_change_stays_pending_until_distinct_six_digit_commit(self):
        self.mobile()
        self.browser()
        row = self.stage()
        aid = row['approval_id']
        self.assertEqual(self.data(self.call('/plans/1',method='GET'))['plan_name'],'Mini')
        code = self.data(self.approve(row))['code']
        self.assertEqual(len(code),6)
        self.assertEqual(self.data(self.call('/plans/1',method='GET'))['plan_name'],'Mini')
        self.assertEqual(self.call('/approvals/'+aid+'/commit',{'code':'0042'}).status_code,401)
        self.now.return_value += 3
        result = self.data(self.call('/approvals/'+aid+'/commit',{'code':code}))
        self.assertEqual(result['status'],'completed')
        self.assertEqual(self.data(self.call('/plans/1',method='GET'))['plan_name'],'Revised')
        self.assertEqual(self.call('/approvals/'+aid+'/commit',{'code':code}).status_code,409)
        self.assertNotIn(code, str(self.data(self.call('/approvals/'+aid,method='GET'))))

    def test_07_stale_and_tampered_payload_never_commit(self):
        self.mobile()
        row = self.stage(phone=True)
        with self.engine.begin() as db:
            db.execute(update(m.plans).where(m.plans.c.plan_id==1).values(plan_name='Concurrent edit'))
        result = self.approve(row)
        self.assertEqual(result.status_code,409,result.get_json())
        self.assertEqual(self.data(self.call('/plans/1',method='GET',phone=True))['plan_name'],'Concurrent edit')
        row = self.stage(phone=True)
        with self.engine.begin() as db:
            db.execute(update(t.approvals).where(t.approvals.c.approval_id==row['approval_id']).values(payload='{}'))
        self.assertEqual(self.approve(row).status_code,409)

        # Existing plan form changes entitlements in the same reviewed transaction.
        with self.engine.begin() as db:
            db.execute(insert(m.features).values(feature_id=1, feature_code='reports.view', feature_name='Reports', feature_group='reports', min_plan_level=1, is_system_owner_only=0, status='active'))
        row = self.stage(phone=True, changes={'enabled_features':[1]})
        self.data(self.approve(row))
        self.assertEqual(self.data(self.call('/plans/1',method='GET',phone=True))['enabled_features'],[1])
        with self.engine.begin() as db:
            db.execute(insert(m.users).values(user_id=1,tenant_id=1,email='test@example.test',password_hash='!unusable',status='active'))
            db.execute(insert(m.branches).values(branch_id=2,tenant_id=1,tenant_code='T1',tenant_name='Test Tenant',branch_code='B2',branch_name='Second',branch_status='active',tenant_status='active'))
            db.execute(insert(m.licenses).values(license_id=2,tenant_id=1,branch_id=2,plan_id=1,status='active',activation_key_digest=b'z'*32,valid_from=m.utc()-timedelta(days=1),valid_until=m.utc()+timedelta(days=30)))
        staged = self.data(self.call('/approvals', {'idempotency_key':c.uid(),'resource':'assignments','operation':'create','changes':{'tenant_id':'1','branch_id':'1','user_id':'1','role_code':'manager','access_from':'2020-01-01T00:00:00+00:00','additional_branch_ids':['2']},'reason':'Two branch assignment'},phone=True))
        self.data(self.approve(staged))
        with self.engine.connect() as db:
            self.assertEqual(len(db.execute(select(m.assignments)).all()),2)
        effective = self.data(self.call('/permissions/effective?branch_id=1&user_id=1',method='GET',phone=True))
        self.assertFalse(effective['items'][0]['allowed'])
        self.assertEqual(effective['items'][0]['reason_code'], 'ROLE_GRANT_REQUIRED')

    def test_08_rotation_digest_commit_once_and_only_target_claim_released(self):
        self.mobile()
        row = self.stage('rotate-key', 'licenses', changes={}, phone=True)
        result = self.data(self.approve(row))
        key = result['one_time_key']['value']
        self.assertRegex(key, '^' + m.license_key_prefix() + r'(?:-[A-HJ-NP-Z2-9]{4}){2}$')
        with self.engine.connect() as db:
            digest = db.execute(select(m.licenses.c.activation_key_digest)).scalar_one()
            self.assertEqual(digest, hashlib.sha256(key.encode()).digest())
            stored = db.execute(select(t.approvals.c.result)).scalar_one()
            self.assertNotIn(key, stored)
            self.assertEqual(len(db.execute(select(t.audit.c.audit_id).where(
                t.audit.c.event == 'change.committed')).all()), 1)
        self.assertNotIn(key, str(self.data(
            self.call('/licenses/1', method='GET', phone=True))))

        # A signed rotation allows reactivation and must revoke only the scoped session.
        instance = c.uid()
        claimed_at = m.utc()
        with self.engine.begin() as db:
            db.exec_driver_sql('CREATE TABLE org_auth_sessions (device_id INTEGER, tenant_id INTEGER, branch_id INTEGER, revoked_at DATETIME)')
            db.execute(insert(m.devices).values(
                device_id=1, tenant_id=1, branch_id=1, license_id=1,
                install_key_digest=b'y' * 32, status='active', platform='android',
                activation_claimed_at=claimed_at, installation_instance_id=instance,
                activation_request_id=c.uid(), updated_at=m.utc()))
            db.exec_driver_sql('INSERT INTO org_auth_sessions VALUES (1,1,1,NULL),(1,1,2,NULL),(2,1,1,NULL),(1,2,1,NULL)')
        pending = self.stage('rotate-key', 'devices', changes={}, phone=True)
        self.assertNotIn('one_time_key', str(pending))
        with self.engine.connect() as db:
            before = db.execute(select(m.devices).where(
                m.devices.c.device_id == 1)).mappings().one()
            self.assertEqual(before['install_key_digest'], b'y' * 32)
        committed = self.data(self.approve(pending))
        rotated = committed['one_time_key']['value']
        self.assertRegex(rotated, r'^DA(?:-[A-HJ-NP-Z2-9]{4}){2}$')
        self.assertEqual(committed['one_time_key']['type'], 'device_installation')
        with self.engine.connect() as db:
            after = db.execute(select(m.devices).where(
                m.devices.c.device_id == 1)).mappings().one()
            for field in ('device_id', 'tenant_id', 'branch_id', 'license_id',
                          'platform', 'status', 'revoked_at'):
                self.assertEqual(after[field], before[field])
            for field in ('installation_instance_id', 'activation_claimed_at', 'activation_request_id'):
                self.assertIsNotNone(before[field])
                self.assertIsNone(after[field])
            self.assertEqual(db.exec_driver_sql(
                'SELECT device_id,tenant_id,branch_id FROM org_auth_sessions WHERE revoked_at IS NOT NULL'
            ).all(), [(1, 1, 1)])
            self.assertEqual(after['install_key_digest'],
                             hashlib.sha256(rotated.encode('ascii')).digest())
            self.assertNotEqual(after['install_key_digest'], before['install_key_digest'])
            approval = db.execute(select(t.approvals.c.result).where(
                t.approvals.c.approval_id == pending['approval_id'])).scalar_one()
            self.assertNotIn(rotated, approval)
        self.assertNotIn(rotated, str(self.data(self.call(
            '/devices/1', method='GET', phone=True))))
        # Completed approvals cannot request another signed challenge.
        replay = self.call('/approvals/' + pending['approval_id'] + '/challenge',
                           {'decision': 'approve', 'reason': 'Replay attempt'},
                           phone=True)
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.get_json()['error']['code'], 'APPROVAL_UNAVAILABLE')

    def test_08b_unclaimed_device_key_rotation_and_incomplete_binding_denied(self):
        self.mobile()
        with self.engine.begin() as db:
            db.exec_driver_sql('CREATE TABLE org_auth_sessions (device_id INTEGER, tenant_id INTEGER, branch_id INTEGER, revoked_at DATETIME)')
            db.execute(insert(m.devices).values(
                device_id=2, tenant_id=1, branch_id=1, license_id=1,
                install_key_digest=b'z' * 32, status='active', platform='android',
                updated_at=m.utc()))
        pending = self.stage('rotate-key', 'devices', '2', {}, phone=True)
        self.data(self.approve(pending))
        with self.engine.begin() as db:
            db.execute(update(m.devices).where(m.devices.c.device_id == 2)
                       .values(installation_instance_id=c.uid()))
        revision = self.data(self.call('/devices/2', method='GET', phone=True))['revision']
        bad = self.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': 'devices',
            'operation': 'rotate-key', 'target_id': '2',
            'expected_revision': revision, 'changes': {},
            'reason': 'Review incomplete binding',
        }, phone=True)
        self.assertEqual(bad.status_code, 409, bad.get_json())
        self.assertEqual(bad.get_json()['error']['code'], 'RECOVERY_REQUIRED')

    def test_08c_claimed_device_rotation_denies_revoked_or_stale_approval(self):
        self.mobile()
        with self.engine.begin() as db:
            db.execute(insert(m.devices).values(
                device_id=3, tenant_id=1, branch_id=1, license_id=1,
                install_key_digest=b'x' * 32, status='active', platform='android',
                activation_claimed_at=m.utc(), installation_instance_id=c.uid(),
                updated_at=m.utc()))
        row = self.stage('rotate-key', 'devices', '3', {}, phone=True)
        with self.engine.begin() as db:
            db.execute(update(m.devices).where(m.devices.c.device_id == 3)
                       .values(status='revoked', revoked_at=m.utc()))
        self.assertEqual(self.approve(row).status_code, 409)
        revision = self.data(self.call('/devices/3', method='GET', phone=True))['revision']
        revoked = self.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': 'devices',
            'operation': 'rotate-key', 'target_id': '3',
            'expected_revision': revision, 'changes': {},
            'reason': 'Review revoked binding',
        }, phone=True)
        self.assertEqual(revoked.status_code, 409)
        self.assertEqual(revoked.get_json()['error']['code'], 'RECOVERY_REQUIRED')
        with self.engine.connect() as db:
            after = db.execute(select(m.devices.c.install_key_digest).where(
                m.devices.c.device_id == 3)).scalar_one()
            self.assertEqual(after, b'x' * 32)


    def test_09_pos_secret_access_requires_signed_admin_confirmation_and_is_device_bound(self):
        self.mobile()
        requested = self.data(self.pos_call(
            '/devices/secret-access/request', {'purpose': 'secret_page'}))
        rid = requested['request_id']
        self.assertEqual(requested['status'], 'pending')
        self.assertNotIn('code', requested)

        pending = self.data(self.call(
            '/pos-secret-access/pending', method='GET', phone=True))
        self.assertEqual(len(pending['items']), 1)
        self.assertEqual(pending['items'][0]['request_id'], rid)
        self.assertNotIn('code_hash', pending['items'][0])

        challenge = self.data(self.call(
            '/pos-secret-access/' + rid + '/challenge',
            {'decision': 'confirm'}, phone=True))
        with patch('secrets.randbelow', return_value=42):
            confirmed = self.data(self.call(
                '/pos-secret-access/' + rid + '/confirm',
                self.signed(challenge), phone=True))
        self.assertEqual(confirmed['code'], '0042')
        self.assertEqual(confirmed['status'], 'confirmed')

        with self.engine.connect() as db:
            row = db.execute(select(t.pos_secret_access).where(
                t.pos_secret_access.c.request_id == rid)).mappings().one()
            self.assertNotEqual(row['code_hash'], '0042')
            self.assertEqual(row['status'], 'confirmed')
            self.assertEqual(row['phone_id'], self.phone_id)

        wrong_actor = {
            'session_id': c.uid(), 'user_id': 77, 'device_id': 502,
            'tenant_id': 1, 'branch_id': 1, 'role_code': 'owner',
        }
        denied = self.pos_call('/devices/secret-access/verify',
            {'request_id': rid, 'code': '0042'}, actor=wrong_actor)
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(denied.get_json()['error']['code'], 'CODE_UNAVAILABLE')

        verified = self.data(self.pos_call('/devices/secret-access/verify',
            {'request_id': rid, 'code': '0042'}))
        self.assertTrue(verified['verified'])
        self.assertEqual(verified['status'], 'consumed')
        replay = self.pos_call('/devices/secret-access/verify',
            {'request_id': rid, 'code': '0042'})
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.get_json()['error']['code'], 'CODE_UNAVAILABLE')
        with self.engine.connect() as db:
            row = db.execute(select(t.pos_secret_access).where(
                t.pos_secret_access.c.request_id == rid)).mappings().one()
            self.assertEqual(row['status'], 'consumed')
            self.assertIsNone(row['code_hash'])

    def test_10_pos_secret_access_wrong_code_locks_after_three_attempts(self):
        self.mobile()
        requested = self.data(self.pos_call(
            '/devices/secret-access/request', {'purpose': 'secret_page'}))
        rid = requested['request_id']
        challenge = self.data(self.call(
            '/pos-secret-access/' + rid + '/challenge',
            {'decision': 'confirm'}, phone=True))
        with patch('secrets.randbelow', return_value=42):
            confirmed = self.data(self.call(
                '/pos-secret-access/' + rid + '/confirm',
                self.signed(challenge), phone=True))
        self.assertEqual(confirmed['code'], '0042')

        for _ in range(3):
            bad = self.pos_call('/devices/secret-access/verify',
                {'request_id': rid, 'code': '9999'})
            self.assertEqual(bad.status_code, 401, bad.get_json())
            self.now.return_value += 10

        locked = self.pos_call('/devices/secret-access/verify',
            {'request_id': rid, 'code': '0042'})
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(locked.get_json()['error']['code'], 'CODE_UNAVAILABLE')
        with self.engine.connect() as db:
            row = db.execute(select(t.pos_secret_access).where(
                t.pos_secret_access.c.request_id == rid)).mappings().one()
            self.assertEqual(row['attempts'], 3)
            self.assertEqual(row['status'], 'locked')

    def test_11_pos_secret_access_is_disabled_with_platform_admin_flag(self):
        self.app.config['PLATFORM_ADMIN_ENABLED'] = False
        response = self.pos_call('/devices/secret-access/request',
            {'purpose': 'secret_page'})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()['error']['code'], 'ADMIN_DISABLED')


if __name__ == '__main__':
    unittest.main()
