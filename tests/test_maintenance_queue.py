"""Open maintenance is an authorized branch-scoped read, not an overdue policy."""
from sqlalchemy import text
import test_assets_workflow as fixture
import unittest


class MaintenanceQueueTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.AssetWorkflowTests(); self.base.setUp()
        self.engine,self.client,self.headers=self.base.engine,self.base.client,self.base.headers
        _,aid=self.base.create()
        self.aid=aid
        with self.engine.begin() as db:
            for mid,status in ((1,'scheduled'),(2,'in_progress'),(3,'completed'),(4,'cancelled')):
                db.execute(text("INSERT INTO ops_asset_maintenance(maintenance_id,tenant_id,branch_id,asset_id,maintenance_type,maintenance_status,scheduled_at,maintenance_note) VALUES(:id,7,11,:aid,'service',:status,'2026-11-20 10:00:00','Private note')"),{'id':mid,'aid':aid,'status':status})
            # Deliberately inconsistent rows exercise BOTH scoped join keys.
            db.execute(text("INSERT INTO ops_asset_maintenance(maintenance_id,tenant_id,branch_id,asset_id,maintenance_type,maintenance_status) VALUES(5,7,12,:aid,'repair','scheduled'),(6,8,11,:aid,'repair','scheduled')"),{'aid':aid})
            db.execute(text("UPDATE ops_assets SET asset_status='retired' WHERE asset_id=:aid"),{'aid':aid})

    def tearDown(self):self.base.tearDown()
    def get(self,suffix=''):return self.client.get('/api/v1/assets/maintenance-queue'+suffix,headers=self.headers)

    def test_open_jobs_scoped_paging_and_retired_history_preserved(self):
        first=self.get('?limit=1');self.assertEqual(first.status_code,200,first.json)
        data=first.json['data'];self.assertEqual(data['next_before_maintenance_id'],2)
        row=data['jobs'][0]
        self.assertEqual((row['maintenance_id'],row['asset_id'],row['asset_status']),(2,self.aid,'retired'))
        self.assertEqual(set(row),{'tenant_id','branch_id','maintenance_id','asset_id','maintenance_type','maintenance_status','scheduled_at','asset_code','asset_name','asset_status'})
        tail=self.get('?before_maintenance_id=2').json['data']
        self.assertEqual([job['maintenance_id'] for job in tail['jobs']],[1])
        self.assertIsNone(tail['next_before_maintenance_id'])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ops_asset_maintenance')).scalar(),6)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM fin_expenses')).scalar(),0)

    def test_all_required_permissions_and_query_scope_fail_closed(self):
        for code in ('assets.view','assets.service_reminders','assets.maintenance_log'):
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id IN (SELECT feature_id FROM org_features WHERE feature_code=:code)'),{'code':code})
            self.assertEqual(self.get().status_code,403)
            with self.engine.begin() as db:db.execute(text('UPDATE org_plan_entitlements SET is_enabled=1'))
        for query in ('?branch_id=12','?limit=101','?before_maintenance_id=-1'):
            self.assertEqual(self.get(query).status_code,400)
        self.assertEqual(self.client.post('/api/v1/assets/maintenance-queue',json={},headers=self.headers).status_code,405)
