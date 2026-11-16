"""Normal Purchase draft/receiving over real routes; no QA permissions or flags."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_reads as read_fixture


class PurchaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = read_fixture.PurchaseReadTests()
        self.base.setUp()
        self.engine, self.client = self.base.engine, self.base.client
        self.sequence = 0
        self.headers = {'Authorization': 'Bearer fixture'}
        for fid, code in ((501, 'supplier.view'), (502, 'purchase.create'),
                          (503, 'purchase.draft_edit'), (504, 'purchase.draft_cancel'),
                          (505, 'purchase.receive_post'), (506, 'inventory.view')):
            self.base.sql("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only) "
                          "VALUES(" + str(fid) + ",'" + code + "','active',0)")
            self.base.sql('INSERT INTO org_plan_entitlements VALUES(2,' + str(fid) + ',1)')
        self.base.sql("UPDATE mst_suppliers SET status='active' WHERE supplier_id=2002")
        self.base.sql('INSERT INTO inv_stock_balances VALUES(7,11,10,0,0)')

    def tearDown(self):
        self.base.tearDown()

    def operation(self, action='draft_create', *, original=None, version=0, payload=None):
        self.sequence += 1
        return dict(operation_id=str(uuid4()), local_sequence=self.sequence, actor_user_id=31,
            action=action, client_document_id=original['client_document_id'] if original else str(uuid4()),
            document_id=original['document_id'] if original else None, expected_version=version,
            payload=payload if payload is not None else {'supplier_id': 2002, 'invoice': 'NEW-' + str(self.sequence),
                'lines': [{'product_id': 10, 'quantity': '2', 'unit_price_paise': 1200}]})

    def post(self, operation):
        return self.client.post('/api/v1/purchases/operations', json=operation, headers=self.headers)

    def create(self):
        operation = self.operation()
        response = self.post(operation)
        self.assertEqual(response.status_code, 200, response.json)
        return {**operation, 'document_id': response.json['data']['document_id']}, response.json['data']

    def test_owner_on_each_plan_drafts_edit_cancel_and_full_receive_exactly_once(self):
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            with self.subTest(plan=plan):
                self.base.sql("UPDATE org_plans SET plan_code='" + plan + "'")
                original, saved = self.create()
                self.assertEqual((saved['status'], saved['record_version']), ('draft', 1))
                detail = self.base.get('/' + str(original['document_id'])).json['data']['document']
                self.assertEqual(detail['client_document_id'], original['client_document_id'])
                self.assertEqual(detail['grand_total_paise'], 2400)
                edit = self.operation('draft_edit', original=original, version=1,
                    payload={'supplier_id': 2002, 'invoice': detail['invoice_number'],
                             'lines': [{'product_id': 10, 'quantity': '3', 'unit_price_paise': 1250}]})
                self.assertEqual(self.post(edit).status_code, 200)
                with self.engine.connect() as db:
                    stock_version = db.execute(text('SELECT balance_version FROM inv_stock_balances')).scalar()
                    before = db.execute(text('SELECT on_hand_qty FROM inv_stock_balances')).scalar()
                    moves = db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar()
                receive = self.operation('receive_full', original=original, version=2,
                    payload={'stock_versions': [{'product_id': 10, 'balance_version': stock_version}]})
                received = self.post(receive)
                self.assertEqual(received.status_code, 200, received.json)
                self.assertEqual(received.json['data']['status'], 'posted')
                self.assertTrue(self.post(receive).json['data']['replayed'])
                receipt = self.client.get('/api/v1/purchases/receipts/' + receive['operation_id'], headers=self.headers)
                self.assertEqual(receipt.status_code, 200)
                self.assertEqual(receipt.json['data']['request_sha256'], received.json['data']['request_sha256'])
                with self.engine.connect() as db:
                    self.assertEqual(float(db.execute(text('SELECT on_hand_qty FROM inv_stock_balances')).scalar()), float(before) + 3)
                    self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(), moves + 1)
                    self.assertEqual(db.execute(text('SELECT count(*) FROM fin_payments')).scalar(), 2)  # Original synthetic fixture, no settlement added.
                forbidden = self.operation('draft_cancel', original=original, version=3, payload={})
                self.assertEqual(self.post(forbidden).status_code, 409)
                another, _ = self.create()
                cancel = self.operation('draft_cancel', original=another, version=1, payload={})
                self.assertEqual(self.post(cancel).status_code, 200)
                self.assertTrue(self.post(cancel).json['data']['replayed'])

    def test_stock_stale_version_and_late_receipt_failure_rollback(self):
        original, _ = self.create()
        stale = self.operation('receive_full', original=original, version=1,
            payload={'stock_versions': [{'product_id': 10, 'balance_version': 99}]})
        self.assertEqual(self.post(stale).status_code, 409)
        current = self.operation('receive_full', original=original, version=1,
            payload={'stock_versions': [{'product_id': 10, 'balance_version': 0}]})
        def fail(connection, clause, *args):
            if str(clause).startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic receipt failure')
        event.listen(self.engine, 'before_execute', fail)
        try:
            self.assertEqual(self.post(current).status_code, 500)
        finally:
            event.remove(self.engine, 'before_execute', fail)
        self.assertEqual(self.base.get('/' + str(original['document_id'])).json['data']['document']['doc_status'], 'draft')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(), 0)
            self.assertEqual(db.execute(text('SELECT on_hand_qty FROM inv_stock_balances')).scalar(), 0)
        self.assertEqual(self.post(current).status_code, 200)

    def test_staff_can_explicitly_draft_but_unapproved_posting_is_denied(self):
        for role in ('manager', 'senior_employee'):
            self.base.sql("UPDATE org_user_branches SET role_code='" + role + "'")
            self.base.sql('DELETE FROM org_tenant_role_permissions')
            self.assertEqual(self.post(self.operation()).status_code, 403)
            for fid in (500, 501, 502, 505):
                self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'" + role + "'," + str(fid) + ',1)')
            original, _ = self.create()
            receive = self.operation('receive_full', original=original, version=1,
                payload={'stock_versions': [{'product_id': 10, 'balance_version': 0}]})
            response = self.post(receive)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json['error']['details']['reason_code'], 'POSTING_POLICY_UNAPPROVED')
        self.base.sql("UPDATE org_user_branches SET role_code='employee'")
        self.base.sql('DELETE FROM org_tenant_role_permissions')
        for fid in (500, 501, 502, 505):
            self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee'," + str(fid) + ',1)')
        self.assertEqual(self.base.get().status_code, 200)
        self.assertEqual(self.post(self.operation()).json['error']['details']['reason_code'], 'ROLE_ACTION_RESTRICTED')
        self.assertEqual(self.post(receive).status_code, 403)

    def test_invalid_partial_tax_cross_scope_and_replaced_identity_deny(self):
        original, _ = self.create()
        partial = self.operation('receive_full', original=original, version=1, payload={'stock_versions': []})
        self.assertEqual(self.post(partial).status_code, 400)
        tax = self.operation()
        tax['payload']['tax_paise'] = 1
        self.assertEqual(self.post(tax).status_code, 400)
        foreign = self.operation('draft_cancel', original={**original, 'document_id': 3}, version=1, payload={})
        self.assertEqual(self.post(foreign).status_code, 404)
        same_id = {**original, 'document_id': None, 'payload': {**original['payload'], 'invoice': 'CHANGED'}}
        self.assertEqual(self.post(same_id).status_code, 409)
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,500,0)')
        self.assertEqual(self.post(self.operation()).status_code, 403)

    def test_normal_catalog_requires_inventory_grant_and_reports_verified_stock(self):
        result = self.client.get('/api/v1/inventory/catalog?barcode=123', headers=self.headers)
        self.assertEqual(result.status_code, 200, result.json)
        products = result.json['data']['products']
        self.assertEqual([p['product_id'] for p in products], [10])
        self.assertEqual((products[0]['tenant_id'], products[0]['branch_id']), (7, 11))
        self.assertEqual((products[0]['on_hand_quantity'], products[0]['balance_version']), ('0.000', 0))
        self.base.sql('UPDATE inv_stock_balances SET on_hand_qty=9')
        result = self.client.get('/api/v1/inventory/catalog', headers=self.headers)
        self.assertIsNone(result.json['data']['products'][0]['on_hand_quantity'])
        self.assertFalse(result.json['data']['products'][0]['stock_reconciled'])
        self.base.sql('DELETE FROM org_plan_entitlements WHERE feature_id=506')
        self.assertEqual(self.client.get('/api/v1/inventory/catalog', headers=self.headers).status_code, 403)
        self.assertEqual(self.client.get('/api/v1/inventory/catalog?branch_id=12', headers=self.headers).status_code, 400)
