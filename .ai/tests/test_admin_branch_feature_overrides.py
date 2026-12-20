"""Branch-scoped commercial feature gates with signed Admin approval.

Ephemeral SQLite double; no production database or hosting writes.
"""
import unittest
from datetime import timedelta
from sqlalchemy import insert, select, update

import test_platform_admin as security
from app.modules.platform_admin import management as m, crypto as c


class BranchFeatureOverridesTests(unittest.TestCase):
    def setUp(self):
        self.f = security.AdminSecurityTests()
        self.f.setUp()
        self.f.mobile()
        with self.f.engine.begin() as db:
            db.execute(insert(m.features).values(feature_id=100, feature_code='sales.view',
                feature_name='Sales', feature_group='Sales', min_plan_level=1,
                status='active', is_system_owner_only=0))
            db.execute(insert(m.entitlements).values(plan_id=1, feature_id=100, is_enabled=1))
            db.execute(insert(m.permissions).values(tenant_id=1, branch_id=0, user_id=0,
                role_code='employee', feature_id=100, is_allowed=1))
            db.execute(insert(m.features).values(
                feature_id=101, feature_code='sales.create', feature_name='Create sale',
                feature_group='Sales', min_plan_level=1, status='active',
                is_system_owner_only=0))
            db.execute(insert(m.features).values(
                feature_id=102, feature_code='reports.forecast', feature_name='Forecast',
                feature_group='Reports', min_plan_level=4, status='active',
                is_system_owner_only=0))
            db.execute(insert(m.features).values(
                feature_id=103, feature_code='owner.recover', feature_name='Recover',
                feature_group='Admin', min_plan_level=1, status='active',
                is_system_owner_only=1))
            db.execute(insert(m.branches).values(
                branch_id=2, tenant_id=1, tenant_code='T1', tenant_name='Test Tenant',
                business_type='retail', tenant_status='active', branch_code='B2',
                branch_name='Second branch', branch_status='active', timezone_name='UTC',
                sync_revision=0, created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.licenses).values(
                license_id=2, tenant_id=1, branch_id=2, plan_id=1,
                status='active', activation_key_digest=b'z' * 32,
                valid_from=m.utc()-timedelta(days=1),
                valid_until=m.utc()+timedelta(days=30),
                created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.users).values(
                user_id=201, tenant_id=1, email='staff@qa.invalid',
                password_hash='!unusable', status='active'))
            db.execute(insert(m.users).values(
                user_id=202, tenant_id=1, email='owner@qa.invalid',
                password_hash='!unusable', status='active'))
            for branch_id in (1, 2):
                db.execute(insert(m.assignments).values(
                    assignment_id=300 + branch_id,
                    tenant_id=1, branch_id=branch_id, user_id=201,
                    role_code='employee', status='active', access_from=m.utc()))
            db.execute(insert(m.assignments).values(
                assignment_id=303, tenant_id=1, branch_id=1, user_id=202,
                role_code='owner', status='active', access_from=m.utc()))
            # Synthetic explicit grants; branch changes must not mutate them.
            db.execute(insert(m.entitlements).values(plan_id=1, feature_id=101,
                is_enabled=1, updated_at=m.utc()))
            db.execute(insert(m.permissions).values(tenant_id=1, branch_id=0, user_id=0,
                role_code='employee', feature_id=101, is_allowed=1, updated_at=m.utc()))

    def tearDown(self):
        self.f.tearDown()

    def data(self, response):
        return self.f.data(response)

    def request(self, path, method='GET', body=None):
        return self.f.call(path, body, phone=True, method=method)

    def effective(self, branch_id=1, user_id=201):
        rows = self.data(self.request(
            f'/permissions/effective?branch_id={branch_id}&user_id={user_id}'))
        return {r['feature_id']: r for r in rows['items']}

    def stage(self, operation, changes, target_id=None):
        body = {'idempotency_key': c.uid(), 'resource': 'branch-features',
                'operation': operation, 'reason': 'QA branch-only toggle',
                'changes': changes}
        if target_id is not None:
            before = self.data(self.request('/branch-features/' + target_id))
            body.update(target_id=target_id, expected_revision=before['revision'])
        return self.data(self.request('/approvals', 'POST', body))

    def test_signed_whole_module_switch_preserves_all_feature_rows(self):
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.assertTrue(self.effective(2)['101']['allowed'])
        request = {
            'idempotency_key': c.uid(), 'resource': 'branch-modules',
            'operation': 'create', 'reason': 'Whole module QA',
            'changes': {'tenant_id': '1', 'branch_id': '1',
                        'module_code': 'sales', 'is_enabled': False},
        }
        pending = self.data(self.request('/approvals', 'POST', request))
        # No SQL mutation before signed phone approval.
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.data(self.f.approve(pending))
        for uid in (201, 202):
            denied = self.effective(1, uid)
            for fid in ('100', '101'):
                self.assertEqual(denied[fid]['reason_code'], 'MODULE_DISABLED')
        self.assertTrue(self.effective(2)['101']['allowed'])
        record = self.data(self.request('/branch-modules/1~sales'))
        self.assertEqual(record['is_enabled'], '0')
        with self.f.engine.connect() as db:
            self.assertEqual(len(db.execute(select(m.branch_modules)).all()), 1)
            self.assertEqual(len(db.execute(select(m.branch_features)).all()), 0)
            self.assertEqual(len(db.execute(select(m.entitlements)).all()), 2)
        change = {
            'idempotency_key': c.uid(), 'resource': 'branch-modules',
            'operation': 'update', 'target_id': '1~sales',
            'expected_revision': record['revision'], 'reason': 'Restore module',
            'changes': {'is_enabled': True},
        }
        self.data(self.f.approve(self.data(self.request('/approvals', 'POST', change))))
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.assertTrue(self.effective(2)['101']['allowed'])
        with self.f.engine.connect() as db:
            self.assertEqual(len(db.execute(select(m.branch_modules)).all()), 1)

    def test_bad_module_code_and_cross_tenant_reference_rejected(self):
        for module, tenant, code in (
            ('unknown_module', '1', 'INVALID_MODULE'),
            ('sales', '42', 'NOT_FOUND'),
        ):
            response = self.request('/approvals', 'POST', {
                'idempotency_key': c.uid(), 'resource': 'branch-modules',
                'operation': 'create', 'reason': 'Negative QA',
                'changes': {'tenant_id': tenant, 'branch_id': '1',
                            'module_code': module, 'is_enabled': False},
            })
            self.assertEqual(response.status_code, 400 if module == 'unknown_module' else 409)
        self.assertEqual(self.effective(1)['101']['allowed'], True)

    def test_branch_off_affects_employee_and_owner_but_not_other_branch(self):
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.assertTrue(self.effective(2)['101']['allowed'])
        self.assertTrue(self.effective(1, 202)['101']['allowed'])
        self.assertTrue(self.effective(1, 202)['103']['allowed'])

        pending = self.stage('create', {
            'tenant_id': '1', 'branch_id': '1', 'feature_id': '101',
            'is_enabled': False})
        # No optimistic writes before signed phone approval.
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.data(self.f.approve(pending))

        self.assertFalse(self.effective(1)['101']['allowed'])
        self.assertFalse(self.effective(1, 202)['101']['allowed'])
        self.assertTrue(self.effective(1, 202)['103']['allowed'])
        self.assertTrue(self.effective(2)['101']['allowed'])
        self.assertIn('branch', self.effective(1)['101']['reason'].lower())
        self.assertEqual(self.data(self.request(
            '/branch-features?tenant_id=1&branch_id=1'))['total'], 1)
        self.assertEqual(self.data(self.request(
            '/branch-features?tenant_id=1&branch_id=2'))['total'], 0)

        # An explicit role-level allow must not bypass a disabled branch feature.
        blocked = self.request('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'permissions',
            'operation': 'create', 'reason': 'Try forbidden branch-role bypass',
            'changes': {'tenant_id': '1', 'branch_id': '1',
                        'user_id': '0', 'role_code': 'employee',
                        'feature_id': '101', 'is_allowed': True}})
        self.assertEqual(blocked.status_code, 409, blocked.get_json())
        self.assertEqual(blocked.get_json()['error']['code'], 'BRANCH_DENIED')

        self.data(self.f.approve(self.stage('update', {
            'is_enabled': True}, '1~101')))
        self.assertTrue(self.effective(1)['101']['allowed'])
        with self.f.engine.connect() as db:
            stored = db.execute(select(m.branch_features).where(
                m.branch_features.c.branch_id == 1,
                m.branch_features.c.feature_id == 101)).mappings().all()
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]['is_enabled'], 1)
            entitlements = db.execute(select(m.entitlements)).mappings().all()
            self.assertEqual(len(entitlements), 2)
            self.assertTrue(all(e['is_enabled'] == 1 for e in entitlements))

    def test_signed_higher_tier_override_preserves_role_and_recovery_boundaries(self):
        self.assertFalse(self.effective(1, 202)['102']['allowed'])
        pending = self.stage('create', {'tenant_id': '1', 'branch_id': '1',
                                        'feature_id': '102', 'is_enabled': True})
        self.assertFalse(self.effective(1, 202)['102']['allowed'])
        self.data(self.f.approve(pending))
        self.assertTrue(self.effective(1, 202)['102']['allowed'])
        self.assertFalse(self.effective(1, 201)['102']['allowed'])
        self.assertFalse(self.effective(2, 201)['102']['allowed'])
        denied = self.request('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'branch-features',
            'operation': 'create', 'reason': 'Reject recovery override',
            'changes': {'tenant_id': '1', 'branch_id': '1',
                        'feature_id': '103', 'is_enabled': True}})
        self.assertEqual(denied.get_json()['error']['code'], 'OWNER_IMPLICIT')

        other_tenant = self.request('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'branch-features',
            'operation': 'create', 'reason': 'Wrong tenant scope',
            'changes': {'tenant_id': '42', 'branch_id': '1',
                        'feature_id': '101', 'is_enabled': False}})
        self.assertEqual(other_tenant.status_code, 409)

        self.data(self.f.approve(self.stage('create', {
            'tenant_id': '1', 'branch_id': '1', 'feature_id': '101',
            'is_enabled': False})))
        duplicate = self.request('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'branch-features',
            'operation': 'create', 'reason': 'Duplicate branch toggle',
            'changes': {'tenant_id': '1', 'branch_id': '1',
                        'feature_id': '101', 'is_enabled': False}})
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.get_json()['error']['code'], 'ALREADY_EXISTS')


    def test_signed_branch_enable_is_scoped_and_does_not_change_global_plan(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.entitlements).where(m.entitlements.c.plan_id == 1,
                m.entitlements.c.feature_id == 101).values(is_enabled=0, updated_at=m.utc()))
        self.assertFalse(self.effective(1)['101']['allowed'])
        self.assertFalse(self.effective(2)['101']['allowed'])
        response = self.request('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'branch-features',
            'operation': 'create', 'reason': 'Try to override plan lock',
            'changes': {'tenant_id': '1', 'branch_id': '1',
                        'feature_id': '101', 'is_enabled': True}})
        pending = self.data(response)
        self.assertFalse(self.effective(1)['101']['allowed'])
        self.data(self.f.approve(pending))
        self.assertTrue(self.effective(1)['101']['allowed'])
        self.assertFalse(self.effective(2)['101']['allowed'])
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(select(m.entitlements.c.is_enabled).where(
                m.entitlements.c.plan_id == 1, m.entitlements.c.feature_id == 101)).scalar_one(), 0)

    def test_signed_owner_role_and_user_denies_override_default_access(self):
        self.assertTrue(self.effective(1, 202)['100']['allowed'])
        body = {'idempotency_key': c.uid(), 'resource': 'permissions',
                'operation': 'create', 'reason': 'Restrict Owner business access',
                'changes': {'tenant_id': '1', 'branch_id': '1', 'user_id': '0',
                            'role_code': 'owner', 'feature_id': '100', 'is_allowed': False}}
        pending = self.data(self.request('/approvals', 'POST', body))
        self.assertTrue(self.effective(1, 202)['100']['allowed'])
        self.data(self.f.approve(pending))
        self.assertEqual(self.effective(1, 202)['100']['reason_code'], 'ROLE_DENIED')
        self.assertFalse(self.effective(1, 202)['101']['allowed'])  # Parent view denied.
        # Owner-specific row uses the existing exact composite identity/update path.
        self.data(self.request('/permissions/1~1~0~owner~100'))
        body['idempotency_key'] = c.uid()
        body['changes'] = {**body['changes'], 'user_id': '202', 'feature_id': '101'}
        self.data(self.f.approve(self.data(self.request('/approvals', 'POST', body))))
        self.assertFalse(self.effective(1, 202)['101']['allowed'])
        body['idempotency_key'] = c.uid()
        body['changes'] = {**body['changes'], 'feature_id': '103'}
        denied = self.request('/approvals', 'POST', body)
        self.assertEqual(denied.get_json()['error']['code'], 'OWNER_IMPLICIT')


if __name__ == '__main__':
    unittest.main()
