"""Sale change transport: bounded delta, scope, idempotency and same-ID edits.

Run with the existing disposable SQLite business-counter fixture. No test
mutates the production database.
"""
import hashlib
import json
import unittest

from sqlalchemy import text

import test_business_counter as fixture


class SaleChangesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.CounterTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.engine = self.fixture.engine
        self.revision = self.fixture.get('/business/capabilities').json['data']['policy_revision']

    def feed(self, cursor):
        return self.fixture.get(
            '/sync/operational/sales/changes?policy_revision=' + self.revision
            + '&cursor=' + str(cursor) + '&limit=100'
        )

    def watermark(self):
        with self.engine.connect() as db:
            return db.execute(text(
                'SELECT sync_revision FROM org_tenants WHERE tenant_id=7 AND branch_id=11'
            )).scalar_one()

    def test_same_id_versioned_note_correction_and_small_delta(self):
        opened = self.fixture.post(self.fixture.op('cash_open', {'opening_paise': 0}))
        self.assertEqual(opened.status_code, 200, opened.json)
        starting_cursor = self.watermark()
        posted = self.fixture.post(self.fixture.sale())
        self.assertEqual(posted.status_code, 200, posted.json)
        doc = posted.json['data']['entity_id']
        created = self.feed(starting_cursor)
        self.assertEqual(created.status_code, 200, created.json)
        page = created.json['data']
        self.assertEqual(page['scope'],
                         {'tenant_id': 7, 'branch_id': 11, 'device_id': 21, 'user_id': 31})
        self.assertEqual(len(page['changes']), 1)
        entry = page['changes'][0]
        self.assertEqual(entry['document_id'], doc)
        self.assertEqual(entry['actor_device_id'], 21)
        self.assertEqual(entry['actor_user_id'], 31)
        self.assertEqual(entry['record_version'], 1)
        self.assertEqual(entry['operation_kind'], 'post')
        for domain in ('summary', 'receipt'):
            packed = entry[domain]
            digest = hashlib.sha256(json.dumps(
                {'entity_id': doc, 'record': packed['record']},
                sort_keys=True, ensure_ascii=False, separators=(',', ':')
            ).encode()).hexdigest()
            self.assertEqual(digest, packed['sha256'])
        self.assertNotIn('lines', entry['summary']['record'])
        self.assertIn('lines', entry['receipt']['record'])
        self.assertEqual(self.feed(page['next_cursor']).json['data']['changes'], [])

        original = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        with self.engine.connect() as db:
            counts = [
                db.execute(text('SELECT COUNT(*) FROM ' + table +
                                ' WHERE tenant_id=7 AND branch_id=11 AND document_id=:doc'),
                           {'doc': doc}).scalar_one()
                for table in ('ops_document_items', 'fin_payments', 'inv_stock_movements')
            ]
        amendment = self.fixture.op('sale_metadata_update', {
            'document_id': doc, 'expected_version': original['record_version'],
            'customer_id': original['customer_id'], 'note': 'Corrected from device B',
        })
        updated = self.fixture.post(amendment)
        self.assertEqual(updated.status_code, 200, updated.json)
        self.assertEqual(updated.json['data']['entity_id'], doc)
        self.assertEqual(updated.json['data']['record_version'], 2)
        detail = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        for key in ('document_id', 'number', 'total_paise', 'posted_at', 'payments', 'lines'):
            self.assertEqual(detail[key], original[key], key)
        self.assertEqual(detail['note'], 'Corrected from device B')
        self.assertEqual(detail['record_version'], 2)
        with self.engine.connect() as db:
            self.assertEqual(counts, [
                db.execute(text('SELECT COUNT(*) FROM ' + table +
                                ' WHERE tenant_id=7 AND branch_id=11 AND document_id=:doc'),
                           {'doc': doc}).scalar_one()
                for table in ('ops_document_items', 'fin_payments', 'inv_stock_movements')
            ])
        changed = self.feed(page['next_cursor'])
        self.assertEqual(changed.status_code, 200, changed.json)
        actions = changed.json['data']['changes']
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]['document_id'], doc)
        self.assertEqual(actions[0]['operation_kind'], 'update')
        self.assertEqual(actions[0]['record_version'], 2)
        self.assertEqual(actions[0]['summary']['record']['note'], 'Corrected from device B')
        self.assertEqual(self.fixture.post(amendment).status_code, 200)  # same receipt
        self.assertEqual(self.feed(changed.json['data']['next_cursor']).json['data']['changes'], [])

        conflict = self.fixture.op('sale_metadata_update', {
            'document_id': doc, 'expected_version': 1,
            'customer_id': None, 'note': 'Old offline editor',
        })
        failed = self.fixture.post(conflict)
        self.assertEqual(failed.status_code, 409, failed.json)
        self.assertEqual(failed.json['error']['code'], 'SALE_VERSION_CONFLICT')
        self.assertEqual(self.fixture.get('/sales/' + str(doc)).json['data']['document']['note'],
                         'Corrected from device B')

    def test_pending_upi_draft_edit_updates_same_bill_amount_without_confirming_payment(self):
        start = self.watermark()
        made = self.fixture.post(self.fixture.sale(pending=True))
        self.assertEqual(made.status_code, 200, made.json)
        doc = made.json['data']['entity_id']
        before = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        # New UPI bills are recorded as confirmed even while funds are pending.
        # This status must be editable, with provider/stock guards still intact.
        self.assertEqual(before['status'], 'confirmed')
        self.assertEqual(before['payments'][0]['status'], 'pending')
        payment_id = before['payments'][0]['payment_id']
        self.assertEqual(before['total_paise'], 1200)
        with self.engine.connect() as db:
            stock_before = db.execute(text("""
                SELECT on_hand_qty,balance_version FROM inv_stock_balances
                WHERE tenant_id=7 AND branch_id=11 AND product_id=10
            """)).first()
        action = self.fixture.op('sale_draft_update', {
            'document_id': doc, 'expected_version': 1, 'customer_id': None,
            'note': 'Updated before payment confirmation',
            'lines': [{
                'product_id': 10, 'quantity': '2', 'unit_price_paise': 1200,
                'product_version': 1, 'balance_version': 1,
            }],
        })
        saved = self.fixture.post(action)
        self.assertEqual(saved.status_code, 200, saved.json)
        self.assertEqual(saved.json['data']['entity_id'], doc)
        self.assertEqual(saved.json['data']['record_version'], 2)
        after = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(after['document_id'], doc)
        self.assertEqual(after['number'], before['number'])
        self.assertEqual(after['status'], 'confirmed')
        self.assertEqual(after['record_version'], 2)
        self.assertEqual(after['total_paise'], 2400)
        self.assertEqual(after['lines'][0]['quantity'], '2.000')
        self.assertEqual(after['note'], 'Updated before payment confirmation')
        self.assertEqual(after['payments'][0]['payment_id'], payment_id)
        self.assertEqual(after['payments'][0]['amount_paise'], 2400)
        self.assertEqual(after['payments'][0]['status'], 'pending')
        with self.engine.connect() as db:
            self.assertEqual(stock_before, db.execute(text("""
                SELECT on_hand_qty,balance_version FROM inv_stock_balances
                WHERE tenant_id=7 AND branch_id=11 AND product_id=10
            """)).first())
            self.assertEqual(db.execute(text("""
                SELECT COUNT(*) FROM inv_stock_movements
                WHERE tenant_id=7 AND branch_id=11 AND document_id=:doc
            """), {'doc': doc}).scalar_one(), 0)
        replay = self.fixture.post(action)
        self.assertEqual(replay.status_code, 200, replay.json)
        stale = self.fixture.post(self.fixture.op('sale_draft_update', action['payload']))
        self.assertEqual(stale.status_code, 409, stale.json)
        self.assertEqual(stale.json['error']['code'], 'SALE_VERSION_CONFLICT')
        feed = self.feed(start)
        self.assertEqual(feed.status_code, 200, feed.json)
        self.assertEqual([e['operation_kind'] for e in feed.json['data']['changes']],
                         ['post', 'update'])
        self.assertEqual(feed.json['data']['changes'][-1]['summary']['record']['total_paise'], 2400)

    def test_older_upi_sale_in_legacy_draft_state_remains_cancellable(self):
        # Installations created before the POS status correction still hold
        # their original 'draft' enum. No bulk DB migration or Bill ID change.
        created = self.fixture.post(self.fixture.sale(pending=True))
        self.assertEqual(created.status_code, 200, created.json)
        doc = created.json['data']['entity_id']
        with self.engine.begin() as db:
            db.execute(text("""
                UPDATE ops_documents SET doc_status='draft'
                WHERE tenant_id=7 AND branch_id=11 AND document_id=:doc
            """), {'doc': doc})
        old = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(old['status'], 'draft')
        self.assertEqual(old['payments'][0]['status'], 'pending')
        cancelled = self.fixture.post(self.fixture.op('sale_cancel_pending', {
            'document_id': doc, 'expected_version': 1,
        }))
        self.assertEqual(cancelled.status_code, 200, cancelled.json)
        updated = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(updated['document_id'], doc)
        self.assertEqual(updated['status'], 'cancelled')
        self.assertEqual(updated['payments'][0]['status'], 'void')

    def test_pending_upi_provider_reference_blocks_edit_and_delete(self):
        created = self.fixture.post(self.fixture.sale(pending=True))
        self.assertEqual(created.status_code, 200, created.json)
        doc = created.json['data']['entity_id']
        with self.engine.begin() as db:
            db.execute(text("""
                UPDATE fin_payments SET provider_name='Paytm',
                  payment_reference='verified-provider-reference'
                WHERE tenant_id=7 AND branch_id=11 AND document_id=:doc
            """), {'doc': doc})
        draft = self.fixture.op('sale_draft_update', {
            'document_id': doc, 'expected_version': 1, 'customer_id': None,
            'note': 'Attempted edit', 'lines': [{
                'product_id': 10, 'quantity': '2', 'unit_price_paise': 1200,
                'product_version': 1, 'balance_version': 1,
            }],
        })
        edit = self.fixture.post(draft)
        self.assertEqual(edit.status_code, 409, edit.json)
        self.assertEqual(edit.json['error']['code'], 'UPI_PAYMENT_REVIEW_REQUIRED')
        delete = self.fixture.post(self.fixture.op('sale_cancel_pending', {
            'document_id': doc, 'expected_version': 1,
        }))
        self.assertEqual(delete.status_code, 409, delete.json)
        self.assertEqual(delete.json['error']['code'], 'SALE_DELETE_REQUIRES_REVERSAL')
        unchanged = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(unchanged['status'], 'confirmed')
        self.assertEqual(unchanged['record_version'], 1)
        self.assertEqual(unchanged['payments'][0]['status'], 'pending')

    def test_pending_upi_delete_is_versioned_and_never_physically_erases_bill(self):
        start = self.watermark()
        created = self.fixture.post(self.fixture.sale(pending=True))
        self.assertEqual(created.status_code, 200, created.json)
        doc = created.json['data']['entity_id']
        before = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(before['status'], 'confirmed')
        self.assertEqual(before['payments'][0]['status'], 'pending')
        pending_operation = self.fixture.op('sale_cancel_pending', {
            'document_id': doc, 'expected_version': 1,
        })
        cancelled = self.fixture.post(pending_operation)
        self.assertEqual(cancelled.status_code, 200, cancelled.json)
        self.assertEqual(cancelled.json['data']['entity_id'], doc)
        self.assertEqual(cancelled.json['data']['record_version'], 2)
        after = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(after['document_id'], doc)
        self.assertEqual(after['number'], before['number'])
        self.assertEqual(after['status'], 'cancelled')
        self.assertEqual(after['record_version'], 2)
        self.assertEqual(after['lines'], before['lines'])
        self.assertEqual(after['total_paise'], before['total_paise'])
        self.assertEqual(after['payments'][0]['status'], 'void')
        self.assertEqual(self.fixture.post(pending_operation).status_code, 200)
        self.assertEqual(self.fixture.post(self.fixture.op('sale_cancel_pending', {
            'document_id': doc, 'expected_version': 1,
        })).status_code, 409)
        changes = self.feed(start)
        self.assertEqual(changes.status_code, 200, changes.json)
        self.assertEqual(
            [row['operation_kind'] for row in changes.json['data']['changes']],
            ['post', 'delete'],
        )
        self.assertEqual(
            changes.json['data']['changes'][-1]['summary']['record']['status'],
            'cancelled',
        )

    def test_delete_rejects_confirmed_cash_without_stock_or_payment_mutation(self):
        opened = self.fixture.post(self.fixture.op('cash_open', {'opening_paise': 0}))
        self.assertEqual(opened.status_code, 200, opened.json)
        created = self.fixture.post(self.fixture.sale())
        self.assertEqual(created.status_code, 200, created.json)
        doc = created.json['data']['entity_id']
        before = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        with self.engine.connect() as db:
            stock_before = db.execute(text("""
                SELECT on_hand_qty,balance_version FROM inv_stock_balances
                WHERE tenant_id=7 AND branch_id=11 AND product_id=10
            """)).first()
            cash_before = db.execute(text("""
                SELECT COUNT(*) FROM fin_cash_entries e
                JOIN fin_payments p ON p.payment_id=e.source_payment_id
                WHERE p.tenant_id=7 AND p.branch_id=11 AND p.document_id=:doc
            """), {'doc': doc}).scalar_one()
        outcome = self.fixture.post(self.fixture.op('sale_cancel_pending', {
            'document_id': doc, 'expected_version': before['record_version'],
        }))
        self.assertEqual(outcome.status_code, 409, outcome.json)
        self.assertEqual(outcome.json['error']['code'], 'SALE_DELETE_REQUIRES_REVERSAL')
        after = self.fixture.get('/sales/' + str(doc)).json['data']['document']
        self.assertEqual(after, before)
        with self.engine.connect() as db:
            self.assertEqual(stock_before, db.execute(text("""
                SELECT on_hand_qty,balance_version FROM inv_stock_balances
                WHERE tenant_id=7 AND branch_id=11 AND product_id=10
            """)).first())
            self.assertEqual(cash_before, db.execute(text("""
                SELECT COUNT(*) FROM fin_cash_entries e
                JOIN fin_payments p ON p.payment_id=e.source_payment_id
                WHERE p.tenant_id=7 AND p.branch_id=11 AND p.document_id=:doc
            """), {'doc': doc}).scalar_one())

    def test_scope_capabilities_and_strict_parameters(self):
        self.assertEqual(self.fixture.get('/sync/operational/sales/changes').status_code, 409)
        for suffix in ('&tenant_id=8', '&cursor=-1', '&cursor=1&cursor=2',
                       '&limit=101', '&limit=0'):
            self.assertEqual(self.fixture.get(
                '/sync/operational/sales/changes?policy_revision=' + self.revision + suffix
            ).status_code, 400)
        self.assertEqual(self.feed(self.watermark()).status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("""
                UPDATE org_plan_entitlements SET is_enabled=0
                WHERE feature_id=(SELECT feature_id FROM org_features
                                  WHERE feature_code='sales.receipt_view')
            """))
        stale = self.feed(self.watermark())
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json['error']['code'], 'SYNC_POLICY_CHANGED')
        self.revision = self.fixture.get('/business/capabilities').json['data']['policy_revision']
        scoped = self.feed(self.watermark())
        self.assertEqual(scoped.status_code, 200, scoped.json)
        self.assertFalse(scoped.json['data']['receipt_access'])
        self.assertEqual(scoped.json['data']['changes'], [])
        posted = self.fixture.post(self.fixture.sale(pending=True))
        self.assertEqual(posted.status_code, 200, posted.json)
        summary = self.feed(self.watermark() - 1)
        self.assertEqual(summary.status_code, 200, summary.json)
        self.assertEqual(len(summary.json['data']['changes']), 1)
        self.assertIsNone(summary.json['data']['changes'][0]['receipt'])
        self.assertNotIn('lines', summary.json['data']['changes'][0]['summary']['record'])



if __name__ == '__main__':
    unittest.main()
