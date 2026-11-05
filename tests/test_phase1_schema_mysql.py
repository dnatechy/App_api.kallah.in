"""CI-only verification of the exact reviewed staging DDL, including FKs/CHECKs.
No hosting use. Refuses connections unless GitHub Actions + exact localhost DB.
"""
import os
import re
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from app.core.errors import ApiError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from app import create_app
from app.modules.sync import service as sync
from app.modules.phase1 import service
from app.modules.suppliers import service as suppliers
from app.modules.inventory import stock
from app.tools.check_phase1_readiness import REQUIRED, INDEXES
from test_supplier_workflow import FIELDS

class Phase1ApprovedSchemaMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = os.getenv('KALLAH_PHASE0_MYSQL_TEST_URL')
        if not raw:
            raise unittest.SkipTest('No disposable approved-schema MySQL URL')
        url = make_url(raw)
        if os.getenv('GITHUB_ACTIONS') != 'true' or url.host != '127.0.0.1' or url.database != 'kallah_phase0_ci':
            raise RuntimeError('Refusing fixture DDL outside exact disposable CI schema')
        cls.engine = create_engine(url)
        cls.addClassCleanup(cls.engine.dispose)
        source = (Path(__file__).parents[1] / 'SQL/staging/01_phase1_qa_FRESH_REVIEW_ONLY.sql').read_text(encoding='utf-8')
        tables = re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', source)
        # All identifiers are from the reviewed repository artifact, never URL/body input.
        with cls.engine.begin() as db:
            db.execute(text('SET FOREIGN_KEY_CHECKS=0'))
            for table in reversed(tables):
                db.execute(text('DROP TABLE IF EXISTS `' + table + '`'))
            db.execute(text('SET FOREIGN_KEY_CHECKS=1'))
        sql = re.sub(r'--[^\n]*', '', source)
        with cls.engine.begin() as db:
            for statement in sql.split(';'):
                if statement.strip():
                    db.execute(text(statement))
        cls.app = create_app()
        cls.app.config.update(APP_ENV='staging', TESTING=True, KALLAH_SYNC_PHASE0_ENABLED=True,
            KALLAH_PHASE1_INVENTORY_READ_ENABLED=True, KALLAH_PHASE1_STOCK_ENABLED=True,
            KALLAH_PHASE1_SUPPLIER_ENABLED=True, KALLAH_PHASE1_QA_ENABLED=True)

    def test_exact_approved_schema_full_receipt_sale_cash_and_second_device(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.engine.begin() as db:
            found = {}
            for table, column in db.execute(text('SELECT table_name,column_name FROM information_schema.columns WHERE table_schema=DATABASE()')):
                found.setdefault(table, set()).add(column)
            for table, columns in REQUIRED.items():
                self.assertLessEqual(columns, found.get(table, set()), table)
            indexes = set(db.execute(text('SELECT table_name,index_name FROM information_schema.statistics WHERE table_schema=DATABASE()')).all())
            self.assertLessEqual(INDEXES, indexes)
            db.execute(text("INSERT INTO org_tenants(branch_id,tenant_id,tenant_code,tenant_name,tenant_status,branch_code,branch_name) VALUES(11,7,'QA7','Synthetic QA','active','QA11','QA branch')"))
            db.execute(text("INSERT INTO org_plans(plan_id,plan_code,plan_name,device_limit) VALUES(2,'diamond','QA Diamond',2)"))
            db.execute(text("INSERT INTO org_users(user_id,tenant_id,email,password_hash) VALUES(31,7,'qa@example.com','fixture-not-used-for-login')"))
            db.execute(text("INSERT INTO org_user_branches(user_id,tenant_id,branch_id,role_code,access_from) VALUES(31,7,11,'owner','2020-01-01')"))
            db.execute(text("INSERT INTO org_licenses(license_id,tenant_id,branch_id,plan_id,activation_key_digest,status) VALUES(1,7,11,2,:digest,'active')"), {'digest': b'L'*32})
            for did in [101,102]:
                db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,install_key_digest,platform,activation_claimed_at) VALUES(:did,7,11,1,:digest,'android',:now)"), {'did':did,'digest':bytes([did])*32,'now':now})
                db.execute(text("INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,current_refresh_hash,created_at,refresh_expires_at,session_expires_at) VALUES(:sid,7,11,31,:did,:digest,:now,:end,:end)"), {'sid':str(UUID(int=did)),'did':did,'digest':bytes([did])*32,'now':now,'end':now+timedelta(days=1)})
            features = ['supplier.view','supplier.manage','purchase.view','purchase.create','purchase.approve','sales.view','sales.create','cash.view','cash.manage','inventory.view','inventory.manage']
            for i, feature in enumerate(features, 1):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,feature_name,feature_group) VALUES(:i,:feature,:feature,'qa')"), {'i':i,'feature':feature})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(2,:i,1)'), {'i':i})
            db.execute(text("INSERT INTO mst_categories(category_id,category_code,category_name) VALUES(1,'QA','QA')"))
            db.execute(text("INSERT INTO mst_units(unit_id,unit_code,unit_name,unit_symbol,quantity_decimals) VALUES(1,'KG','Kilogram','kg',3)"))
            db.execute(text("INSERT INTO mst_products(product_id,product_code,product_name,product_type,category_id,unit_id,track_stock) VALUES(10,'QA10','QA product','goods',1,1,1)"))
            db.execute(text("INSERT INTO mst_branch_products(tenant_id,branch_id,product_id,selling_price,is_available) VALUES(7,11,10,'12.00',1)"))
            db.execute(text('INSERT INTO inv_stock_balances(tenant_id,branch_id,product_id) VALUES(7,11,10)'))
        actor = {'tenant_id':7,'branch_id':11,'device_id':101,'user_id':31,'role_code':'owner','session_id':str(UUID(int=101))}
        other = {**actor,'device_id':102,'session_id':str(UUID(int=102))}
        seq = 1
        def post(kind, payload):
            nonlocal seq
            seq += 1
            op = {'operation_id':str(uuid4()),'local_sequence':seq,'actor_user_id':31,'kind':kind,'payload':payload}
            result = service.post(actor, op)
            self.assertTrue(service.post(actor,op)['replayed'])
            return result
        def lines(quantity, version):
            return [{'product_id':10,'quantity':quantity,'unit_price_paise':1200,'expected_balance_version':version}]
        with patch.object(sync, 'get_engine', return_value=self.engine), self.app.app_context():
            vendor = suppliers.post(actor, {'operation_id':str(uuid4()),'local_sequence':1,'actor_user_id':31,'action':'create','client_record_id':str(uuid4()),'supplier_id':None,'expected_version':0,'fields':FIELDS})
            post('purchase_receipt', {'supplier_id':vendor['supplier_id'],'invoice':'QA001','lines':lines('2',0)})
            cash = post('cash_open', {'opening_paise':10000})['entity_id']
            post('sale_cash', {'cash_session_id':cash,'customer_id':None,'lines':lines('1',1)})
            post('sale_upi_pending', {'cash_session_id':None,'customer_id':None,'lines':lines('1',2)})
            post('cash_manual_in', {'session_id':cash,'amount_paise':500,'reason':'QA cash IN'})
            post('cash_manual_out', {'session_id':cash,'amount_paise':200,'reason':'QA cash OUT'})
            post('cash_close', {'session_id':cash,'counted_paise':11400})
            self.assertEqual(stock.read_stock(other,10)['on_hand_qty'],'1.000')
            state = service.read_state(other)
            self.assertEqual(state['cash_sessions'][0]['expected_paise'],11500)
            self.assertEqual(state['cash_sessions'][0]['variance_paise'],-100)
            ledger = service.cash_ledger(other,cash,limit=2)
            self.assertTrue(ledger['has_more'])
            self.assertEqual(ledger['entries'][0]['document_id'],state['documents'][1]['document_id'])
            self.assertEqual(ledger['entries'][0]['amount_paise'],1200)
            final = service.cash_ledger(other,cash,after_entry_id=ledger['next_after_entry_id'],limit=2,snapshot=ledger['snapshot'])
            self.assertFalse(final['has_more'])
            self.assertEqual(final['entries'][0]['kind'],'manual_out')
            self.assertEqual(final['session']['expected_paise'],11500)
            history=service.document_history(other,'sale',limit=1)
            self.assertTrue(history['has_more'])
            self.assertEqual(history['documents'][0]['payments'][0]['status'],'pending')
            older=service.document_history(other,'sale',limit=1,before_document_id=history['next_before_document_id'],expected_revision=history['revision'])
            self.assertFalse(older['has_more'])
            self.assertEqual(older['documents'][0]['status'],'posted')
            purchases=service.document_history(other,'purchase',supplier_id=vendor['supplier_id'])
            self.assertEqual(len(purchases['documents']),1)
            self.assertEqual(purchases['documents'][0]['total_paise'],2400)


            self.assertIn('phase1_document', {c['entity_type'] for c in sync.pull(other)['changes']})
            post('branch_product_update',{'product_id':10,'selling_price_paise':1300,'is_available':False,'expected_record_version':1})
            product=service.branch_product_detail(other,10)
            self.assertEqual((product['selling_price_paise'],product['record_version'],product['is_available']),(1300,2,False))
            self.assertIn('branch_product',{c['entity_type'] for c in sync.pull(other)['changes']})
            movements=service.stock_movements(other,10,limit=1)
            self.assertTrue(movements['has_more'])
            self.assertEqual(movements['movements'][0]['quantity_change'],'-1.000')
            earlier=service.stock_movements(other,10,limit=1,before_movement_id=movements['next_before_movement_id'],expected_revision=movements['revision'])
            self.assertFalse(earlier['has_more'])
            self.assertEqual(earlier['movements'][0]['quantity_change'],'2.000')
            self.assertEqual(earlier['on_hand_qty'],'1.000')


        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),3)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_expenses')).scalar(),0)
            self.assertEqual(db.execute(text("SELECT count(*) FROM fin_payments WHERE direction='out'")).scalar(),0)

        def supplier_op(sequence, code, *, existing=None, name='Synthetic QA race'):
            return {'operation_id':str(uuid4()),'local_sequence':sequence,'actor_user_id':31,
                'action':'update' if existing else 'create','client_record_id':existing['client_record_id'] if existing else str(uuid4()),
                'supplier_id':existing['supplier_id'] if existing else None,'expected_version':existing['record_version'] if existing else 0,
                'fields':{**FIELDS,'supplier_code':code,'supplier_name':name}}
        def race(actors, operations):
            barrier=threading.Barrier(2)
            def send(index):
                with self.app.app_context():
                    barrier.wait(timeout=15)
                    try:return suppliers.post(actors[index],operations[index])
                    except ApiError as error:return error.code
            with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(send,[0,1]))
        with patch.object(sync,'get_engine',return_value=self.engine),self.app.app_context():
            identical=supplier_op(100,'QA-RACE-RETRY')
            result=race([actor,actor],[identical,identical])
            self.assertEqual(sorted(r['replayed'] for r in result),[False,True])
            result=race([actor,other],[supplier_op(101,'QA-RACE-CODE'),supplier_op(1,'QA-RACE-CODE')])
            self.assertEqual(sum(isinstance(r,dict) for r in result),1)
            self.assertIn('SUPPLIER_IDENTITY_CONFLICT',result)
            original=suppliers.detail(actor,vendor['supplier_id'])['supplier']
            result=race([actor,other],[supplier_op(102,original['supplier_code'],existing=original,name='QA first editor'),supplier_op(2,original['supplier_code'],existing=original,name='QA second editor')])
            self.assertEqual(sum(isinstance(r,dict) for r in result),1)
            self.assertIn('SUPPLIER_VERSION_CONFLICT',result)
            self.assertEqual(suppliers.detail(actor,vendor['supplier_id'])['supplier']['record_version'],2)
        with self.engine.connect() as db:
            for code in ['QA-RACE-RETRY','QA-RACE-CODE']:
                self.assertEqual(db.execute(text('SELECT count(*) FROM mst_suppliers WHERE tenant_id=7 AND supplier_code=:code'),{'code':code}).scalar(),1)
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
