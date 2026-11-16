import hashlib
import json
import unittest
from unittest.mock import patch
from sqlalchemy import text
from app.modules.sync import dashboard_sources
import test_dashboard_analytics as fixture


class DashboardSourceSyncTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.DashboardAnalyticsTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers

    def get(self, kind='sales', suffix=''):
        revision = self.client.get('/api/v1/business/capabilities', headers=self.headers).json['data']['policy_revision']
        return self.client.get('/api/v1/sync/operational/dashboard/' + kind + '?policy_revision=' + revision + suffix, headers=self.headers)

    def test_complete_canonical_rows_hash_and_scope_no_cached_aggregate(self):
        with patch.object(dashboard_sources, 'datetime', fixture.Clock):
            for kind in ('sales','payments','expenses','purchases'):
                response = self.get(kind)
                self.assertEqual(response.status_code, 200, response.json)
                data = response.json['data']
                self.assertEqual(data['source_count'], len(data['records']))
                self.assertEqual(data['scope'], dict(tenant_id=7,branch_id=11,device_id=21,user_id=31))
                self.assertNotIn('totals', data)
                self.assertNotIn('series', data)
                self.assertEqual(data['time_basis'], 'stored_datetime_unconverted')
                raw = {k:v for k,v in data.items() if k not in ('snapshot','complete','observed_at')}
                self.assertEqual(hashlib.sha256(json.dumps(raw,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest(), data['snapshot'])
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.get(suffix='&branch_id=12').status_code, 400)
        self.assertEqual(self.get('unknown').status_code, 404)

    def test_source_permissions_window_bounds_revision_and_late_policy_change(self):
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=8400'))
        with patch.object(dashboard_sources, 'datetime', fixture.Clock):
            data = self.get().json['data']
            self.assertEqual(data['date_from'], '2026-11-11')
            self.assertEqual(data['records'], [])
        revision = self.client.get('/api/v1/business/capabilities', headers=self.headers).json['data']['policy_revision']
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=8201'))
        self.assertEqual(self.get().status_code, 403)
        self.assertEqual(self.client.get('/api/v1/sync/operational/dashboard/sales?policy_revision='+revision,headers=self.headers).status_code,409)
        with self.engine.begin() as db:
            db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with patch.object(dashboard_sources, 'datetime', fixture.Clock), patch.object(dashboard_sources.reports,'MAX_RECORDS',1):
            self.assertEqual(self.get().status_code,413)
        original = dashboard_sources.load_business_policy
        count = 0
        def revoke(*args):
            nonlocal count
            count += 1
            scope, plan, decisions = original(*args)
            if count == 2: plan['plan_code'] = 'mini'
            return scope, plan, decisions
        with patch.object(dashboard_sources,'load_business_policy',side_effect=revoke):
            self.assertEqual(self.get().status_code,409)
