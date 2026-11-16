"""Plan-tier and branch-role permissions regression with signed Admin approvals.

Uses an ephemeral SQLite double; does not touch hosting, MySQL or tenants.
"""
import unittest
from sqlalchemy import insert, select
import test_platform_admin as security
from app.modules.platform_admin import management as m, crypto as c


class PlanRolePermissionsTests(unittest.TestCase):
    def setUp(self):
        self.f = security.AdminSecurityTests()
        self.f.setUp()
        self.f.mobile()
        with self.f.engine.begin() as db:
            db.execute(insert(m.features).values(feature_id=100, feature_code='sales.view',
                feature_name='Sales', feature_group='Sales & Billing', min_plan_level=1,
                status='active', is_system_owner_only=0))
            db.execute(insert(m.entitlements).values(plan_id=1, feature_id=100, is_enabled=1))
            db.execute(insert(m.permissions).values(tenant_id=1, branch_id=0, user_id=0,
                role_code='employee', feature_id=100, is_allowed=1))
            db.execute(insert(m.features).values(
                feature_id=101, feature_code='sales.create', feature_name='Create Sale',
                feature_group='Sales & Billing', min_plan_level=1,
                is_system_owner_only=0, status='active'))
            db.execute(insert(m.features).values(
                feature_id=102, feature_code='reports.forecast', feature_name='Forecast',
                feature_group='Reports & Analytics', min_plan_level=4,
                is_system_owner_only=0, status='active'))
            db.execute(insert(m.features).values(
                feature_id=103, feature_code='license.manage', feature_name='Manage license',
                feature_group='Admin', min_plan_level=1,
                is_system_owner_only=1, status='active'))
            db.execute(insert(m.users).values(
                user_id=201, tenant_id=1, email='employee@qa.invalid',
                password_hash='!unusable', status='active'))
            db.execute(insert(m.assignments).values(
                assignment_id=301, tenant_id=1, branch_id=1,
                user_id=201, role_code='employee', status='active',
                access_from=m.utc()))
    
    def tearDown(self):
        self.f.tearDown()

    def data(self, response):
        return self.f.data(response)

    def call(self, path, method='GET', data=None):
        return self.f.call(path, data, phone=True, method=method)

    def effective(self):
        result = self.data(self.call('/permissions/effective?branch_id=1&user_id=201'))
        return {item['feature_id']: item for item in result['items']}

    def create(self, resource, changes):
        return self.data(self.call('/approvals', 'POST', {
            'idempotency_key': c.uid(),
            'resource': resource,
            'operation': 'create',
            'reason': 'Scoped permissions regression',
            'changes': changes,
        }))

    def update(self, resource, target, changes):
        before = self.data(self.call('/' + resource + '/' + target))
        return self.data(self.call('/approvals', 'POST', {
            'idempotency_key': c.uid(),
            'resource': resource,
            'operation': 'update',
            'target_id': target,
            'expected_revision': before['revision'],
            'reason': 'Scoped permissions regression update',
            'changes': changes,
        }))

    def approve(self, row):
        self.data(self.f.approve(row))

    def test_missing_grants_deny_and_signed_role_toggle_round_trip(self):
        rows = self.effective()
        self.assertFalse(rows['101']['allowed'])
        self.assertEqual(rows['101']['reason_code'], 'PLAN_ENTITLEMENT_REQUIRED')
        self.assertFalse(rows['102']['allowed'])  # Above Mini tier.
        self.assertFalse(rows['103']['allowed'])  # Owner-only.

        self.approve(self.create('entitlements', {
            'plan_id': '1', 'feature_id': '101', 'is_enabled': True,
        }))
        self.assertEqual(self.effective()['101']['reason_code'], 'ROLE_GRANT_REQUIRED')

        target = '1~1~0~employee~101'
        self.approve(self.create('permissions', {
            'tenant_id': '1', 'branch_id': '1', 'user_id': '0',
            'role_code': 'employee', 'feature_id': '101', 'is_allowed': False,
        }))
        self.assertFalse(self.effective()['101']['allowed'])
        denied = self.data(self.call('/permissions/' + target))
        self.assertEqual(denied['id'], target)
        self.assertEqual(denied['is_allowed'], '0')

        self.approve(self.update('permissions', target, {'is_allowed': True}))
        self.assertTrue(self.effective()['101']['allowed'])
        enabled = self.data(self.call('/permissions/' + target))
        self.assertEqual(enabled['is_allowed'], '1')
        with self.f.engine.connect() as db:
            rows = db.execute(select(m.permissions).where(
                m.permissions.c.feature_id == 101,
                m.permissions.c.branch_id == 1,
                m.permissions.c.role_code == 'employee')).all()
        self.assertEqual(len(rows), 1)  # Re-enable updated the original DB row.

    def test_plan_toggle_round_trip_and_prevents_bypass_above_tier(self):
        target = '1~101'
        self.approve(self.create('entitlements', {
            'plan_id': '1', 'feature_id': '101', 'is_enabled': False,
        }))
        self.assertFalse(self.effective()['101']['allowed'])
        self.approve(self.update('entitlements', target, {'is_enabled': True}))
        self.assertFalse(self.effective()['101']['allowed'])  # Plan is not a staff grant.
        self.approve(self.create('permissions', {
            'tenant_id': '1', 'branch_id': '1', 'user_id': '0',
            'role_code': 'employee', 'feature_id': '101', 'is_allowed': True,
        }))
        self.assertTrue(self.effective()['101']['allowed'])
        with self.f.engine.connect() as db:
            self.assertEqual(len(db.execute(select(m.entitlements).where(
                m.entitlements.c.plan_id == 1,
                m.entitlements.c.feature_id == 101)).all()), 1)
        response = self.call('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'entitlements',
            'operation': 'create', 'reason': 'Attempt tier bypass',
            'changes': {'plan_id':'1', 'feature_id':'102', 'is_enabled': True},
        })
        self.assertEqual(response.status_code, 409, response.get_json())
        self.assertEqual(response.get_json()['error']['code'], 'PLAN_DENIED')

    def test_zero_scope_query_returns_only_role_wide_rules(self):
        self.approve(self.create('permissions', {
            'tenant_id': '1', 'branch_id': '1', 'user_id': '0',
            'role_code': 'employee', 'feature_id': '101', 'is_allowed': False,
        }))
        result = self.data(self.call('/permissions?tenant_id=1&branch_id=1&user_id=0'))
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['role_code'], 'employee')
        result = self.data(self.call('/permissions?tenant_id=1&branch_id=0&user_id=0'))
        self.assertEqual([r['feature_id'] for r in result['items']], ['100'])
        self.assertTrue(all(r['user_id'] == '0' for r in result['items']))


if __name__ == '__main__':
    unittest.main()
