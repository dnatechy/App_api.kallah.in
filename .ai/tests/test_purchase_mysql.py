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
from maintenance.prepare_phase1_qa import build_fixture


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
            source = (Path(__file__).parents[2] / '.ai/database/staging/01_phase1_qa_FRESH_REVIEW_ONLY.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', source).split(';'):
                if statement.strip():
                    db.execute(text(statement))
            replacement = (Path(__file__).parents[2] / '.ai/database/migrations/20261117_device_replacement.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', replacement).split(';'):
                if statement.strip():
                    db.execute(text(statement))
            # Extend only this newly owned test schema, never historical DDL.
            policy = (Path(__file__).parent / 'fixtures/business_policy.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', policy).split(';'):
                if statement.strip():
                    db.execute(text(statement))
            assets = (Path(__file__).parent / 'fixtures/assets.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', assets).split(';'):
                if statement.strip():
                    db.execute(text(statement))
            staff = (Path(__file__).parent / 'fixtures/staff.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', staff).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        now = datetime.now(timezone.utc)
        with cls.engine.begin() as db:
            preferences = (Path(__file__).parent / 'fixtures/branch_preferences.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', preferences).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        seed, credentials = build_fixture(url.database, now + timedelta(days=2), now=now - timedelta(seconds=5))
        cls.fixture_credentials = credentials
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
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
            db.execute(text('DELETE FROM org_branch_module_overrides'))
            db.execute(text('UPDATE org_features SET min_plan_level=1'))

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

    def test_module_off_blocks_all_purchase_reads_and_restore_preserves_grants(self):
        original = self.client.get('/api/v1/business/capabilities', headers=self.headers)
        self.assertEqual(original.status_code, 200, original.json)
        first_revision = original.json['data']['policy_revision']
        self.assertEqual(self.get('/2').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO org_branch_module_overrides(
                tenant_id,branch_id,module_code,is_enabled)
                VALUES(7,11,'purchase',0)"""))
        self.assertEqual(self.get('/2').status_code, 403)
        snapshot = self.client.get('/api/v1/business/capabilities', headers=self.headers)
        self.assertEqual(snapshot.status_code, 200, snapshot.json)
        entry = next(f for f in snapshot.json['data']['features']
                     if f['feature_code'] == 'purchase.view')
        self.assertEqual((entry['allowed'], entry['reason_code']),
                         (False, 'MODULE_DISABLED'))
        self.assertNotEqual(first_revision, snapshot.json['data']['policy_revision'])
        with self.engine.begin() as db:
            db.execute(text("""UPDATE org_branch_module_overrides
                SET is_enabled=1 WHERE branch_id=11 AND module_code='purchase'"""))
        self.assertEqual(self.get('/2').status_code, 200)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("""SELECT is_enabled
                FROM org_plan_entitlements WHERE plan_id=2 AND
                feature_id=(SELECT feature_id FROM org_features
                    WHERE feature_code='purchase.view')""")).scalar_one(), 1)

    def test_branch_owner_tier_and_visibility_snapshot(self):
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO org_branch_feature_overrides(tenant_id,branch_id,feature_id,is_enabled)
                SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='purchase.view'"""))
        self.assertEqual(self.get('/2').status_code, 403)
        snapshot = self.client.get('/api/v1/business/capabilities', headers=self.headers)
        self.assertEqual(snapshot.status_code, 200, snapshot.json)
        entry = next(f for f in snapshot.json['data']['features'] if f['feature_code'] == 'purchase.view')
        self.assertEqual((entry['allowed'], entry['reason_code']), (False, 'BRANCH_DISABLED'))
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_branch_feature_overrides SET is_enabled=1'))
            db.execute(text("UPDATE org_plans SET plan_code='mini' WHERE plan_id=2"))
            db.execute(text("UPDATE org_features SET min_plan_level=4 WHERE feature_code='purchase.view'"))
        self.assertEqual(self.get('/2').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plans SET plan_code='diamond' WHERE plan_id=2"))
        self.assertEqual(self.get('/2').status_code, 200)

    def test_supplier_normal_crud_independent_actions_and_tenant_branch_tombstones(self):
        from app.modules.suppliers.service import FIELDS
        feature = 60001
        with self.engine.begin() as db:
            for code in ('supplier.create', 'supplier.update', 'supplier.archive'):
                db.execute(text("""INSERT INTO org_features(feature_id,feature_code,feature_name,feature_group,min_plan_level)
                    VALUES(:fid,:code,:code,'Supplier',1)"""), {'fid': feature, 'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(2,:fid,1)'), {'fid': feature})
                feature += 1
            db.execute(text("""INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled)
                SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code='supplier.view'
                AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)"""))
        fields = {key: None for key in FIELDS}
        fields.update(supplier_code='NORMAL-SYNTHETIC', supplier_name='Synthetic normal supplier', status='active')
        operation = dict(operation_id=str(uuid4()), local_sequence=1, actor_user_id=31,
            action='create', client_record_id=str(uuid4()), supplier_id=None, expected_version=0, fields=fields)
        def post(body):
            return self.client.post('/api/v1/supplier-directory/operations', json=body, headers=self.headers)
        created = post(operation)
        self.assertEqual(created.status_code, 200, created.json)
        sid = created.json['data']['supplier_id']
        self.assertTrue(post(operation).json['data']['replayed'])
        archive = {**operation, 'operation_id': str(uuid4()), 'local_sequence': 2,
                   'action': 'delete', 'supplier_id': sid, 'expected_version': 1}
        self.assertEqual(post(archive).status_code, 200)
        receipt = self.client.get('/api/v1/supplier-directory/receipts/' + archive['operation_id'], headers=self.headers)
        self.assertEqual(receipt.status_code, 200, receipt.json)
        self.assertEqual(receipt.json['data']['projection']['supplier']['status'], 'deleted')
        self.assertEqual(self.client.get('/api/v1/supplier-directory/' + str(sid), headers=self.headers).status_code, 404)
        with self.engine.connect() as db:
            rows = db.execute(text("SELECT branch_id,change_kind FROM ops_sync_changes WHERE origin_operation_id=:opid ORDER BY branch_id"),
                              {'opid': archive['operation_id']}).all()
            self.assertEqual([tuple(row) for row in rows], [(11, 'tombstone'), (12, 'tombstone')])
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(), 0)

    def test_z_normal_purchase_draft_edit_full_receive_with_real_mysql_locks(self):
        with self.engine.begin() as db:
            for code in ('purchase.view', 'purchase.create', 'purchase.draft_edit', 'purchase.draft_cancel',
                         'purchase.receive_post', 'supplier.view', 'inventory.view'):
                db.execute(text("""INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level)
                    SELECT :code,:code,'Purchase',1 WHERE NOT EXISTS(
                    SELECT 1 FROM org_features WHERE feature_code=:code)"""), {'code': code})
                db.execute(text("""INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled)
                    SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(
                    SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)"""), {'code': code})
            db.execute(text("""INSERT INTO mst_suppliers(supplier_id,tenant_id,supplier_code,supplier_name,status)
                VALUES(2100,7,'NORMAL-PO','Synthetic normal purchase supplier','active')"""))
            if not db.execute(text('SELECT product_id FROM inv_stock_balances WHERE tenant_id=7 AND branch_id=11 AND product_id=10')).first():
                db.execute(text('INSERT INTO inv_stock_balances(tenant_id,branch_id,product_id,on_hand_qty,balance_version) VALUES(7,11,10,0,0)'))
        sequence = 100
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plans SET plan_code=:plan WHERE plan_id=2'), {'plan': plan})
            def post(body):
                return self.client.post('/api/v1/purchases/operations', json=body, headers=self.headers)
            create = dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31,
                action='draft_create', client_document_id=str(uuid4()), document_id=None, expected_version=0,
                payload={'supplier_id': 2100, 'invoice': 'NORMAL-' + plan,
                         'lines': [{'product_id': 10, 'quantity': '2', 'unit_price_paise': 1250}]})
            sequence += 1
            created = post(create)
            self.assertEqual(created.status_code, 200, created.json)
            doc = created.json['data']['document_id']
            edit = {**create, 'operation_id': str(uuid4()), 'local_sequence': sequence,
                    'action': 'draft_edit', 'document_id': doc, 'expected_version': 1,
                    'payload': {**create['payload'], 'lines': [{'product_id': 10, 'quantity': '3', 'unit_price_paise': 1250}]}}
            sequence += 1
            self.assertEqual(post(edit).status_code, 200)
            with self.engine.connect() as db:
                before, version = db.execute(text('SELECT on_hand_qty,balance_version FROM inv_stock_balances WHERE tenant_id=7 AND branch_id=11 AND product_id=10')).first()
                movements = db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar()
            receive = {**create, 'operation_id': str(uuid4()), 'local_sequence': sequence,
                       'action': 'receive_full', 'document_id': doc, 'expected_version': 2,
                       'payload': {'stock_versions': [{'product_id': 10, 'balance_version': int(version)}]}}
            sequence += 1
            response = post(receive)
            self.assertEqual(response.status_code, 200, response.json)
            self.assertTrue(post(receive).json['data']['replayed'])
            with self.engine.connect() as db:
                after = db.execute(text('SELECT on_hand_qty FROM inv_stock_balances WHERE tenant_id=7 AND branch_id=11 AND product_id=10')).scalar()
                self.assertEqual(after - before, 3)
                self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(), movements + 1)
            detail = self.get('/' + str(doc)).json['data']['document']
            self.assertEqual((detail['doc_status'], detail['grand_total_paise'], detail['record_version']), ('posted', 3750, 3))


    def test_zz_normal_cash_sales_pending_upi_receipts_and_concurrent_stock(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.modules.business_counter.service import FEATURES
        with self.engine.begin() as db:
            for code in set(f for values in FEATURES.values() for f in values) | {'cash.view', 'cash.ledger', 'sales.view', 'sales.history', 'sales.receipt_view', 'inventory.stock_history'}:
                db.execute(text("""INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level)
                    SELECT :code,:code,'Counter',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"""), {'code': code})
                db.execute(text("""INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled)
                    SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(
                    SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)"""), {'code': code})
        sequence = 1000
        def get(path):
            result = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.json)
            return result.json['data']
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=self.headers)
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plans SET plan_code=:plan WHERE plan_id=2'), {'plan': plan})
            opened = post(operation('cash_open', {'opening_paise': 5000}))
            self.assertEqual(opened.status_code, 200, opened.json)
            cash = get('/cash/sessions')['active_session']
            product = get('/inventory/catalog?product_id=10')['products'][0]
            line = dict(product_id=10, quantity='1', unit_price_paise=product['selling_price_paise'],
                        balance_version=product['balance_version'], product_version=product['record_version'])
            from datetime import datetime
            capabilities = get('/business/capabilities')
            self.assertEqual(capabilities['sales_document_number_version'], 1)
            prefix = str(capabilities['device_id']) + '-S-' + datetime.now().strftime('%d%m%y') + '-'
            payload = dict(customer_id=None, lines=[line], session_id=cash['session_id'], expected_snapshot=cash['snapshot'],
                           sale_number=prefix + f'{sequence % 1000:03}')
            first, other = operation('sale_cash', payload), operation('sale_cash', payload)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(post, [first, other]))
            self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
            winner = first if results[0].status_code == 200 else other
            self.assertTrue(post(winner).json['data']['replayed'])
            document = get('/sales/' + str(post(winner).json['data']['entity_id']))['document']
            self.assertEqual(document['number'], payload['sale_number'])
            self.assertEqual((document['status'], document['payments'][0]['status']), ('posted', 'confirmed'))
            current = get('/cash/sessions')['active_session']
            self.assertEqual(current['expected_paise'], 5000 + product['selling_price_paise'])
            updated = get('/inventory/catalog?product_id=10')['products'][0]
            self.assertEqual(updated['balance_version'], product['balance_version'] + 1)
            from decimal import Decimal
            self.assertEqual(Decimal(updated['on_hand_quantity']), Decimal(product['on_hand_quantity']) - 1)
            pending = operation('sale_upi_pending', {'customer_id': None, 'lines': [{**line, 'balance_version': updated['balance_version']}],
                                                    'sale_number': prefix + f'{sequence % 1000:03}'})
            response = post(pending)
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json['data']['status'], 'upi_pending')
            duplicate = post(operation('sale_upi_pending', pending['payload']))
            self.assertEqual(duplicate.status_code, 409, duplicate.json)
            self.assertEqual(duplicate.json['error']['code'], 'SALE_NUMBER_CONFLICT')
            self.assertEqual(get('/cash/sessions')['active_session']['expected_paise'], current['expected_paise'])
            self.assertEqual(get('/inventory/catalog?product_id=10')['products'][0]['balance_version'], updated['balance_version'])
            ledger = get('/cash/sessions/' + str(cash['session_id']) + '/entries')
            self.assertEqual(len(ledger['entries']), 1)
            close = post(operation('cash_close', {'session_id': current['session_id'], 'expected_snapshot': current['snapshot'], 'counted_paise': current['expected_paise']}))
            self.assertEqual(close.status_code, 200, close.json)
            closed = get('/cash/sessions')['sessions'][0]
            self.assertEqual((closed['status'], closed['variance_paise']), ('closed', 0))


    def test_zz_assets_parent_cas_idempotent_maintenance_and_nonfinancial_retirement(self):
        from concurrent.futures import ThreadPoolExecutor
        from test_assets_workflow import FIELDS, CODES
        from decimal import Decimal
        with self.engine.begin() as db:
            for code in CODES:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) VALUES(:code,:code,'Assets',3)"), {'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code'), {'code': code})
            baseline = {table: db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar() for table in ('inv_stock_movements', 'fin_expenses', 'fin_cash_entries')}
        sequence = 20000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=self.headers)
        def get(path):
            response = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.json)
            return response.json['data']
        created = operation('asset_create', dict(client_record_id=str(uuid4()), fields=FIELDS))
        response = post(created)
        self.assertEqual(response.status_code, 200, response.json)
        aid = response.json['data']['entity_id']
        self.assertTrue(post(created).json['data']['replayed'])
        job = dict(asset_id=aid, expected_version=1, maintenance_type='inspection', maintenance_status='scheduled', scheduled_at='2026-12-01T11:20:00Z', maintenance_note='Synthetic inspection')
        create_job = operation('asset_maintenance_create', job)
        profile = operation('asset_update', dict(asset_id=aid, expected_version=1, client_record_id=created['payload']['client_record_id'], fields={**FIELDS, 'asset_name': 'Concurrent label'}))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, [create_job, profile]))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        if results[0].status_code == 409:
            create_job = operation('asset_maintenance_create', {**job, 'expected_version': 2})
            results[0] = post(create_job)
        self.assertEqual(results[0].status_code, 200, results[0].json)
        self.assertTrue(post(create_job).json['data']['replayed'])
        mid = results[0].json['data']['maintenance_id']
        version = get('/assets/' + str(aid))['asset']['record_version']
        complete = operation('asset_maintenance_update', {**job, 'expected_version': version, 'maintenance_id': mid, 'maintenance_status': 'completed', 'scheduled_at': None, 'preserve_schedule': True})
        self.assertEqual(post(complete).status_code, 200)
        details = operation('asset_purchase_details', dict(asset_id=aid, expected_version=version + 1, supplier_id=None, purchased_on='2026-11-01', warranty_until='2027-11-01', purchase_cost_paise=12345))
        self.assertEqual(post(details).status_code, 200)
        retire = operation('asset_update', dict(asset_id=aid, expected_version=version + 2, client_record_id=created['payload']['client_record_id'], fields={**FIELDS, 'asset_status': 'retired'}))
        self.assertEqual(post(retire).status_code, 200)
        history = get('/assets/' + str(aid) + '/maintenance')['maintenance']
        self.assertEqual((len(history), history[0]['maintenance_id'], history[0]['maintenance_status']), (1, mid, 'completed'))
        self.assertTrue(history[0]['scheduled_at'].startswith('2026-12-01'))
        self.assertEqual(get('/business/receipts/' + created['operation_id'])['record_version'], 1)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT purchase_cost FROM ops_assets WHERE asset_id=:id'), {'id': aid}).scalar(), Decimal('123.45'))
            for table, count in baseline.items():
                self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar(), count)


    def test_zz_expense_author_draft_cas_void_with_no_stock_payment_or_cash(self):
        from concurrent.futures import ThreadPoolExecutor
        from test_expense_workflow import FIELDS
        with self.engine.begin() as db:
            for code in ('expense.view', 'expense.create', 'expense.expense_search'):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Expense',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)'), {'code': code})
            before = {table: db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar() for table in ('fin_payments', 'fin_cash_entries', 'inv_stock_movements')}
        sequence = 61000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=self.headers)
        def get(path):
            response = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.json)
            return response.json['data']
        create = operation('expense_create', dict(client_record_id=str(uuid4()), fields=FIELDS))
        response = post(create)
        self.assertEqual(response.status_code, 200, response.json)
        eid = response.json['data']['entity_id']
        self.assertTrue(post(create).json['data']['replayed'])
        edits = [operation('expense_update', dict(expense_id=eid, expected_version=1, client_record_id=create['payload']['client_record_id'], preserve_expense_time=True, fields={**FIELDS, 'expense_name': name, 'expense_at': None})) for name in ('Synthetic request one', 'Synthetic request two')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, edits))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        detail = get('/expenses/' + str(eid))['expense']
        self.assertTrue(detail['editable_draft'])
        self.assertEqual((detail['record_version'], detail['amount_paise']), (2, 12345))
        self.assertTrue(detail['expense_at'].startswith('2026-11-10T10:00:00'))
        self.assertEqual(post(operation('expense_void', dict(expense_id=eid, expected_version=2))).status_code, 200)
        self.assertEqual(get('/expenses/' + str(eid))['expense']['expense_status'], 'void')
        self.assertEqual(get('/business/receipts/' + create['operation_id'])['record_version'], 1)
        with self.engine.connect() as db:
            for table, count in before.items():
                self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar(), count)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_expenses WHERE client_record_id=:client'), {'client': create['payload']['client_record_id']}).scalar(), 1)


    def test_zz_orders_cash_handoff_cas_exactly_one_sale_and_stock_payment(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.modules.business_counter.service import FEATURES
        with self.engine.begin() as db:
            codes = {'orders.view', 'orders.order_queue', 'orders.order_detail'} | {c for k, values in FEATURES.items() if k.startswith('order_') for c in values}
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Orders',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)'), {'code': code})
            db.execute(text("UPDATE org_features SET min_plan_level=3 WHERE feature_code IN ('orders.order_to_invoice','orders.preparation_queue')"))
            moves = db.execute(text('SELECT COUNT(*) FROM inv_stock_movements')).scalar()
        sequence = 50000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=self.headers)
        def get(path):
            response = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.json)
            return response.json['data']
        product = get('/inventory/catalog?product_id=10')['products'][0]
        line = dict(product_id=10, quantity='1', unit_price_paise=product['selling_price_paise'], product_version=product['record_version'])
        create = operation('order_create', dict(customer_id=None, lines=[line]))
        response = post(create)
        self.assertEqual(response.status_code, 200, response.json)
        oid = response.json['data']['entity_id']
        self.assertTrue(post(create).json['data']['replayed'])
        edits = [operation('order_update', dict(order_id=oid, expected_version=1, customer_id=None, lines=[{**line, 'quantity': qty}])) for qty in ('1', '2')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, edits))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements')).scalar(), moves)
        self.assertEqual(post(operation('order_accept', dict(order_id=oid, expected_version=2))).status_code, 200)
        detail = get('/orders/' + str(oid))['order']
        self.assertEqual(post(operation('cash_open', dict(opening_paise=0))).status_code, 200)
        cash = get('/cash/sessions')['active_session']
        checkout_line = {**line, 'quantity': detail['lines'][0]['quantity'], 'balance_version': product['balance_version']}
        conversions = [operation('order_convert_cash', dict(order_id=oid, expected_version=3, lines=[checkout_line], session_id=cash['session_id'], expected_snapshot=cash['snapshot'])) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, conversions))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        winner = conversions[0] if results[0].status_code == 200 else conversions[1]
        replay = post(winner)
        self.assertTrue(replay.json['data']['replayed'])
        sale = replay.json['data']['sale_document_id']
        final = get('/orders/' + str(oid))['order']
        self.assertEqual((final['doc_status'], final['order_stage'], final['record_version'], final['linked_sale_id']), ('posted', 'fulfilled', 4, sale))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_documents WHERE source_document_id=:id AND doc_type='sale'"), {'id': oid}).scalar(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements')).scalar(), moves + 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_payments WHERE document_id=:id'), {'id': sale}).scalar(), 1)
        current = get('/cash/sessions')['active_session']
        self.assertEqual(current['expected_paise'], detail['total_paise'])
        self.assertEqual(post(operation('cash_close', dict(session_id=current['session_id'], expected_snapshot=current['snapshot'], counted_paise=current['expected_paise']))).status_code, 200)


    def test_zz_staff_profile_cas_concurrent_clock_and_immutable_attendance(self):
        from concurrent.futures import ThreadPoolExecutor
        from test_employee_workflow import FIELDS, CODES
        with self.engine.begin() as db:
            for code in CODES:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Employees',:tier WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code, 'tier': 2 if code in ('employee.attendance', 'employee.clock_in_out') else 1})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)'), {'code': code})
        sequence = 31000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=self.headers)
        def get(path):
            result = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.json)
            return result.json['data']
        profile = get('/employees/31/profile')
        create = operation('employee_profile_create', dict(user_id=31, expected_snapshot=profile['snapshot'], fields=FIELDS))
        self.assertEqual(post(create).status_code, 200)
        self.assertTrue(post(create).json['data']['replayed'])
        snapshot = get('/employees/31/profile')['snapshot']
        edits = [operation('employee_profile_update', dict(user_id=31, expected_snapshot=snapshot, fields={**FIELDS, 'display_name': name})) for name in ('Synthetic staff one', 'Synthetic staff two')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, edits))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        clocks = [operation('employee_clock_in', {'expected_last_attendance_id': 0}) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, clocks))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        winner = clocks[0] if results[0].status_code == 200 else clocks[1]
        self.assertTrue(post(winner).json['data']['replayed'])
        aid = get('/employees/clock')['open_attendance_id']
        with patch('app.modules.business_counter.employees.datetime', wraps=datetime) as timer:
            timer.now.return_value = datetime.now(timezone.utc) + timedelta(seconds=2)
            close = operation('employee_clock_out', {'attendance_id': aid})
            response = post(close)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertTrue(post(close).json['data']['replayed'])
        self.assertEqual(post(operation('employee_clock_out', {'attendance_id': aid})).status_code, 409)
        history = get('/employees/31/attendance')['attendance']
        self.assertEqual((len(history), history[0]['attendance_status']), (1, 'closed'))
        self.assertGreater(history[0]['clock_out_at'], history[0]['clock_in_at'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM org_user_branches WHERE user_id=31 AND role_code='owner'")).scalar(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_staff_profiles WHERE user_id=31')).scalar(), 1)


    def test_zzz_customer_two_licensed_devices_cas_consent_archive_and_bill_history(self):
        from concurrent.futures import ThreadPoolExecutor
        from test_customer_workflow import FIELDS
        with self.engine.begin() as db:
            for code in ('customer.view', 'customer.manage', 'customer.contact_preferences', 'customer.purchase_history',
                         'sales.customer_attach', 'sales.history', 'sales.view', 'sales.receipt_view'):
                db.execute(text("""INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level)
                    SELECT :code,:code,'Customer',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"""), {'code': code})
                db.execute(text("""INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled)
                    SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(
                    SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)"""), {'code': code})
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_features SET min_plan_level=2 WHERE feature_code IN ('customer.contact_preferences','customer.purchase_history')"))
        registration = self.fixture_credentials['devices'][1]
        activated = self.client.post('/api/v1/devices/activate', json={
            'email': self.fixture_credentials['email'], 'password': self.fixture_credentials['password'],
            'activation_key': self.fixture_credentials['activation_key'], 'installation_key': registration['installation_key'],
            'platform': 'android', 'installation_instance_id': str(uuid4()), 'activation_request_id': str(uuid4())})
        self.assertEqual(activated.status_code, 200)
        second_headers = {'Authorization': 'Bearer ' + activated.json['data']['access_token']}
        sequence = 10000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(body, headers=None):
            return self.app.test_client().post('/api/v1/business/operations', json=body, headers=headers or self.headers)
        def get(path):
            result = self.client.get('/api/v1' + path, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.json)
            return result.json['data']
        create = operation('customer_create', {'client_record_id': str(uuid4()), 'fields': FIELDS})
        response = post(create)
        self.assertEqual(response.status_code, 200, response.json)
        cid = response.json['data']['entity_id']
        self.assertTrue(post(create).json['data']['replayed'])
        detail = get('/customers/' + str(cid))['customer']
        self.assertFalse(detail['marketing_opt_in'])
        edits = [operation('customer_update', {'customer_id': cid, 'expected_version': 1,
            'client_record_id': detail['client_record_id'], 'fields': {**FIELDS, 'customer_name': name}})
            for name in ('Synthetic device one', 'Synthetic device two')]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: post(*pair), [(edits[0], self.headers), (edits[1], second_headers)]))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409], [r.json for r in results])
        self.assertEqual(get('/customers/' + str(cid))['customer']['record_version'], 2)
        self.assertEqual(self.client.get('/api/v1/business/receipts/' + create['operation_id'], headers=second_headers).status_code, 403)
        consent = post(operation('customer_consent', {'customer_id': cid, 'expected_version': 2, 'marketing_opt_in': True}))
        self.assertEqual(consent.status_code, 200, consent.json)
        opened = post(operation('cash_open', {'opening_paise': 0}))
        self.assertEqual(opened.status_code, 200, opened.json)
        cash, product = get('/cash/sessions')['active_session'], get('/inventory/catalog?product_id=10')['products'][0]
        sale = post(operation('sale_cash', {'customer_id': cid, 'session_id': cash['session_id'], 'expected_snapshot': cash['snapshot'],
            'lines': [{'product_id': 10, 'quantity': '1', 'unit_price_paise': product['selling_price_paise'],
                       'product_version': product['record_version'], 'balance_version': product['balance_version']}]}))
        self.assertEqual(sale.status_code, 200, sale.json)
        doc = sale.json['data']['entity_id']
        archive = post(operation('customer_archive', {'customer_id': cid, 'expected_version': 3}))
        self.assertEqual(archive.status_code, 200, archive.json)
        self.assertEqual(self.client.get('/api/v1/customers/' + str(cid), headers=self.headers).status_code, 404)
        self.assertEqual(get('/customers/' + str(cid) + '/history')['documents'][0]['document_id'], doc)
        self.assertEqual(get('/sales/' + str(doc))['document']['customer_id'], cid)
        self.assertEqual(get('/business/receipts/' + create['operation_id'])['record_version'], 1)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM mst_customers WHERE branch_id=11 AND client_record_id=:client'), {'client': create['payload']['client_record_id']}).scalar(), 1)


    def test_zz_source_reports_exact_snapshot_and_pending_collection_reconciliation(self):
        features = ('reports.view', 'reports.daily_sales', 'reports.payment_summary', 'reports.date_range', 'sales.view', 'sales.history',
                    'dashboard.view', 'dashboard.today_sales', 'dashboard.today_collections')
        with self.engine.begin() as db:
            for code in features:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,status,min_plan_level) SELECT :code,:code,'Reports','active',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text("INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1"), {'code': code})
            for number in range(2):
                did = db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,
                    doc_status,created_by_user_id,subtotal_amount,grand_total_amount,document_at,posted_at)
                    VALUES(7,11,'sale',:code,:code,'posted',31,999999999999.99,999999999999.99,'2090-01-01 00:00:00','2090-01-01 00:00:00')"""), {'code': 'REPORT-SYNTHETIC-' + str(number)}).lastrowid
                for state, amount in (('confirmed', '0.01'), ('pending', '9.99')):
                    db.execute(text("""INSERT INTO fin_payments(document_id,tenant_id,branch_id,payment_request_key,direction,
                        payment_method,payment_status,amount,payment_at) VALUES(:id,7,11,:key,'in','upi',:state,:amount,'2090-01-01 01:00:00')"""),
                        {'id': did, 'key': 'REPORT-PAY-' + str(number) + state, 'state': state, 'amount': amount})
        def get(kind, tail=''):
            result = self.client.get('/api/v1/reports/' + kind + '?date_from=2090-01-01&date_to=2090-01-01' + tail, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.json)
            return result.json['data']
        first = get('sales', '&limit=1')
        self.assertEqual(first['totals']['posted_gross_paise'], '199999999999998')
        second = get('sales', '&limit=1&offset=1&snapshot=' + first['snapshot'])
        self.assertEqual(second['totals'], first['totals'])
        self.assertNotEqual(second['records'][0]['id'], first['records'][0]['id'])
        collections = get('payments')
        self.assertEqual(collections['totals']['confirmed_in_paise'], '2')
        self.assertEqual(collections['totals']['pending_in_paise'], '1998')
        from app.modules.business_counter import reports
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2090, 1, 1, 12, 0, tzinfo=timezone.utc)
        with patch.object(reports, 'datetime', Clock):
            for kind in ('sales', 'payments'):
                actual = self.client.get('/api/v1/dashboard/sources/' + kind, headers=self.headers)
                self.assertEqual(actual.status_code, 200, actual.json)
                expected = self.client.get('/api/v1/reports/' + kind, headers=self.headers).json['data']
                for key in ('totals', 'snapshot', 'date_from', 'date_to', 'source_count'):
                    self.assertEqual(actual.json['data'][key], expected[key])
        with self.engine.begin() as db:
            db.execute(text("UPDATE fin_payments SET payment_status='failed' WHERE payment_request_key='REPORT-PAY-0pending'"))
        changed = self.client.get('/api/v1/reports/payments?date_from=2090-01-01&date_to=2090-01-01&snapshot=' + collections['snapshot'], headers=self.headers)
        self.assertEqual(changed.status_code, 409)


    def test_zz_source_item_sales_scoped_exact_lines_and_original_units(self):
        with self.engine.begin() as db:
            for code in ('reports.view', 'reports.item_sales', 'reports.date_range', 'sales.view', 'sales.history', 'sales.receipt_view'):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Reports',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text("INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1"), {'code': code})
            did = db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,
                doc_status,created_by_user_id,subtotal_amount,grand_total_amount,document_at,posted_at)
                VALUES(7,11,'sale','ITEMS-SYNTHETIC','ITEMS-SYNTHETIC','posted',31,10,10,'2091-01-01 00:00:00','2091-01-01 00:00:00')""")).lastrowid
            for number, quantity, price in ((1, '1.250', '4.00'), (2, '2.500', '2.00')):
                db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,
                    product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,line_total)
                    VALUES(:id,7,11,:number,10,'Synthetic item','kg',:quantity,:price,5,5)"""),
                    {'id': did, 'number': number, 'quantity': quantity, 'price': price})
        result = self.client.get('/api/v1/reports/items?date_from=2091-01-01&date_to=2091-01-01', headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        self.assertEqual(data['totals'], {'posted_line_count': '2', 'line_total_paise': '1000'})
        self.assertEqual([row['quantity'] for row in data['records']], ['1.250', '2.500'])
        self.assertEqual({row['document_id'] for row in data['records']}, {did})


    def test_zz_management_branch_cas_and_retained_expense_reference(self):
        from concurrent.futures import ThreadPoolExecutor
        codes = ('branches.view','branches.branch_profile','branches.manage','assets.view','assets.manage',
            'assets.maintenance_log','assets.service_reminders','assets.repair_expenses','expense.view','expense.create')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Management',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text("INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1"), {'code': code})
        sequence = 800000
        def operation(kind, payload):
            nonlocal sequence
            sequence += 1
            return dict(operation_id=str(uuid4()), local_sequence=sequence, actor_user_id=31, kind=kind, payload=payload)
        def post(op):
            with self.app.test_client() as client:
                return client.post('/api/v1/business/operations', json=op, headers=self.headers)
        before = self.client.get('/api/v1/branches/profile', headers=self.headers).json['data']['profile']
        edits = [operation('branch_profile_update', {'expected_version': before['sync_revision'], 'branch_name': 'Synthetic branch ' + str(i)}) for i in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, edits))
        self.assertEqual(sorted(r.status_code for r in results), [200,409])
        from test_assets_workflow import FIELDS
        from test_expense_workflow import FIELDS as EXPENSE
        expense = post(operation('expense_create', {'client_record_id': str(uuid4()), 'fields': {**EXPENSE, 'expense_code': 'MGMT-EXPENSE'}}))
        self.assertEqual(expense.status_code, 200, expense.json)
        asset = post(operation('asset_create', {'client_record_id': str(uuid4()), 'fields': {**FIELDS, 'asset_code': 'MGMT-ASSET'}}))
        self.assertEqual(asset.status_code, 200, asset.json)
        aid = asset.json['data']['entity_id']
        job = post(operation('asset_maintenance_create', {'asset_id': aid, 'expected_version': 1, 'maintenance_type': 'repair', 'maintenance_status': 'scheduled', 'scheduled_at': None, 'maintenance_note': None}))
        self.assertEqual(job.status_code, 200, job.json)
        link = operation('asset_maintenance_expense_link', {'asset_id': aid, 'expected_version': 2, 'maintenance_id': job.json['data']['maintenance_id'], 'expense_id': expense.json['data']['entity_id']})
        self.assertEqual(post(link).status_code, 200)
        self.assertTrue(post(link).json['data']['replayed'])
        references = self.client.get('/api/v1/assets/' + str(aid) + '/expenses', headers=self.headers)
        self.assertEqual(references.status_code, 200, references.json)
        self.assertEqual(len(references.json['data']['expenses']), 1)
        self.assertEqual(references.json['data']['expenses'][0]['expense_status'], 'draft')


    def test_zz_operational_stock_and_committed_activity(self):
        codes = ('reports.view', 'reports.stock_on_hand', 'inventory.view', 'admin.view', 'admin.activity_log',
                 'branches.view', 'branches.branch_profile', 'branches.manage')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Inspection',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text("INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1"), {'code': code})
        stock = self.client.get('/api/v1/reports/stock?limit=1', headers=self.headers)
        self.assertEqual(stock.status_code, 200, stock.json)
        self.assertEqual(stock.json['data']['authorization']['permission'], 'reports.stock_on_hand')
        self.assertEqual(stock.json['data']['products'][0]['branch_id'], 11)
        self.assertIs(type(stock.json['data']['products'][0]['stock_reconciled']), bool)
        before = self.client.get('/api/v1/branches/profile', headers=self.headers).json['data']['profile']
        operation = dict(operation_id=str(uuid4()), local_sequence=990001, actor_user_id=31,
                         kind='branch_profile_update', payload={'expected_version': before['sync_revision'], 'branch_name': 'Synthetic activity branch'})
        applied = self.client.post('/api/v1/business/operations', json=operation, headers=self.headers)
        self.assertEqual(applied.status_code, 200, applied.json)
        result = self.client.get('/api/v1/administration/activity?limit=1', headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        row = result.json['data']['records'][0]
        self.assertEqual((row['operation_id'], row['action'], row['actor_user_id']), (operation['operation_id'], 'branch_profile_update', 31))
        self.assertNotIn('request_sha256', row)
        self.assertNotIn('payload', row)
        self.assertIsNotNone(row['recorded_at'])
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_branch_feature_overrides(tenant_id,branch_id,feature_id,is_enabled) SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='admin.activity_log' ON DUPLICATE KEY UPDATE is_enabled=0"))
        self.assertEqual(self.client.get('/api/v1/administration/activity', headers=self.headers).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM org_branch_feature_overrides WHERE tenant_id=7 AND branch_id=11 AND feature_id=(SELECT feature_id FROM org_features WHERE feature_code='admin.activity_log')"))


    def test_zz_preferences_cross_section_cas_and_display_receipt(self):
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy.exc import DBAPIError, IntegrityError
        codes=('branches.view','branches.manage','branches.branch_contact','branches.branch_business_hours',
               'admin.view','admin.manage','admin.receipt_template','sales.view','sales.receipt_view')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Preferences',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
        read=lambda section:self.client.get('/api/v1/branches/preferences/'+section,headers=self.headers)
        version=read('receipt').json['data']['preferences']['record_version']
        def op(kind,fields,expected): return dict(operation_id=str(uuid4()),local_sequence=secrets.randbelow(100000000)+100000000,
            actor_user_id=31,kind=kind,payload={'expected_version':expected,'fields':fields})
        edits=[op('pos_receipt_update',{'receipt_footer':'Synthetic footer'},version),
               op('branch_hours_update',{'opening_hours':'Synthetic display schedule'},version)]
        def post(body):
            with self.app.test_client() as client: return client.post('/api/v1/business/operations',json=body,headers=self.headers)
        with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(post,edits))
        self.assertEqual(sorted(r.status_code for r in results),[200,409])
        version+=1
        footer=op('pos_receipt_update',{'receipt_footer':'Reviewed current footer'},version)
        self.assertEqual(post(footer).status_code,200)
        self.assertTrue(post(footer).json['data']['replayed'])
        original=self.client.get('/api/v1/sales/5',headers=self.headers)
        self.assertEqual(original.status_code,200,original.json)
        self.assertEqual(original.json['data']['document']['current_receipt_footer'],'Reviewed current footer')
        with self.assertRaises(DBAPIError) as constraint_error,self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_preferences(branch_id,tenant_id,record_version,updated_by_user_id) VALUES(12,7,0,31)'))
        self.assertIn(constraint_error.exception.orig.args[0], (3819,4025))
        with self.assertRaises(IntegrityError),self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_preferences(branch_id,tenant_id,record_version,updated_by_user_id) VALUES(12,8,1,31)'))

    def test_zzz_reporting_cashbook_and_closed_attendance_sources(self):
        codes=('reports.view','reports.cashbook','reports.employee','reports.date_range','cash.view','cash.ledger','employee.view','employee.attendance')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Reporting',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            sid=db.execute(text("INSERT INTO fin_cash_sessions(tenant_id,branch_id,opened_by_user_id,opening_amount,session_status) VALUES(7,11,31,500,'closed')")).lastrowid
            for direction,amount in (('in','12.34'),('out','2.00')):
                db.execute(text("""INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,direction,amount,note,entered_by_user_id,entry_at)
                    VALUES(:sid,7,11,:key,:kind,:direction,:amount,'Synthetic reason',31,'2092-01-01 10:00:00')"""),
                    {'sid':sid,'key':str(uuid4()),'kind':'manual_'+direction,'direction':direction,'amount':amount})
            db.execute(text("INSERT INTO org_staff_profiles(user_id,tenant_id,display_name) SELECT 31,7,'Synthetic report staff' WHERE NOT EXISTS(SELECT 1 FROM org_staff_profiles WHERE user_id=31)"))
            db.execute(text("""INSERT INTO org_staff_attendance(tenant_id,branch_id,user_id,shift_date,clock_in_at,clock_out_at,attendance_status)
                VALUES(7,11,31,'2092-01-01','2092-01-01 23:30:00','2092-01-02 00:30:01','closed')"""))
        for kind,expected in [('cashbook',{'cash_entry_count':'2','cash_in_paise':'1234','cash_out_paise':'200'}),
                              ('attendance',{'closed_shift_count':'1','elapsed_seconds':'3601'})]:
            result=self.client.get('/api/v1/reports/'+kind+'?date_from=2092-01-01&date_to=2092-01-01',headers=self.headers)
            self.assertEqual(result.status_code,200,result.json)
            self.assertEqual(result.json['data']['totals'],expected)


    def test_zzzz_audited_full_report_export_and_safe_device_registrations(self):
        import hashlib
        codes=('reports.view','reports.daily_sales','reports.date_range','reports.export','sales.view','sales.history',
               'branches.view','branches.branch_device_list','assets.view','assets.maintenance_log','assets.service_reminders')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'ExportDevice',:tier WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code,'tier':2 if code in ('reports.export','branches.branch_device_list') else 1})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            financial_before=[db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')]
            audit_before=db.execute(text("SELECT COUNT(*) FROM org_audit_logs WHERE event_code='REPORT_EXPORT_SALES'")).scalar()
        report=self.client.get('/api/v1/reports/sales?date_from=2091-01-01&date_to=2091-01-01&limit=1',headers=self.headers)
        self.assertEqual(report.status_code,200,report.json)
        payload={'snapshot':report.json['data']['snapshot'],'date_from':'2091-01-01','date_to':'2091-01-01'}
        result=self.client.post('/api/v1/reports/sales/export',json=payload,headers=self.headers)
        self.assertEqual(result.status_code,200,result.json)
        data=result.json['data']
        self.assertEqual(data['content_sha256'],hashlib.sha256(data['csv'].encode()).hexdigest())
        self.assertEqual(data['source_count'],report.json['data']['source_count'])
        self.assertIn('ITEMS-SYNTHETIC',data['csv'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM org_audit_logs WHERE event_code='REPORT_EXPORT_SALES'")).scalar(),audit_before+1)
            financial_after=[db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')]
            self.assertEqual(financial_after,financial_before)
            audit=db.execute(text('SELECT * FROM org_audit_logs WHERE audit_id=:id'),{'id':data['audit_id']}).mappings().one()
            self.assertEqual((audit['tenant_id'],audit['branch_id'],audit['actor_user_id'],audit['device_id']),
                             (7,11,31,self.fixture_credentials['devices'][0]['device_id']))
        devices=self.client.get('/api/v1/branches/devices',headers=self.headers)
        self.assertEqual(devices.status_code,200,devices.json)
        rows=devices.json['data']['devices']
        self.assertTrue(any(row['device_id']==self.fixture_credentials['devices'][0]['device_id'] and row['current_device'] for row in rows))
        for row in rows:
            self.assertEqual((row['tenant_id'],row['branch_id']),(7,11))
            self.assertFalse(set(row)&{'install_key_digest','installation_instance_id','activation_key','license_id','sqlite_key_hex'})
        queue=self.client.get('/api/v1/assets/maintenance-queue',headers=self.headers)
        self.assertEqual(queue.status_code,200,queue.json)
        for row in queue.json['data']['jobs']:
            self.assertEqual((row['tenant_id'],row['branch_id']),(7,11))
            self.assertIn(row['maintenance_status'],('scheduled','in_progress'))
            self.assertNotIn('maintenance_note',row)


    def test_zzzzz_current_branch_staff_read_tracks_assignment_without_contact_or_grant_leak(self):
        with self.engine.begin() as db:
            for code in ('branches.view','branches.branch_users'):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Branch',2 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            db.execute(text("INSERT INTO org_users(user_id,tenant_id,email,password_hash,status) VALUES(7731,7,'branch-staff-synthetic@qa.invalid','!unusable','active')"))
            aid=db.execute(text("INSERT INTO org_user_branches(user_id,tenant_id,branch_id,role_code,status,access_from) VALUES(7731,7,11,'manager','active','2020-01-01')")).lastrowid
            before=[db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')]
        get=lambda:self.client.get('/api/v1/branches/staff',headers=self.headers)
        result=get();self.assertEqual(result.status_code,200,result.json)
        rows=result.json['data']['assignments']
        self.assertTrue(any(row['user_id']==31 and row['current_user'] for row in rows))
        target=next(row for row in rows if row['assignment_id']==aid)
        self.assertEqual(target['role_code'],'manager')
        for row in rows:
            self.assertEqual((row['tenant_id'],row['branch_id']),(7,11))
            self.assertFalse(set(row)&{'email','password_hash','locked_until','phone_e164','permissions','activation_key'})
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='employee' WHERE assignment_id=:id"),{'id':aid})
            db.execute(text("UPDATE org_users SET status='disabled' WHERE user_id=7731"))
        target=next(row for row in get().json['data']['assignments'] if row['assignment_id']==aid)
        self.assertEqual((target['role_code'],target['user_status']),('employee','disabled'))
        with self.engine.connect() as db:
            self.assertEqual([db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')],before)


    def test_zzzzzz_operational_customer_signed_reads_two_device_incremental_convergence(self):
        from test_customer_workflow import FIELDS
        with self.engine.begin() as db:
            for code in ('customer.view', 'customer.manage'):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'Customer',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"), {'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'), {'code': code})
            existing = db.execute(text('SELECT installation_instance_id,activation_request_id FROM org_devices WHERE device_id=102')).mappings().one()
        registration = self.fixture_credentials['devices'][1]
        response = self.client.post('/api/v1/devices/activate', json={
            'email': self.fixture_credentials['email'], 'password': self.fixture_credentials['password'],
            'activation_key': self.fixture_credentials['activation_key'], 'installation_key': registration['installation_key'],
            'platform': 'android', 'installation_instance_id': existing['installation_instance_id'] or str(uuid4()),
            'activation_request_id': existing['activation_request_id'] or str(uuid4()), 'registered_device_id': 102})
        self.assertEqual(response.status_code, 200, response.json)
        second = {'Authorization': 'Bearer ' + response.json['data']['access_token']}
        def get(path, headers):
            result = self.client.get('/api/v1/sync/operational' + path, headers=headers)
            self.assertEqual(result.status_code, 200, result.json)
            return result.json['data']
        grants = [get('/lease', h) for h in (self.headers, second)]
        self.assertEqual([g['scope']['device_id'] for g in grants], [101, 102])
        snapshots = [get('/customers/bootstrap?limit=100&policy_revision=' + g['policy_revision'], h)
                     for g, h in zip(grants, (self.headers, second))]
        self.assertEqual(snapshots[0]['snapshot'], snapshots[1]['snapshot'])
        create = dict(operation_id=str(uuid4()), local_sequence=600001, actor_user_id=31, kind='customer_create',
                      payload={'client_record_id': str(uuid4()), 'fields': {**FIELDS, 'customer_code': 'SYNC-NORMAL', 'customer_name': 'Device A customer'}})
        posted = self.client.post('/api/v1/business/operations', json=create, headers=self.headers)
        self.assertEqual(posted.status_code, 200, posted.json)
        cid = posted.json['data']['entity_id']
        def pull(index, cursor):
            return get('/customers/pull?limit=100&cursor=' + str(cursor) + '&policy_revision=' + grants[index]['policy_revision'], (self.headers, second)[index])
        inbound = pull(1, snapshots[1]['server_cursor'])
        self.assertEqual(inbound['changes'][-1]['record']['customer_name'], 'Device A customer')
        self.assertEqual(inbound['changes'][-1]['entity_key'], cid)
        update = dict(operation_id=str(uuid4()), local_sequence=600001, actor_user_id=31, kind='customer_update',
                      payload={'customer_id': cid, 'client_record_id': create['payload']['client_record_id'], 'expected_version': 1,
                               'fields': {**create['payload']['fields'], 'customer_name': 'Device B customer'}})
        changed = self.client.post('/api/v1/business/operations', json=update, headers=second)
        self.assertEqual(changed.status_code, 200, changed.json)
        replay = self.client.post('/api/v1/business/operations', json=update, headers=second)
        self.assertTrue(replay.json['data']['replayed'])
        incoming_a = pull(0, inbound['next_cursor'])
        self.assertEqual(incoming_a['changes'][-1]['record']['customer_name'], 'Device B customer')
        stale = {**update, 'operation_id': str(uuid4()), 'local_sequence': 600002}
        self.assertEqual(self.client.post('/api/v1/business/operations', json=stale, headers=self.headers).status_code, 409)
        archive = dict(operation_id=str(uuid4()), local_sequence=600003, actor_user_id=31, kind='customer_archive', payload={'customer_id': cid, 'expected_version': 2})
        self.assertEqual(self.client.post('/api/v1/business/operations', json=archive, headers=self.headers).status_code, 200)
        tombstone = pull(1, incoming_a['next_cursor'])['changes'][-1]
        self.assertEqual((tombstone['change_kind'], tombstone['record_version'], tombstone['record']), ('tombstone', 3, None))

        # Both licensed devices receive current effective decisions. Revisions
        # intentionally differ because the signed identity includes device_id.
        policies = [get('/policy', h) for h in (self.headers, second)]
        import base64, json
        def claims(data):
            raw = data['read_lease'].split('.')[1]
            return json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
        self.assertEqual(claims(policies[0])['features'], claims(policies[1])['features'])
        with self.engine.begin() as db:
            fid = db.execute(text("SELECT feature_id FROM org_features WHERE feature_code='customer.view'")).scalar_one()
            db.execute(text('INSERT INTO org_branch_feature_overrides(tenant_id,branch_id,feature_id,is_enabled) VALUES(7,11,:fid,0)'), {'fid':fid})
        for headers in (self.headers, second):
            policy = claims(get('/policy', headers))
            decisions = {r['feature_code']:r['allowed'] for r in policy['features']}
            self.assertFalse(decisions['customer.view'])
            self.assertFalse(decisions['customer.manage'])
            self.assertEqual(self.client.get('/api/v1/sync/operational/lease',headers=headers).status_code,403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides WHERE tenant_id=7 AND branch_id=11 AND feature_id=:fid'), {'fid':fid})

    def test_zzzzzzz_dashboard_canonical_sources_policy_and_cash_reconciliation(self):
        import hashlib, json
        codes=('dashboard.view','dashboard.today_sales','dashboard.today_collections','dashboard.today_expenses',
               'dashboard.week_month_trends','sales.view','sales.history','purchase.view','purchase.history','expense.view','cash.view')
        with self.engine.begin() as db:
            for code in codes:
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'DashboardSource',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            before=[db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')]
        revision=self.client.get('/api/v1/sync/operational/policy',headers=self.headers).json['data']['policy_revision']
        for kind in ('sales','payments','purchases','expenses','cash'):
            result=self.client.get('/api/v1/sync/operational/dashboard/'+kind+'?policy_revision='+revision,headers=self.headers)
            self.assertEqual(result.status_code,200,result.json)
            data=result.json['data']
            self.assertEqual(len(data['records']),data['source_count'])
            self.assertNotIn('totals',data)
            unsigned={k:v for k,v in data.items() if k not in ('snapshot','complete','observed_at')}
            self.assertEqual(data['snapshot'],hashlib.sha256(json.dumps(unsigned,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest())
            if kind=='cash':
                current=self.client.get('/api/v1/cash/sessions?limit=5',headers=self.headers).json['data']['active_session']
                if current is None:self.assertEqual(data['records'],[])
                else:
                    self.assertEqual(data['records'][0]['entry_kind'],'opening')
                    amount=sum((1 if r['direction']=='in' else -1)*int(r['amount_paise']) for r in data['records'])
                    self.assertEqual(amount,current['expected_paise'])
        with self.engine.connect() as db:
            self.assertEqual([db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')],before)


    def test_normal_entity_generations_match_canonical_reads_and_isolate_unchanged_business_tables(self):
        from app.modules.sync.module_sources import FEATURES
        import hashlib, json
        with self.engine.connect() as db:
            original_features=set(db.execute(text('SELECT feature_id FROM org_features')).scalars())
            original_entitlements=set(db.execute(text('SELECT feature_id FROM org_plan_entitlements WHERE plan_id=2')).scalars())
        def restore_fixture_catalog():
            # This class owns the disposable schema. Remove only catalog rows
            # seeded by this case so later fixture builders remain independent.
            with self.engine.begin() as db:
                current=set(db.execute(text('SELECT feature_id FROM org_features')).scalars())
                entitlements=set(db.execute(text('SELECT feature_id FROM org_plan_entitlements WHERE plan_id=2')).scalars())
                for fid in entitlements-original_entitlements:
                    db.execute(text('DELETE FROM org_plan_entitlements WHERE plan_id=2 AND feature_id=:fid'),{'fid':fid})
                for fid in current-original_features:
                    db.execute(text('DELETE FROM org_features WHERE feature_id=:fid'),{'fid':fid})
        self.addCleanup(restore_fixture_catalog)
        with self.engine.begin() as db:
            for code in sorted({f for features in FEATURES.values() for f in features}):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'EntitySource',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            before=[db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')]
        revision=self.client.get('/api/v1/business/capabilities',headers=self.headers).json['data']['policy_revision']
        for domain in FEATURES:
            with self.subTest(domain=domain):
                url='/api/v1/sync/operational/entities/'+domain+'?policy_revision='+revision
                result=self.client.get(url,headers=self.headers)
                self.assertEqual(result.status_code,200,result.json)
                data=result.json['data']
                self.assertEqual(data['scope'],dict(tenant_id=7,branch_id=11,device_id=101,user_id=31))
                self.assertEqual(data['source_count'],len(data['records']))
                for row in data['records']:
                    expected=hashlib.sha256(json.dumps(dict(entity_id=row['entity_id'],record=row['record']),sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
                    self.assertEqual(row['sha256'],expected)
                    self.assertNotIn('authorization',row['record'])
                if domain=='inventory':
                    live=self.client.get('/api/v1/inventory/catalog?limit=100',headers=self.headers).json['data']['products']
                    self.assertEqual([r['record'] for r in data['records']],live)
                if domain=='purchases':
                    for row in data['records']:
                        self.assertEqual(row['record'],self.get('/'+str(row['entity_id'])).json['data']['document'])
                if data['records']:
                    first=self.client.get(url+'&limit=1',headers=self.headers).json['data']
                    if first['has_more']:
                        continuation='&limit=100&after_id='+str(first['next_after_id'])+'&expected_snapshot='+first['snapshot']+'&expected_cursor='+str(first['server_cursor'])
                        tail=self.client.get(url+continuation,headers=self.headers)
                        self.assertEqual(tail.status_code,200,tail.json)
                        self.assertEqual(first['records']+tail.json['data']['records'],data['records'])
        # Owned disposable schema only: model a host that has not applied the
        # optional branding migration, then restore the exact table in finally.
        from app.modules.business_counter.preferences import receipt_footer
        with self.engine.begin() as db:
            db.execute(text('RENAME TABLE org_branch_preferences TO qa_saved_branch_preferences'))
        try:
            with self.engine.connect() as db:
                self.assertIsNone(receipt_footer(db, {'tid': 7, 'bid': 11}))
            result=self.client.get('/api/v1/sync/operational/entities/sale_receipts?policy_revision='+revision,headers=self.headers)
            self.assertEqual(result.status_code,200,result.json)
        finally:
            with self.engine.begin() as db:
                db.execute(text('RENAME TABLE qa_saved_branch_preferences TO org_branch_preferences'))
        with self.engine.connect() as db:
            self.assertEqual([db.execute(text('SELECT COUNT(*) FROM '+table)).scalar() for table in ('ops_documents','fin_payments','fin_cash_entries','inv_stock_movements','ops_sync_operations')],before)


    def test_zzzzzzzz_retained_cash_expense_sources_and_exact_raw_report_generation(self):
        with self.engine.begin() as db:
            for code in ('cash.view','cash.ledger','reports.view','reports.cashbook','reports.date_range'):
                db.execute(text("INSERT INTO org_features(feature_code,feature_name,feature_group,min_plan_level) SELECT :code,:code,'CashRead',1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:code)"),{'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code ON DUPLICATE KEY UPDATE is_enabled=1'),{'code':code})
            sid=db.execute(text("INSERT INTO fin_cash_sessions(tenant_id,branch_id,opened_by_user_id,opening_amount,counted_close_amount,session_status) VALUES(7,11,31,100,75,'closed')")).lastrowid
            eid=db.execute(text("""INSERT INTO fin_expenses(tenant_id,branch_id,expense_code,category_code,expense_name,
                amount,tax_amount,expense_status,paid_method,paid_at,expense_at,created_by_user_id)
                VALUES(7,11,'NATIVE-PAID-READ','OPS','Disposable paid reference',25,0,'paid','cash',
                '2026-11-01 10:00:00','2026-11-01 10:00:00',31)""")).lastrowid
            cid=db.execute(text("""INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,
                direction,amount,source_expense_id,entered_by_user_id,entry_at)
                VALUES(:sid,7,11,'native-expense-read','expense','out',25,:eid,31,'2026-11-01 10:00:00')"""),{'sid':sid,'eid':eid}).lastrowid
        revision=self.client.get('/api/v1/business/capabilities',headers=self.headers).json['data']['policy_revision']
        feed=self.client.get('/api/v1/sync/operational/entities/cash_sessions?policy_revision='+revision,headers=self.headers)
        self.assertEqual(feed.status_code,200,feed.json)
        retained=next(r['record'] for r in feed.json['data']['records'] if r['entity_id']==sid)
        self.assertNotIn('expected_paise',retained)
        self.assertEqual(retained['entries'][0]['entry_id'],cid)
        report=self.client.get('/api/v1/sync/operational/entities/report_cashbook?policy_revision='+revision,headers=self.headers)
        self.assertEqual(report.status_code,200,report.json)
        self.assertNotIn('totals',report.json['data']['records'][0]['record'])
        with self.engine.begin() as db:
            db.execute(text("UPDATE fin_expenses SET paid_method='upi' WHERE expense_id=:id"),{'id':eid})
        self.assertEqual(self.client.get('/api/v1/sync/operational/entities/cash_sessions?policy_revision='+revision,headers=self.headers).status_code,409)


    def test_zzzzzzzzzz_replacement_claim_race_and_key_failure_are_atomic(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.core.errors import ApiError
        from app.modules.platform_admin.management import new_key
        key, digest = new_key()
        with self.engine.begin() as db:
            source = db.execute(text('SELECT * FROM org_devices WHERE device_id=102')).mappings().one()
            self.assertEqual(source['status'], 'active')
            self.assertIsNotNone(source['activation_claimed_at'])
            old_wrapped = db.execute(text('SELECT wrapped_key FROM org_device_sqlite_keys WHERE device_id=102')).scalar_one()
            target = db.execute(text("""INSERT INTO org_devices
                (tenant_id,branch_id,license_id,install_key_digest,platform,device_label,status,activated_at,replaces_device_id)
                VALUES(:tid,:bid,:lid,:digest,:platform,'Synthetic replacement','active',UTC_TIMESTAMP(),102)"""),
                dict(tid=source['tenant_id'], bid=source['branch_id'], lid=source['license_id'], digest=digest,
                     platform=source['platform'])).lastrowid
        body = dict(email=self.fixture_credentials['email'], password=self.fixture_credentials['password'],
            activation_key=self.fixture_credentials['activation_key'], installation_key=key,
            platform=source['platform'], installation_instance_id=str(uuid4()), activation_request_id=str(uuid4()))
        with patch.object(devices, 'wrap_device_key', side_effect=RuntimeError('synthetic key failure')):
            with self.assertRaises(RuntimeError):
                devices.activate(body)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT status FROM org_devices WHERE device_id=102')).scalar_one(), 'active')
            self.assertIsNone(db.execute(text('SELECT activation_claimed_at FROM org_devices WHERE device_id=:id'), {'id': target}).scalar_one())
        rival = {**body, 'installation_instance_id': str(uuid4()), 'activation_request_id': str(uuid4())}
        def attempt(payload):
            try:
                return devices.activate(payload)
            except ApiError as error:
                return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (body, rival)))
        winners = [r for r in results if isinstance(r, dict)]
        self.assertEqual(len(winners), 1)
        self.assertIn('DEVICE_ALREADY_ACTIVATED', results)
        self.assertEqual(winners[0]['device_id'], target)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT status FROM org_devices WHERE device_id=102')).scalar_one(), 'revoked')
            self.assertEqual(db.execute(text('SELECT wrapped_key FROM org_device_sqlite_keys WHERE device_id=102')).scalar_one(), old_wrapped)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_auth_sessions WHERE device_id=102 AND revoked_at IS NULL')).scalar_one(), 0)
            self.assertNotEqual(db.execute(text('SELECT wrapped_key FROM org_device_sqlite_keys WHERE device_id=:id'), {'id': target}).scalar_one(), old_wrapped)


if __name__ == '__main__':
    unittest.main()
