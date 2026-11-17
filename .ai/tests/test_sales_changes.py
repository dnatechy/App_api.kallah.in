"""Sale change transport: bounded delta, scope, idempotency and same-ID edits.

Run with the existing disposable MariaDB business-counter fixture. No test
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
