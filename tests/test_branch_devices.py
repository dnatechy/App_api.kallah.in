"""Current branch device metadata never reveals installation or activation keys."""
import unittest
from sqlalchemy import text
import test_purchase_reads as fixture

class BranchDeviceTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.PurchaseReadTests();self.base.setUp()
        self.engine,self.client=self.base.engine,self.base.client
        self.headers={'Authorization':'Bearer fixture'}
        with self.engine.begin() as db:
            for column in ('platform TEXT','device_label TEXT','last_verified_at DATETIME'):
                db.execute(text('ALTER TABLE org_devices ADD COLUMN '+column))
            db.execute(text("UPDATE org_devices SET platform='android',device_label='Synthetic POS'"))
            for fid,code in ((9700,'branches.view'),(9701,'branches.branch_device_list')):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),{'id':fid,'code':code,'tier':2 if fid==9701 else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'),{'id':fid})
            db.execute(text("""INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,status,device_label)
                VALUES(22,7,11,1,'windows','revoked','Old synthetic terminal'),(23,7,12,1,'android','active','Foreign branch'),
                      (24,8,11,1,'android','active','Foreign tenant')"""))
    def tearDown(self):self.base.tearDown()
    def get(self,suffix=''):return self.client.get('/api/v1/branches/devices'+suffix,headers=self.headers)
    def test_scope_cursor_metadata_allowlist_and_current_registration(self):
        result=self.get('?limit=1');self.assertEqual(result.status_code,200,result.json)
        data=result.json['data'];row=data['devices'][0]
        self.assertEqual(data['next_after_device_id'],21)
        self.assertTrue(row['current_device'])
        self.assertEqual(set(row),{'tenant_id','branch_id','device_id','platform','label','registration_status','last_verified_at','revoked_at','current_device'})
        tail=self.get('?after_device_id=21').json['data']
        self.assertEqual([r['device_id'] for r in tail['devices']],[22])
        self.assertFalse(tail['devices'][0]['current_device'])
        self.assertIsNone(tail['devices'][0]['last_verified_at'])
    def test_explicit_feature_parent_tier_and_pinned_scope(self):
        self.assertEqual(self.get('?branch_id=12').status_code,400)
        for code in ('branches.view','branches.branch_device_list'):
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code=:code)'),{'code':code})
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.get().status_code,403)
        self.assertEqual(self.client.post('/api/v1/branches/devices',json={},headers=self.headers).status_code,405)
