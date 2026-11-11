"""Normal source feed tests against real scoped SQL and authorization."""
import hashlib
import json
import unittest
from sqlalchemy import text
import test_business_counter as fixture


class ModuleSourcesTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.CounterTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.engine, self.client = self.base.engine, self.base.client
        self.revision = self.base.get('/business/capabilities').json['data']['policy_revision']

    def feed(self, domain, query=''):
        return self.base.get('/sync/operational/entities/' + domain + '?policy_revision=' + self.revision + query)

    def test_inventory_matches_normal_authorized_stock_catalog_and_contains_no_response_cache(self):
        result = self.feed('inventory')
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        rows = [r['record'] for r in data['records']]
        self.assertEqual(rows, self.base.get('/inventory/catalog').json['data']['products'])
        self.assertFalse(data['has_more'])
        self.assertNotIn('authorization', data)
        self.assertEqual(data['scope'], dict(tenant_id=7, branch_id=11, device_id=21, user_id=31))
        for record in data['records']:
            value = dict(entity_id=record['entity_id'], record=record['record'])
            digest = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            self.assertEqual(record['sha256'], digest)
            self.assertNotIn('password', json.dumps(record))
        digest = hashlib.sha256(''.join(f"{r['entity_id']}:{r['sha256']}\n" for r in data['records']).encode()).hexdigest()
        self.assertEqual(digest, data['snapshot'])

    def test_read_grants_and_scope_overrides_are_rejected(self):
        self.assertEqual(self.client.get('/api/v1/sync/operational/entities/inventory').status_code, 401)
        for query in ('&tenant_id=8', '&user_id=999', '&limit=101', '&after_id=-1', '&limit=1&limit=2'):
            self.assertEqual(self.feed('inventory', query).status_code, 400, query)
        self.assertEqual(self.feed('unknown').status_code, 404)
        self.assertEqual(self.feed('inventory', '&after_id=10').status_code, 400)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code='inventory.view')"))
        self.assertEqual(self.feed('inventory').status_code, 403)

    def test_global_master_change_invalidates_snapshot_without_branch_cursor_event(self):
        first = self.feed('inventory').json['data']
        with self.engine.begin() as db:
            db.execute(text("UPDATE mst_products SET product_name='Changed canonical master' WHERE product_id=10"))
        changed = self.feed('inventory', '&expected_snapshot=' + first['snapshot'] + '&expected_cursor=' + str(first['server_cursor']))
        self.assertEqual(changed.status_code, 409, changed.json)
        self.assertEqual(changed.json['error']['code'], 'SYNC_REBOOTSTRAP_REQUIRED')

    def test_purchases_include_canonical_lines_and_payments_without_posting(self):
        result = self.feed('purchases')
        self.assertEqual(result.status_code, 200, result.json)
        for record in result.json['data']['records']:
            detail = self.base.get('/purchases/' + str(record['entity_id'])).json['data']['document']
            self.assertEqual(record['record'], detail)

    def test_sales_and_receipts_are_separate_grants_and_exact_canonical_facts(self):
        opened = self.base.post(self.base.op('cash_open', {'opening_paise': 0}))
        self.assertEqual(opened.status_code, 200, opened.json)
        sale = self.base.post(self.base.sale())
        self.assertEqual(sale.status_code, 200, sale.json)
        history, receipts = self.feed('sales'), self.feed('sale_receipts')
        self.assertEqual(history.status_code, 200, history.json)
        self.assertEqual(receipts.status_code, 200, receipts.json)
        for record in receipts.json['data']['records']:
            detail = self.base.get('/sales/' + str(record['entity_id'])).json['data']['document']
            self.assertEqual(record['record'], detail)
        self.assertNotIn('lines', history.json['data']['records'][0]['record'])
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code='sales.receipt_view')"))
        self.assertEqual(self.feed('sale_receipts').status_code, 403)

    def test_revocation_during_read_rejects_result(self):
        from unittest.mock import patch
        from app.modules.sync import module_sources
        original = module_sources._dataset
        def change(db, scope, domain, engine):
            result = original(db, scope, domain, engine)
            db.execute(text("UPDATE org_devices SET status='revoked' WHERE device_id=21"))
            return result
        with patch.object(module_sources, '_dataset', side_effect=change):
            self.assertEqual(self.feed('inventory').status_code, 403)

    def test_receipts_preserve_invoice_when_optional_preferences_migration_is_absent(self):
        from sqlalchemy import inspect
        self.assertEqual(self.base.post(self.base.op('cash_open', {'opening_paise': 0})).status_code, 200)
        self.assertEqual(self.base.post(self.base.sale()).status_code, 200)
        original = self.feed('sale_receipts').json['data']['records']
        with self.engine.begin() as db:
            db.execute(text('DROP TABLE org_branch_preferences'))
        receipts = self.feed('sale_receipts')
        self.assertEqual(receipts.status_code, 200, receipts.json)
        self.assertEqual(receipts.json['data']['records'], original)
        for record in original:
            detail = self.base.get('/sales/' + str(record['entity_id']))
            self.assertEqual(detail.status_code, 200, detail.json)
            self.assertEqual(detail.json['data']['document'], record['record'])
            self.assertIsNone(record['record']['current_receipt_footer'])
        self.assertFalse(inspect(self.engine).has_table('org_branch_preferences'))

    def test_receipt_footer_errors_and_missing_financial_source_still_fail_closed(self):
        self.assertEqual(self.base.post(self.base.op('cash_open', {'opening_paise': 0})).status_code, 200)
        self.assertEqual(self.base.post(self.base.sale()).status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_branch_preferences(branch_id,tenant_id,receipt_footer,updated_by_user_id) VALUES(11,7,:footer,31)"), {'footer': 'Invalid\x01footer'})
        self.assertEqual(self.feed('sale_receipts').status_code, 400)
        with self.engine.begin() as db:
            db.execute(text('DROP TABLE org_branch_preferences'))
            db.execute(text('DROP TABLE ops_document_items'))
        self.assertEqual(self.feed('sale_receipts').status_code, 500)
