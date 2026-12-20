"""Signed bulk Role Features tests; ephemeral SQLite and no hosted mutations."""
import unittest
from datetime import timedelta

from sqlalchemy import insert, select, update
import test_platform_admin as security
from app.modules.platform_admin import management as m, crypto as c


class RoleFeatureBatchTests(unittest.TestCase):
    def setUp(self):
        self.f = security.AdminSecurityTests()
        self.f.setUp()
        self.f.mobile()
        with self.f.engine.begin() as db:
            for fid, code, group, level, owner_only in [
                (100, 'sales.view', 'Sales & Billing', 1, 0),
                (101, 'sales.create', 'Sales & Billing', 1, 0),
                (102, 'reports.forecast', 'Reports & Analytics', 4, 0),
                (103, 'license.recover', 'Admin', 1, 1),
                (104, 'purchase.receive_post', 'Purchase', 1, 0),
                (105, 'purchase.view', 'Purchase', 1, 0),
            ]:
                db.execute(insert(m.features).values(
                    feature_id=fid, feature_code=code, feature_name=code,
                    feature_group=group, min_plan_level=level, status='active',
                    is_system_owner_only=owner_only))
                if fid != 103:
                    db.execute(insert(m.entitlements).values(
                        plan_id=1, feature_id=fid, is_enabled=1))
            db.execute(insert(m.branches).values(
                branch_id=2, tenant_id=1, tenant_code='T1',
                tenant_name='Test Tenant', business_type='retail',
                tenant_status='active', branch_code='B2',
                branch_name='Second branch', branch_status='active',
                timezone_name='UTC', sync_revision=0,
                created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.licenses).values(
                license_id=2, tenant_id=1, branch_id=2, plan_id=1,
                status='active', activation_key_digest=b'z' * 32,
                valid_from=m.utc()-timedelta(days=1),
                valid_until=m.utc()+timedelta(days=30),
                created_at=m.utc(), updated_at=m.utc()))
            db.execute(insert(m.users).values(
                user_id=201, tenant_id=1, email='manager@qa.invalid',
                password_hash='!unused', status='active'))
            for bid in (1, 2):
                db.execute(insert(m.assignments).values(
                    assignment_id=300 + bid, tenant_id=1, branch_id=bid,
                    user_id=201, role_code='manager', status='active',
                    access_from=m.utc()))

    def tearDown(self):
        self.f.tearDown()

    def call(self, path, method='GET', body=None):
        return self.f.call(path, body, method=method, phone=True)

    def data(self, response):
        return self.f.data(response)

    def stage(self, *, role='manager', branch=1, module='all', allowed=True,
              tenant=1):
        return self.call('/approvals', 'POST', {
            'idempotency_key': c.uid(), 'resource': 'role-feature-batch',
            'operation': 'create', 'reason': 'Reviewed scoped bulk role feature QA',
            'changes': {'tenant_id': str(tenant), 'branch_id': str(branch),
                        'role_code': role, 'module_code': module,
                        'is_allowed': allowed},
        })

    def effective(self, bid=1):
        return {r['feature_id']: r for r in self.data(self.call(
            f'/permissions/effective?branch_id={bid}&user_id=201'))['items']}

    def test_all_on_off_is_one_signed_approval_and_branch_scoped(self):
        self.assertEqual(self.effective()['100']['reason_code'], 'ROLE_GRANT_REQUIRED')
        pending = self.data(self.stage())
        self.assertEqual(pending['change']['before']['eligible_features'], 4)
        self.assertEqual(pending['change']['before']['role_allowed_before'], 0)
        self.assertFalse(self.effective()['100']['allowed'])  # Stage alone cannot grant.
        result = self.data(self.f.approve(pending))
        self.assertEqual(result['changed_features'], 4)
        self.assertEqual(self.effective()['100']['reason_code'], 'ROLE_GRANTED')
        self.assertTrue(self.effective()['101']['allowed'])
        self.assertFalse(self.effective()['102']['allowed'])  # Diamond tier.
        self.assertFalse(self.effective()['103']['allowed'])  # Owner-only recovery.
        self.assertTrue(self.effective()['104']['allowed'])
        self.assertFalse(self.effective(2)['104']['allowed'])
        self.assertFalse(self.effective(2)['100']['allowed'])  # Other branch untouched.

        with self.f.engine.connect() as db:
            rows = db.execute(select(m.permissions).where(
                m.permissions.c.branch_id == 1,
                m.permissions.c.role_code == 'manager')).mappings().all()
            self.assertEqual({r['feature_id'] for r in rows}, {100, 101, 104, 105})
        pending = self.data(self.stage(allowed=False))
        self.data(self.f.approve(pending))
        self.assertEqual(self.effective()['100']['reason_code'], 'ROLE_DENIED')
        self.assertFalse(self.effective()['101']['allowed'])
        self.assertFalse(self.effective(2)['100']['allowed'])
        self.data(self.f.approve(self.data(self.stage())))
        self.assertTrue(self.effective()['101']['allowed'])
        with self.f.engine.connect() as db:
            self.assertEqual(len(db.execute(select(m.permissions).where(
                m.permissions.c.branch_id == 1,
                m.permissions.c.role_code == 'manager')).all()), 4)

    def test_module_only_and_user_specific_deny_precedence(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.permissions).values(
                tenant_id=1, branch_id=1, user_id=201, role_code='manager',
                feature_id=101, is_allowed=0, updated_at=m.utc()))
        self.data(self.f.approve(self.data(self.stage(module='sales'))))
        self.assertTrue(self.effective()['100']['allowed'])
        self.assertEqual(self.effective()['101']['reason_code'], 'ROLE_DENIED')
        # No other module or user rule was changed by a role-wide batch.
        with self.f.engine.connect() as db:
            rows = db.execute(select(m.permissions).where(
                m.permissions.c.user_id == 201)).all()
            self.assertEqual(len(rows), 1)
        self.data(self.f.approve(self.data(self.stage(module='sales', allowed=False))))
        self.assertFalse(self.effective()['100']['allowed'])

    def test_disabled_module_plan_scope_and_invalid_payload_rejected(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.branch_modules).values(
                tenant_id=1, branch_id=1, module_code='sales', is_enabled=0,
                created_at=m.utc(), updated_at=m.utc()))
        for kwargs, error in [
            ({'module': 'sales'}, 'NO_ELIGIBLE_FEATURES'),
            ({'tenant': 42}, 'DEPENDENCY_MISSING'),
            ({'module': 'not-a-module'}, 'INVALID_MODULE'),
            ({'role': 'fake'}, 'INVALID_ROLE'),
        ]:
            response = self.stage(**kwargs)
            self.assertEqual(response.get_json()['error']['code'], error)
        # An explicitly approved purchase grant is scoped to its own module.
        staged = self.data(self.stage(module='purchase'))
        self.assertFalse(self.effective()['104']['allowed'])
        self.data(self.f.approve(staged))
        self.assertTrue(self.effective()['104']['allowed'])
        self.assertFalse(self.effective()['100']['allowed'])
        self.assertFalse(self.effective(2)['104']['allowed'])

    def test_stale_plan_or_role_change_rolls_back_entire_batch(self):
        pending = self.data(self.stage(module='sales'))
        with self.f.engine.begin() as db:
            db.execute(update(m.entitlements).where(
                m.entitlements.c.plan_id == 1,
                m.entitlements.c.feature_id == 101).values(
                    is_enabled=0, updated_at=m.utc()))
        response = self.f.approve(pending)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['error']['code'], 'STALE_REVISION')
        with self.f.engine.connect() as db:
            self.assertFalse(db.execute(select(m.permissions).where(
                m.permissions.c.branch_id == 1,
                m.permissions.c.role_code == 'manager')).first())


if __name__ == '__main__':
    unittest.main()
