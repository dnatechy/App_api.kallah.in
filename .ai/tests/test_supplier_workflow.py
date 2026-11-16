"""Real route + current SQL authorization + CRUD transaction tests, isolated SQLite."""
import unittest
from uuid import uuid4, UUID
from sqlalchemy import text,event
from app.core.errors import ApiError
from app.modules.suppliers import service
import test_phase0_sync as base_fixture
import test_supplier_repository as supplier_fixture

AUTH_DDL = [
"CREATE TABLE org_users(user_id INTEGER,tenant_id INTEGER,email TEXT,status TEXT)",
"CREATE TABLE org_user_branches(user_id INTEGER,tenant_id INTEGER,branch_id INTEGER,role_code TEXT,status TEXT,access_from TEXT,access_until TEXT)",
"CREATE TABLE org_auth_sessions(session_id TEXT,user_id INTEGER,device_id INTEGER,tenant_id INTEGER,branch_id INTEGER,created_at TEXT,refresh_expires_at TEXT,session_expires_at TEXT,revoked_at TEXT)",
"CREATE TABLE org_features(feature_id INTEGER,feature_code TEXT,status TEXT,is_system_owner_only INTEGER)",
"CREATE TABLE org_plan_entitlements(plan_id INTEGER,feature_id INTEGER,is_enabled INTEGER)"]
ACTOR={**base_fixture.ACTOR,"session_id":"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"}
FIELDS={"supplier_code":"NEW","supplier_name":"New Vendor","contact_name":None,
        "phone_e164":None,"email":None,"address_line":None,"gstin":None,"status":"active"}

class SupplierWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base=base_fixture.Phase0SyncTests(); self.base.setUp()
        self.app,self.engine,self.client=self.base.app,self.base.engine,self.base.client
        self.base.actor=ACTOR.copy()
        self.app.config.update(APP_ENV="staging",KALLAH_PHASE1_SUPPLIER_ENABLED=True)
        with self.engine.begin() as db:
            db.connection.driver_connection.create_function("UTC_TIMESTAMP",0,lambda:"2026-11-05 00:00:00")
            db.execute(text(supplier_fixture.SCHEMA.replace("supplier_id BIGINT PRIMARY KEY","supplier_id INTEGER PRIMARY KEY AUTOINCREMENT")))
            db.execute(text("CREATE UNIQUE INDEX supplier_code_uq ON mst_suppliers(tenant_id,supplier_code)"))
            db.execute(text("CREATE UNIQUE INDEX supplier_client_uq ON mst_suppliers(tenant_id,client_record_id)"))
            for table,col in [("org_plans","status TEXT DEFAULT 'active'"),("org_licenses","valid_from TEXT"),
                ("org_licenses","valid_until TEXT"),("org_devices","status TEXT DEFAULT 'active'"),
                ("org_devices","revoked_at TEXT"),("org_devices","activation_claimed_at TEXT DEFAULT '2020-01-01'")]:
                db.execute(text("ALTER TABLE "+table+" ADD COLUMN "+col))
            for ddl in AUTH_DDL: db.execute(text(ddl))
            db.execute(text("INSERT INTO org_users VALUES(31,7,'fixture@example.com','active')"))
            db.execute(text("INSERT INTO org_user_branches VALUES(31,7,11,'owner','active','2020-01-01',NULL)"))
            db.execute(text("INSERT INTO org_auth_sessions VALUES(:sid,31,21,7,11,'2026-01-01','2099-01-01','2099-01-01',NULL)"),{"sid":ACTOR["session_id"]})
            db.execute(text("INSERT INTO org_features VALUES(101,'supplier.view','active',0),(102,'supplier.manage','active',0)"))
            db.execute(text("INSERT INTO org_plan_entitlements VALUES(2,101,1),(2,102,1)"))

    def tearDown(self): self.base.tearDown()
    def op(self,**changes):
        return {"operation_id":str(uuid4()),"local_sequence":1,"actor_user_id":31,"action":"create",
          "client_record_id":str(uuid4()),"supplier_id":None,"expected_version":0,"fields":FIELDS.copy(),**changes}
    def post(self,op):
        return self.client.post('/api/v1/suppliers/operations',json=op,headers={"Authorization":"Bearer fixture"})
    def get(self):
        return self.client.get('/api/v1/suppliers',headers={"Authorization":"Bearer fixture"})
    def assert_code(self,response,code):
        self.assertEqual(response.json['error']['code'],code,response.json)

    def test_create_edit_soft_delete_replay_and_historical_reference(self):
        op=self.op(); first=self.post(op)
        self.assertEqual(first.status_code,200,first.json)
        sid=first.json['data']['supplier_id']
        self.assertTrue(self.post(op).json['data']['replayed'])
        with self.engine.begin() as db:
            db.execute(text("CREATE TABLE purchase_reference(supplier_id INTEGER REFERENCES mst_suppliers(supplier_id))"))
            db.execute(text("INSERT INTO purchase_reference VALUES(:sid)"),{"sid":sid})
        edit=self.op(local_sequence=2,action='update',client_record_id=op['client_record_id'],supplier_id=sid,
                     expected_version=1,fields={**FIELDS,'supplier_name':'Edited'})
        self.assertEqual(self.post(edit).status_code,200)
        delete=self.op(local_sequence=3,action='delete',client_record_id=op['client_record_id'],supplier_id=sid,expected_version=2)
        self.assertEqual(self.post(delete).status_code,200)
        page=self.get().json['data']; row=page['suppliers'][0]
        self.assertEqual((row['status'],row['record_version']),('deleted',3))
        self.assertEqual(row['supplier_name'],'Edited')
        self.assertTrue(page['authorization']['can_manage'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT supplier_id FROM purchase_reference")).scalar(),sid)
            self.assertEqual(db.execute(text("SELECT count(*) FROM mst_suppliers")).scalar(),1)
            self.assertEqual(db.execute(text("SELECT count(*) FROM ops_sync_operations")).scalar(),3)

    def test_stale_version_actor_tenant_and_changed_payload_reject(self):
        op=self.op(); sid=self.post(op).json['data']['supplier_id']
        self.assert_code(self.post({**op,'fields':{**FIELDS,'supplier_name':'Changed'}}),'OPERATION_CONFLICT')
        self.assert_code(self.post(self.op(actor_user_id=32)),'ORIGINAL_ACTOR_REQUIRED')
        self.assert_code(self.post(self.op(local_sequence=2,action='update',supplier_id=sid,
            client_record_id=op['client_record_id'],expected_version=0)),'SUPPLIER_VERSION_CONFLICT')
        with self.engine.begin() as db: db.execute(text("UPDATE mst_suppliers SET tenant_id=8"))
        self.assert_code(self.post(self.op(local_sequence=2,action='update',supplier_id=sid,
            client_record_id=op['client_record_id'],expected_version=1)),'SUPPLIER_UNAVAILABLE')

    def test_actual_entitlement_membership_revocation_and_production_gate(self):
        for sql,undo in [
          ("UPDATE org_plan_entitlements SET is_enabled=0","UPDATE org_plan_entitlements SET is_enabled=1"),
          ("UPDATE org_user_branches SET status='disabled'","UPDATE org_user_branches SET status='active'"),
          ("UPDATE org_auth_sessions SET revoked_at='2026-01-01'","UPDATE org_auth_sessions SET revoked_at=NULL"),
          ("UPDATE org_licenses SET valid_until='2020-01-01'","UPDATE org_licenses SET valid_until=NULL")]:
            with self.engine.begin() as db: db.execute(text(sql))
            self.assert_code(self.get(),'SUPPLIER_NOT_ALLOWED')
            with self.engine.begin() as db: db.execute(text(undo))
        self.app.config['APP_ENV']='production'
        self.assert_code(self.get(),'SUPPLIER_DISABLED')

    def test_late_receipt_failure_rolls_back_supplier_and_change_cursor(self):
        def fail(conn,clause,*args):
            if str(clause).startswith('INSERT INTO ops_sync_operations'): raise RuntimeError('Synthetic receipt failure')
        event.listen(self.engine,'before_execute',fail)
        try:
            with self.app.app_context(),self.assertRaises(RuntimeError): service.post(ACTOR,self.op())
        finally: event.remove(self.engine,'before_execute',fail)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM mst_suppliers')).scalar(),0)
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_changes')).scalar(),0)
            self.assertEqual(db.execute(text('SELECT sync_revision FROM org_tenants WHERE branch_id=11')).scalar(),0)


    def test_committed_supplier_receipt_can_be_reconciled_without_new_write(self):
        op=self.op();first=self.post(op).json['data']
        response=self.client.get('/api/v1/suppliers/receipts/'+op['operation_id'],headers={'Authorization':'Bearer fixture'})
        self.assertEqual(response.status_code,200,response.json)
        self.assertEqual(response.json['data']['supplier_id'],first['supplier_id'])
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM mst_suppliers')).scalar(),1)

        missing=self.client.get('/api/v1/suppliers/receipts/'+str(uuid4()),headers={'Authorization':'Bearer fixture'})
        self.assertEqual(missing.json['error']['code'],'SUPPLIER_RECEIPT_NOT_FOUND')
        with self.engine.begin() as db:db.execute(text('UPDATE ops_sync_operations SET user_id=999'))
        denied=self.client.get('/api/v1/suppliers/receipts/'+op['operation_id'],headers={'Authorization':'Bearer fixture'})
        self.assertEqual(denied.json['error']['code'],'RECEIPT_NOT_ALLOWED')
