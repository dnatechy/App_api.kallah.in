"""Branch directory reflects current assignments without leaking account secrets."""
import unittest
from unittest.mock import patch
from sqlalchemy import text
import test_purchase_reads as fixture


class BranchStaffTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.PurchaseReadTests();self.base.setUp()
        self.engine,self.client=self.base.engine,self.base.client
        self.headers={'Authorization':'Bearer fixture'}
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE org_user_branches ADD COLUMN assignment_id INTEGER'))
            db.execute(text('UPDATE org_user_branches SET assignment_id=1'))
            for fid,code in ((9750,'branches.view'),(9751,'branches.branch_users')):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),{'id':fid,'code':code,'tier':2 if fid==9751 else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'),{'id':fid})
            for aid,uid,tid,bid,role,user_status,status,start,end in (
                (2,32,7,11,'manager','active','active','2020-01-01',None),
                (3,33,7,11,'employee','disabled','active','2020-01-01',None),
                (4,34,7,11,'owner','deleted','active','2020-01-01',None),
                (5,35,7,11,'employee','active','disabled','2020-01-01',None),
                (6,36,7,11,'employee','active','active','2020-01-01','2021-01-01'),
                (7,37,7,11,'employee','active','active','2099-01-01',None),
                (8,38,7,12,'owner','active','active','2020-01-01',None),
                (9,39,8,11,'owner','active','active','2020-01-01',None)):
                db.execute(text("INSERT INTO org_users(user_id,tenant_id,email,status) VALUES(:uid,:tid,'private@qa.invalid',:state)"),{'uid':uid,'tid':tid,'state':user_status})
                db.execute(text('INSERT INTO org_user_branches VALUES(:uid,:tid,:bid,:role,:status,:start,:end,:aid)'),{'uid':uid,'tid':tid,'bid':bid,'role':role,'status':status,'start':start,'end':end,'aid':aid})
    def tearDown(self):self.base.tearDown()
    def get(self,suffix=''):return self.client.get('/api/v1/branches/staff'+suffix,headers=self.headers)

    def test_scoped_effective_windows_account_labels_cursor_and_committed_roles(self):
        first=self.get('?limit=1');self.assertEqual(first.status_code,200,first.json)
        data=first.json['data'];self.assertEqual(data['next_after_assignment_id'],1)
        self.assertTrue(data['assignments'][0]['current_user'])
        tail=self.get('?after_assignment_id=1').json['data']
        self.assertEqual([row['user_id'] for row in tail['assignments']],[32,33])
        self.assertEqual(tail['assignments'][1]['user_status'],'disabled')
        self.assertEqual(set(tail['assignments'][0]),{'tenant_id','branch_id','assignment_id','user_id','role_code','user_status','access_from','access_until','current_user'})
        self.assertIsNone(tail['next_after_assignment_id'])
        # Simulates committed signed-Admin state, never changes production grants.
        with self.engine.begin() as db:db.execute(text("UPDATE org_user_branches SET role_code='employee' WHERE assignment_id=2"))
        self.assertEqual(self.get('?after_assignment_id=1').json['data']['assignments'][0]['role_code'],'employee')

    def test_role_parent_plan_branch_denies_and_no_scope_or_write_bypass(self):
        for fid in (9750,9751):
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=:id'),{'id':fid})
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='manager' WHERE user_id=31"))
        self.assertEqual(self.get().status_code,403)
        with self.engine.begin() as db:
            for fid in (9750,9751):db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'manager',:fid,1)"),{'fid':fid})
        self.assertEqual(self.get().status_code,200)
        with self.engine.begin() as db:db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,9751,0)'))
        self.assertEqual(self.get().status_code,403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
            db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.get().status_code,403)
        for query in ('?branch_id=12','?user_id=32','?limit=101','?after_assignment_id=-1','?limit=1&limit=2'):
            self.assertEqual(self.get(query).status_code,400)
        self.assertEqual(self.client.post('/api/v1/branches/staff',json={},headers=self.headers).status_code,405)
        self.assertEqual(self.client.get('/api/v1/branches/staff').status_code,401)

    def test_late_permission_revocation_returns_no_directory(self):
        from app.modules.business_counter import branch_staff
        from app.core.errors import ApiError
        original=branch_staff.require_business_read
        calls=[]
        def current(db,session,code):
            calls.append(code)
            if len(calls)==2:raise ApiError(403,'BUSINESS_READ_NOT_ALLOWED','Synthetic late revocation')
            return original(db,session,code)
        with patch.object(branch_staff,'require_business_read',side_effect=current):result=self.get()
        self.assertEqual(result.status_code,403);self.assertNotIn('data',result.json)
        self.assertEqual(calls,['branches.branch_users','branches.branch_users'])
