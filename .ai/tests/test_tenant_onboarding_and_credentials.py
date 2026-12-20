"""Synthetic Admin onboarding tests; never touch a hosted database."""
import json
import unittest
from sqlalchemy import insert, select
from werkzeug.security import check_password_hash
import test_platform_admin as security
from app.modules.platform_admin import management as m, crypto as c


class OnboardingCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.f = security.AdminSecurityTests()
        self.f.setUp()
        self.f.mobile()

    def tearDown(self):
        self.f.tearDown()

    def request(self, path, data=None, method='POST'):
        return self.f.call(path, data, phone=True, method=method)

    def data(self, response):
        return self.f.data(response)

    def stage(self, resource, changes, target=None):
        body = {
            'idempotency_key': c.uid(), 'resource': resource,
            'operation': 'update' if target else 'create',
            'reason': 'QA credential-reviewed change', 'changes': changes,
        }
        if target:
            record = self.data(self.request('/' + resource + '/' + target, method='GET'))
            body.update(target_id=target, expected_revision=record['revision'])
        return self.request('/approvals', body)

    def test_next_code_is_server_owned_and_tenant_has_4_plan_options(self):
        self.assertEqual(self.data(self.request(
            '/tenants/next-code', method='GET'))['tenant_code'], 'KAL-002001')
        self.assertEqual([p['code'] for p in self.data(self.request(
            '/plans/overview', method='GET'))['items']],
            ['mini', 'silver', 'gold', 'diamond'])
        response = self.stage('tenants', {
            'tenant_code': 'EDITOR_FORGED', 'tenant_name': 'Untrusted input',
            'branch_name': 'Main', 'branch_code': 'HQ',
            'owner_email': 'owner@example.invalid', 'plan_code': 'mini',
            'password': 'SyntheticOwnerPassword123!',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()['error']['code'], 'INVALID_FIELDS')

    def test_create_generates_next_code_and_active_hashed_owner(self):
        # The SQLite fixture has no hosting trigger. Emulate server allocation
        # only when the API delegates the code, preserving the legacy preview check.
        with self.f.engine.begin() as db:
            db.exec_driver_sql("""
                CREATE TRIGGER qa_allocate_tenant_code AFTER INSERT ON org_tenants
                WHEN NEW.tenant_code = ''
                BEGIN
                    UPDATE org_tenants SET tenant_code=(
                        SELECT printf('KAL-%06d', max(2000, coalesce(
                            max(cast(substr(tenant_code,5) AS INTEGER)), 0)) + 1)
                        FROM org_tenants WHERE tenant_code GLOB 'KAL-[0-9]*')
                    WHERE branch_id=NEW.branch_id AND tenant_id=NEW.tenant_id;
                END
            """)
        password = 'SyntheticOwnerPassword123!'
        request = self.data(self.stage('tenants', {
            'tenant_name': 'Bakery Test', 'business_type': 'bakery',
            'branch_name': 'Main', 'branch_code': 'HQ',
            'owner_email': 'owner@bakery.example.invalid',
            'plan_code': 'gold', 'timezone_name': 'Asia/Kolkata',
            'password': password,
        }))
        exposed = json.dumps(request)
        self.assertNotIn(password, exposed)
        self.assertNotIn('_password_hash', exposed)
        self.assertTrue(request['change']['changes']['password_configured'])
        self.assertNotIn('tenant_code', request['change']['changes'])
        approved = self.data(self.f.approve(request))
        tid = int(approved['target_id'])
        tenant = self.data(self.request('/tenants/' + str(tid), method='GET'))
        self.assertEqual(tenant['tenant_code'], 'KAL-002001')
        self.assertEqual(tenant['business_type'], 'bakery')
        with self.f.engine.connect() as db:
            owner = db.execute(select(m.users).where(m.users.c.tenant_id == tid)).mappings().one()
            self.assertEqual(owner['status'], 'active')
            self.assertTrue(check_password_hash(owner['password_hash'], password))
            self.assertNotIn(password, owner['password_hash'])
            plan = db.execute(select(m.plans).where(m.plans.c.plan_code == 'gold')).mappings().one()
            self.assertEqual(plan['device_limit'], 4)
            license_row = db.execute(select(m.licenses).where(m.licenses.c.tenant_id == tid)).mappings().one()
            self.assertEqual(license_row['plan_id'], plan['plan_id'])
            self.assertEqual(license_row['status'], 'draft')
        self.assertEqual(self.data(self.request(
            '/tenants/next-code', method='GET'))['tenant_code'], 'KAL-002002')

    def test_legacy_invited_user_gets_active_with_signed_password_reset(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=88, tenant_id=1, email='invited@example.invalid',
                status='invited', password_hash='!legacy-not-valid',
                created_at=m.utc(), updated_at=m.utc()))
        no_password = self.stage('users', {'status': 'active'}, target='88')
        self.assertEqual(no_password.status_code, 409)
        self.assertEqual(no_password.get_json()['error']['code'], 'PASSWORD_REQUIRED')
        password = 'SyntheticResetPassword123!'
        staged = self.data(self.stage('users', {'status': 'active', 'password': password}, target='88'))
        exposed = json.dumps(staged)
        self.assertNotIn(password, exposed)
        self.assertNotIn('_password_hash', exposed)
        self.data(self.f.approve(staged))
        with self.f.engine.connect() as db:
            user = db.execute(select(m.users).where(m.users.c.user_id == 88)).mappings().one()
            self.assertEqual(user['status'], 'active')
            self.assertTrue(check_password_hash(user['password_hash'], password))


if __name__ == '__main__':
    unittest.main()
