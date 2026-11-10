"""Source cash entries and closed attendance, without cash/payroll policy guesses."""
import unittest
from sqlalchemy import text
import test_source_reports as fixture
import test_employee_workflow as staff


class CashAttendanceReportTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.SourceReportTests()
        self.base.setUp()
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        with self.engine.begin() as db:
            for ddl in staff.DDL: db.execute(text(ddl))
            db.execute(text('ALTER TABLE fin_cash_entries ADD COLUMN entry_at DATETIME'))
            for fid, code in enumerate(('reports.cashbook', 'cash.view', 'cash.ledger', 'reports.employee', 'employee.view', 'employee.attendance'), 9400):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),
                    {'id': fid, 'code': code, 'tier': 3 if code == 'reports.employee' else 2 if code in ('reports.cashbook', 'employee.attendance') else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
            db.execute(text("INSERT INTO fin_cash_sessions(session_id,tenant_id,branch_id,opening_amount,session_status) VALUES(101,7,11,100,'closed'),(102,7,12,900,'open')"))
            for eid, direction, amount, bid in ((101,'in','12.34',11),(102,'out','2.00',11),(103,'in','900',12)):
                db.execute(text("""INSERT INTO fin_cash_entries(cash_entry_id,session_id,tenant_id,branch_id,entry_kind,direction,amount,note,entered_by_user_id,entry_at)
                    VALUES(:id,:sid,7,:bid,:kind,:direction,:amount,'Synthetic reason',31,'2026-11-01 10:00:00')"""),
                    {'id':eid,'sid':101 if bid == 11 else 102,'bid':bid,'kind':'manual_'+direction,'direction':direction,'amount':amount})
            for aid, bid, status, start, end in ((101,11,'closed','2026-11-01 23:30:00','2026-11-02 00:30:01'),
                    (102,11,'open','2026-11-01 11:00:00',None),(103,12,'closed','2026-11-01 10:00:00','2026-11-01 18:00:00'),
                    (104,11,'void','2026-11-01 10:00:00','2026-11-01 18:00:00')):
                db.execute(text("""INSERT INTO org_staff_attendance(attendance_id,tenant_id,branch_id,user_id,shift_date,clock_in_at,clock_out_at,attendance_status)
                    VALUES(:id,7,:bid,31,'2026-11-01',:start,:end,:status)"""), {'id':aid,'bid':bid,'start':start,'end':end,'status':status})
    def tearDown(self): self.base.tearDown()
    def get(self, kind, suffix=''): return self.base.get(kind,suffix)

    def test_cashbook_exact_source_entries_not_openings_or_foreign_branch(self):
        result = self.get('cashbook')
        self.assertEqual(result.status_code,200,result.json)
        data = result.json['data']
        self.assertEqual(data['totals'],{'cash_entry_count':'2','cash_in_paise':'1234','cash_out_paise':'200'})
        self.assertEqual([r['id'] for r in data['records']],[101,102])
        self.assertEqual(data['event_field'],'entry_at')
        self.assertNotIn('closing_paise',data['totals'])
        with self.engine.begin() as db: db.execute(text("UPDATE fin_cash_entries SET entry_kind='payment',source_payment_id=999 WHERE cash_entry_id=101"))
        self.assertEqual(self.get('cashbook').status_code,409)

    def test_closed_attendance_keeps_cross_midnight_seconds_and_excludes_payroll(self):
        result = self.get('attendance')
        self.assertEqual(result.status_code,200,result.json)
        data=result.json['data']
        self.assertEqual(data['totals'],{'closed_shift_count':'1','elapsed_seconds':'3601'})
        self.assertEqual([r['id'] for r in data['records']],[101])
        self.assertEqual(data['event_field'],'clock_in_at')
        self.assertNotIn('amount_paise',data['records'][0])
        with self.engine.begin() as db: db.execute(text('UPDATE org_staff_attendance SET clock_out_at=NULL WHERE attendance_id=101'))
        self.assertEqual(self.get('attendance').status_code,409)

    def test_permissions_and_changed_cash_snapshot_remain_fail_closed(self):
        first = self.get('cashbook','&limit=1').json['data']
        second = self.get('cashbook','&limit=1&offset=1&snapshot='+first['snapshot'])
        self.assertEqual(second.status_code,200,second.json)
        self.assertEqual(second.json['data']['totals'],first['totals'])
        with self.engine.begin() as db: db.execute(text('UPDATE fin_cash_entries SET amount=3 WHERE cash_entry_id=102'))
        self.assertEqual(self.get('cashbook','&snapshot='+first['snapshot']).status_code,409)
        for kind, codes in {'cashbook':('reports.view','reports.cashbook','cash.view','cash.ledger'),
                            'attendance':('reports.employee','employee.view','employee.attendance')}.items():
            for code in codes:
                with self.engine.begin() as db:
                    db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code=:code)'),{'code':code})
                self.assertEqual(self.get(kind).status_code,403,code)
                with self.engine.begin() as db: db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
