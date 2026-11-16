"""Author-owned Expense requests: no approval/payment or accounting side effects."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_reads as fixture

FIELDS = dict(expense_code='EX-SYNTHETIC', category_code='OPERATING', expense_name='Synthetic operating request',
              expense_note=None, payee_name=None, amount_paise=12345, expense_at='2026-11-10T10:00:00Z')
DDL = """CREATE TABLE fin_expenses(expense_id INTEGER PRIMARY KEY AUTOINCREMENT,tenant_id BIGINT NOT NULL,
    branch_id BIGINT NOT NULL,client_record_id VARCHAR(36),record_version BIGINT NOT NULL DEFAULT 1,
    expense_code VARCHAR(50) NOT NULL,category_code VARCHAR(40) NOT NULL,expense_name VARCHAR(120) NOT NULL,
    expense_note VARCHAR(255),payee_name VARCHAR(140),amount DECIMAL(14,2) NOT NULL,tax_amount DECIMAL(14,2) NOT NULL DEFAULT 0,
    expense_status VARCHAR(16) NOT NULL DEFAULT 'draft',paid_method VARCHAR(16),payment_reference VARCHAR(100),paid_at DATETIME,
    expense_at DATETIME NOT NULL,created_by_user_id BIGINT NOT NULL,
    UNIQUE(branch_id,expense_code),UNIQUE(branch_id,client_record_id),CHECK(amount>0))"""


class ExpenseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.PurchaseReadTests()
        self.base.setUp()
        self.engine, self.client = self.base.engine, self.base.client
        self.headers = {'Authorization': 'Bearer fixture'}
        self.sequence = 60000
        with self.engine.begin() as db:
            db.execute(text(DDL))
            db.execute(text('ALTER TABLE fin_cash_entries ADD COLUMN source_expense_id BIGINT'))
            for fid, code in enumerate(('expense.view', 'expense.create', 'expense.expense_search'), 7900):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"), {'id': fid, 'code': code, 'tier': 2 if code.endswith('expense_search') else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})

    def tearDown(self):
        self.base.tearDown()

    def op(self, kind, payload):
        self.sequence += 1
        return dict(operation_id=str(uuid4()), local_sequence=self.sequence, actor_user_id=31, kind=kind, payload=payload)

    def post(self, operation):
        return self.client.post('/api/v1/business/operations', json=operation, headers=self.headers)

    def get(self, path):
        return self.client.get('/api/v1' + path, headers=self.headers)

    def create(self, code='EX-SYNTHETIC'):
        op = self.op('expense_create', dict(client_record_id=str(uuid4()), fields={**FIELDS, 'expense_code': code}))
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        return op, result.json['data']['entity_id']

    def test_author_draft_edit_void_retains_history_and_creates_no_ledger_or_stock(self):
        original, eid = self.create()
        self.assertTrue(self.post(original).json['data']['replayed'])
        before = self.get('/expenses/' + str(eid)).json['data']['expense']
        self.assertEqual((before['amount_paise'], before['expense_status'], before['editable_draft']), (12345, 'draft', True))
        edit = self.op('expense_update', dict(expense_id=eid, expected_version=1, client_record_id=original['payload']['client_record_id'], preserve_expense_time=True,
            fields={**FIELDS, 'expense_name': 'Corrected request', 'expense_at': None}))
        self.assertEqual(self.post(edit).status_code, 200)
        self.assertEqual(self.get('/expenses/' + str(eid)).json['data']['expense']['expense_at'], before['expense_at'])
        self.assertEqual(self.post(self.op('expense_update', edit['payload'])).status_code, 409)
        self.assertEqual(self.post(self.op('expense_void', dict(expense_id=eid, expected_version=2))).status_code, 200)
        final = self.get('/expenses/' + str(eid)).json['data']['expense']
        self.assertEqual((final['expense_status'], final['record_version'], final['editable_draft']), ('void', 3, False))
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).json['data']['record_version'], 1)
        with self.engine.connect() as db:
            for table in ('fin_payments', 'fin_cash_entries', 'inv_stock_movements'):
                # PurchaseRead fixture has two existing synthetic payments; untouched.
                self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar(), 2 if table == 'fin_payments' else 0)

    def test_paid_approved_foreign_author_legacy_and_cash_linked_drafts_cannot_change(self):
        original, eid = self.create()
        for assignment in ("expense_status='paid'", "expense_status='approved'", 'created_by_user_id=32', 'client_record_id=NULL', "paid_method='cash'", 'tax_amount=1'):
            with self.engine.begin() as db:
                db.execute(text("UPDATE fin_expenses SET expense_status='draft',created_by_user_id=31,client_record_id=:client,paid_method=NULL,tax_amount=0"), {'client': original['payload']['client_record_id']})
                db.execute(text('UPDATE fin_expenses SET ' + assignment))
            self.assertFalse(self.get('/expenses/' + str(eid)).json['data']['expense']['editable_draft'])
            self.assertEqual(self.post(self.op('expense_void', dict(expense_id=eid, expected_version=1))).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE fin_expenses SET expense_status='draft',created_by_user_id=31,client_record_id=:client,paid_method=NULL,tax_amount=0"), {'client': original['payload']['client_record_id']})
            db.execute(text("INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,direction,amount,source_expense_id) VALUES(99,7,11,'SYNTHETIC-CORRUPT','expense','out',123.45,:id)"), {'id': eid})
        self.assertFalse(self.get('/expenses/' + str(eid)).json['data']['expense']['editable_draft'])
        self.assertEqual(self.post(self.op('expense_void', dict(expense_id=eid, expected_version=1))).status_code, 403)

    def test_missing_staff_grants_parent_off_all_plans_and_search_tier_are_current(self):
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            self.base.sql("UPDATE org_plans SET plan_code='" + plan + "'")
            self.create('EX-' + plan)
            self.assertEqual(self.get('/expenses?search=EX').status_code, 403 if plan == 'mini' else 200)
        self.base.sql("UPDATE org_user_branches SET role_code='employee'")
        self.assertEqual(self.get('/expenses').status_code, 403)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',7900,1),(7,11,31,'employee',7901,1)")
        original, _ = self.create('EX-STAFF')
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,7900,0)')
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).status_code, 403)

    def test_scope_duplicates_validation_and_no_payment_approval_or_tax_fields(self):
        original, eid = self.create()
        self.assertEqual(self.post(self.op('expense_create', dict(client_record_id=str(uuid4()), fields=FIELDS))).status_code, 409)
        self.assertEqual(self.get('/expenses?tenant_id=8').status_code, 400)
        self.assertEqual(self.get('/expenses/999').status_code, 404)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO fin_expenses(tenant_id,branch_id,expense_code,category_code,expense_name,amount,expense_at,created_by_user_id) VALUES(7,12,'PRIVATE','OTHER','Other branch secret',100,'2026-11-10',31)"))
        self.assertEqual(len(self.get('/expenses').json['data']['expenses']), 1)
        self.assertEqual(self.get('/expenses/2').status_code, 404)
        self.assertEqual(self.get('/expenses?search=%25').json['data']['expenses'], [])
        for key, value in [('amount_paise', 0), ('amount_paise', 1.5), ('expense_at', '2026-02-30T10:00:00Z'), ('paid_method', 'cash'), ('tax_amount', 10), ('expense_status', 'approved')]:
            self.assertEqual(self.post(self.op('expense_create', dict(client_record_id=str(uuid4()), fields={**FIELDS, key: value}))).status_code, 400)
        self.assertEqual(self.post(self.op('expense_approve', {'expense_id': eid})).status_code, 400)

    def test_late_receipt_failure_rolls_back_draft_and_cursor_then_replays_once(self):
        op = self.op('expense_create', dict(client_record_id=str(uuid4()), fields=FIELDS))
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic Expense receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(op).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.get('/expenses').json['data']['expenses'], [])
        self.assertEqual(self.post(op).status_code, 200)
        self.assertTrue(self.post(op).json['data']['replayed'])
