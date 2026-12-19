"""Order lifecycle and atomic one-time cash invoice, with no reservation/advance."""
import unittest
from sqlalchemy import text, event
import test_business_counter as fixture

LINE = {'product_id': 10, 'quantity': '1', 'unit_price_paise': 1200, 'product_version': 1}


class OrderWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.CounterTests()
        self.base.setUp()
        self.client, self.engine = self.base.client, self.base.engine
        with self.engine.begin() as db:
            # source_document_id already exists in CounterTests.
            db.execute(text('ALTER TABLE ops_documents ADD COLUMN order_stage VARCHAR(24)'))
            for fid, code in enumerate(('orders.view', 'orders.order_queue'), 7800):
                if db.execute(text('SELECT 1 FROM org_features WHERE feature_code=:code'), {'code': code}).first():
                    continue
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,1)"), {'id': fid, 'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
            db.execute(text("UPDATE org_features SET min_plan_level=3 WHERE feature_code IN ('orders.preparation_queue','orders.order_to_invoice')"))
        self.sequence = 40000

    def tearDown(self):
        self.base.tearDown()

    def op(self, kind, payload):
        self.sequence += 1
        from uuid import uuid4
        return dict(operation_id=str(uuid4()), local_sequence=self.sequence, actor_user_id=31, kind=kind, payload=payload)

    def post(self, op):
        return self.base.post(op)

    def get(self, path):
        return self.base.get(path)

    def create(self):
        op = self.op('order_create', {'customer_id': None, 'lines': [LINE]})
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        return op, result.json['data']['entity_id']

    def accept(self, oid, version=1):
        op = self.op('order_accept', {'order_id': oid, 'expected_version': version})
        self.assertEqual(self.post(op).status_code, 200)

    def checkout(self, oid, version=2):
        opened = self.post(self.op('cash_open', {'opening_paise': 0}))
        self.assertEqual(opened.status_code, 200, opened.json)
        cash = self.get('/cash/sessions').json['data']['active_session']
        return self.op('order_convert_cash', {'order_id': oid, 'expected_version': version, 'session_id': cash['session_id'], 'expected_snapshot': cash['snapshot'], 'lines': [{**LINE, 'balance_version': 1}]})

    def state(self):
        with self.engine.connect() as db:
            return {table: db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar() for table in ('ops_documents', 'fin_payments', 'fin_cash_entries', 'inv_stock_movements')}

    def test_create_accept_cash_invoice_once_with_original_order_link_and_stock_once(self):
        before = self.state()
        original, oid = self.create()
        self.assertTrue(self.post(original).json['data']['replayed'])
        self.assertEqual(self.state(), {**before, 'ops_documents': before['ops_documents'] + 1})
        detail = self.get('/orders/' + str(oid)).json['data']['order']
        self.assertEqual((detail['doc_status'], detail['order_stage'], detail['total_paise']), ('draft', 'new', 1200))
        self.assertEqual(len(detail['lines']), 1)
        self.accept(oid)
        checkout = self.checkout(oid)
        response = self.post(checkout)
        self.assertEqual(response.status_code, 200, response.json)
        sale = response.json['data']['sale_document_id']
        self.assertTrue(self.post(checkout).json['data']['replayed'])
        self.assertEqual(self.post(self.op('order_convert_cash', {**checkout['payload'], 'expected_version': 3})).status_code, 409)
        final = self.get('/orders/' + str(oid)).json['data']['order']
        self.assertEqual((final['record_version'], final['doc_status'], final['order_stage'], final['linked_sale_id']), (3, 'posted', 'fulfilled', sale))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT source_document_id FROM ops_documents WHERE document_id=:sale'), {'sale': sale}).scalar(), oid)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements WHERE document_id=:sale'), {'sale': sale}).scalar(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_payments WHERE document_id=:sale'), {'sale': sale}).scalar(), 1)
        self.assertEqual(self.get('/cash/sessions').json['data']['active_session']['expected_paise'], 1200)
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).json['data']['record_version'], 1)

    def test_draft_versions_prepare_ready_cancel_preserve_lines_without_reservation(self):
        original, oid = self.create()
        update = self.op('order_update', {'order_id': oid, 'expected_version': 1, 'customer_id': None, 'lines': [{**LINE, 'quantity': '2'}]})
        self.assertEqual(self.post(update).status_code, 200)
        self.assertEqual(self.post(self.op('order_update', update['payload'])).status_code, 409)
        self.accept(oid, 2)
        self.assertEqual(self.post(self.op('order_update', {**update['payload'], 'expected_version': 3})).status_code, 409)
        for version, kind in [(3, 'order_prepare'), (4, 'order_ready'), (5, 'order_cancel')]:
            result = self.post(self.op(kind, {'order_id': oid, 'expected_version': version}))
            self.assertEqual(result.status_code, 200, result.json)
        detail = self.get('/orders/' + str(oid)).json['data']['order']
        self.assertEqual((detail['doc_status'], detail['total_paise'], len(detail['lines'])), ('cancelled', 2400, 1))
        self.assertEqual(self.post(self.op('order_accept', {'order_id': oid, 'expected_version': 6})).status_code, 409)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements WHERE document_id=:id'), {'id': oid}).scalar(), 0)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_payments WHERE document_id=:id'), {'id': oid}).scalar(), 0)

    def test_no_partial_advance_scope_injection_or_changed_quote_conversion(self):
        self.assertEqual(self.post(self.op('order_create', {'customer_id': None, 'lines': [LINE], 'table_id': 9})).status_code, 400)
        self.assertEqual(self.post(self.op('order_create', {'customer_id': 999, 'lines': [LINE]})).status_code, 404)
        _, oid = self.create()
        self.assertEqual(self.get('/orders?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/orders/999').status_code, 404)
        self.assertEqual(self.get('/orders?status=unknown').status_code, 400)
        self.accept(oid)
        checkout = self.checkout(oid)
        self.assertEqual(self.post(self.op('order_convert_cash', {**checkout['payload'], 'lines': [{**LINE, 'quantity': '0.5', 'balance_version': 1}]})).status_code, 409)
        self.base.base.base.sql("UPDATE mst_branch_products SET selling_price=13 WHERE product_id=10")
        self.assertEqual(self.post(checkout).status_code, 409)
        self.assertEqual(self.get('/orders/' + str(oid)).json['data']['order']['doc_status'], 'confirmed')

    def test_late_receipt_failure_rolls_back_invoice_stock_cash_and_order_then_replays_once(self):
        _, oid = self.create()
        self.accept(oid)
        checkout, before = self.checkout(oid), self.state()
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic order conversion receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(checkout).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.get('/orders/' + str(oid)).json['data']['order']['record_version'], 2)
        self.assertEqual(self.post(checkout).status_code, 200)
        self.assertTrue(self.post(checkout).json['data']['replayed'])

    def test_plan_role_parent_branch_and_receipt_revocation_are_current(self):
        self.base.base.base.sql("UPDATE org_plans SET plan_code='mini'")
        original, oid = self.create()
        self.accept(oid)
        checkout = self.checkout(oid)
        self.assertEqual(self.post(checkout).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_branch_feature_overrides SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='orders.view'"))
        self.assertEqual(self.get('/orders').status_code, 403)
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
            db.execute(text("UPDATE org_plans SET plan_code='gold'"))
            db.execute(text("UPDATE org_user_branches SET role_code='manager'"))
        candidate = self.op('order_create', {'customer_id': None, 'lines': [LINE]})
        self.assertEqual(self.post(candidate).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions(tenant_id,branch_id,user_id,role_code,feature_id,is_allowed) SELECT 7,11,31,'manager',feature_id,1 FROM org_features WHERE feature_code IN ('orders.view','orders.create','inventory.view')"))
        self.assertEqual(self.post(candidate).status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions(tenant_id,branch_id,user_id,role_code,feature_id,is_allowed) SELECT 7,11,31,'manager',feature_id,0 FROM org_features WHERE feature_code='orders.create'"))
        self.assertEqual(self.post(candidate).status_code, 403)
        self.assertEqual(self.get('/business/receipts/' + candidate['operation_id']).status_code, 403)
