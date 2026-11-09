"""Current branch staff references and online self-clock, with real scoped SQL."""
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_reads as fixture

FIELDS = dict(display_name='Synthetic staff', phone_e164=None, joined_on=None,
              employment_type='full_time', employment_status='active')
CODES = ('employee.view', 'employee.manage', 'employee.profile', 'employee.attendance', 'employee.clock_in_out')
DDL = ["""CREATE TABLE org_staff_profiles(user_id INTEGER PRIMARY KEY,tenant_id BIGINT NOT NULL,
    display_name VARCHAR(140) NOT NULL,phone_e164 VARCHAR(20),joined_on DATE,employment_type VARCHAR(24),
    employment_status VARCHAR(24),updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE org_staff_attendance(attendance_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id BIGINT NOT NULL,branch_id BIGINT NOT NULL,user_id BIGINT NOT NULL,shift_date DATE NOT NULL,
    clock_in_at DATETIME NOT NULL,clock_out_at DATETIME,attendance_status VARCHAR(16) NOT NULL,
    attendance_note VARCHAR(255),CHECK(clock_out_at IS NULL OR clock_out_at>clock_in_at))"""]


class EmployeeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.PurchaseReadTests()
        self.base.setUp()
        self.engine, self.client = self.base.engine, self.base.client
        self.headers = {'Authorization': 'Bearer fixture'}
        self.sequence = 30000
        with self.engine.begin() as db:
            for ddl in DDL:
                db.execute(text(ddl))
            for fid, code in enumerate(CODES, 7700):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"), {'id': fid, 'code': code, 'tier': 2 if fid >= 7703 else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
            db.execute(text("INSERT INTO org_users(user_id,tenant_id,email,status) VALUES(32,7,'synthetic-staff@example.test','active'),(33,7,'other-branch@example.test','active')"))
            db.execute(text("INSERT INTO org_user_branches(user_id,tenant_id,branch_id,role_code,status,access_from) VALUES(32,7,11,'employee','active','2020-01-01'),(33,7,12,'employee','active','2020-01-01')"))

    def tearDown(self):
        self.base.tearDown()

    def op(self, kind, payload):
        self.sequence += 1
        return dict(operation_id=str(uuid4()), local_sequence=self.sequence, actor_user_id=31, kind=kind, payload=payload)

    def post(self, operation):
        return self.client.post('/api/v1/business/operations', json=operation, headers=self.headers)

    def get(self, path):
        return self.client.get('/api/v1' + path, headers=self.headers)

    def create(self, uid=31):
        result = self.get('/employees/' + str(uid) + '/profile')
        self.assertEqual(result.status_code, 200, result.json)
        self.assertIsNone(result.json['data']['profile'])
        op = self.op('employee_profile_create', dict(user_id=uid, expected_snapshot=result.json['data']['snapshot'], fields=FIELDS))
        saved = self.post(op)
        self.assertEqual(saved.status_code, 200, saved.json)
        return op

    def test_profile_snapshot_cas_retains_auth_roles_and_inactive_reference(self):
        original = self.create(32)
        self.assertTrue(self.post(original).json['data']['replayed'])
        current = self.get('/employees/32/profile').json['data']
        edit = self.op('employee_profile_update', dict(user_id=32, expected_snapshot=current['snapshot'], fields={**FIELDS, 'display_name': 'Updated reference', 'employment_status': 'inactive'}))
        self.assertEqual(self.post(edit).status_code, 200)
        stale = self.op('employee_profile_update', {**edit['payload'], 'fields': {**FIELDS, 'display_name': 'Stale overwrite'}})
        self.assertEqual(self.post(stale).status_code, 409)
        self.assertEqual(self.get('/employees/32/profile').json['data']['profile']['employment_status'], 'inactive')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT status FROM org_users WHERE user_id=32')).scalar(), 'active')
            self.assertEqual(db.execute(text('SELECT role_code FROM org_user_branches WHERE user_id=32')).scalar(), 'employee')
        self.assertEqual(self.get('/employees/33/profile').status_code, 404)
        self.assertEqual(self.get('/employees/32/profile?branch_id=12').status_code, 400)

    def test_online_self_clock_midnight_replay_no_overlap_and_immutable_close(self):
        self.assertEqual(self.post(self.op('employee_clock_in', {'expected_last_attendance_id': 0})).status_code, 409)
        self.create()
        clock_in = self.op('employee_clock_in', {'expected_last_attendance_id': 0})
        with patch('app.modules.business_counter.employees.datetime', wraps=datetime) as timer:
            timer.now.return_value = datetime(2026, 11, 10, 23, 59, tzinfo=timezone.utc)
            response = self.post(clock_in)
        self.assertEqual(response.status_code, 200, response.json)
        aid = response.json['data']['entity_id']
        self.assertTrue(self.post(clock_in).json['data']['replayed'])
        self.assertEqual(self.post(self.op('employee_clock_in', {'expected_last_attendance_id': aid})).status_code, 409)
        self.assertEqual(self.post(self.op('employee_clock_in', {'expected_last_attendance_id': aid, 'user_id': 32})).status_code, 400)
        close = self.op('employee_clock_out', {'attendance_id': aid})
        with patch('app.modules.business_counter.employees.datetime', wraps=datetime) as timer:
            timer.now.return_value = datetime(2026, 11, 11, 0, 1, tzinfo=timezone.utc)
            response = self.post(close)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json['data']['record_version'], 2)
        self.assertTrue(self.post(close).json['data']['replayed'])
        self.assertEqual(self.post(self.op('employee_clock_out', {'attendance_id': aid})).status_code, 409)
        # A server clock rollback or future legacy close must not create overlap.
        with patch('app.modules.business_counter.employees.datetime', wraps=datetime) as timer:
            timer.now.return_value = datetime(2026, 11, 10, 23, 59, tzinfo=timezone.utc)
            self.assertEqual(self.post(self.op('employee_clock_in', {'expected_last_attendance_id': aid})).status_code, 409)
        history = self.get('/employees/31/attendance').json['data']['attendance']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['shift_date'], '2026-11-10')
        self.assertTrue(history[0]['clock_out_at'].startswith('2026-11-11'))

    def test_grants_tier_parent_branch_denies_and_current_license_on_receipt(self):
        self.base.sql("UPDATE org_plans SET plan_code='mini'")
        original = self.create()
        self.assertEqual(self.get('/employees/clock').status_code, 403)
        self.base.sql("UPDATE org_plans SET plan_code='silver'")
        self.base.sql("UPDATE org_user_branches SET role_code='employee' WHERE user_id=31")
        self.assertEqual(self.get('/employees/clock').status_code, 403)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',7700,1),(7,11,31,'employee',7703,1),(7,11,31,'employee',7704,1)")
        self.assertEqual(self.get('/employees/clock').status_code, 200)
        self.assertEqual(self.get('/employees/31/profile').status_code, 403)
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,7700,0)')
        self.assertEqual(self.get('/employees/clock').status_code, 403)
        self.base.sql("UPDATE org_user_branches SET role_code='owner' WHERE user_id=31")
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).status_code, 403)
        self.base.sql('DELETE FROM org_branch_feature_overrides')
        self.base.sql("UPDATE org_auth_sessions SET revoked_at='2026-01-01'")
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).status_code, 403)

    def test_other_branch_open_shift_blocks_overlap_and_transferred_history_survives(self):
        self.create()
        self.base.sql("INSERT INTO org_staff_attendance(tenant_id,branch_id,user_id,shift_date,clock_in_at,attendance_status) VALUES(7,12,31,'2026-11-01','2026-11-01 10:00:00','open')")
        state = self.get('/employees/clock').json['data']
        self.assertTrue(state['open_elsewhere'])
        self.assertIsNone(state['open_attendance_id'])
        self.assertEqual(self.post(self.op('employee_clock_in', {'expected_last_attendance_id': 1})).status_code, 409)
        self.assertEqual(self.post(self.op('employee_clock_out', {'attendance_id': 1})).status_code, 404)
        self.create(32)
        self.base.sql("INSERT INTO org_staff_attendance(tenant_id,branch_id,user_id,shift_date,clock_in_at,clock_out_at,attendance_status) VALUES(7,11,32,'2026-11-01','2026-11-01 10:00:00','2026-11-01 18:00:00','closed')")
        self.base.sql("UPDATE org_user_branches SET branch_id=12 WHERE user_id=32")
        self.assertEqual(self.get('/employees/32/profile').status_code, 404)
        self.assertEqual(len(self.get('/employees/32/attendance').json['data']['attendance']), 1)
        self.assertEqual(self.get('/employees/31/attendance').json['data']['attendance'], [])

    def test_no_provisioning_or_backdating_fields_and_late_receipt_rollback(self):
        profile = self.get('/employees/31/profile').json['data']
        bad = self.op('employee_profile_create', dict(user_id=31, expected_snapshot=profile['snapshot'], fields={**FIELDS, 'role_code': 'owner'}))
        self.assertEqual(self.post(bad).status_code, 400)
        for field, value in [('phone_e164', 'local number'), ('joined_on', '2026-02-30'), ('display_name', ''), ('employment_type', 'unknown')]:
            self.assertEqual(self.post(self.op('employee_profile_create', dict(user_id=31, expected_snapshot=profile['snapshot'], fields={**FIELDS, field: value}))).status_code, 400)
        self.create()
        clock_in = self.op('employee_clock_in', {'expected_last_attendance_id': 0})
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic attendance receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(clock_in).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.get('/employees/clock').json['data']['last_attendance_id'], 0)
        self.assertEqual(self.get('/employees/31/attendance').json['data']['attendance'], [])
        self.assertEqual(self.post(clock_in).status_code, 200)
        self.assertTrue(self.post(clock_in).json['data']['replayed'])
