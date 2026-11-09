"""Fixed-asset metadata and maintenance are never stock or financial transactions."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
import test_purchase_reads as fixture

FIELDS = dict(asset_code='A-SYNTHETIC', asset_name='Synthetic fixed equipment', category_code='EQUIPMENT',
              serial_number=None, asset_status='active')
CODES = ('assets.view', 'assets.manage', 'assets.purchase_details', 'assets.maintenance_log', 'assets.service_reminders')
DDL = ["""CREATE TABLE ops_assets(asset_id INTEGER PRIMARY KEY AUTOINCREMENT,tenant_id BIGINT NOT NULL,
    branch_id BIGINT NOT NULL,client_record_id VARCHAR(36),record_version BIGINT NOT NULL DEFAULT 1,
    asset_code VARCHAR(50) NOT NULL,asset_name VARCHAR(140) NOT NULL,category_code VARCHAR(40) NOT NULL,
    serial_number VARCHAR(100),asset_status VARCHAR(24) NOT NULL DEFAULT 'active',supplier_id BIGINT,
    purchased_on DATE,purchase_cost DECIMAL(14,2),warranty_until DATE,
    UNIQUE(branch_id,asset_code),UNIQUE(branch_id,client_record_id))""",
    """CREATE TABLE ops_asset_maintenance(maintenance_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id BIGINT NOT NULL,branch_id BIGINT NOT NULL,asset_id BIGINT NOT NULL,maintenance_type VARCHAR(24),
    maintenance_status VARCHAR(24) NOT NULL DEFAULT 'scheduled',scheduled_at DATETIME,completed_at DATETIME,
    maintenance_note VARCHAR(255),expense_id BIGINT)"""]


class AssetWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.PurchaseReadTests()
        self.base.setUp()
        self.engine, self.client = self.base.engine, self.base.client
        self.headers = {'Authorization': 'Bearer fixture'}
        self.sequence = 12000
        with self.engine.begin() as db:
            for ddl in DDL:
                db.execute(text(ddl))
            db.execute(text('CREATE TABLE fin_expenses(expense_id INTEGER PRIMARY KEY,tenant_id BIGINT,branch_id BIGINT,amount DECIMAL(14,2))'))
            for fid, code in enumerate(CODES, 7600):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,3)"), {'id': fid, 'code': code})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})

    def tearDown(self):
        self.base.tearDown()

    def operation(self, kind, payload):
        self.sequence += 1
        return dict(operation_id=str(uuid4()), local_sequence=self.sequence, actor_user_id=31, kind=kind, payload=payload)

    def post(self, operation):
        return self.client.post('/api/v1/business/operations', json=operation, headers=self.headers)

    def get(self, path):
        return self.client.get('/api/v1' + path, headers=self.headers)

    def create(self):
        op = self.operation('asset_create', dict(client_record_id=str(uuid4()), fields=FIELDS))
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        return op, result.json['data']['entity_id']

    def job(self, aid, version, **changes):
        return dict(asset_id=aid, expected_version=version, maintenance_type='service',
                    maintenance_status='scheduled', scheduled_at='2026-11-20T10:00:00Z',
                    maintenance_note='Synthetic technician note', **changes)

    def test_profile_retirement_keeps_maintenance_and_never_posts_stock_or_money(self):
        original, aid = self.create()
        self.assertTrue(self.post(original).json['data']['replayed'])
        asset = self.get('/assets/' + str(aid)).json['data']['asset']
        self.assertEqual((asset['tenant_id'], asset['branch_id'], asset['record_version']), (7, 11, 1))
        self.assertNotIn('purchase_cost_paise', asset)
        created = self.post(self.operation('asset_maintenance_create', self.job(aid, 1)))
        self.assertEqual(created.status_code, 200, created.json)
        mid = created.json['data']['maintenance_id']
        update = dict(asset_id=aid, expected_version=2, client_record_id=asset['client_record_id'], fields={**FIELDS, 'asset_status': 'retired'})
        self.assertEqual(self.post(self.operation('asset_update', update)).status_code, 409)
        completed = self.post(self.operation('asset_maintenance_update', {**self.job(aid, 2), 'maintenance_id': mid, 'maintenance_status': 'completed', 'scheduled_at': None, 'preserve_schedule': True}))
        self.assertEqual(completed.status_code, 200, completed.json)
        final_edit = self.operation('asset_maintenance_update', {**self.job(aid, 3), 'maintenance_id': mid, 'preserve_schedule': False})
        self.assertEqual(self.post(final_edit).status_code, 409)
        self.assertEqual(self.post(self.operation('asset_update', {**update, 'expected_version': 3})).status_code, 200)
        history = self.get('/assets/' + str(aid) + '/maintenance').json['data']
        self.assertEqual((history['record_version'], history['maintenance'][0]['maintenance_status']), (4, 'completed'))
        self.assertIsNotNone(history['maintenance'][0]['completed_at'])
        self.assertTrue(history['maintenance'][0]['scheduled_at'].startswith('2026-11-20'))
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).json['data']['record_version'], 1)
        with self.engine.connect() as db:
            for table in ('inv_stock_movements', 'fin_cash_entries', 'fin_expenses'):
                self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ' + table)).scalar(), 0)

    def test_purchase_reference_permission_exact_money_supplier_scope_and_hidden_fields_preserved(self):
        _, aid = self.create()
        args = dict(asset_id=aid, expected_version=1, supplier_id=None, purchased_on='2026-11-01',
                    warranty_until='2027-11-01', purchase_cost_paise=12345)
        for key, value in [('purchase_cost_paise', 1.5), ('purchase_cost_paise', True), ('purchased_on', '2026-02-30'), ('warranty_until', '2025-01-01'), ('expense_id', 1)]:
            self.assertEqual(self.post(self.operation('asset_purchase_details', {**args, key: value})).status_code, 400)
        self.base.sql('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=7602')
        self.assertEqual(self.post(self.operation('asset_purchase_details', args)).status_code, 403)
        self.assertEqual(self.get('/assets/' + str(aid) + '/purchase-details').status_code, 403)
        legacy = self.get('/business/directories/assets').json['data']['records'][0]
        self.assertIsNone(legacy['amount_paise'])
        self.assertIsNone(legacy['date'])
        self.base.sql('UPDATE org_plan_entitlements SET is_enabled=1 WHERE feature_id=7602')
        self.assertEqual(self.post(self.operation('asset_purchase_details', args)).status_code, 200)
        profile = self.get('/assets/' + str(aid)).json['data']['asset']
        self.assertEqual(self.post(self.operation('asset_update', dict(asset_id=aid, expected_version=2, client_record_id=profile['client_record_id'], fields={**FIELDS, 'asset_name': 'New label'}))).status_code, 200)
        self.assertEqual(self.get('/assets/' + str(aid) + '/purchase-details').json['data']['purchase_cost_paise'], 12345)
        # Supplier linking requires an independent supplier view grant, not a raw foreign key.
        self.base.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code='supplier.view')")
        foreign = self.operation('asset_purchase_details', {**args, 'expected_version': 3, 'supplier_id': 2003})
        self.assertEqual(self.post(foreign).status_code, 403)
        self.base.sql("UPDATE org_plan_entitlements SET is_enabled=1 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code='supplier.view')")
        self.assertEqual(self.post(foreign).status_code, 404)

    def test_scope_cursor_duplicate_identity_and_stale_parent_guard(self):
        original, aid = self.create()
        self.assertEqual(self.post(self.operation('asset_create', dict(client_record_id=str(uuid4()), fields=FIELDS))).status_code, 409)
        self.assertEqual(self.post({**original, 'payload': {**original['payload'], 'fields': {**FIELDS, 'asset_name': 'Replay changed'}}}).status_code, 409)
        self.base.sql("INSERT INTO ops_assets(tenant_id,branch_id,asset_code,asset_name,category_code) VALUES(7,12,'OTHER','Foreign','OTHER')")
        self.assertEqual(self.get('/assets/2').status_code, 404)
        self.assertEqual(self.get('/assets/2/maintenance').status_code, 404)
        self.assertEqual(self.get('/assets?branch_id=12').status_code, 400)
        self.assertEqual(self.get('/assets?search=%25').json['data']['assets'], [])
        self.assertEqual([a['asset_id'] for a in self.get('/assets?limit=1').json['data']['assets']], [aid])
        self.assertEqual(self.post(self.operation('asset_maintenance_create', self.job(aid, 2))).status_code, 409)
        self.assertEqual(self.post(self.operation('asset_maintenance_create', {**self.job(aid, 1), 'expense_id': 2})).status_code, 400)
        self.assertEqual(self.post(self.operation('asset_maintenance_create', {**self.job(aid, 1), 'scheduled_at': '2026-11-20 10:00:00'})).status_code, 400)

    def test_tier_staff_branch_denies_revocation_and_disposed_history(self):
        for plan in ('mini', 'silver'):
            self.base.sql("UPDATE org_plans SET plan_code='" + plan + "'")
            self.assertEqual(self.get('/assets').status_code, 403)
        self.base.sql("UPDATE org_plans SET plan_code='gold'")
        self.base.sql("UPDATE org_user_branches SET role_code='manager'")
        self.assertEqual(self.get('/assets').status_code, 403)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,0,'manager',7600,1),(7,11,0,'manager',7601,1)")
        original, aid = self.create()
        self.assertEqual(self.get('/assets/' + str(aid) + '/maintenance').status_code, 403)
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,7600,0)')
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).status_code, 403)
        self.base.sql("UPDATE org_user_branches SET role_code='owner'")
        self.assertEqual(self.get('/assets').status_code, 403)
        self.base.sql('DELETE FROM org_branch_feature_overrides')
        self.base.sql("UPDATE ops_assets SET asset_status='disposed' WHERE asset_id=1")
        self.assertEqual(self.get('/assets/' + str(aid)).status_code, 200)
        self.assertEqual(self.post(self.operation('asset_maintenance_create', self.job(aid, 1))).status_code, 403)

    def test_late_receipt_failure_rolls_back_asset_job_and_cursor(self):
        _, aid = self.create()
        op = self.operation('asset_maintenance_create', self.job(aid, 1))
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(op).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.get('/assets/' + str(aid)).json['data']['asset']['record_version'], 1)
        self.assertEqual(self.get('/assets/' + str(aid) + '/maintenance').json['data']['maintenance'], [])
        self.assertEqual(self.post(op).status_code, 200)
        self.assertTrue(self.post(op).json['data']['replayed'])
        self.assertEqual(len(self.get('/assets/' + str(aid) + '/maintenance').json['data']['maintenance']), 1)
