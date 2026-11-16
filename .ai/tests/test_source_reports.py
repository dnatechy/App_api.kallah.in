"""Source reconciliation, bounded snapshots and current report authorization."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from sqlalchemy import text
import test_expense_workflow as fixture
from app.modules.business_counter import reports


class SourceReportTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.ExpenseWorkflowTests()
        self.base.setUp()
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE fin_payments ADD COLUMN payment_at DATETIME'))
            for fid, code in enumerate(('reports.view', 'reports.daily_sales', 'reports.payment_summary',
                    'reports.purchase', 'reports.expense', 'reports.date_range', 'sales.view', 'sales.history', 'purchase.history'), 8100):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),
                           {'id': fid, 'code': code, 'tier': 2 if code in ('reports.purchase', 'reports.expense', 'reports.date_range') else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
            for did, status, amount, bid in ((6, 'posted', '10.01', 11), (7, 'draft', '90.00', 11), (8, 'posted', '900.00', 12)):
                db.execute(text("""INSERT INTO ops_documents(document_id,tenant_id,branch_id,doc_type,doc_number,doc_status,
                    grand_total_amount,document_at) VALUES(:id,7,:bid,'sale',:code,:status,:amount,'2026-11-01 12:00:00')"""),
                    {'id': did, 'bid': bid, 'code': 'SYNTHETIC-' + str(did), 'status': status, 'amount': amount})
            for doc, state, amount in ((6, 'confirmed', '4.00'), (6, 'confirmed', '6.01'), (6, 'pending', '99.00'),
                                        (7, 'pending', '9.00'), (7, 'confirmed', '5.00'), (8, 'confirmed', '900.00')):
                db.execute(text("""INSERT INTO fin_payments(document_id,tenant_id,branch_id,direction,payment_method,
                    payment_status,amount,payment_at) VALUES(:doc,7,:bid,'in','upi',:state,:amount,'2026-11-01 13:00:00')"""),
                    {'doc': doc, 'bid': 12 if doc == 8 else 11, 'state': state, 'amount': amount})
            db.execute(text("""INSERT INTO fin_expenses(tenant_id,branch_id,expense_code,category_code,expense_name,
                amount,expense_at,expense_status,created_by_user_id) VALUES
                (7,11,'DRAFT','OPS','Synthetic request',12.34,'2026-11-01 00:00:00','draft',31),
                (7,11,'PAID','OPS','Synthetic recorded expense',20,'2026-11-01 00:00:00','paid',31)"""))

    def tearDown(self):
        self.base.tearDown()

    def get(self, kind='sales', suffix=''):
        return self.client.get('/api/v1/reports/' + kind + '?date_from=2026-11-01&date_to=2026-11-01' + suffix, headers=self.headers)

    def test_headers_not_multiplied_and_pending_not_confirmed_collection(self):
        sales = self.get().json['data']
        self.assertEqual(sales['totals'], {'posted_document_count': '2', 'posted_gross_paise': '163501'})
        self.assertEqual([r['id'] for r in sales['records']], [5, 6])
        self.assertEqual(sales['time_basis'], 'stored_datetime_unconverted')
        self.assertFalse(sales['cached'])
        collections = self.get('payments').json['data']
        self.assertEqual(collections['event_field'], 'payment_at')
        self.assertEqual(collections['totals'], {'confirmed_in_paise': '1001', 'confirmed_out_paise': '0',
            'pending_in_paise': '10800', 'pending_out_paise': '0', 'unposted_confirmed_count': '1'})
        self.assertEqual(len(collections['records']), 5)
        purchases = self.get('purchases').json['data']
        self.assertEqual(purchases['totals']['posted_gross_paise'], '325000')
        self.assertEqual(self.get('expenses').json['data']['totals'], {'draft_reference_paise': '1234',
            'approved_reference_paise': '0', 'paid_reference_paise': '2000', 'void_reference_paise': '0'})

    def test_page_totals_stable_cursor_requires_snapshot_and_source_changes_conflict(self):
        first = self.get(suffix='&limit=1').json['data']
        self.assertEqual(first['next_offset'], 1)
        second = self.get(suffix='&limit=1&offset=1&snapshot=' + first['snapshot']).json['data']
        self.assertEqual(second['totals'], first['totals'])
        self.assertEqual(second['records'][0]['id'], 6)
        self.assertIsNone(second['next_offset'])
        self.assertEqual(self.get(suffix='&offset=1').status_code, 400)
        with self.engine.begin() as db:
            db.execute(text("UPDATE ops_documents SET grand_total_amount=11.01 WHERE document_id=6"))
        changed = self.get(suffix='&offset=1&snapshot=' + first['snapshot'])
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.json['error']['code'], 'REPORT_SNAPSHOT_CHANGED')

    def test_exact_totals_can_exceed_single_invoice_and_javascript_integer_ranges(self):
        with self.engine.begin() as db:
            for number in range(200):
                db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,doc_status,
                    grand_total_amount,document_at) VALUES(7,11,'sale',:code,'posted',999999999999.99,'2026-11-01 00:00:00')"""),
                    {'code': 'LARGE-' + str(number)})
        total = self.get().json['data']['totals']['posted_gross_paise']
        self.assertEqual(total, str(200 * 99999999999999 + 163501))
        self.assertIsInstance(total, str)

    def test_source_limits_invalid_dates_scope_and_unknown_queries_fail_without_partial_totals(self):
        for suffix in ('&branch_id=12', '&limit=0', '&limit=101', '&date_from=2026-11-02', '&snapshot=wrong'):
            self.assertEqual(self.get(suffix=suffix).status_code, 400)
        for query in ('date_from=2026-02-30&date_to=2026-03-01', 'date_from=2026-01-01&date_to=2026-03-01', 'date_from=2026-11-02&date_to=2026-11-01', 'date_from=2026-11-01'):
            self.assertEqual(self.client.get('/api/v1/reports/sales?' + query, headers=self.headers).status_code, 400)
        self.assertEqual(self.get('profit').status_code, 404)
        with patch.object(reports, 'MAX_RECORDS', 1):
            too_large = self.get()
            self.assertEqual(too_large.status_code, 413)
            self.assertNotIn('data', too_large.json)

    def test_missing_action_source_parent_grants_branch_denies_and_revocation_apply_on_every_page(self):
        first = self.get(suffix='&limit=1').json['data']
        for code in ('reports.daily_sales', 'sales.history', 'reports.view', 'sales.view', 'reports.date_range'):
            with self.engine.begin() as db:
                db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=(SELECT feature_id FROM org_features WHERE feature_code=:code)"), {'code': code})
            self.assertEqual(self.get().status_code, 403, code)
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,8101,0)'))
        self.assertEqual(self.get(suffix='&offset=1&snapshot=' + first['snapshot']).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
            db.execute(text("UPDATE org_user_branches SET status='revoked'"))
        self.assertEqual(self.get().status_code, 403)

    def test_core_today_does_not_infer_custom_date_grants_or_staff_access(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.client.get('/api/v1/reports/sales', headers=self.headers).status_code, 200)
        self.assertEqual(self.get().status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='employee'"))
        self.assertEqual(self.client.get('/api/v1/reports/sales', headers=self.headers).status_code, 403)

    def dashboard_features(self):
        with self.engine.begin() as db:
            for fid, code in enumerate(('dashboard.view', 'dashboard.today_sales', 'dashboard.today_collections', 'dashboard.today_expenses'), 8200):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,1)"), {'id': fid, 'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})

    def test_dashboard_same_source_totals_period_and_snapshot_without_report_grant_inference(self):
        self.dashboard_features()
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 1, 23, 59, 59, tzinfo=timezone.utc)
        with patch.object(reports, 'datetime', Clock):
            for kind in ('sales', 'payments', 'expenses'):
                result = self.client.get('/api/v1/dashboard/sources/' + kind, headers=self.headers)
                self.assertEqual(result.status_code, 200, result.json)
                actual = result.json['data']
                normal = self.client.get('/api/v1/reports/' + kind, headers=self.headers).json['data']
                for key in ('totals', 'date_from', 'date_to', 'source_count', 'snapshot', 'time_basis', 'event_field'):
                    self.assertEqual(actual[key], normal[key], (kind, key))
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=8100'))
            self.assertEqual(self.client.get('/api/v1/dashboard/sources/sales', headers=self.headers).status_code, 200)
            self.assertEqual(self.client.get('/api/v1/reports/sales', headers=self.headers).status_code, 403)
            with self.engine.begin() as db:
                db.execute(text("UPDATE org_plans SET plan_code='mini'"))
            self.assertEqual(self.client.get('/api/v1/dashboard/sources/expenses', headers=self.headers).status_code, 200)

    def test_dashboard_rejects_ungated_sources_scope_custom_dates_and_branch_denies(self):
        self.dashboard_features()
        self.assertEqual(self.client.get('/api/v1/dashboard/sources/purchases', headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get('/api/v1/dashboard/sources/sales?date_from=2026-11-01', headers=self.headers).status_code, 400)
        for code in ('dashboard.view', 'dashboard.today_sales', 'sales.view', 'sales.history'):
            with self.engine.begin() as db:
                db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=(SELECT feature_id FROM org_features WHERE feature_code=:code)"), {'code': code})
            self.assertEqual(self.client.get('/api/v1/dashboard/sources/sales', headers=self.headers).status_code, 403)
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,8201,0)'))
        self.assertEqual(self.client.get('/api/v1/dashboard/sources/sales', headers=self.headers).status_code, 403)

    def item_lines(self):
        with self.engine.begin() as db:
            for fid, code in ((8300, 'reports.item_sales'), (8301, 'sales.receipt_view')):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,1)"), {'id': fid, 'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
            for number, document, tenant, branch, quantity, amount in ((1,6,7,11,'1.250','1.25'), (2,6,7,11,'2.500','8.76'),
                    (3,6,8,11,'9','900'), (1,7,7,11,'1','90'), (1,8,7,12,'1','900')):
                db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,
                    product_name_snapshot,unit_symbol_snapshot,quantity,line_total)
                    VALUES(:doc,:tid,:bid,:number,10,'Synthetic posted item','kg',:qty,:amount)"""),
                    {'doc': document, 'tid': tenant, 'bid': branch, 'number': number, 'qty': quantity, 'amount': amount})

    def test_item_sales_uses_scoped_posted_lines_and_preserves_unit_quantities_without_header_multiplication(self):
        self.item_lines()
        result = self.get('items')
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        self.assertEqual(data['totals'], {'posted_line_count': '2', 'line_total_paise': '1001'})
        self.assertEqual([row['quantity'] for row in data['records']], ['1.250', '2.500'])
        self.assertEqual({row['document_id'] for row in data['records']}, {6})
        self.assertEqual({row['unit'] for row in data['records']}, {'kg'})
        self.assertEqual(self.get('sales').json['data']['totals']['posted_gross_paise'], '163501')
        with self.engine.begin() as db:
            db.execute(text("UPDATE ops_document_items SET quantity=-1 WHERE document_id=6 AND tenant_id=7"))
        self.assertEqual(self.get('items').status_code, 409)

    def test_item_report_does_not_bypass_receipt_permission_or_its_own_action(self):
        self.item_lines()
        for fid in (8300, 8301):
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=:id'), {'id': fid})
            self.assertEqual(self.get('items').status_code, 403)
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
