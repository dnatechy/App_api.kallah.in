"""Real normal routes/SQL transactions with synthetic, disposable branch data."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_workflow as purchase_fixture
from app.modules.business_counter.service import FEATURES


class CounterTests(unittest.TestCase):
    def setUp(self):
        self.base = purchase_fixture.PurchaseWorkflowTests()
        self.base.setUp()
        self.client, self.engine = self.base.client, self.base.engine
        self.headers = self.base.headers
        self.sequence = 100
        features = set(f for values in FEATURES.values() for f in values) | {
            'sales.view', 'sales.history', 'sales.receipt_view', 'cash.view', 'cash.ledger',
            'inventory.stock_history', 'sales.customer_attach', 'customer.view'}
        with self.engine.begin() as db:
            # The shared purchase SQLite fixture is intentionally smaller than
            # the production KALLAH SQL dump. Normal Sales corrections need
            # these existing production fields; add them only in disposable QA.
            for ddl in (
                'ALTER TABLE ops_documents ADD COLUMN source_document_id BIGINT',
                'ALTER TABLE ops_documents ADD COLUMN updated_at DATETIME',
                'ALTER TABLE fin_payments ADD COLUMN provider_name VARCHAR(40)',
                'ALTER TABLE fin_payments ADD COLUMN payment_reference VARCHAR(100)',
                'ALTER TABLE fin_payments ADD COLUMN updated_at DATETIME',
            ):
                db.execute(text(ddl))
            for fid, feature in enumerate(sorted(features), 600):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only) VALUES(:fid,:code,'active',0)"), {'fid': fid, 'code': feature})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:fid,1)'), {'fid': fid})
        # Authoritative stock IN comes from a normal received Purchase.
        operation, _ = self.base.create()
        receive = self.base.operation('receive_full', original=operation, version=1,
                                      payload={'stock_versions': [{'product_id': 10, 'balance_version': 0}]})
        result = self.base.post(receive)
        self.assertEqual(result.status_code, 200, result.json)

    def tearDown(self):
        self.base.tearDown()

    def op(self, kind, payload):
        self.sequence += 1
        return {'operation_id': str(uuid4()), 'local_sequence': self.sequence, 'actor_user_id': 31, 'kind': kind, 'payload': payload}

    def post(self, op):
        return self.client.post('/api/v1/business/operations', json=op, headers=self.headers)

    def get(self, path):
        return self.client.get('/api/v1' + path, headers=self.headers)

    def cash(self):
        result = self.get('/cash/sessions')
        self.assertEqual(result.status_code, 200, result.json)
        return result.json['data']['sessions'][0]

    def sale(self, *, pending=False):
        payload = {'customer_id': None, 'lines': [{'product_id': 10, 'quantity': '1', 'unit_price_paise': 1200,
                                                  'balance_version': 1, 'product_version': 1}]}
        if not pending:
            cash = self.cash()
            payload.update(session_id=cash['session_id'], expected_snapshot=cash['snapshot'])
        return self.op('sale_upi_pending' if pending else 'sale_cash', payload)

    def test_other_five_module_directories_only_read_authorized_branch_records(self):
        with self.engine.begin() as db:
            db.execute(text("""CREATE TABLE ops_assets (
                asset_id BIGINT,tenant_id BIGINT,branch_id BIGINT,
                asset_code VARCHAR(50),asset_name VARCHAR(140),
                category_code VARCHAR(40),asset_status VARCHAR(24),
                purchase_cost DECIMAL(14,2),warranty_until DATE)"""))
            db.execute(text("""CREATE TABLE fin_expenses (
                expense_id BIGINT,tenant_id BIGINT,branch_id BIGINT,
                expense_code VARCHAR(50),expense_name VARCHAR(120),
                expense_status VARCHAR(24),amount DECIMAL(14,2),expense_at DATETIME)"""))
            db.execute(text("""CREATE TABLE ana_branch_daily_summary (
                tenant_id BIGINT,branch_id BIGINT,summary_date DATE,
                sales_count BIGINT,sales_total_amount DECIMAL(14,2),
                purchase_total_amount DECIMAL(14,2),
                expense_paid_amount DECIMAL(14,2),refreshed_at DATETIME)"""))
            db.execute(text("""INSERT INTO ops_assets VALUES
                (100,7,11,'A-1','Branch boiler','equipment','active',5000,'2027-01-01'),
                (101,7,12,'A-2','Foreign branch secret','equipment','active',6000,NULL)"""))
            db.execute(text("""INSERT INTO fin_expenses VALUES
                (100,7,11,'E-1','Cleaning supplies','paid',50,'2026-11-01'),
                (101,8,11,'E-2','Foreign tenant secret','paid',100,'2026-11-01')"""))
            db.execute(text("""INSERT INTO ana_branch_daily_summary VALUES
                (7,11,'2026-11-01',2,75,1625,43,'2026-11-05'),
                (7,12,'2026-11-01',999,9999,0,0,'2026-11-05')"""))
            for fid, feature in enumerate(
                ('assets.view','expense.view','orders.view','returns.view','reports.view'), 800):
                db.execute(text("""INSERT INTO org_features
                    (feature_id,feature_code,status,is_system_owner_only,min_plan_level)
                    SELECT :fid,:feature,'active',0,1 WHERE NOT EXISTS(SELECT 1 FROM org_features WHERE feature_code=:feature)"""),
                    {'fid': fid, 'feature': feature})
                db.execute(text('INSERT INTO org_plan_entitlements SELECT 2,f.feature_id,1 FROM org_features f WHERE f.feature_code=:code AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=f.feature_id)'), {'code': feature})
        for module in ('assets','expenses','orders','returns'):
            with self.subTest(module=module):
                response = self.get('/business/directories/' + module + '?limit=10')
                self.assertEqual(response.status_code, 200, response.json)
                self.assertEqual(response.json['data']['authorization']['permission'],
                                 {'assets':'assets.view','expenses':'expense.view','orders':'orders.view',
                                  'returns':'returns.view','reports':'reports.view'}[module])
        self.assertEqual(self.get('/business/directories/assets').json['data']['records'][0]['title'], 'Branch boiler')
        self.assertEqual(self.get('/business/directories/expenses').json['data']['records'][0]['amount_paise'], 5000)
        legacy = self.get('/business/directories/reports')
        self.assertEqual(legacy.status_code, 410)
        self.assertEqual(legacy.json['error']['code'], 'REPORT_ROUTE_REPLACED')
        self.assertNotIn('data', legacy.json)
        self.assertEqual(self.get('/business/directories/assets?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/business/directories/unknown').status_code, 404)
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO org_branch_feature_overrides
                VALUES(7,11,800,0)"""))
        self.assertEqual(self.get('/business/directories/assets').status_code, 403)

    def test_employee_directory_current_branch_and_permission_guard(self):
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE org_user_branches ADD COLUMN assignment_id BIGINT'))
            db.execute(text('UPDATE org_user_branches SET assignment_id=100 WHERE user_id=31'))
            db.execute(text("""INSERT INTO org_users(user_id,tenant_id,email,status)
                VALUES(32,7,'staff@example.test','active'),
                      (33,7,'secret@example.test','active')"""))
            db.execute(text("""INSERT INTO org_user_branches
                (assignment_id,user_id,tenant_id,branch_id,role_code,status,access_from,access_until)
                VALUES(101,32,7,11,'employee','active','2020-01-01',NULL),
                      (102,33,7,12,'manager','active','2020-01-01',NULL)"""))
            db.execute(text("""INSERT INTO org_features
                (feature_id,feature_code,status,is_system_owner_only,min_plan_level)
                VALUES(720,'employee.view','active',0,1)"""))
            db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,720,1)'))
        first = self.get('/employees?limit=1')
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(len(first.json['data']['employees']), 1)
        self.assertEqual(first.json['data']['employees'][0]['user_id'], 31)
        self.assertEqual(first.json['data']['next_after_assignment_id'], 100)
        next_page = self.get('/employees?after_assignment_id=100&limit=10')
        self.assertEqual([r['user_id'] for r in next_page.json['data']['employees']], [32])
        self.assertEqual(self.get('/employees?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/employees?search=secret').json['data']['employees'], [])
        self.assertEqual(self.get('/employees?search=staff').json['data']['employees'][0]['role_code'], 'employee')
        with self.engine.begin() as db:
            db.execute(text("""UPDATE org_plan_entitlements SET is_enabled=0
                WHERE feature_id=720"""))
        self.assertEqual(self.get('/employees').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1 WHERE feature_id=720'))
            db.execute(text("""INSERT INTO org_branch_feature_overrides
                VALUES(7,11,720,0)"""))
        self.assertEqual(self.get('/employees').status_code, 403)

    def test_customer_directory_is_branch_scoped_and_independent_of_sales_attach(self):
        # The disposable QA sqlite schema intentionally contains only a minimal
        # customer stub; add production fields for this isolated read contract.
        with self.engine.begin() as db:
            for column in (
                'customer_code VARCHAR(50)', 'customer_name VARCHAR(140)',
                'contact_name VARCHAR(120)', 'phone_e164 VARCHAR(20)',
                'email VARCHAR(191)', 'address_line VARCHAR(255)',
                'gstin VARCHAR(15)', 'marketing_opt_in INT DEFAULT 0',
                'record_version BIGINT DEFAULT 1', 'client_record_id VARCHAR(36)', 'marketing_opt_in_at DATETIME'):
                db.execute(text('ALTER TABLE mst_customers ADD COLUMN ' + column))
            for cid, tenant, branch, name, status in (
                (9001, 7, 11, 'Alpha Customer', 'active'),
                (9002, 7, 11, 'Beta Customer', 'disabled'),
                (9003, 7, 11, 'Archived Secret', 'deleted'),
                (9004, 7, 12, 'Other Branch Secret', 'active'),
                (9005, 8, 11, 'Other Tenant Secret', 'active')):
                db.execute(text("""INSERT INTO mst_customers
                    (customer_id,tenant_id,branch_id,status,customer_code,customer_name,
                     phone_e164,record_version)
                    VALUES(:cid,:tenant,:branch,:status,:code,:name,'+919900000000',1)"""),
                    {'cid': cid, 'tenant': tenant, 'branch': branch,
                     'status': status, 'name': name, 'code': 'C-' + str(cid)})
        page = self.get('/customers?limit=1')
        self.assertEqual(page.status_code, 200, page.json)
        rows = page.json['data']['customers']
        self.assertEqual([(r['customer_id'], r['customer_name']) for r in rows],
                         [(9001, 'Alpha Customer')])
        self.assertEqual(page.json['data']['next_after_customer_id'], 9001)
        next_page = self.get('/customers?after_customer_id=9001&limit=5')
        self.assertEqual([r['customer_id'] for r in next_page.json['data']['customers']], [9002])
        self.assertEqual(self.get('/customers?status=disabled').json['data']['customers'][0]['customer_id'], 9002)
        self.assertEqual(self.get('/customers?status=deleted').status_code, 400)
        self.assertEqual(self.get('/customers?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/customers/9004').status_code, 404)
        self.assertEqual(self.get('/customers/9003').status_code, 404)
        detail = self.get('/customers/9001')
        self.assertEqual(detail.status_code, 200, detail.json)
        self.assertEqual(detail.json['data']['customer']['phone_e164'], '+919900000000')
        self.assertEqual(detail.json['data']['authorization']['permission'], 'customer.view')
        with self.engine.begin() as db:
            db.execute(text("""UPDATE org_plan_entitlements SET is_enabled=0
                WHERE feature_id=(SELECT feature_id FROM org_features
                                  WHERE feature_code='sales.customer_attach')"""))
        self.assertEqual(self.get('/sales/customers').status_code, 403)
        self.assertEqual(self.get('/customers').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO org_branch_feature_overrides
                SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='customer.view'"""))
        self.assertEqual(self.get('/customers').status_code, 403)
        self.assertEqual(self.get('/customers/9001').status_code, 403)

    def test_normal_cash_sale_exact_stock_ledger_receipt_close_and_all_plans(self):
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            self.base.base.sql("UPDATE org_plans SET plan_code='" + plan + "'")
            self.assertEqual(self.get('/sales').status_code, 200)
            self.assertEqual(self.get('/cash/sessions').status_code, 200)
        opened = self.post(self.op('cash_open', {'opening_paise': 5000}))
        self.assertEqual(opened.status_code, 200, opened.json)
        op = self.sale()
        first = self.post(op)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(self.post(op).status_code, 200)
        self.assertEqual(self.cash()['expected_paise'], 6200)
        doc = first.json['data']['entity_id']
        detail = self.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual((detail['status'], detail['total_paise'], detail['payments'][0]['status']), ('posted', 1200, 'confirmed'))
        self.assertEqual(detail['lines'][0]['quantity'], '1.000')
        ledger = self.get('/cash/sessions/' + str(self.cash()['session_id']) + '/entries').json['data']
        self.assertEqual(len(ledger['entries']), 1)
        self.assertEqual(ledger['entries'][0]['document_id'], doc)
        stock = self.get('/inventory/movements/10').json['data']
        self.assertEqual(stock['on_hand_quantity'], '1.000')
        self.assertEqual([r['kind'] for r in stock['movements']], ['sale_out', 'purchase_in'])
        cash = self.cash()
        closed = self.post(self.op('cash_close', {'session_id': cash['session_id'], 'expected_snapshot': cash['snapshot'], 'counted_paise': 6100}))
        self.assertEqual(closed.status_code, 200, closed.json)
        self.assertEqual((self.cash()['status'], self.cash()['variance_paise']), ('closed', -100))
        self.assertEqual(self.get('/business/receipts/' + op['operation_id']).json['data']['request_sha256'], first.json['data']['request_sha256'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements WHERE movement_type='sale_out'")).scalar(), 1)

    def test_upi_stays_pending_without_stock_cash_or_manual_confirmation(self):
        op = self.sale(pending=True)
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json['data']['status'], 'upi_pending')
        self.assertEqual(self.post(op).status_code, 200)
        doc = result.json['data']['entity_id']
        detail = self.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual((detail['status'], detail['posted_at'], detail['payments'][0]['status']), ('confirmed', None, 'pending'))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_cash_entries')).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements WHERE movement_type='sale_out'")).scalar(), 0)
        self.assertEqual(self.post(self.op('sale_upi_confirm', {'document_id': doc})).status_code, 400)

    def test_device_sale_number_is_exact_idempotent_and_rejects_collision_without_writes(self):
        from datetime import datetime
        prefix = '21-S-' + datetime.now().strftime('%d%m%y') + '-'
        with self.engine.connect() as db:
            before_sales = db.execute(text("SELECT COUNT(*) FROM ops_documents WHERE doc_type='sale'")).scalar_one()
            before_payments = db.execute(text('SELECT COUNT(*) FROM fin_payments')).scalar_one()
        operation = self.sale(pending=True)
        operation['payload']['sale_number'] = prefix + '000'
        response = self.post(operation)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['data']['status'], 'upi_pending')
        again = self.post(operation)
        self.assertEqual(again.status_code, 200, again.json)
        self.assertEqual(again.json['data']['entity_id'], response.json['data']['entity_id'])
        receipt = self.get('/sales/' + str(response.json['data']['entity_id']))
        self.assertEqual(receipt.json['data']['document']['number'], prefix + '000')
        collision = self.sale(pending=True)
        collision['payload']['sale_number'] = prefix + '000'
        denied = self.post(collision)
        self.assertEqual(denied.status_code, 409, denied.json)
        self.assertEqual(denied.json['error']['code'], 'SALE_NUMBER_CONFLICT')
        for invalid in ('22-S-151126-001', '21-S-310226-001', '21-S-151126-1000', None, 123):
            bad = self.sale(pending=True)
            bad['payload']['sale_number'] = invalid
            result = self.post(bad)
            self.assertEqual(result.status_code, 400, (invalid, result.json))
        with self.engine.begin() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_documents WHERE doc_type='sale'")).scalar(), before_sales + 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_payments')).scalar(), before_payments + 1)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements WHERE movement_type='sale_out'")).scalar(), 0)
        next_bill = self.sale(pending=True)
        next_bill['payload']['sale_number'] = prefix + '001'
        self.assertEqual(self.post(next_bill).status_code, 200)

    def test_stale_cash_stock_price_insufficient_stock_scope_and_current_grants(self):
        self.assertEqual(self.post(self.op('cash_open', {'opening_paise': 5000})).status_code, 200)
        op = self.sale()
        for field, value, code in [('balance_version', 0, 'STOCK_VERSION_CONFLICT'), ('product_version', 2, 'PRICE_CHANGED'), ('quantity', '3', 'NEGATIVE_STOCK_BLOCKED')]:
            invalid = self.sale()
            invalid['payload']['lines'][0][field] = value
            response = self.post(invalid)
            self.assertEqual(response.json['error']['code'], code)
        cash = self.cash()
        move = self.op('cash_in', {'session_id': cash['session_id'], 'expected_snapshot': cash['snapshot'], 'amount_paise': 200, 'reason': 'Synthetic float'})
        self.assertEqual(self.post(move).status_code, 200)
        self.assertEqual(self.post(op).json['error']['code'], 'CASH_SNAPSHOT_CHANGED')
        self.assertEqual(self.post(move).status_code, 200)
        cash = self.cash()
        self.assertEqual(self.post(self.op('cash_out', {'session_id': cash['session_id'], 'expected_snapshot': cash['snapshot'], 'amount_paise': 999999, 'reason': 'Synthetic'})).status_code, 409)
        self.base.base.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=(SELECT feature_id FROM org_features WHERE feature_code='sales.post')")
        self.assertEqual(self.post(self.sale()).status_code, 403)
        self.assertEqual(self.get('/cash/sessions?branch_id=12').status_code, 400)
        self.assertEqual(self.get('/sales?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/sales/3').status_code, 404)

    def test_branch_price_and_availability_are_independent_versioned_permissions(self):
        price = self.op('branch_price', {'product_id': 10, 'expected_version': 1, 'selling_price_paise': 1350})
        self.assertEqual(self.post(price).status_code, 200)
        self.assertEqual(self.post(price).status_code, 200)
        self.assertEqual(self.post(self.op('branch_availability', {'product_id': 10, 'expected_version': 1, 'is_available': False})).status_code, 409)
        self.base.base.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=(SELECT feature_id FROM org_features WHERE feature_code='inventory.branch_availability_update')")
        self.assertEqual(self.post(self.op('branch_availability', {'product_id': 10, 'expected_version': 2, 'is_available': False})).status_code, 403)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT product_name FROM mst_products WHERE product_id=10')).scalar(), 'Tea')

    def test_late_receipt_failure_rolls_back_entire_cash_sale_and_same_id_retries(self):
        self.assertEqual(self.post(self.op('cash_open', {'opening_paise': 0})).status_code, 200)
        op = self.sale()
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic final receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(op).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.cash()['expected_paise'], 0)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements WHERE movement_type='sale_out'")).scalar(), 0)
        self.assertEqual(self.post(op).status_code, 200)
        self.assertEqual(self.cash()['expected_paise'], 1200)

    def test_current_employee_grants_branch_off_and_corrupt_payment_source_fail_closed(self):
        self.base.base.sql("UPDATE org_user_branches SET role_code='employee'")
        self.assertEqual(self.post(self.op('cash_open', {'opening_paise': 0})).status_code, 403)
        self.base.base.sql("INSERT INTO org_tenant_role_permissions SELECT 7,11,0,'employee',feature_id,1 FROM org_features")
        self.assertEqual(self.post(self.op('cash_open', {'opening_paise': 0})).status_code, 200)
        sale = self.sale()
        self.assertEqual(self.post(sale).status_code, 200)
        self.base.base.sql("INSERT INTO org_branch_feature_overrides SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='sales.view'")
        self.assertEqual(self.get('/sales').status_code, 403)
        self.assertEqual(self.post(sale).status_code, 403)
        self.base.base.sql("UPDATE fin_payments SET payment_status='pending' WHERE direction='in'")
        result = self.get('/cash/sessions')
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json['error']['code'], 'CASH_RECONCILIATION_REQUIRED')
