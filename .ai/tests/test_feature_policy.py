"""Commercial boundaries and scoped precedence, without production data."""
import unittest
from app.core.feature_policy import evaluate, evaluate_catalog, module_for_feature, MODULES


class FeaturePolicyTests(unittest.TestCase):
    def decision(self, **changes):
        args = dict(feature=dict(feature_id=1, status='active', min_plan_level=1,
                                 is_system_owner_only=0),
                    plan=dict(plan_code='mini', status='active'), entitlement=1,
                    branch_override=None, roles={'owner'}, rules=[],
                    tenant_id=7, branch_id=11, user_id=31)
        args.update(changes)
        return evaluate(**args)

    def rule(self, branch=0, user=0, allowed=1, **changes):
        return dict(tenant_id=7, branch_id=branch, user_id=user, role_code='employee',
                    feature_id=1, is_allowed=allowed, **changes)

    def test_plan_ceiling_and_explicit_branch_override(self):
        for level, code in enumerate(('mini', 'silver', 'gold', 'diamond'), 1):
            for floor in range(1, 5):
                feature = dict(feature_id=1, status='active', min_plan_level=floor, is_system_owner_only=0)
                plan = dict(plan_code=code, status='active')
                self.assertEqual(self.decision(feature=feature, plan=plan).allowed, floor <= level)
                self.assertFalse(self.decision(feature=feature, plan=plan, entitlement=None).allowed)
                self.assertFalse(self.decision(feature=feature, plan=plan, entitlement=0).allowed)
                self.assertTrue(self.decision(feature=feature, plan=plan, entitlement=0, branch_override=1).allowed)

    def test_branch_off_blocks_owner_and_staff_with_grants(self):
        for role in ('owner', 'manager', 'senior_employee', 'employee'):
            rule = {**self.rule(), 'role_code': role}
            self.assertFalse(self.decision(roles={role}, rules=[rule], branch_override=0).allowed)
            self.assertTrue(self.decision(roles={role}, rules=[rule]).allowed)
        # Case normalization prevents silent ROLE_GRANT_REQUIRED denials on mixed-case roles.
        upper_rule = {**self.rule(), 'role_code': 'senior_employee'}
        self.assertTrue(self.decision(roles={'SENIOR_EMPLOYEE'}, rules=[upper_rule]).allowed)

    def test_owner_default_is_restricted_by_exact_role_and_user_rules(self):
        self.assertTrue(self.decision().allowed)
        deny = {**self.rule(allowed=0), 'role_code': 'owner'}
        self.assertEqual(self.decision(rules=[deny]).reason_code, 'ROLE_DENIED')
        # Existing explicit precedence is unchanged: branch > tenant, user > role.
        allow = {**deny, 'branch_id': 11, 'user_id': 31, 'is_allowed': 1}
        self.assertTrue(self.decision(rules=[deny, allow]).allowed)
        self.assertFalse(self.decision(rules=[allow, {**allow, 'is_allowed': 0}]).allowed)
        for field, value in [('tenant_id', 8), ('branch_id', 12), ('user_id', 32),
                             ('role_code', 'employee'), ('feature_id', 2)]:
            self.assertTrue(self.decision(rules=[{**deny, field: value}]).allowed)
        self.assertFalse(self.decision(rules=[allow], entitlement=0).allowed)
        self.assertFalse(self.decision(rules=[allow], branch_override=0).allowed)
        self.assertFalse(self.decision(rules=[allow], module_override=0).allowed)

    def test_staff_missing_grants_scope_and_role_fail_closed(self):
        self.assertEqual(self.decision(roles={'employee'}).reason_code, 'ROLE_GRANT_REQUIRED')
        valid = self.rule()
        for invalid in ({**valid, 'tenant_id': 8}, {**valid, 'branch_id': 12},
                        {**valid, 'user_id': 32}, {**valid, 'role_code': 'manager'},
                        {**valid, 'feature_id': 2}):
            self.assertFalse(self.decision(roles={'employee'}, rules=[invalid]).allowed)

    def test_all_four_specificities_and_equal_priority_deny(self):
        rules = [self.rule(allowed=0), self.rule(user=31), self.rule(branch=11, allowed=0),
                 self.rule(branch=11, user=31)]
        for count, allowed in ((1, False), (2, True), (3, False), (4, True)):
            self.assertEqual(self.decision(roles={'employee'}, rules=rules[:count]).allowed, allowed)
        rules.append(self.rule(branch=11, user=31, allowed=0))
        self.assertFalse(self.decision(roles={'employee'}, rules=rules).allowed)

    def test_no_implicit_business_recovery_or_unknown_tier(self):
        for floor in (None, 0, 5, 'bad'):
            self.assertFalse(self.decision(feature=dict(feature_id=1, status='active',
                min_plan_level=floor, is_system_owner_only=0)).allowed)
        self.assertFalse(self.decision(feature=dict(feature_id=1, status='active',
            min_plan_level=1, is_system_owner_only=1)).allowed)
        self.assertFalse(self.decision(scope_active=False).allowed)
        self.assertFalse(self.decision(roles=set()).allowed)

    def test_entire_module_off_and_restore_without_changing_grants(self):
        self.assertEqual(len(MODULES), 16)
        self.assertEqual(module_for_feature({'module_code': 'credit',
            'feature_group': 'Credit'}), 'credit')
        self.assertEqual(self.decision(feature=dict(feature_id=1, status='active',
            min_plan_level=1, is_system_owner_only=0, module_status='disabled')).reason_code,
            'MODULE_DISABLED')
        self.assertEqual(module_for_feature({'feature_code': 'license.manage',
            'feature_group': 'Admin'}), 'admin')
        self.assertEqual(module_for_feature({'feature_code': 'permissions.edit',
            'feature_group': 'Admin'}), 'admin')
        features = [
            dict(feature_id=1, feature_code='reports.view',
                 feature_group='Reports & Analytics', status='active',
                 min_plan_level=1, is_system_owner_only=0),
            dict(feature_id=2, feature_code='reports.export',
                 feature_group='Reports & Analytics', status='active',
                 min_plan_level=1, is_system_owner_only=0)]
        def check(switch):
            return evaluate_catalog(features, dict(plan_code='mini', status='active'),
                {1: 1, 2: 1}, {}, {'owner'}, [],
                module_overrides=switch, tenant_id=7, branch_id=11, user_id=31)
        self.assertTrue(check({})['reports.export'].allowed)
        self.assertEqual(check({'reports': 0})['reports.view'].reason_code, 'MODULE_DISABLED')
        self.assertEqual(check({'reports': 0})['reports.export'].reason_code, 'MODULE_DISABLED')
        self.assertTrue(check({'reports': 1})['reports.export'].allowed)
        self.assertTrue(check({})['reports.export'].allowed)

    def test_parent_denial_blocks_an_independently_granted_action(self):
        features = [dict(feature_id=1, feature_code='purchase.view', status='active',
                         min_plan_level=1, is_system_owner_only=0),
                    dict(feature_id=2, feature_code='purchase.receive_post', status='active',
                         min_plan_level=1, is_system_owner_only=0)]
        def check(entitlements, branch):
            return evaluate_catalog(features, dict(plan_code='mini', status='active'),
                entitlements, branch, {'owner'}, [], tenant_id=7, branch_id=11, user_id=31)
        self.assertTrue(check({1: 1, 2: 1}, {})['purchase.receive_post'].allowed)
        self.assertEqual(check({2: 1}, {})['purchase.receive_post'].reason_code, 'PARENT_FEATURE_DENIED')
        self.assertFalse(check({1: 1, 2: 1}, {1: 0})['purchase.receive_post'].allowed)
