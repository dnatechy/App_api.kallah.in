"""Exact-scope production pilot boundary; ephemeral policies, no hosting access."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from uuid import uuid4
from sqlalchemy import text
from app.core import pilot
from app.modules.sync import service as sync
import test_phase1_workflow as fixture
from test_supplier_workflow import ACTOR


class PilotAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.Phase1WorkflowTests();self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.app,self.engine,self.client=self.base.app,self.base.engine,self.base.client
        self.folder=tempfile.TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.path=Path(self.folder.name)/'policy.json'
        self.instance=str(uuid4())
        self.policy={'v':1,'approval_id':str(uuid4()),'issued_at':int(time.time())-5,
            'expires_at':int(time.time())+3600,'entries':[dict(tenant_id=7,branch_id=11,user_id=31,
            device_id=21,license_id=1,instance_id=self.instance,features=sorted(pilot.FEATURES))]}
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE org_devices ADD COLUMN installation_instance_id TEXT'))
            db.execute(text('ALTER TABLE org_tenants ADD COLUMN tenant_code TEXT'))
            db.execute(text('ALTER TABLE org_tenants ADD COLUMN branch_code TEXT'))
            db.execute(text("UPDATE org_tenants SET tenant_code='QA-PILOT-7',branch_code='QA-11' WHERE tenant_id=7"))
            db.execute(text('UPDATE org_devices SET installation_instance_id=:value'),{'value':self.instance})
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
        self.app.config.update(APP_ENV='production',TESTING=True,KALLAH_PHASE01_PILOT_ENABLED=True,
            KALLAH_PHASE01_PILOT_POLICY_FILE=str(self.path))
        for flag in ['KALLAH_SYNC_PHASE0_ENABLED','KALLAH_PHASE1_INVENTORY_READ_ENABLED',
                     'KALLAH_PHASE1_STOCK_ENABLED','KALLAH_PHASE1_SUPPLIER_ENABLED','KALLAH_PHASE1_QA_ENABLED']:
            self.app.config[flag]=False
        self.save()

    def save(self, policy=None):
        self.path.write_text(json.dumps(policy or self.policy),encoding='utf-8')
        self.path.chmod(0o600)
        self.app.config['KALLAH_PHASE01_PILOT_POLICY_SHA256']=hashlib.sha256(self.path.read_bytes()).hexdigest()

    def allowed(self, feature='supplier.view', actor=None):
        with self.app.app_context():return pilot.enabled('KALLAH_PHASE1_SUPPLIER_ENABLED',actor or ACTOR,feature)

    def test_production_pilot_works_with_global_flags_off_and_keeps_real_authorization(self):
        self.assertTrue(self.allowed())
        self.assertEqual(self.base.base.get().status_code,200)
        self.assertEqual(self.app.config['APP_ENV'],'production')
        self.assertFalse(self.app.config['KALLAH_PHASE1_SUPPLIER_ENABLED'])
        with self.app.app_context():self.assertTrue(sync.capabilities(ACTOR)['feature_enabled'])
        self.assertEqual(self.client.get('/api/v1/inventory/products',headers={'Authorization':'Bearer fixture'}).status_code,200)

    def test_non_allowlisted_identity_and_staff_never_gain_access(self):
        for field in ['tenant_id','branch_id','device_id','user_id']:
            self.assertFalse(self.allowed(actor={**ACTOR,field:99999}))
        self.assertFalse(self.allowed(actor={**ACTOR,'role_code':'employee'}))
        self.assertFalse(self.allowed(actor={**ACTOR,'device_id':True}))
        self.assertFalse(self.allowed(actor={**ACTOR,'session_id':str(uuid4())}))

    def test_current_license_instance_plan_entitlement_and_membership_revocation(self):
        cases=[("UPDATE org_tenants SET tenant_code='EXISTING-NON-QA' WHERE tenant_id=7","UPDATE org_tenants SET tenant_code='QA-PILOT-7' WHERE tenant_id=7"),
            ("UPDATE org_licenses SET status='revoked'","UPDATE org_licenses SET status='active'"),
            ("UPDATE org_plans SET plan_code='gold'","UPDATE org_plans SET plan_code='diamond'"),
            ("UPDATE org_licenses SET valid_until=NULL","UPDATE org_licenses SET valid_until='2099-01-01'"),
            ("UPDATE org_licenses SET valid_until='2020-01-01'","UPDATE org_licenses SET valid_until='2099-01-01'"),
            ("UPDATE org_user_branches SET status='disabled'","UPDATE org_user_branches SET status='active'"),
            ("UPDATE org_devices SET installation_instance_id='different'",None),
            ("UPDATE org_plan_entitlements SET is_enabled=0","UPDATE org_plan_entitlements SET is_enabled=1")]
        for deny,restore in cases:
            with self.engine.begin() as db:db.execute(text(deny))
            self.assertFalse(self.allowed(),deny)
            with self.engine.begin() as db:
                if restore:db.execute(text(restore))
                else:db.execute(text('UPDATE org_devices SET installation_instance_id=:value'),{'value':self.instance})
            self.assertTrue(self.allowed())

    def test_missing_changed_unpinned_and_expired_policy_deny_without_cache(self):
        for change in [dict(expires_at=int(time.time())-1),dict(issued_at=int(time.time())+50),
                       dict(expires_at=int(time.time())+86401),dict(v=True),dict(unknown='field')]:
            self.save({**self.policy,**change});self.assertFalse(self.allowed())
        self.save();self.path.write_text('{}');self.assertFalse(self.allowed())
        self.save();self.app.config['KALLAH_PHASE01_PILOT_POLICY_SHA256']='';self.assertFalse(self.allowed())
        self.save();self.path.unlink();self.assertFalse(self.allowed())

    def test_unknown_duplicate_and_unapproved_feature_rejected(self):
        for change in [dict(features=['refund.create']),dict(features=['supplier.view','supplier.view']),
                       dict(license_id=2),dict(instance_id=str(uuid4())),dict(tenant_id=True),dict(extra=True)]:
            policy=copy.deepcopy(self.policy);policy['entries'][0].update(change);self.save(policy)
            self.assertFalse(self.allowed())
        self.save();raw=self.path.read_text().replace('"v": 1','"v": 1, "v": 1')
        self.path.write_text(raw);self.app.config['KALLAH_PHASE01_PILOT_POLICY_SHA256']=hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.assertFalse(self.allowed())

    def test_read_only_policy_cannot_post_supplier_or_financial_actions(self):
        policy=copy.deepcopy(self.policy);policy['entries'][0]['features']=['supplier.view'];self.save(policy)
        self.assertEqual(self.base.base.get().status_code,200)
        self.assertFalse(self.base.base.get().json['data']['authorization']['can_manage'])
        self.assertEqual(self.base.base.post(self.base.base.op()).status_code,403)
        self.assertEqual(self.base.post(self.base.operation('cash_open',{'opening_paise':0})).status_code,403)
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_sessions')).scalar(),0)

    def test_kill_switch_and_testing_flag_never_open_production(self):
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED']=False
        for flag in ['KALLAH_SYNC_PHASE0_ENABLED','KALLAH_PHASE1_SUPPLIER_ENABLED','KALLAH_PHASE1_QA_ENABLED']:
            self.app.config[flag]=True
        self.assertFalse(self.allowed())
        with self.app.app_context():self.assertFalse(sync.capabilities(ACTOR)['feature_enabled'])
        self.assertEqual(self.base.base.get().status_code,503)

    def test_policy_permissions_and_audit_are_private_and_correlated(self):
        if os.name!='nt':
            self.path.chmod(0o644);self.assertFalse(self.allowed());self.path.chmod(0o600)
        with self.assertLogs(self.app.logger,level='WARNING') as output:self.assertTrue(self.allowed())
        audit=' '.join(output.output)
        self.assertIn(self.policy['approval_id'],audit)
        self.assertIn(self.app.config['KALLAH_PHASE01_PILOT_POLICY_SHA256'],audit)
        self.assertNotIn(self.instance,audit)
        self.assertNotIn('fixture@example.com',audit)
