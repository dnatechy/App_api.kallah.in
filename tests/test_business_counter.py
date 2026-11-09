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
        self.assertEqual((detail['status'], detail['posted_at'], detail['payments'][0]['status']), ('draft', None, 'pending'))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_cash_entries')).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements WHERE movement_type='sale_out'")).scalar(), 0)
        self.assertEqual(self.post(self.op('sale_upi_confirm', {'document_id': doc})).status_code, 400)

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
