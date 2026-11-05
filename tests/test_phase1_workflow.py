"""Approved zero-tax QA flow against real routes and isolated SQL transactions."""
import unittest
from uuid import uuid4
from sqlalchemy import text,event
import test_supplier_workflow as auth_fixture
from app.modules.phase1 import service
from app.modules.inventory import stock
from app.modules.sync import service as sync

DDL=[
"""CREATE TABLE ops_documents(document_id INTEGER PRIMARY KEY AUTOINCREMENT,tenant_id BIGINT,branch_id BIGINT,doc_type VARCHAR(24),doc_number VARCHAR(50),request_key VARCHAR(80),doc_status VARCHAR(24),supplier_id BIGINT,customer_id BIGINT,created_by_user_id BIGINT,document_note VARCHAR(255),subtotal_amount DECIMAL(14,2) DEFAULT 0,grand_total_amount DECIMAL(14,2) DEFAULT 0,posted_at DATETIME,UNIQUE(branch_id,doc_number),UNIQUE(branch_id,request_key))""",
"""CREATE TABLE ops_document_items(line_id INTEGER PRIMARY KEY AUTOINCREMENT,document_id BIGINT,tenant_id BIGINT,branch_id BIGINT,line_number INT,product_id BIGINT,product_name_snapshot VARCHAR(180),unit_symbol_snapshot VARCHAR(16),quantity DECIMAL(14,3),unit_price DECIMAL(14,2),line_subtotal DECIMAL(14,2),line_total DECIMAL(14,2),UNIQUE(document_id,line_number))""",
"""CREATE TABLE inv_stock_movements(movement_id INTEGER PRIMARY KEY AUTOINCREMENT,document_id BIGINT,document_line_id BIGINT,tenant_id BIGINT,branch_id BIGINT,product_id BIGINT,movement_type VARCHAR(24),quantity_change DECIMAL(14,3),UNIQUE(document_line_id,branch_id,movement_type))""",
"""CREATE TABLE inv_stock_balances(tenant_id BIGINT,branch_id BIGINT,product_id BIGINT,on_hand_qty DECIMAL(14,3),balance_version BIGINT,PRIMARY KEY(branch_id,product_id))""",
"""CREATE TABLE fin_payments(payment_id INTEGER PRIMARY KEY AUTOINCREMENT,document_id BIGINT,tenant_id BIGINT,branch_id BIGINT,payment_request_key VARCHAR(80),direction VARCHAR(8),payment_method VARCHAR(16),payment_status VARCHAR(16),amount DECIMAL(14,2),confirmed_at DATETIME,UNIQUE(branch_id,payment_request_key))""",
"""CREATE TABLE fin_cash_sessions(session_id INTEGER PRIMARY KEY AUTOINCREMENT,tenant_id BIGINT,branch_id BIGINT,drawer_code VARCHAR(40),opened_by_user_id BIGINT,closed_by_user_id BIGINT,opening_amount DECIMAL(14,2),counted_close_amount DECIMAL(14,2),session_status VARCHAR(16) DEFAULT 'open',closed_at DATETIME)""",
"""CREATE TABLE fin_cash_entries(cash_entry_id INTEGER PRIMARY KEY AUTOINCREMENT,session_id BIGINT,tenant_id BIGINT,branch_id BIGINT,entry_key VARCHAR(80),entry_kind VARCHAR(16),direction VARCHAR(8),amount DECIMAL(14,2),source_payment_id BIGINT,entered_by_user_id BIGINT,note VARCHAR(255),UNIQUE(branch_id,entry_key),UNIQUE(source_payment_id))""",
"""CREATE TABLE mst_customers(customer_id BIGINT PRIMARY KEY,tenant_id BIGINT,branch_id BIGINT,status VARCHAR(16))"""]
FEATURES=['sales.view','sales.create','purchase.view','purchase.create','purchase.approve','cash.view','cash.manage','customer.view','inventory.view','inventory.manage']

class Phase1WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base=auth_fixture.SupplierWorkflowTests();self.base.setUp()
        self.app,self.engine,self.client=self.base.app,self.base.engine,self.base.client
        self.app.config.update(KALLAH_PHASE1_QA_ENABLED=True,KALLAH_PHASE1_STOCK_ENABLED=True)
        self.sequence=0
        with self.engine.begin() as db:
            for ddl in DDL: db.execute(text(ddl))
            for i,feature in enumerate(FEATURES,200):
                db.execute(text("INSERT INTO org_features VALUES(:i,:feature,'active',0)"),{"i":i,"feature":feature})
                db.execute(text("INSERT INTO org_plan_entitlements VALUES(2,:i,1)"),{"i":i})
            db.execute(text("INSERT INTO inv_stock_balances VALUES(7,11,10,0,0)"))
    def tearDown(self):self.base.tearDown()
    def operation(self,kind,payload,**extra):
        self.sequence+=1
        return {"operation_id":str(uuid4()),"local_sequence":self.sequence,"actor_user_id":31,"kind":kind,"payload":payload,**extra}
    def post(self,op):return self.client.post('/api/v1/phase1/operations',json=op,headers={"Authorization":"Bearer fixture"})
    def state(self):
        response=self.client.get('/api/v1/phase1/state',headers={"Authorization":"Bearer fixture"})
        self.assertEqual(response.status_code,200,response.json)
        return response.json['data']
    def lines(self,qty,version,price=1200):
        return [{"product_id":10,"quantity":qty,"unit_price_paise":price,"expected_balance_version":version}]
    def receive(self):
        supplier=self.base.post(self.base.op()).json['data']['supplier_id']
        self.sequence=1 # Supplier used shared device sequence1.
        operation=self.operation('purchase_receipt',{"supplier_id":supplier,"invoice":"QA-001","lines":self.lines('2',0)})
        result=self.post(operation)
        self.assertEqual(result.status_code,200,result.json)
        self.assertTrue(self.post(operation).json['data']['replayed'])
        return operation
    def test_supplier_receipt_cash_sale_upi_pending_cash_close_and_two_device_pull(self):
        self.receive()
        opening=self.operation('cash_open',{"opening_paise":10000})
        cash=self.post(opening).json['data']['entity_id']
        sale=self.operation('sale_cash',{"lines":self.lines('1',1),"cash_session_id":cash,"customer_id":None})
        result=self.post(sale);self.assertEqual(result.status_code,200,result.json)
        self.assertTrue(self.post(sale).json['data']['replayed'])
        upi=self.operation('sale_upi_pending',{"lines":self.lines('1',2),"cash_session_id":None,"customer_id":None})
        result=self.post(upi);self.assertEqual(result.status_code,200,result.json)
        self.assertEqual(result.json['data']['status'],'upi_pending')
        state=self.state()
        self.assertEqual(state['cash_sessions'][0]['expected_paise'],11200)
        self.assertEqual(state['documents'][0]['status'],'draft')
        self.assertEqual(state['documents'][0]['payments'][0]['status'],'pending')
        close=self.operation('cash_close',{"session_id":cash,"counted_paise":11100})
        self.assertEqual(self.post(close).status_code,200)
        self.assertTrue(self.post(close).json['data']['replayed'])
        self.assertEqual(self.state()['cash_sessions'][0]['variance_paise'],-100)
        with self.app.app_context():
            self.assertEqual(stock.read_stock(auth_fixture.ACTOR,10)['on_hand_qty'],'1.000')
            changes=sync.pull(auth_fixture.ACTOR)['changes']
            self.assertIn('phase1_document',{r['entity_type'] for r in changes})
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_payments')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),1)
            self.assertEqual(db.execute(text("SELECT count(*) FROM fin_payments WHERE direction='out'")).scalar(),0)

    def test_receipt_uses_existing_sync_operation_kind_enum(self):
        self.post(self.operation('cash_open', {'opening_paise':100}))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT operation_kind FROM ops_sync_operations WHERE entity_type='phase1_document'")).scalar(), 'post')

    def test_duplicate_invoice_stale_negative_and_float_money_reject_without_effects(self):
        received=self.receive()
        duplicate=self.operation('purchase_receipt',received['payload'])
        self.assertEqual(self.post(duplicate).json['error']['code'],'DUPLICATE_INVOICE')
        cash=self.post(self.operation('cash_open',{"opening_paise":0})).json['data']['entity_id']
        for qty,version,code in [('1',0,'STOCK_VERSION_CONFLICT'),('3',1,'NEGATIVE_STOCK_BLOCKED')]:
            result=self.post(self.operation('sale_cash',{"lines":self.lines(qty,version),"cash_session_id":cash,"customer_id":None}))
            self.assertEqual(result.json['error']['code'],code,result.json)
        self.assertEqual(self.post(self.operation('cash_manual_in',{"session_id":cash,"amount_paise":1.5,"reason":"bad"})).json['error']['code'],'INVALID_AMOUNT')
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM ops_documents')).scalar(),1)

    def test_actual_entitlement_original_actor_production_and_rollback(self):
        op=self.operation('cash_open',{"opening_paise":100})
        self.assertEqual(self.post({**op,'actor_user_id':32}).json['error']['code'],'ORIGINAL_ACTOR_REQUIRED')
        with self.engine.begin() as db:db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=206"))
        self.assertEqual(self.post(op).json['error']['code'],'SUPPLIER_NOT_ALLOWED')
        with self.engine.begin() as db:db.execute(text("UPDATE org_plan_entitlements SET is_enabled=1"))
        def fail(conn,clause,*args):
            if str(clause).startswith('INSERT INTO ops_sync_operations'):raise RuntimeError('Synthetic commit boundary')
        event.listen(self.engine,'before_execute',fail)
        try:
            with self.app.app_context(),self.assertRaises(RuntimeError):service.post(auth_fixture.ACTOR,op)
        finally:event.remove(self.engine,'before_execute',fail)
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_sessions')).scalar(),0)
        self.app.config['APP_ENV']='production'
        self.assertEqual(self.post(op).json['error']['code'],'SUPPLIER_DISABLED')


    def test_receipt_reconciliation_is_scoped_and_read_only(self):
        op=self.operation('cash_open',{'opening_paise':100})
        first=self.post(op).json['data']
        response=self.client.get('/api/v1/phase1/receipts/'+op['operation_id'],headers={'Authorization':'Bearer fixture'})
        self.assertEqual(response.status_code,200,response.json)
        self.assertEqual(response.json['data']['entity_id'],first['entity_id'])
        absent=self.client.get('/api/v1/phase1/receipts/'+str(uuid4()),headers={'Authorization':'Bearer fixture'})
        self.assertEqual(absent.json['error']['code'],'QA_RECEIPT_NOT_FOUND')
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_sessions')).scalar(),1)

        with self.engine.begin() as db:db.execute(text('UPDATE ops_sync_operations SET device_id=999'))
        denied=self.client.get('/api/v1/phase1/receipts/'+op['operation_id'],headers={'Authorization':'Bearer fixture'})
        self.assertEqual(denied.json['error']['code'],'RECEIPT_NOT_ALLOWED')

    def test_manual_cash_idempotency_variance_and_closed_session_immutability(self):
        cash=self.post(self.operation('cash_open',{'opening_paise':1000})).json['data']['entity_id']
        for kind,amount in [('cash_manual_in',200),('cash_manual_out',50)]:
            op=self.operation(kind,{'session_id':cash,'amount_paise':amount,'reason':'Synthetic QA reconciliation'})
            self.assertEqual(self.post(op).status_code,200)
            self.assertTrue(self.post(op).json['data']['replayed'])
        close=self.operation('cash_close',{'session_id':cash,'counted_paise':1100})
        self.assertEqual(self.post(close).status_code,200)
        self.assertTrue(self.post(close).json['data']['replayed'])
        state=self.state()['cash_sessions'][0]
        self.assertEqual((state['expected_paise'],state['counted_paise'],state['variance_paise']),(1150,1100,-50))
        denied=self.post(self.operation('cash_manual_out',{'session_id':cash,'amount_paise':1,'reason':'Closed session'}))
        self.assertEqual(denied.json['error']['code'],'CASH_SESSION_CONFLICT')
        with self.engine.connect() as db:self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),2)

    def test_cash_ledger_pages_link_sales_and_reject_changed_snapshot(self):
        self.receive()
        cash=self.post(self.operation('cash_open',{'opening_paise':1000})).json['data']['entity_id']
        self.post(self.operation('sale_cash',{'lines':self.lines('1',1),'cash_session_id':cash,'customer_id':None}))
        self.post(self.operation('sale_upi_pending',{'lines':self.lines('1',2),'cash_session_id':None,'customer_id':None}))
        self.post(self.operation('cash_manual_out',{'session_id':cash,'amount_paise':50,'reason':'QA audit reason'}))
        url=f'/api/v1/phase1/cash-sessions/{cash}/entries'
        headers={'Authorization':'Bearer fixture'}
        first=self.client.get(url+'?limit=1',headers=headers).json['data']
        self.assertTrue(first['has_more'])
        self.assertEqual(first['session']['expected_paise'],2150)
        entry=first['entries'][0]
        self.assertEqual((entry['kind'],entry['amount_paise']),('payment',1200))
        self.assertIsNotNone(entry['payment_id'])
        self.assertTrue(entry['document_number'].startswith('S-'))
        second=self.client.get(url+f"?limit=1&after_entry_id={first['next_after_entry_id']}&snapshot={first['snapshot']}",headers=headers).json['data']
        self.assertFalse(second['has_more'])
        self.assertEqual(second['entries'][0]['note'],'QA audit reason')
        self.assertEqual(second['entries'][0]['direction'],'out')
        self.assertIsNone(second['entries'][0]['document_id'])
        self.assertEqual(self.client.get(url+'?after_entry_id=1',headers=headers).json['error']['code'],'CASH_SNAPSHOT_REQUIRED')
        self.assertEqual(self.client.get(url+'?limit=101',headers=headers).status_code,400)
        self.assertEqual(self.client.get(url+'?after_entry_id=1&snapshot=bad',headers=headers).status_code,400)
        self.post(self.operation('cash_close',{'session_id':cash,'counted_paise':2100}))
        changed=self.client.get(url+f"?after_entry_id={first['next_after_entry_id']}&snapshot={first['snapshot']}",headers=headers)
        self.assertEqual(changed.json['error']['code'],'CASH_SNAPSHOT_CHANGED')
        closed=self.client.get(url,headers=headers).json['data']
        self.assertEqual(closed['session']['variance_paise'],-50)
        self.assertEqual(len(closed['entries']),2) # pending UPI is never a cash entry.
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)

    def test_cash_ledger_current_entitlement_scope_and_production_gate(self):
        cash=self.post(self.operation('cash_open',{'opening_paise':0})).json['data']['entity_id']
        url=f'/api/v1/phase1/cash-sessions/{cash}/entries'
        headers={'Authorization':'Bearer fixture'}
        self.assertEqual(self.client.get(url).status_code,401)
        self.assertEqual(self.client.get('/api/v1/phase1/cash-sessions/999/entries',headers=headers).json['error']['code'],'CASH_SESSION_UNAVAILABLE')
        with self.engine.begin() as db:db.execute(text('UPDATE fin_cash_sessions SET branch_id=999'))
        self.assertEqual(self.client.get(url,headers=headers).status_code,404)
        with self.engine.begin() as db:
            db.execute(text('UPDATE fin_cash_sessions SET branch_id=11'))
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=205'))
        self.assertEqual(self.client.get(url,headers=headers).status_code,403)
        with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        self.app.config['APP_ENV']='production'
        self.assertEqual(self.client.get(url,headers=headers).json['error']['code'],'SUPPLIER_DISABLED')

    def test_separate_document_history_pages_supplier_filter_and_snapshot(self):
        received=self.receive()
        supplier=received['payload']['supplier_id']
        cash=self.post(self.operation('cash_open',{'opening_paise':1000})).json['data']['entity_id']
        self.post(self.operation('sale_cash',{'lines':self.lines('1',1),'cash_session_id':cash,'customer_id':None}))
        self.post(self.operation('sale_upi_pending',{'lines':self.lines('1',2),'cash_session_id':None,'customer_id':None}))
        headers={'Authorization':'Bearer fixture'}
        url='/api/v1/phase1/history'
        first=self.client.get(url+'?kind=sale&limit=1',headers=headers).json['data']
        self.assertTrue(first['has_more'])
        self.assertEqual(first['documents'][0]['payments'][0]['status'],'pending')
        second=self.client.get(url+f"?kind=sale&limit=1&before_document_id={first['next_before_document_id']}&expected_revision={first['revision']}",headers=headers).json['data']
        self.assertFalse(second['has_more'])
        self.assertEqual(second['documents'][0]['status'],'posted')
        self.assertEqual(second['documents'][0]['lines'][0]['name'],'Tea')
        purchases=self.client.get(url+f'?kind=purchase&supplier_id={supplier}',headers=headers).json['data']
        self.assertEqual(len(purchases['documents']),1)
        self.assertEqual(purchases['documents'][0]['supplier_id'],supplier)
        self.assertEqual(self.client.get(url+'?kind=purchase&supplier_id=999',headers=headers).json['data']['documents'],[])
        self.assertEqual(self.client.get(url+'?kind=sale&before_document_id=2',headers=headers).json['error']['code'],'HISTORY_SNAPSHOT_REQUIRED')
        self.post(self.operation('cash_manual_in',{'session_id':cash,'amount_paise':1,'reason':'QA snapshot change'}))
        changed=self.client.get(url+f"?kind=sale&before_document_id={first['next_before_document_id']}&expected_revision={first['revision']}",headers=headers)
        self.assertEqual(changed.json['error']['code'],'HISTORY_SNAPSHOT_CHANGED')
        for query in ['kind=refund','kind=sale&supplier_id=1','kind=sale&limit=51','kind=sale&before_document_id=-1']:
            self.assertEqual(self.client.get(url+'?'+query,headers=headers).status_code,400)
        self.assertEqual(self.client.get(url+'?kind=sale').status_code,401)
        with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=202'))
        self.assertEqual(self.client.get(url+'?kind=purchase',headers=headers).status_code,403)
        self.assertEqual(self.client.get(url+'?kind=sale',headers=headers).status_code,200)
        with self.engine.begin() as db:db.execute(text('UPDATE ops_documents SET branch_id=999'))
        self.assertEqual(self.client.get(url+'?kind=sale',headers=headers).json['data']['documents'],[])

    def test_purchase_history_remains_available_beyond_combined_recent_limit(self):
        self.receive()
        for _ in range(101):
            result=self.post(self.operation('sale_upi_pending',{'lines':self.lines('1',1),'cash_session_id':None,'customer_id':None}))
            self.assertEqual(result.status_code,200,result.json)
        self.assertTrue(all(row['kind']=='sale' for row in self.state()['documents']))
        response=self.client.get('/api/v1/phase1/history?kind=purchase',headers={'Authorization':'Bearer fixture'})
        self.assertEqual(response.status_code,200,response.json)
        self.assertEqual(len(response.json['data']['documents']),1)
        self.assertEqual(response.json['data']['documents'][0]['kind'],'purchase')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),1)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),0)

    def test_branch_price_availability_is_versioned_idempotent_and_never_edits_global_product(self):
        self.receive()
        cash=self.post(self.operation('cash_open',{'opening_paise':1000})).json['data']['entity_id']
        payload={'product_id':10,'selling_price_paise':1250,'is_available':False,'expected_record_version':1}
        op=self.operation('branch_product_update',payload)
        self.assertEqual(self.post(op).status_code,200)
        self.assertTrue(self.post(op).json['data']['replayed'])
        headers={'Authorization':'Bearer fixture'}
        product=self.client.get('/api/v1/phase1/branch-products/10',headers=headers).json['data']
        self.assertEqual((product['selling_price_paise'],product['is_available'],product['record_version']),(1250,False,2))
        stale=self.post(self.operation('branch_product_update',payload))
        self.assertEqual(stale.json['error']['code'],'BRANCH_PRODUCT_VERSION_CONFLICT')
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'expected_record_version':2,'product_name':'Do not mutate global'})).status_code,400)
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'expected_record_version':2,'selling_price_paise':1.5})).status_code,400)
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'expected_record_version':2,'is_available':1})).status_code,400)
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'product_id':999})).status_code,404)
        sale={'lines':self.lines('1',1),'cash_session_id':cash,'customer_id':None}
        self.assertEqual(self.post(self.operation('sale_cash',sale)).json['error']['code'],'PRICE_CHANGED')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT product_name FROM mst_products WHERE product_id=10')).scalar(),'Tea')
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_documents')).scalar(),1)
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),1)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),0)
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'expected_record_version':2,'is_available':True})).status_code,200)
        self.assertEqual(self.post(self.operation('sale_cash',{**sale,'lines':self.lines('1',1,1250)})).status_code,200)
        with self.app.app_context():self.assertIn('branch_product',{r['entity_type'] for r in sync.pull(auth_fixture.ACTOR)['changes']})
        with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=209'))
        self.assertEqual(self.post(self.operation('branch_product_update',{**payload,'expected_record_version':3})).status_code,403)
        self.assertEqual(self.client.get('/api/v1/phase1/branch-products/10',headers=headers).status_code,200)

    def test_branch_stock_movement_history_is_reconciled_scoped_paged_and_excludes_upi(self):
        self.receive()
        cash=self.post(self.operation('cash_open',{'opening_paise':1000})).json['data']['entity_id']
        self.post(self.operation('sale_cash',{'lines':self.lines('1',1),'cash_session_id':cash,'customer_id':None}))
        self.post(self.operation('sale_upi_pending',{'lines':self.lines('1',2),'cash_session_id':None,'customer_id':None}))
        url='/api/v1/phase1/stock-movements/10'
        headers={'Authorization':'Bearer fixture'}
        first=self.client.get(url+'?limit=1',headers=headers).json['data']
        self.assertTrue(first['has_more'])
        self.assertEqual((first['on_hand_qty'],first['balance_version']),('1.000',2))
        self.assertEqual((first['movements'][0]['kind'],first['movements'][0]['quantity_change']),('sale_out','-1.000'))
        second=self.client.get(url+f"?limit=1&before_movement_id={first['next_before_movement_id']}&expected_revision={first['revision']}",headers=headers).json['data']
        self.assertFalse(second['has_more'])
        self.assertEqual(second['movements'][0]['kind'],'purchase_in')
        self.assertEqual(second['movements'][0]['quantity_change'],'2.000')
        self.assertEqual(self.client.get(url+'?before_movement_id=1',headers=headers).json['error']['code'],'STOCK_SNAPSHOT_REQUIRED')
        self.assertEqual(self.client.get(url+'?limit=51',headers=headers).status_code,400)
        self.assertEqual(self.client.get(url).status_code,401)
        self.assertEqual(self.client.get('/api/v1/phase1/stock-movements/999',headers=headers).status_code,404)
        self.post(self.operation('cash_manual_in',{'session_id':cash,'amount_paise':1,'reason':'QA revision'}))
        changed=self.client.get(url+f"?before_movement_id={first['next_before_movement_id']}&expected_revision={first['revision']}",headers=headers)
        self.assertEqual(changed.json['error']['code'],'STOCK_SNAPSHOT_CHANGED')
        with self.engine.begin() as db:db.execute(text('UPDATE inv_stock_balances SET on_hand_qty=99'))
        self.assertEqual(self.client.get(url,headers=headers).json['error']['code'],'STOCK_RECONCILIATION_REQUIRED')
        with self.engine.begin() as db:
            db.execute(text('UPDATE inv_stock_balances SET on_hand_qty=1'))
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=208'))
        self.assertEqual(self.client.get(url,headers=headers).status_code,403)

    def test_stock_conflict_receipt_lookup_is_read_only_and_original_actor_device_bound(self):
        self.receive()
        self.sequence+=1
        op={'operation_id':str(uuid4()),'local_sequence':self.sequence,'product_id':10,'quantity_change':'1','reason':'QA reviewed adjustment','expected_balance_version':1}
        headers={'Authorization':'Bearer fixture'}
        result=self.client.post('/api/v1/inventory/adjustments',json=op,headers=headers)
        self.assertEqual(result.status_code,200,result.json)
        url='/api/v1/inventory/adjustments/receipts/'+op['operation_id']
        receipt=self.client.get(url,headers=headers)
        self.assertEqual(receipt.status_code,200,receipt.json)
        self.assertEqual(receipt.json['data']['document_id'],result.json['data']['document_id'])
        self.assertTrue(receipt.json['data']['replayed'])
        absent=self.client.get('/api/v1/inventory/adjustments/receipts/'+str(uuid4()),headers=headers)
        self.assertEqual(absent.json['error']['code'],'STOCK_RECEIPT_NOT_FOUND')
        self.assertEqual(self.client.get(url).status_code,401)
        with self.engine.begin() as db:db.execute(text('UPDATE ops_sync_operations SET user_id=999 WHERE operation_id=:opid'),{'opid':op['operation_id']})
        self.assertEqual(self.client.get(url,headers=headers).json['error']['code'],'RECEIPT_NOT_ALLOWED')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),0)
