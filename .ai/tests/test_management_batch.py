"""Isolated real SQL for branch metadata and Expense references; no posting policy."""
from uuid import uuid4
from sqlalchemy import text, event
import test_expense_workflow as expense_fixture
import test_assets_workflow as asset_fixture
import unittest


class ManagementBatchTests(unittest.TestCase):
    def setUp(self):
        self.base = expense_fixture.ExpenseWorkflowTests()
        self.base.setUp()
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        self.seq = 80000
        with self.engine.begin() as db:
            for ddl in asset_fixture.DDL:
                db.execute(text(ddl))
            columns = {r[1] for r in db.execute(text('PRAGMA table_info(org_tenants)'))}
            for name, ddl in [('branch_name', "TEXT DEFAULT 'Original branch'"), ('branch_code', "TEXT DEFAULT 'B-11'")]:
                if name not in columns: db.execute(text('ALTER TABLE org_tenants ADD COLUMN ' + name + ' ' + ddl))
            for table, column in [('ops_documents', 'source_document_id BIGINT'), ('ops_document_items', 'source_line_id BIGINT'), ('ops_document_items', "return_condition TEXT DEFAULT 'not_applicable'")]:
                db.execute(text('ALTER TABLE ' + table + ' ADD COLUMN ' + column))
            codes = {'branches.view': 1, 'branches.branch_profile': 1, 'branches.manage': 3,
                'assets.view': 3, 'assets.manage': 3, 'assets.maintenance_log': 3, 'assets.repair_expenses': 3, 'assets.service_reminders': 3,
                'returns.view': 1, 'returns.original_receipt': 2, 'sales.view': 1, 'sales.receipt_view': 1}
            for fid, (code, tier) in enumerate(codes.items(), 9100):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"), {'id': fid, 'code': code, 'tier': tier})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})
    def tearDown(self): self.base.tearDown()
    def get(self, path): return self.client.get('/api/v1' + path, headers=self.headers)
    def op(self, kind, payload):
        self.seq += 1
        return dict(operation_id=str(uuid4()), local_sequence=self.seq, actor_user_id=31, kind=kind, payload=payload)
    def post(self, op): return self.client.post('/api/v1/business/operations', json=op, headers=self.headers)

    def test_branch_display_name_cas_replay_scope_no_license_or_assignment_mutation(self):
        original = self.get('/branches/profile').json['data']['profile']
        op = self.op('branch_profile_update', {'expected_version': original['sync_revision'], 'branch_name': 'Updated display'})
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json['data']['entity_id'], 11)
        current = self.get('/branches/profile').json['data']['profile']
        self.assertEqual(current['branch_name'], 'Updated display')
        self.assertEqual(current['branch_code'], original['branch_code'])
        self.assertTrue(self.post(op).json['data']['replayed'])
        self.assertEqual(self.post(self.op('branch_profile_update', op['payload'])).status_code, 409)
        self.assertEqual(self.get('/branches/profile?branch_id=12').status_code, 400)
        self.assertEqual(self.post(self.op('branch_profile_update', {**op['payload'], 'license_id': 1})).status_code, 400)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plans SET plan_code='mini'"))
        self.assertEqual(self.get('/branches/profile').status_code, 200)
        self.assertEqual(self.post(self.op('branch_profile_update', {'expected_version': current['sync_revision'], 'branch_name': 'Denied'})).status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,9101,0)'))
        self.assertEqual(self.get('/branches/profile').status_code, 403)
        self.assertEqual(self.get('/business/receipts/' + op['operation_id']).status_code, 403)

    def test_expense_links_retained_once_no_financial_mutation_and_current_grants(self):
        _, eid = self.base.create()
        create = self.post(self.op('asset_create', {'client_record_id': str(uuid4()), 'fields': asset_fixture.FIELDS}))
        self.assertEqual(create.status_code, 200, create.json)
        aid = create.json['data']['entity_id']
        version = 1
        for index in range(2):
            job = self.post(self.op('asset_maintenance_create', {'asset_id': aid, 'expected_version': version,
                'maintenance_type': 'repair', 'maintenance_status': 'scheduled', 'scheduled_at': None, 'maintenance_note': None}))
            self.assertEqual(job.status_code, 200, job.json)
            version += 1
            mid = job.json['data']['maintenance_id']
            op = self.op('asset_maintenance_expense_link', {'asset_id': aid, 'expected_version': version, 'maintenance_id': mid, 'expense_id': eid})
            linked = self.post(op)
            self.assertEqual(linked.status_code, 200, linked.json)
            version += 1
            self.assertEqual(linked.json['data']['maintenance_id'], mid)
            self.assertTrue(self.post(op).json['data']['replayed'])
            self.assertEqual(self.post(self.op(op['kind'], op['payload'])).status_code, 409)
        references = self.get('/assets/' + str(aid) + '/expenses').json['data']['expenses']
        self.assertEqual([r['expense_id'] for r in references], [eid])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_expenses')).scalar(), 1)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_cash_entries')).scalar(), 0)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM inv_stock_movements')).scalar(), 0)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=7900"))
        self.assertEqual(self.get('/assets/' + str(aid) + '/expenses').status_code, 403)
        self.assertEqual(self.get('/business/receipts/' + op['operation_id']).status_code, 403)

    def test_branch_receipt_failure_rolls_back_display_name(self):
        current = self.get('/branches/profile').json['data']['profile']
        op = self.op('branch_profile_update', {'expected_version': current['sync_revision'], 'branch_name': 'Rollback name'})
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'): raise RuntimeError('Synthetic receipt fault')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(op).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.get('/branches/profile').json['data']['profile'], current)

    def test_return_inspection_scoped_original_lines_and_no_posting(self):
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO ops_document_items(line_id,document_id,tenant_id,branch_id,line_number,product_id,product_name_snapshot,unit_symbol_snapshot,quantity,line_total) VALUES(100,5,7,11,1,10,'Original item','kg',2,20)"))
            db.execute(text("INSERT INTO ops_documents(document_id,tenant_id,branch_id,doc_type,doc_number,doc_status,source_document_id,document_at,grand_total_amount) VALUES(99,7,11,'sale_return','RET-99','posted',5,'2026-11-10',10)"))
            db.execute(text("INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,product_name_snapshot,unit_symbol_snapshot,quantity,line_total,source_line_id,return_condition) VALUES(99,7,11,1,10,'Original item','kg',1,10,100,'resellable')"))
        self.assertEqual(len(self.get('/returns').json['data']['returns']), 1)
        data = self.get('/returns/99').json['data']
        self.assertFalse(data['posting_available'])
        self.assertEqual(data['original']['document_id'], 5)
        self.assertTrue(data['lines'][0]['source_link_valid'])
        with self.engine.begin() as db:
            db.execute(text('UPDATE ops_documents SET branch_id=12 WHERE document_id=5'))
        data = self.get('/returns/99').json['data']
        self.assertIsNone(data['original'])
        self.assertFalse(data['lines'][0]['source_link_valid'])
        self.assertIsNone(data['lines'][0]['original_quantity'])
        self.assertEqual(self.get('/returns/5').status_code, 404)
        self.assertEqual(self.client.post('/api/v1/returns/99', json={}, headers=self.headers).status_code, 405)
