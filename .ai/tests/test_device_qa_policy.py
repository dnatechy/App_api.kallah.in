"""Explicit v2 QA grants, isolated SQLite; no production login/SQL/config access."""
import copy
import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import text

from app.core import pilot
from app.modules.sync import service as sync
from maintenance.prepare_device_qa_policy import prepare, write_pending
import test_pilot_authorization as legacy


class DeviceQaPolicyTests(unittest.TestCase):
    def setUp(self):
        self.legacy = legacy.PilotAuthorizationTests()
        self.legacy.setUp()
        self.addCleanup(self.legacy.doCleanups)
        self.app, self.engine = self.legacy.app, self.legacy.engine
        self.flow = self.legacy.base
        self.scope = {k:self.legacy.policy['entries'][0][k] for k in pilot.IDENTITY}
        self.scope['branch_code'] = 'WR'
        self.scope_patch = patch.object(pilot, 'DEVICE_QA_SCOPE', self.scope)
        self.scope_patch.start()
        self.addCleanup(self.scope_patch.stop)
        self.policy = {**self.legacy.policy, 'v':2, 'mode':pilot.DEVICE_QA_MODE,
            'entries':[{**self.scope, 'features':sorted(pilot.FEATURES)}]}
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_tenants SET branch_code='WR' WHERE tenant_id=7"))
            db.execute(text('DELETE FROM org_plan_entitlements'))
            db.execute(text('DELETE FROM org_features'))
        self.save()

    def save(self, policy=None):
        self.legacy.save(policy or self.policy)

    def test_missing_catalog_owner_diamond_loop_and_receipt_retries_preserve_global_tables(self):
        self.assertTrue(self.legacy.allowed())
        self.flow.receive()
        cash = self.flow.post(self.flow.operation('cash_open', {'opening_paise':10000})).json['data']['entity_id']
        sale = self.flow.operation('sale_cash', {'cash_session_id':cash,
            'customer_id':None, 'lines':self.flow.lines('1', 1)})
        self.assertEqual(self.flow.post(sale).status_code, 200)
        self.assertTrue(self.flow.post(sale).json['data']['replayed'])
        upi = self.flow.operation('sale_upi_pending', {'cash_session_id':None,
            'customer_id':None, 'lines':self.flow.lines('1', 2)})
        self.assertEqual(self.flow.post(upi).json['data']['status'], 'upi_pending')
        for kind, payload in [('cash_manual_in',dict(session_id=cash,amount_paise=500,reason='QA IN')),
                              ('cash_manual_out',dict(session_id=cash,amount_paise=200,reason='QA OUT')),
                              ('cash_close',dict(session_id=cash,counted_paise=11400))]:
            op = self.flow.operation(kind, payload)
            self.assertEqual(self.flow.post(op).status_code, 200)
            self.assertTrue(self.flow.post(op).json['data']['replayed'])
        state = self.flow.state()
        self.assertEqual(state['plan'], 'diamond')
        self.assertEqual(state['qa_contract'], 'owner_diamond_zero_tax_v1')
        self.assertEqual(state['cash_sessions'][0]['expected_paise'], 11500)
        self.assertEqual(state['cash_sessions'][0]['variance_paise'], -100)
        with self.app.app_context():
            self.assertIn('phase1_document', {x['entity_type'] for x in sync.pull(legacy.ACTOR)['changes']})
        with self.engine.connect() as db:
            for table, expected in [('org_features',0),('org_plan_entitlements',0),
                                    ('inv_stock_movements',2),('fin_cash_entries',3)]:
                self.assertEqual(db.execute(text('SELECT count(*) FROM '+table)).scalar(), expected)

    def test_each_identity_and_mode_mutation_denies_even_when_repinned(self):
        for key in self.scope:
            value = self.scope[key]
            for changed in ([value+1, True] if type(value) is int else ['different']):
                policy = copy.deepcopy(self.policy)
                policy['entries'][0][key] = changed
                self.save(policy)
                self.assertFalse(self.legacy.allowed(), key)
        for change in [dict(mode='other'),dict(v=1),dict(v=True),
                       dict(entries=self.policy['entries']*2),
                       dict(expires_at=self.policy['issued_at']+7201),
                       dict(issued_at=int(time.time())+5),dict(expires_at=int(time.time())-1)]:
            self.save({**self.policy, **change})
            self.assertFalse(self.legacy.allowed())

    def test_grant_does_not_replace_real_plan_license_owner_or_session(self):
        cases=[("UPDATE org_plans SET plan_code='gold'","UPDATE org_plans SET plan_code='diamond'"),
            ("UPDATE org_plans SET status='inactive'","UPDATE org_plans SET status='active'"),
            ("UPDATE org_licenses SET valid_until=NULL","UPDATE org_licenses SET valid_until='2099-01-01'"),
            ("UPDATE org_licenses SET status='revoked'","UPDATE org_licenses SET status='active'"),
            ("UPDATE org_user_branches SET role_code='manager'","UPDATE org_user_branches SET role_code='owner'"),
            ("UPDATE org_users SET status='disabled'","UPDATE org_users SET status='active'"),
            ("UPDATE org_devices SET revoked_at='2026-01-01'","UPDATE org_devices SET revoked_at=NULL"),
            ("UPDATE org_auth_sessions SET revoked_at='2026-01-01'","UPDATE org_auth_sessions SET revoked_at=NULL")]
        for deny, restore in cases:
            with self.engine.begin() as db: db.execute(text(deny))
            self.assertFalse(self.legacy.allowed(), deny)
            with self.engine.begin() as db: db.execute(text(restore))
            self.assertTrue(self.legacy.allowed())
        for key in ('tenant_id','branch_id','user_id','device_id'):
            self.assertFalse(self.legacy.allowed(actor={**legacy.ACTOR,key:999999}))

    def test_read_only_subset_and_unknown_features_never_gain_posting(self):
        policy = copy.deepcopy(self.policy)
        policy['entries'][0]['features'] = ['supplier.view']
        self.save(policy)
        response = self.flow.base.get()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['data']['authorization']['can_manage'])
        self.assertEqual(self.flow.base.post(self.flow.base.op()).status_code, 403)
        for feature in ('refund.create','admin.manage','customer.view'):
            policy['entries'][0]['features'] = [feature]
            self.save(policy)
            self.assertFalse(self.legacy.allowed())

    def test_revoked_policy_after_branch_lock_blocks_new_write_and_existing_receipt(self):
        op = self.flow.operation('cash_open', {'opening_paise':0})
        original = sync._branch
        def revoke(*args, **kwargs):
            row = original(*args, **kwargs)
            self.app.config['KALLAH_PHASE01_PILOT_ENABLED'] = False
            return row
        with patch.object(sync, '_branch', side_effect=revoke):
            self.assertEqual(self.flow.post(op).status_code, 503)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_sessions')).scalar(), 0)
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED'] = True
        self.assertEqual(self.flow.post(op).status_code, 200)
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED'] = False
        self.assertNotEqual(self.flow.post(op).status_code, 200)

    def test_private_pin_expiry_and_explicit_override_audit(self):
        with self.assertLogs(self.app.logger, level='WARNING') as output:
            self.assertTrue(self.legacy.allowed())
        self.assertIn('authorization_source=device_qa_override', ' '.join(output.output))
        self.assertIn(self.policy['approval_id'], ' '.join(output.output))
        self.assertNotIn(self.scope['instance_id'], ' '.join(output.output))
        self.legacy.path.write_text('{}')
        self.assertFalse(self.legacy.allowed())
        self.save()
        # The parser accepts at the first check; authorization must reject an
        # expiry that occurs during SQL/lock wait rather than returning a grant.
        now = int(time.time())
        with patch.object(pilot, 'time') as clock:
            clock.time.side_effect = [now,self.policy['expires_at']]
            self.assertFalse(self.legacy.allowed())

    def test_window_cannot_outlive_license_and_returned_permission_is_capped(self):
        with self.engine.begin() as db:
            expiry = (datetime.now(timezone.utc)+timedelta(seconds=60)).replace(tzinfo=None)
            db.execute(text('UPDATE org_licenses SET valid_until=:expiry'), {'expiry':expiry})
        self.assertFalse(self.legacy.allowed())
        policy = {**self.policy, 'expires_at':int(time.time())+30}
        self.save(policy)
        response = self.flow.base.get()
        self.assertEqual(response.status_code, 200)
        expires = datetime.fromisoformat(response.json['data']['authorization']['expires_at'])
        self.assertLessEqual(expires.timestamp(), policy['expires_at'])


class DeviceQaPreparationTests(unittest.TestCase):
    def test_only_approved_identity_current_diamond_and_two_hour_bound(self):
        scope = {**pilot.DEVICE_QA_SCOPE, 'role_code':'owner', 'plan_code':'diamond',
            'license_expires_at':10000}
        policy = prepare(scope, 1000)
        self.assertEqual(policy['expires_at'], 8200)
        self.assertEqual(policy['mode'], pilot.DEVICE_QA_MODE)
        for change in [dict(plan_code='gold'),dict(branch_code='PILOT-QA'),dict(device_id=2004),
                       dict(user_id=True),dict(role_code='manager'),dict(token='forbidden'),
                       dict(license_expires_at=2000)]:
            with self.assertRaises(ValueError): prepare({**scope, **change}, 1000)
        for seconds in (0,True,7201):
            with self.assertRaises(ValueError): prepare(scope,1000,seconds)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'qa.pending.json'
            self.assertEqual(len(write_pending(policy,target)),64)
            with self.assertRaises(FileExistsError): write_pending(policy,target)
        for path in ('relative.pending.json','/home/dnatechy/public_html/qa.pending.json',
                     '/home/dnatechy/api.kallah.in/qa.pending.json'):
            with self.assertRaises(ValueError): write_pending(policy,path)
