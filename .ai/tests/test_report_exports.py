"""Bounded exact-source export authorization, spreadsheet text safety and audit."""
import csv
import hashlib
import io
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from sqlalchemy import text, event
import test_source_reports as fixture
from app.modules.business_counter import reports, report_export


class ReportExportTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.SourceReportTests();self.base.setUp()
        self.engine,self.client,self.headers=self.base.engine,self.base.client,self.base.headers
        with self.engine.begin() as db:
            db.execute(text('''CREATE TABLE org_audit_logs(audit_id INTEGER PRIMARY KEY AUTOINCREMENT,tenant_id BIGINT,
                branch_id BIGINT,actor_user_id BIGINT,device_id BIGINT,event_code VARCHAR(40),outcome VARCHAR(12),reason_code VARCHAR(32))'''))
            db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(9600,'reports.export','active',0,2)"))
            db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,9600,1)'))
    def tearDown(self):self.base.tearDown()
    def snapshot(self):return self.base.get().json['data']['snapshot']
    def payload(self):return {'snapshot':self.snapshot(),'date_from':'2026-11-01','date_to':'2026-11-01'}
    def post(self,body=None,kind='sales',query=''):
        return self.client.post('/api/v1/reports/'+kind+'/export'+query,json=body if body is not None else self.payload(),headers=self.headers)
    def audit_count(self):
        with self.engine.connect() as db:return db.execute(text('SELECT COUNT(*) FROM org_audit_logs')).scalar()

    def test_complete_snapshot_csv_is_exact_scoped_formula_safe_and_audited(self):
        with self.engine.begin() as db:db.execute(text('UPDATE ops_documents SET doc_number=:value WHERE document_id=6'),{'value':' =SUM(1,2)\nSynthetic text'})
        first=self.base.get(suffix='&limit=1').json['data']
        result=self.post({**self.payload(),'snapshot':first['snapshot']})
        self.assertEqual(result.status_code,200,result.json)
        data=result.json['data'];content=data['csv']
        self.assertEqual(result.headers['Cache-Control'],'no-store')
        self.assertEqual(data['source_count'],2)
        self.assertEqual(data['content_sha256'],hashlib.sha256(content.encode()).hexdigest())
        self.assertEqual(data['authorization']['permission'],'reports.export')
        self.assertEqual(data['filename'],'kallah_sales_branch_11_2026-11-01_2026-11-01.csv')
        rows=list(csv.reader(io.StringIO(content,newline='')))
        header=rows.index(['id','reference','recorded_at','status','amount_paise'])
        self.assertEqual(len(rows[header+1:]),2)
        self.assertEqual(rows[-1][1],"' =SUM(1,2)\nSynthetic text")
        self.assertIn(['total.posted_gross_paise','163501'],rows)
        self.assertNotIn('SYNTHETIC-8',content)
        with self.engine.connect() as db:
            row=db.execute(text('SELECT * FROM org_audit_logs')).mappings().one()
            self.assertEqual((row['tenant_id'],row['branch_id'],row['actor_user_id'],row['device_id']),(7,11,31,21))
            self.assertEqual(row['event_code'],'REPORT_EXPORT_SALES')
            self.assertEqual(row['audit_id'],data['audit_id'])

    def test_export_never_bypasses_current_action_source_parent_period_or_plan(self):
        payload=self.payload()
        for code in ('reports.export','reports.view','reports.daily_sales','sales.view','sales.history','reports.date_range'):
            with self.engine.begin() as db:
                db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code=:code)'),{'code':code})
            self.assertEqual(self.post(payload).status_code,403,code)
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        with self.engine.begin() as db:db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.post(payload).status_code,403)
        self.assertEqual(self.audit_count(),0)

    def test_stale_snapshot_invalid_scope_queries_and_get_do_not_generate_exports(self):
        payload=self.payload()
        self.assertEqual(self.post({**payload,'branch_id':12}).status_code,400)
        self.assertEqual(self.post(payload,query='?branch_id=12').status_code,400)
        self.assertEqual(self.post({**payload,'snapshot':None}).status_code,400)
        self.assertEqual(self.post(payload,kind='stock').status_code,404)
        self.assertEqual(self.client.get('/api/v1/reports/sales/export',headers=self.headers).status_code,405)
        self.assertEqual(self.client.post('/api/v1/reports/sales/export',json=payload).status_code,401)
        with self.engine.begin() as db:db.execute(text('UPDATE ops_documents SET grand_total_amount=99 WHERE document_id=6'))
        self.assertEqual(self.post(payload).status_code,409)
        self.assertEqual(self.audit_count(),0)

    def test_no_export_on_audit_fault_or_oversized_payload(self):
        payload=self.payload()
        def fail(conn,cursor,statement,parameters,context,many):
            if statement.startswith('INSERT INTO org_audit_logs'):raise RuntimeError('Synthetic export audit fault')
        event.listen(self.engine,'before_cursor_execute',fail)
        self.assertEqual(self.post(payload).status_code,500)
        event.remove(self.engine,'before_cursor_execute',fail)
        with patch.object(report_export,'MAX_BYTES',20):self.assertEqual(self.post(payload).status_code,413)
        self.assertEqual(self.audit_count(),0)

    def test_default_export_does_not_infer_custom_period_permission(self):
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):return cls(2026,11,1,12,tzinfo=timezone.utc)
        with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=8105'))
        with patch.object(reports,'datetime',Clock):
            view=self.client.get('/api/v1/reports/sales',headers=self.headers)
            self.assertEqual(view.status_code,200,view.json)
            self.assertEqual(self.post({'snapshot':view.json['data']['snapshot']}).status_code,200)
            self.assertEqual(self.post({'date_from':'2026-11-01','date_to':'2026-11-01','snapshot':view.json['data']['snapshot']}).status_code,403)

    def test_all_formula_prefixes_are_escaped_without_changing_exact_numeric_text(self):
        for value in ('=1+2',' +1','\t@SUM(1)','-cmd','\rtext','\ntext','\ufeff =SUM(1)',' \x00 =2'):
            self.assertTrue(report_export.cell(value).startswith("'"))
        self.assertEqual(report_export.cell('99999999999999999999'),'99999999999999999999')
