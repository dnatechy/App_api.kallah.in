"""Real isolated SQL for stock reconciliation and committed POS metadata."""
import unittest
from uuid import uuid4
from sqlalchemy import text
import test_business_counter as fixture


class OperationalInspectionTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.CounterTests()
        self.base.setUp()
        self.engine, self.client, self.headers = self.base.engine, self.base.client, self.base.headers
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE ops_sync_operations ADD COLUMN operation_row_id BIGINT'))
            db.execute(text("ALTER TABLE ops_sync_operations ADD COLUMN processed_at DATETIME DEFAULT '2026-11-10 10:00:00'"))
            db.execute(text('UPDATE ops_sync_operations SET operation_row_id=rowid'))
            for fid, code in enumerate(('reports.view', 'reports.stock_on_hand', 'admin.view', 'admin.activity_log'), 9300):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),
                    {'id': fid, 'code': code, 'tier': 3 if code == 'admin.activity_log' else 1})
                db.execute(text('INSERT INTO org_plan_entitlements VALUES(2,:id,1)'), {'id': fid})

    def tearDown(self): self.base.tearDown()
    def get(self, path): return self.base.get(path)
    def sql(self, sql):
        with self.engine.begin() as db: db.execute(text(sql))

    def test_stock_reuses_actual_ledger_and_missing_or_corrupt_balance_is_not_zero(self):
        result = self.get('/reports/stock?limit=1')
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        self.assertEqual(data['authorization']['permission'], 'reports.stock_on_hand')
        product = data['products'][0]
        self.assertEqual((product['tenant_id'], product['branch_id'], product['product_id']), (7,11,10))
        self.assertEqual(product['on_hand_quantity'], '2.000')
        self.assertTrue(product['stock_reconciled'])
        self.sql('UPDATE inv_stock_balances SET on_hand_qty=999 WHERE branch_id=11')
        product = self.get('/reports/stock').json['data']['products'][0]
        self.assertFalse(product['stock_reconciled'])
        self.assertIsNone(product['on_hand_quantity'])
        self.assertIsNone(product['balance_version'])
        self.sql('DELETE FROM inv_stock_balances WHERE branch_id=11')
        self.assertIsNone(self.get('/reports/stock').json['data']['products'][0]['on_hand_quantity'])
        self.assertEqual([p['product_id'] for p in self.get('/reports/stock?after_product_id=10').json['data']['products']], [20])
        self.assertEqual(self.get('/reports/stock?after_product_id=20').json['data']['products'], [])

    def test_stock_permissions_include_source_parent_scope_and_strict_queries(self):
        for query in ('branch_id=12', 'limit=101', 'limit=0', 'limit=1&limit=2', 'date_from=2026-11-10'):
            self.assertEqual(self.get('/reports/stock?' + query).status_code, 400)
        for code in ('reports.view', 'reports.stock_on_hand', 'inventory.view'):
            self.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code='" + code + "')")
            self.assertEqual(self.get('/reports/stock').status_code, 403)
            self.sql('UPDATE org_plan_entitlements SET is_enabled=1')
        self.sql("INSERT INTO org_branch_feature_overrides SELECT 7,11,feature_id,0 FROM org_features WHERE feature_code='reports.stock_on_hand'")
        self.assertEqual(self.get('/reports/stock').status_code, 403)

    def test_activity_excludes_other_scopes_channels_and_payloads_with_keyset_paging(self):
        with self.engine.begin() as db:
            for rid, tid, bid, status, code in ((101,7,11,'applied','BUSINESS_CASH_OPEN'),
                    (102,7,11,'applied','BUSINESS_CASH_CLOSE'), (103,7,12,'applied','BUSINESS_CASH_OUT'),
                    (104,8,11,'applied','BUSINESS_CASH_IN'), (105,7,11,'rejected','BUSINESS_SALE_CASH'),
                    (106,7,11,'applied','BUSINESSXNOT_COUNTER'), (107,7,11,'applied','PURCHASE_POST')):
                db.execute(text("""INSERT INTO ops_sync_operations(operation_row_id,tenant_id,branch_id,device_id,user_id,
                    operation_id,local_sequence,request_sha256,entity_type,entity_key,operation_kind,process_status,result_code,last_change_seq)
                    VALUES(:rid,:tid,:bid,21,31,:uuid,:rid,:hash,'cash_session','99','post',:status,:code,:rid)"""),
                    dict(rid=rid, tid=tid, bid=bid, uuid=str(uuid4()), hash=b'private hash', status=status, code=code))
        first = self.get('/administration/activity?limit=1')
        self.assertEqual(first.status_code, 200, first.json)
        data = first.json['data']
        self.assertEqual(data['coverage'], 'committed_business_operations')
        self.assertEqual(data['next_before_record_id'], 102)
        row = data['records'][0]
        self.assertEqual((row['record_id'],row['action'],row['actor_user_id'],row['device_id']), (102,'cash_close',31,21))
        self.assertEqual(set(row), {'tenant_id','branch_id','record_id','operation_id','actor_user_id','device_id','action','entity_type','entity_key','change_seq','recorded_at'})
        tail = self.get('/administration/activity?limit=1&before_record_id=102').json['data']
        self.assertEqual([r['record_id'] for r in tail['records']], [101])
        self.assertIsNone(tail['next_before_record_id'])
        self.assertEqual(self.get('/administration/activity?tenant_id=8').status_code, 400)
        self.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=9302")
        self.assertEqual(self.get('/administration/activity').status_code, 403)
        self.sql('UPDATE org_plan_entitlements SET is_enabled=1')
        self.sql("UPDATE org_plans SET plan_code='mini'")
        self.assertEqual(self.get('/administration/activity').status_code, 403)
