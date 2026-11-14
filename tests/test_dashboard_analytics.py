"""Dashboard period, exact aggregate, scope and capability regressions."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy import text
from app.core.errors import ApiError
from app.modules.business_counter import dashboard_analytics as analytics, reports
import test_source_reports as fixture


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 11, 12, tzinfo=timezone.utc)


class DashboardAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.SourceReportTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.base.dashboard_features()
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(8400,'dashboard.week_month_trends','active',0,2)"))
            db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,8400,1)'))
            # Synthetic source facts; no seed or production connection is used.
            for did, tid, bid, status, date in ((20, 7, 11, 'posted', '2026-11-09 23:59:59'),
                    (21, 7, 11, 'posted', '2026-11-12 00:00:00'), (22, 7, 12, 'posted', '2026-11-09 12:00:00'),
                    (23, 8, 11, 'posted', '2026-11-09 12:00:00'), (24, 7, 11, 'draft', '2026-11-09 12:00:00')):
                db.execute(text("""INSERT INTO ops_documents(document_id,tenant_id,branch_id,doc_type,doc_number,
                    doc_status,grand_total_amount,document_at) VALUES(:id,:tid,:bid,'sale',:code,:status,1234.56,:date)"""),
                    dict(id=did, tid=tid, bid=bid, code='DASH-TEST-' + str(did), status=status, date=date))
        for module in (analytics, reports):
            clock = patch.object(module, 'datetime', Clock)
            clock.start()
            self.addCleanup(clock.stop)

    def get(self, kind='sales', query='period=last_7_days&trend=1'):
        return self.client.get('/api/v1/dashboard/analytics/' + kind + '?' + query, headers=self.headers)

    def test_today_zero_does_not_erase_seed_history_and_range_uses_unconverted_dates(self):
        today = self.get(query='period=today&trend=1')
        self.assertEqual(today.status_code, 200, today.json)
        self.assertEqual(today.json['data']['totals']['posted_gross_paise'], '0')
        self.assertEqual(today.json['data']['series'], [])
        result = self.get()
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        self.assertEqual(data['date_from'], '2026-11-05')
        self.assertEqual(data['date_to'], '2026-11-11')
        self.assertEqual(data['source_count'], 1)
        self.assertEqual(data['totals']['posted_gross_paise'], '123456')
        self.assertEqual(data['series'][4], {'date': '2026-11-09', 'amount_paise': '123456', 'document_count': '1'})
        self.assertEqual(len(data['series']), 7)
        self.assertTrue(data['complete'])
        self.assertNotIn('records', data)
        self.assertEqual(data['time_basis'], 'stored_datetime_unconverted')
        self.assertEqual(result.headers['Cache-Control'], 'no-store')
        month = self.get(query='period=last_30_days&trend=1').json['data']
        self.assertEqual(month['date_from'], '2026-10-13')
        self.assertEqual(month['totals']['posted_gross_paise'], '286957')

    def test_aggregate_is_not_one_display_page_or_join_multiplied(self):
        with self.engine.begin() as db:
            for number in range(60):
                db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,doc_status,
                    grand_total_amount,document_at) VALUES(7,11,'sale',:code,'posted',999999999999.99,'2026-11-09 12:00:00')"""),
                    {'code': 'EXACT-' + str(number)})
        data = self.get().json['data']
        expected = 60 * 99999999999999 + 123456
        self.assertEqual(data['source_count'], 61)
        self.assertEqual(data['totals']['posted_gross_paise'], str(expected))
        self.assertEqual(sum(int(day['amount_paise']) for day in data['series']), expected)
        self.assertEqual(sum(int(day['document_count']) for day in data['series']), 61)

    def test_sources_share_report_contracts_pending_upi_is_not_collected(self):
        query = 'period=custom&date_from=2026-11-01&date_to=2026-11-01'
        for kind in ('sales', 'payments', 'purchases', 'expenses'):
            result = self.get(kind, query)
            self.assertEqual(result.status_code, 200, result.json)
            self.assertEqual(result.json['data']['totals'], self.base.get(kind).json['data']['totals'])
            self.assertFalse(result.json['data']['trend_included'])
            self.assertEqual(result.json['data']['series'], [])
        payments = self.get('payments', query).json['data']['totals']
        self.assertEqual(payments['confirmed_in_paise'], '1001')
        self.assertEqual(payments['pending_in_paise'], '10800')
        self.assertEqual(payments['unposted_confirmed_count'], '1')

    def test_history_and_custom_permissions_are_separate_no_report_grant_inference(self):
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (8100,8105)'))
        self.assertEqual(self.get().status_code, 200)
        self.assertEqual(self.get(query='period=custom&date_from=2026-11-01&date_to=2026-11-01').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=8400'))
        self.assertEqual(self.get().status_code, 403)
        self.assertEqual(self.get(query='period=today&trend=1').status_code, 403)
        self.assertEqual(self.get(query='period=today').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.get(query='period=today').status_code, 200)

    def test_every_source_grant_parent_and_branch_deny_remains_effective(self):
        for code in ('dashboard.view', 'dashboard.today_sales', 'sales.history', 'sales.view', 'dashboard.week_month_trends'):
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=(SELECT feature_id FROM org_features WHERE feature_code=:code)'), {'code': code})
            self.assertEqual(self.get().status_code, 403, code)
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,8400,0)'))
        self.assertEqual(self.get().status_code, 403)
        self.assertEqual(self.get(query='period=today').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
            db.execute(text("UPDATE org_user_branches SET role_code='employee'"))
        self.assertEqual(self.get().status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='owner',status='revoked'"))
        self.assertEqual(self.get().status_code, 403)

    def test_staff_role_user_denies_and_expired_license_cannot_use_dashboard_as_alternate_read(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='employee'"))
            db.execute(text("INSERT INTO org_tenant_role_permissions SELECT 7,11,0,'employee',feature_id,1 FROM org_features"))
        self.assertEqual(self.get().status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',8107,0)"))
        self.assertEqual(self.get().status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_tenant_role_permissions WHERE user_id=31'))
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,0,'employee',8201,0)"))
        self.assertEqual(self.get().status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_tenant_role_permissions WHERE is_allowed=0'))
            db.execute(text("UPDATE org_licenses SET valid_until='2020-01-01'"))
        self.assertEqual(self.get().status_code, 403)

    def test_invalid_queries_partial_windows_and_late_revocation_never_return_partial_facts(self):
        for query in ('period=unknown', 'period=last_7_days&branch_id=12', 'period=today&date_from=2026-11-01',
                'period=custom&date_from=2026-11-01', 'period=custom&date_from=2026-11-11&date_to=2026-11-10',
                'period=custom&date_from=2026-10-11&date_to=2026-11-11', 'period=today&period=last_7_days',
                'period=custom&date_from=2026-02-30&date_to=2026-03-01', 'trend=true', 'limit=1'):
            self.assertEqual(self.get(query=query).status_code, 400, query)
        self.assertEqual(self.get('payments').status_code, 400)
        self.assertEqual(self.get('unknown', '').status_code, 404)
        self.assertEqual(self.get(query='period=custom&date_from=2026-10-12&date_to=2026-11-11').status_code, 200)
        with patch.object(reports, 'MAX_RECORDS', 1):
            result = self.get(query='period=last_30_days&trend=1')
            self.assertEqual(result.status_code, 413)
            self.assertNotIn('data', result.json)
        original = reports._authorize
        count = 0
        def revoke(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 4:
                raise ApiError(403, 'BUSINESS_FEATURE_DENIED', 'Permission changed')
            return original(*args, **kwargs)
        with patch.object(reports, '_authorize', side_effect=revoke):
            result = self.get()
            self.assertEqual(result.status_code, 403)
            self.assertNotIn('data', result.json)
