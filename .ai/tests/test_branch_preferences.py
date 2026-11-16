"""Versioned display settings with original receipts and no financial mutation."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_reads as fixture


class BranchPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.PurchaseReadTests(); self.base.setUp()
        self.engine,self.client=self.base.engine,self.base.client
        self.headers={'Authorization':'Bearer fixture'}; self.seq=700000
        codes={'branches.view':1,'branches.manage':3,'branches.branch_contact':1,'branches.branch_business_hours':2,
            'admin.view':1,'admin.manage':1,'admin.receipt_template':1,'sales.view':1,'sales.receipt_view':1}
        with self.engine.begin() as db:
            for fid,(code,tier) in enumerate(codes.items(),9500):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),dict(id=fid,code=code,tier=tier))
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'),dict(id=fid))
    def tearDown(self): self.base.tearDown()
    def get(self, section): return self.client.get('/api/v1/branches/preferences/'+section,headers=self.headers)
    def op(self,kind,version,fields):
        self.seq+=1
        return dict(operation_id=str(uuid4()),actor_user_id=31,local_sequence=self.seq,kind=kind,payload=dict(expected_version=version,fields=fields))
    def post(self,op): return self.client.post('/api/v1/business/operations',headers=self.headers,json=op)

    def test_section_scope_versions_replay_clear_and_no_permission_or_financial_changes(self):
        contact=dict(contact_phone='+919900000000',contact_email='synthetic@example.test',address_line='Synthetic address')
        initial=self.get('contact')
        self.assertEqual(initial.status_code,200,initial.json)
        self.assertEqual(initial.json['data']['preferences']['record_version'],0)
        op=self.op('branch_contact_update',0,contact)
        first=self.post(op); self.assertEqual(first.status_code,200,first.json)
        self.assertEqual(first.json['data']['entity_type'],'branch_preferences')
        self.assertTrue(self.post(op).json['data']['replayed'])
        self.assertEqual(self.get('contact').json['data']['preferences']['fields'],contact)
        self.assertEqual(self.post(self.op('branch_hours_update',0,{'opening_hours':'09:00 to 18:00'})).status_code,409)
        self.assertEqual(self.post(self.op('branch_hours_update',1,{'opening_hours':'Mon-Fri 09:00 to 18:00'})).status_code,200)
        self.assertEqual(set(self.get('hours').json['data']['preferences']['fields']),{'opening_hours'})
        self.assertEqual(self.post(self.op('branch_contact_update',2,{k:None for k in contact})).status_code,200)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_branch_preferences')).scalar(),1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ops_documents')).scalar(),5)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_payments')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements')).scalar(),0)
        self.assertEqual(self.get('contact?branch_id=12').status_code,400)

    def test_receipt_footer_is_live_display_only_and_does_not_grant_admin_access(self):
        op=self.op('pos_receipt_update',0,{'receipt_footer':'Synthetic footer'})
        self.assertEqual(self.post(op).status_code,200)
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_preferences(branch_id,tenant_id,receipt_footer,updated_by_user_id) VALUES(12,7,\'Foreign footer\',31)'))
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code LIKE 'admin.%')"))
        result=self.client.get('/api/v1/sales/5',headers=self.headers)
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual(result.json['data']['document']['current_receipt_footer'],'Synthetic footer')
        self.assertNotIn('contact_email',result.json['data']['document'])
        self.assertEqual(self.get('receipt').status_code,403)
        self.assertEqual(self.client.get('/api/v1/business/receipts/'+op['operation_id'],headers=self.headers).status_code,403)

    def test_mini_receipt_settings_still_require_explicit_grants_and_branch_write_floor(self):
        with self.engine.begin() as db: db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.post(self.op('pos_receipt_update',0,{'receipt_footer':None})).status_code,200)
        self.assertEqual(self.post(self.op('branch_contact_update',1,dict(contact_phone=None,contact_email=None,address_line=None))).status_code,403)
        self.assertEqual(self.post(self.op('pos_receipt_update',1,{'receipt_footer':None,'tax_rate':0})).status_code,400)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_branch_feature_overrides SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='admin.manage'"))
        self.assertEqual(self.post(self.op('pos_receipt_update',1,{'receipt_footer':'Denied'})).status_code,403)
        self.assertEqual(self.get('receipt').status_code,200)

    def test_late_receipt_fault_rolls_back_preferences_and_audit(self):
        def fail(conn,cursor,statement,parameters,context,many):
            if statement.startswith('INSERT INTO ops_sync_operations'): raise RuntimeError('Synthetic receipt boundary')
        event.listen(self.engine,'before_cursor_execute',fail)
        self.assertEqual(self.post(self.op('pos_receipt_update',0,{'receipt_footer':'Rollback'})).status_code,500)
        event.remove(self.engine,'before_cursor_execute',fail)
        self.assertEqual(self.get('receipt').json['data']['preferences']['record_version'],0)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ops_sync_changes')).scalar(),0)
