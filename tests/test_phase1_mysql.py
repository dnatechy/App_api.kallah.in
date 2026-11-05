"""CI-only disposable MySQL business loop, retries and concurrent devices.

Destructive fixture setup is refused outside GitHub Actions, localhost and the
EXACT ephemeral schema. Never use this against staging or production data.
"""
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4,UUID
from sqlalchemy import text,inspect
from sqlalchemy.engine import make_url
from app.modules.phase1 import service
from app.modules.suppliers import service as suppliers
from app.modules.inventory import stock
from app.modules.sync import service as sync
from app.core.errors import ApiError
import test_stock_mysql as fixture
import test_phase0_mysql as sync_fixture
import test_supplier_workflow as auth_fixture
import test_supplier_repository as supplier_fixture
import test_phase1_workflow as finance_fixture

class Phase1MysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw=os.getenv('KALLAH_PHASE0_MYSQL_TEST_URL')
        if not raw:raise unittest.SkipTest('No disposable Phase1 MySQL URL')
        url=make_url(raw)
        if os.getenv('GITHUB_ACTIONS')!='true' or url.host!='127.0.0.1' or url.database!='kallah_phase0_ci':
            raise RuntimeError('Refusing destructive QA fixtures outside exact disposable CI schema')
        fixture.StockMysqlTests.setUpClass()
        cls.engine,cls.app=fixture.StockMysqlTests.engine,fixture.StockMysqlTests.app
        cls.app.config.update(KALLAH_PHASE1_QA_ENABLED=True,KALLAH_PHASE1_SUPPLIER_ENABLED=True)
        with cls.engine.begin() as db:
            for name in ['fin_cash_entries','fin_payments','fin_cash_sessions','inv_stock_movements','inv_stock_balances','ops_document_items','ops_documents','mst_customers','mst_suppliers','org_auth_sessions','org_user_branches','org_users','org_plan_entitlements','org_features']:
                db.execute(text('DROP TABLE IF EXISTS '+name))
            for ddl in finance_fixture.DDL:
                db.execute(text(ddl.replace('INTEGER PRIMARY KEY AUTOINCREMENT','BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY')+' ENGINE=InnoDB'))
            for ddl in auth_fixture.AUTH_DDL:db.execute(text(ddl+' ENGINE=InnoDB'))
            db.execute(text(supplier_fixture.SCHEMA.replace('supplier_id BIGINT PRIMARY KEY','supplier_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY')+' ENGINE=InnoDB'))
            db.execute(text('CREATE UNIQUE INDEX supplier_code_uq ON mst_suppliers(tenant_id,supplier_code)'))
            db.execute(text('CREATE UNIQUE INDEX supplier_client_uq ON mst_suppliers(tenant_id,client_record_id)'))
            additions={'org_plans':{'status':"VARCHAR(16) DEFAULT 'active'"},'org_licenses':{'valid_from':'DATETIME','valid_until':'DATETIME'},'org_devices':{'status':"VARCHAR(16) DEFAULT 'active'",'revoked_at':'DATETIME','activation_claimed_at':'DATETIME'}}
            for table,columns in additions.items():
                existing={c['name'] for c in inspect(db).get_columns(table)}
                for name,definition in columns.items():
                    if name not in existing:db.execute(text('ALTER TABLE '+table+' ADD COLUMN '+name+' '+definition))
    @classmethod
    def tearDownClass(cls):cls.engine.dispose()
    def setUp(self):
        self.base=sync_fixture.Phase0MysqlConcurrencyTests();self.base.setUp()
        with self.engine.begin() as db:
            for table in ['fin_cash_entries','fin_payments','fin_cash_sessions','inv_stock_movements','inv_stock_balances','ops_document_items','ops_documents','mst_customers','mst_suppliers','org_auth_sessions','org_user_branches','org_users','org_plan_entitlements','org_features','org_devices','org_licenses','org_plans','mst_branch_products','mst_products','mst_units','mst_categories']:
                db.execute(text('DELETE FROM '+table))
            db.execute(text("INSERT INTO org_plans(plan_id,plan_code,status) VALUES(2,'diamond','active')"))
            db.execute(text("INSERT INTO org_licenses(license_id,tenant_id,branch_id,plan_id,status) VALUES(1,7,11,2,'active')"))
            db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,status,activation_claimed_at) VALUES(101,7,11,1,'active','2020-01-01'),(102,7,11,1,'active','2020-01-01')"))
            db.execute(text("INSERT INTO org_users VALUES(31,7,'qa@example.com','active')"))
            db.execute(text("INSERT INTO org_user_branches VALUES(31,7,11,'owner','active','2020-01-01',NULL)"))
            for did in [101,102]:
                db.execute(text("INSERT INTO org_auth_sessions VALUES(:sid,31,:did,7,11,'2026-01-01','2099-01-01','2099-01-01',NULL)"),{'sid':str(UUID(int=did)),'did':did})
            for i,feature in enumerate(['supplier.view','supplier.manage']+finance_fixture.FEATURES,100):
                db.execute(text("INSERT INTO org_features VALUES(:i,:feature,'active',0)"),{'i':i,'feature':feature})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:i,1)'),{'i':i})
            db.execute(text("INSERT INTO mst_categories VALUES(1,'QA','active')"))
            db.execute(text("INSERT INTO mst_units VALUES(1,'kg',3,'active')"))
            db.execute(text("INSERT INTO mst_products VALUES(10,'QA10','QA product','goods',1,'123',1,1,'active')"))
            db.execute(text("INSERT INTO mst_branch_products VALUES(7,11,10,'12.00',1,0,1)"))
            db.execute(text('INSERT INTO inv_stock_balances VALUES(7,11,10,0,0)'))
        self.seq=0
    def tearDown(self):self.base.tearDown()
    def actor(self,did=101):return {'tenant_id':7,'branch_id':11,'device_id':did,'user_id':31,'role_code':'owner','session_id':str(UUID(int=did))}
    def op(self,kind,payload):
        self.seq+=1
        return {'operation_id':str(uuid4()),'local_sequence':self.seq,'actor_user_id':31,'kind':kind,'payload':payload}
    def prepare(self):
        with self.app.app_context():
            result=suppliers.post(self.actor(),{'operation_id':str(uuid4()),'local_sequence':1,'actor_user_id':31,'action':'create','client_record_id':str(uuid4()),'supplier_id':None,'expected_version':0,'fields':auth_fixture.FIELDS})
            self.seq=1
            purchase=self.op('purchase_receipt',{'supplier_id':result['supplier_id'],'invoice':'QA001','lines':[{'product_id':10,'quantity':'2','unit_price_paise':1200,'expected_balance_version':0}]})
            service.post(self.actor(),purchase)
            cash=service.post(self.actor(),self.op('cash_open',{'opening_paise':10000}))['entity_id']
            return cash
    def sale(self,cash,qty='1',version=1):return self.op('sale_cash',{'cash_session_id':cash,'customer_id':None,'lines':[{'product_id':10,'quantity':qty,'unit_price_paise':1200,'expected_balance_version':version}]})
    def test_mysql_complete_qa_loop_and_second_device_reconciliation(self):
        cash=self.prepare()
        with self.app.app_context():
            sale=self.sale(cash);service.post(self.actor(),sale)
            self.assertTrue(service.post(self.actor(),sale)['replayed'])
            service.post(self.actor(),self.op('sale_upi_pending',{'cash_session_id':None,'customer_id':None,'lines':[{'product_id':10,'quantity':'1','unit_price_paise':1200,'expected_balance_version':2}]}))
            service.post(self.actor(),self.op('cash_close',{'session_id':cash,'counted_paise':11100}))
            state=service.read_state(self.actor(102))
            self.assertEqual(state['cash_sessions'][0]['expected_paise'],11200)
            self.assertEqual(state['cash_sessions'][0]['variance_paise'],-100)
            self.assertEqual(stock.read_stock(self.actor(102),10)['on_hand_qty'],'1.000')
            changes=sync.pull(self.actor(102))['changes']
            self.assertIn('supplier',{c['entity_type'] for c in changes})
            self.assertIn('phase1_document',{c['entity_type'] for c in changes})
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),1)
            self.assertEqual(db.execute(text("SELECT count(*) FROM fin_payments WHERE direction='out'")).scalar(),0)
    def parallel(self,operations):
        barrier=threading.Barrier(2)
        def send(index):
            with self.app.app_context():
                barrier.wait(timeout=10)
                try:return service.post(self.actor(101+index if operations[0]!=operations[1] else 101),operations[index])
                except ApiError as error:return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(send,[0,1]))
    def test_mysql_parallel_duplicate_cash_sale_posts_once(self):
        cash=self.prepare();op=self.sale(cash)
        results=self.parallel([op,op])
        self.assertEqual(sorted(r['replayed'] for r in results),[False,True])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),1)
    def test_mysql_two_devices_cannot_oversell_same_version(self):
        cash=self.prepare();first=self.sale(cash,qty='2');second={**self.sale(cash,qty='2'),'local_sequence':1}
        results=self.parallel([first,second])
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertIn('STOCK_VERSION_CONFLICT',results)
        with self.app.app_context():self.assertEqual(stock.read_stock(self.actor(),10)['on_hand_qty'],'0.000')

    def test_mysql_two_devices_cannot_overwrite_same_branch_price_version(self):
        self.prepare()
        payload={'product_id':10,'selling_price_paise':1250,'is_available':True,'expected_record_version':1}
        first=self.op('branch_product_update',payload)
        second={**self.op('branch_product_update',{**payload,'selling_price_paise':1260}),'local_sequence':1}
        results=self.parallel([first,second])
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertIn('BRANCH_PRODUCT_VERSION_CONFLICT',results)
        with self.app.app_context():
            product=service.branch_product_detail(self.actor(102),10)
            self.assertEqual(product['record_version'],2)
            self.assertIn(product['selling_price_paise'],[1250,1260])
            self.assertEqual(stock.read_stock(self.actor(),10)['on_hand_qty'],'2.000')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT product_name FROM mst_products WHERE product_id=10')).scalar(),'QA product')
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),0)
