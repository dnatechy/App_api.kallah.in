"""Real MariaDB/MySQL Purchase reads over the reviewed schema and real sessions.

Opt-in, NEW disposable loopback schema only. Never imports a tenant dump, drops
tables, overwrites an existing fixture, or uses production credentials. Create
one qa_disposable_marker row before running, with a random per-run ownership
token supplied in KALLAH_PURCHASE_MYSQL_MARKER. No GITHUB_ACTIONS impersonation.
"""
import os
from pathlib import Path
import re
import secrets
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import create_app
from app.modules.auth import service as auth
from app.modules.devices import service as devices
from app.modules.sync import service as sync
from app.tools.prepare_phase1_qa import build_fixture


class PurchaseMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw, marker = os.getenv('KALLAH_PURCHASE_MYSQL_URL'), os.getenv('KALLAH_PURCHASE_MYSQL_MARKER', '')
        if not raw:
            raise unittest.SkipTest('No newly owned disposable Purchase MySQL schema')
        url = make_url(raw)
        if (url.drivername != 'mysql+pymysql' or url.host != '127.0.0.1'
                or not url.port or (url.port == 3306 and os.getenv('GITHUB_ACTIONS') != 'true')
                or not re.fullmatch(r'purchase_read_[a-f0-9]{8}_kallah_qa', url.database or '')
                or not re.fullmatch(r'[a-f0-9]{64}', marker)):
            raise RuntimeError('Refusing Purchase fixtures outside a new, owned loopback test schema')
        cls.engine = create_engine(url)
        cls.addClassCleanup(cls.engine.dispose)
        with cls.engine.begin() as db:
            tables = set(db.execute(text('SHOW TABLES')).scalars())
            if tables != {'qa_disposable_marker'}:
                raise RuntimeError('Refusing to overwrite an existing or nonempty fixture schema')
            stored = db.execute(text('SELECT ownership_token FROM qa_disposable_marker')).scalars().all()
            if len(stored) != 1 or not secrets.compare_digest(stored[0], marker):
                raise RuntimeError('Disposable schema ownership marker mismatch')
            source = (Path(__file__).parents[1] / 'SQL/staging/01_phase1_qa_FRESH_REVIEW_ONLY.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', source).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        now = datetime.now(timezone.utc)
        seed, credentials = build_fixture(url.database, now + timedelta(days=2), now=now - timedelta(seconds=5))
        with cls.engine.begin() as db:
            for statement in re.sub(r'--[^\n]*', '', seed).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        environment = patch.dict(os.environ, {
            'KALLAH_DEVICE_TEST_ENABLED': 'true',
            'APP_SECRET_KEY': secrets.token_hex(32), 'KALLAH_SQLITE_KEK_HEX': secrets.token_hex(32),
            'KALLAH_LEASE_PRIVATE_KEY_HEX': secrets.token_hex(32)})
        environment.start()
        cls.addClassCleanup(environment.stop)
        for module in (auth, devices, sync):
            binding = patch.object(module, 'get_engine', return_value=cls.engine)
            binding.start()
            cls.addClassCleanup(binding.stop)
        cls.app = create_app({'TESTING': True, 'APP_ENV': 'production',
            'KALLAH_PHASE1_QA_ENABLED': False, 'KALLAH_PHASE01_PILOT_ENABLED': False,
            'KALLAH_PHASE1_SUPPLIER_ENABLED': False, 'KALLAH_SYNC_PHASE0_ENABLED': False})
        cls.client = cls.app.test_client()
        registration = credentials['devices'][0]
        response = cls.client.post('/api/v1/devices/activate', json={
            'email': credentials['email'], 'password': credentials['password'],
            'activation_key': credentials['activation_key'], 'installation_key': registration['installation_key'],
            'platform': 'android', 'installation_instance_id': str(uuid4()), 'activation_request_id': str(uuid4())})
        if response.status_code != 200:
            raise RuntimeError('Disposable real activation failed: HTTP ' + str(response.status_code))
        cls.headers = {'Authorization': 'Bearer ' + response.json['data']['access_token']}
        with cls.engine.begin() as db:
            db.execute(text("""INSERT INTO mst_suppliers(supplier_id,tenant_id,supplier_code,supplier_name,status)
                VALUES(2002,7,'FIXTURE','Synthetic Depot','deleted')"""))
            db.execute(text("""INSERT INTO org_tenants(branch_id,tenant_id,tenant_code,tenant_name,tenant_status,
                branch_code,branch_name) VALUES(12,7,'QA7','Synthetic QA','active','OTHER','Other branch'),
                (13,8,'QA8','Other tenant','active','PRIVATE','Other tenant branch')"""))
            for doc, tid, bid, kind in ((1,7,11,'purchase'),(2,7,11,'purchase'),(3,7,12,'purchase'),
                                      (4,8,13,'purchase'),(5,7,11,'sale')):
                db.execute(text("""INSERT INTO ops_documents(document_id,tenant_id,branch_id,doc_type,doc_number,
                    request_key,doc_status,supplier_id,created_by_user_id,subtotal_amount,item_discount_amount,
                    bill_discount_amount,tax_amount,grand_total_amount,document_at,posted_at)
                    VALUES(:doc,:tid,:bid,:kind,:number,:number,'posted',:supplier,:creator,
                    1700,50,50,25,1625,'2026-11-01 08:30:00','2026-11-01 08:30:00')"""),
                    dict(doc=doc,tid=tid,bid=bid,kind=kind,number='SYNTHETIC-'+str(doc),
                         supplier=2002 if tid == 7 else None,creator=31 if tid == 7 else None))
            for line, qty, cost, discount, tax in ((1,1,500,0,0),(2,2,500,0,0),(3,1,200,50,25)):
                db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,
                    product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,
                    line_discount_amount,line_tax_amount,line_total)
                    VALUES(2,7,11,:line,10,'Synthetic product','kg',:qty,:cost,:subtotal,:discount,:tax,:total)"""),
                    dict(line=line,qty=qty,cost=cost,subtotal=qty*cost,discount=discount,tax=tax,total=qty*cost-discount+tax))
            db.execute(text("""INSERT INTO fin_payments(document_id,tenant_id,branch_id,payment_request_key,
                direction,payment_method,payment_status,amount) VALUES(2,7,11,'SYNTHETIC-PENDING','out','upi','pending',100)"""))

    def setUp(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='owner',status='active'"))
            db.execute(text("UPDATE org_plans SET plan_code='diamond' WHERE plan_id=2"))
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=1"))
            db.execute(text('DELETE FROM org_tenant_role_permissions'))

    def get(self, suffix=''):
        return self.client.get('/api/v1/purchases'+suffix,headers=self.headers)

    def test_real_session_exact_schema_invoice_and_pending_payment(self):
        response = self.get('/2')
        self.assertEqual(response.status_code,200,response.json)
        doc = response.json['data']['document']
        self.assertEqual((doc['supplier_name'],doc['grand_total_paise'],len(doc['lines'])),('Synthetic Depot',162500,3))
        self.assertEqual(doc['lines'][1]['quantity'],'2.000')
        self.assertEqual(doc['lines'][2]['line_tax_amount_paise'],2500)
        self.assertEqual(doc['payments'][0]['status'],'pending')
        self.assertIsNone(doc['payments'][0]['confirmed_at'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),0)
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_operations')).scalar(),0)

    def test_all_four_plans_use_explicit_grants_not_names(self):
        for plan in ('mini','silver','gold','diamond'):
            with self.subTest(plan=plan), self.engine.begin() as db:
                db.execute(text('UPDATE org_plans SET plan_code=:plan WHERE plan_id=2'),{'plan':plan})
            self.assertEqual(self.get().status_code,200)
            with self.engine.begin() as db:
                db.execute(text("""UPDATE org_plan_entitlements e JOIN org_features f USING(feature_id)
                    SET e.is_enabled=0 WHERE f.feature_code='purchase.view'"""))
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))

    def test_scope_filters_pagination_and_http_mutation_denial(self):
        self.assertEqual([r['document_id'] for r in self.get().json['data']['documents']],[2,1])
        self.assertEqual(self.get('?limit=1').json['data']['next_before_document_id'],2)
        self.assertEqual(self.get('?before_document_id=2').json['data']['documents'][0]['document_id'],1)
        self.assertEqual(len(self.get('?search=Depot&supplier_id=2002&status=posted').json['data']['documents']),2)
        self.assertEqual(self.get('?search=%25').json['data']['documents'],[])
        for doc in (3,4,5,999):
            self.assertEqual(self.get('/'+str(doc)).status_code,404)
        self.assertEqual(self.get('?tenant_id=8').status_code,400)
        self.assertEqual(self.client.post('/api/v1/purchases/2',headers=self.headers,json={}).status_code,405)
        # Existing QA posting gate stays closed, even with normal read rights.
        self.assertNotEqual(self.client.get('/api/v1/phase1/state',headers=self.headers).status_code,200)

    def test_current_staff_assignment_and_branch_specific_grants(self):
        for role in ('manager','senior_employee','employee'):
            with self.engine.begin() as db:
                db.execute(text('DELETE FROM org_tenant_role_permissions'))
                db.execute(text('UPDATE org_user_branches SET role_code=:role'),{'role':role})
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:
                db.execute(text("""INSERT INTO org_tenant_role_permissions(tenant_id,branch_id,user_id,role_code,feature_id,is_allowed)
                    SELECT 7,0,0,:role,feature_id,1 FROM org_features WHERE feature_code='purchase.view'"""),{'role':role})
            self.assertEqual(self.get().status_code,200)
            with self.engine.begin() as db:
                db.execute(text("""INSERT INTO org_tenant_role_permissions(tenant_id,branch_id,user_id,role_code,feature_id,is_allowed)
                    SELECT 7,11,0,:role,feature_id,0 FROM org_features WHERE feature_code='purchase.view'"""),{'role':role})
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:
                db.execute(text("""INSERT INTO org_tenant_role_permissions(tenant_id,branch_id,user_id,role_code,feature_id,is_allowed)
                    SELECT 7,11,31,:role,feature_id,1 FROM org_features WHERE feature_code='purchase.view'"""),{'role':role})
            self.assertEqual(self.get().status_code,200)


if __name__ == '__main__':
    unittest.main()
