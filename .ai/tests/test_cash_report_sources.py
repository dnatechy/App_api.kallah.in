"""Real scoped SQL, retained cash expenses and raw offline report generations."""
import unittest
from sqlalchemy import text, inspect
import test_cash_attendance_reports as fixture


class CashReportSourcesTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.CashAttendanceReportTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        with self.engine.begin() as db:
            columns = {c['name'] for c in inspect(db).get_columns('fin_expenses')}
            for name, kind in [('paid_method','VARCHAR(16)'), ('paid_at','DATETIME')]:
                if name not in columns: db.execute(text('ALTER TABLE fin_expenses ADD COLUMN ' + name + ' ' + kind))
            db.execute(text("UPDATE fin_cash_sessions SET counted_close_amount=110.34 WHERE session_id=101"))
            for fid, code in enumerate(('reports.item_sales', 'sales.receipt_view'), 9700):
                if not db.execute(text('SELECT feature_id FROM org_features WHERE feature_code=:code'), {'code':code}).scalar():
                    db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,1)"), {'id':fid,'code':code})
                db.execute(text('INSERT INTO org_plan_entitlements SELECT 2,feature_id,1 FROM org_features WHERE feature_code=:code AND NOT EXISTS(SELECT 1 FROM org_plan_entitlements e WHERE e.plan_id=2 AND e.feature_id=org_features.feature_id)'), {'code':code})

    def feed(self, domain):
        revision = self.client.get('/api/v1/business/capabilities', headers=self.headers).json['data']['policy_revision']
        return self.client.get('/api/v1/sync/operational/entities/'+domain+'?policy_revision='+revision, headers=self.headers)

    def expense(self):
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO fin_expenses(expense_id,tenant_id,branch_id,expense_code,category_code,
                expense_name,amount,tax_amount,expense_status,paid_method,paid_at,expense_at,created_by_user_id)
                VALUES(900,7,11,'QA-PAID','OPS','Disposable retained expense',25,0,'paid','cash',
                '2026-11-01 10:00:00','2026-11-01 10:00:00',31)"""))
            db.execute(text("""INSERT INTO fin_cash_entries(cash_entry_id,session_id,tenant_id,branch_id,
                entry_kind,direction,amount,source_expense_id,entered_by_user_id,entry_at)
                VALUES(900,101,7,11,'expense','out',25,900,31,'2026-11-01 10:00:00')"""))

    def test_cash_expense_reconciles_without_posting_or_altering_history(self):
        self.expense()
        response = self.client.get('/api/v1/cash/sessions', headers=self.headers)
        self.assertEqual(response.status_code,200,response.json)
        session = response.json['data']['sessions'][0]
        self.assertEqual((session['expected_paise'],session['variance_paise']),(8534,2500))
        cashbook = self.base.get('cashbook')
        self.assertEqual(cashbook.status_code,200,cashbook.json)
        self.assertEqual(cashbook.json['data']['totals']['cash_out_paise'],'2700')
        raw = self.feed('cash_sessions')
        self.assertEqual(raw.status_code,200,raw.json)
        source = raw.json['data']['records'][0]['record']
        self.assertNotIn('expected_paise',source)
        self.assertNotIn('snapshot',source)
        self.assertEqual(source['entries'][-1]['kind'],'expense')
        self.assertEqual(len(source['entries']),3)

    def test_expense_status_scope_method_amount_tax_and_duplicate_sources_fail_closed(self):
        self.expense()
        for field,value,original in [('expense_status','approved','paid'),('paid_method','upi','cash'),
                ('amount',26,25),('tax_amount',1,0),('branch_id',12,11),('tenant_id',8,7),('paid_at',None,'2026-11-01 10:00:00')]:
            with self.subTest(field=field):
                with self.engine.begin() as db:
                    db.execute(text('UPDATE fin_expenses SET '+field+'=:value WHERE expense_id=900'), {'value':value})
                self.assertEqual(self.base.get('cashbook').status_code,409)
                self.assertEqual(self.client.get('/api/v1/cash/sessions',headers=self.headers).status_code,409)
                with self.engine.begin() as db:
                    db.execute(text('UPDATE fin_expenses SET '+field+'=:value WHERE expense_id=900'), {'value':original})
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_kind,direction,amount,source_expense_id) VALUES(101,7,11,'expense','out',25,900)"))
        self.assertEqual(self.feed('cash_sessions').status_code,409)

    def test_all_report_generations_contain_canonical_sources_and_coverage_never_totals(self):
        for kind in ('sales','payments','purchases','expenses','items','cashbook','attendance'):
            with self.subTest(kind=kind):
                result=self.feed('report_'+kind)
                self.assertEqual(result.status_code,200,result.json)
                envelope=result.json['data']['records'][0]['record']
                self.assertEqual(set(envelope),{'report_id','date_from','date_to','records'})
                self.assertEqual((envelope['date_from'],envelope['date_to']),('1000-01-01','9998-12-31'))
                canonical=self.base.get(kind)
                self.assertEqual(canonical.status_code,200,canonical.json)
                self.assertEqual(envelope['records'],canonical.json['data']['records'])

    def test_history_deny_transmits_no_historical_rows_and_source_deny_rejects_feed(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN(SELECT feature_id FROM org_features WHERE feature_code='reports.date_range')"))
        from datetime import datetime,timezone
        today=datetime.now(timezone.utc).date().isoformat()
        result=self.feed('report_sales')
        self.assertEqual(result.status_code,200,result.json)
        envelope=result.json['data']['records'][0]['record']
        self.assertEqual((envelope['date_from'],envelope['date_to']),(today,today))
        self.assertTrue(all(r['recorded_at'].startswith(today) for r in envelope['records']))
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN(SELECT feature_id FROM org_features WHERE feature_code='reports.view')"))
        self.assertEqual(self.feed('report_sales').status_code,403)
