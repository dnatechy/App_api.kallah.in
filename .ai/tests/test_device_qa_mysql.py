"""Disposable CI only: actual activation, v2 grant, guarded license SQL and retries."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import text

from app.core import pilot
from app.modules.auth import service as auth
from app.modules.devices import service as devices
from app.modules.sync import service as sync
from maintenance.prepare_phase1_qa import build_fixture
import test_phase1_schema_mysql as schema
from test_supplier_workflow import FIELDS


class DeviceQaMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reuse the exact reviewed-DDL setup and hard GitHub/localhost/schema
        # refusal. No alternative URL, hosting path or destructive CLI switch.
        schema.Phase1ApprovedSchemaMysqlTests.setUpClass.__func__(cls)

    def test_actual_activation_v2_missing_catalog_single_device_business_recovery(self):
        now = datetime.now(timezone.utc)
        seed, credentials = build_fixture('kallah_phase0_ci', now+timedelta(days=2))
        with self.engine.begin() as db:
            for statement in re.sub(r'--[^\n]*','',seed).split(';'):
                if statement.strip(): db.execute(text(statement))
        environment = patch.dict(os.environ, dict(KALLAH_DEVICE_TEST_ENABLED='true',
            APP_SECRET_KEY=secrets.token_hex(32), KALLAH_SQLITE_KEK_HEX=secrets.token_hex(32),
            KALLAH_LEASE_PRIVATE_KEY_HEX=secrets.token_hex(32)))
        environment.start();self.addCleanup(environment.stop)
        for module in (auth,devices,sync):
            engine_patch = patch.object(module,'get_engine',return_value=self.engine)
            engine_patch.start();self.addCleanup(engine_patch.stop)
        client=self.app.test_client()
        headers=[];instances=[]
        for device in credentials['devices']:
            instance=str(uuid4());instances.append(instance)
            body=dict(email=credentials['email'],password=credentials['password'],
                activation_key=credentials['activation_key'],installation_key=device['installation_key'],
                platform='android',installation_instance_id=instance,activation_request_id=str(uuid4()))
            response=client.post('/api/v1/devices/activate',json=body)
            self.assertEqual(response.status_code,200)
            headers.append({'Authorization':'Bearer '+response.json['data']['access_token']})
        scope=dict(tenant_id=7,branch_id=11,user_id=31,device_id=101,license_id=1,
            instance_id=instances[0],branch_code='WR')
        scope_patch=patch.object(pilot,'DEVICE_QA_SCOPE',scope)
        scope_patch.start();self.addCleanup(scope_patch.stop)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_plan_entitlements'))
            db.execute(text('DELETE FROM org_features'))
            db.execute(text("UPDATE org_tenants SET branch_code='WR' WHERE tenant_id=7"))
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        path=Path(folder.name)/'qa.json'
        policy=dict(v=2,mode=pilot.DEVICE_QA_MODE,approval_id=str(uuid4()),
            issued_at=int(time.time())-1,expires_at=int(time.time())+3600,
            entries=[{**scope,'features':sorted(pilot.FEATURES)}])
        path.write_text(json.dumps(policy));path.chmod(0o600)
        self.app.config.update(APP_ENV='production',KALLAH_PHASE01_PILOT_ENABLED=True,
            KALLAH_PHASE01_PILOT_POLICY_FILE=str(path),
            KALLAH_PHASE01_PILOT_POLICY_SHA256=hashlib.sha256(path.read_bytes()).hexdigest())
        for flag in ('KALLAH_SYNC_PHASE0_ENABLED','KALLAH_PHASE1_INVENTORY_READ_ENABLED',
                     'KALLAH_PHASE1_STOCK_ENABLED','KALLAH_PHASE1_SUPPLIER_ENABLED','KALLAH_PHASE1_QA_ENABLED'):
            self.app.config[flag]=False
        self.assertEqual(client.get('/api/v1/inventory/products',headers=headers[0]).status_code,200)
        self.assertNotEqual(client.get('/api/v1/phase1/state',headers=headers[1]).status_code,200)
        self.assertNotEqual(client.get('/api/v1/suppliers',headers=headers[1]).status_code,200)
        supplier=client.post('/api/v1/suppliers/operations',headers=headers[0],json=dict(
            operation_id=str(uuid4()),local_sequence=1,actor_user_id=31,action='create',
            client_record_id=str(uuid4()),supplier_id=None,expected_version=0,fields=FIELDS))
        self.assertEqual(supplier.status_code,200)
        sequence=1
        def operation(kind,payload):
            nonlocal sequence
            sequence+=1
            return dict(operation_id=str(uuid4()),local_sequence=sequence,actor_user_id=31,kind=kind,payload=payload)
        def send(op): return client.post('/api/v1/phase1/operations',headers=headers[0],json=op)
        def lines(qty,version):return [dict(product_id=10,quantity=qty,unit_price_paise=1200,expected_balance_version=version)]
        purchase=operation('purchase_receipt',dict(supplier_id=supplier.json['data']['supplier_id'],invoice='V2-QA',lines=lines('2',0)))
        self.assertEqual(send(purchase).status_code,200)
        self.assertTrue(send(purchase).json['data']['replayed'])
        cash=send(operation('cash_open',dict(opening_paise=10000))).json['data']['entity_id']
        for qty,version,error in [('1',0,'STOCK_VERSION_CONFLICT'),('3',1,'NEGATIVE_STOCK_BLOCKED')]:
            response=send(operation('sale_cash',dict(cash_session_id=cash,customer_id=None,lines=lines(qty,version))))
            self.assertEqual(response.json['error']['code'],error)
        sale=operation('sale_cash',dict(cash_session_id=cash,customer_id=None,lines=lines('1',1)))
        # Durable-intent model: denied while revoked, same original UUID then
        # succeeds once after explicit restoration; duplicate returns receipt.
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED']=False
        self.assertNotEqual(send(sale).status_code,200)
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED']=True
        self.assertEqual(send(sale).status_code,200)
        self.assertTrue(send(sale).json['data']['replayed'])
        pending=operation('sale_upi_pending',dict(cash_session_id=None,customer_id=None,lines=lines('1',2)))
        self.assertEqual(send(pending).json['data']['status'],'upi_pending')
        for kind,payload in [('cash_manual_in',dict(session_id=cash,amount_paise=500,reason='QA IN')),
                             ('cash_manual_out',dict(session_id=cash,amount_paise=200,reason='QA OUT')),
                             ('cash_close',dict(session_id=cash,counted_paise=11400))]:
            op=operation(kind,payload)
            self.assertEqual(send(op).status_code,200)
            self.assertTrue(send(op).json['data']['replayed'])
        state=client.get('/api/v1/phase1/state',headers=headers[0]).json['data']
        self.assertEqual(state['cash_sessions'][0]['expected_paise'],11500)
        self.assertEqual(state['cash_sessions'][0]['variance_paise'],-100)
        changes=client.get('/api/v1/sync/pull',headers=headers[0])
        self.assertEqual(changes.status_code,200)
        with self.engine.connect() as db:
            for table,count in [('org_features',0),('org_plan_entitlements',0),('inv_stock_movements',2),('fin_cash_entries',3)]:
                self.assertEqual(db.execute(text('SELECT count(*) FROM '+table)).scalar(),count)
            self.assertEqual(str(db.execute(text('SELECT on_hand_qty FROM inv_stock_balances WHERE product_id=10')).scalar()),'1.000')
        policy['expires_at']=int(time.time())-1
        path.write_text(json.dumps(policy))
        self.app.config['KALLAH_PHASE01_PILOT_POLICY_SHA256']=hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertNotEqual(send(sale).status_code,200)

    def test_review_sql_changes_only_exact_license_and_rolls_back_without_key_changes(self):
        folder=Path(__file__).parents[2]/'.ai/database/pilot'
        def statement(name):
            source=(folder/name).read_text()
            return text(source.split('-- BEGIN GUARDED UPDATE\n')[1].split('-- END GUARDED UPDATE')[0])
        forward=statement('device_qa_license_forward_REVIEW_ONLY.sql')
        rollback=statement('device_qa_license_rollback_REVIEW_ONLY.sql')
        with self.engine.connect() as db:
            transaction=db.begin()
            try:
                # All rows below are synthetic disposable fixtures with actual
                # approved numeric scope so the exact SQL is tested unchanged.
                db.execute(text("UPDATE org_plans SET plan_code='fixture_diamond' WHERE plan_code='diamond'"))
                db.execute(text("INSERT INTO org_plans(plan_id,plan_code,plan_name,device_limit) VALUES(3,'gold','QA Gold',1),(4,'diamond','QA Diamond',1)"))
                db.execute(text("INSERT INTO org_tenants(branch_id,tenant_id,tenant_code,tenant_name,tenant_status,branch_code,branch_name) VALUES(2013,930105,'QA930105','Synthetic only','active','WR','QA')"))
                db.execute(text("INSERT INTO org_users(user_id,tenant_id,email,password_hash) VALUES(2037,930105,'owner@qa.invalid','unused_fixture_hash')"))
                db.execute(text("INSERT INTO org_user_branches(user_id,tenant_id,branch_id,role_code,access_from) VALUES(2037,930105,2013,'owner','2020-01-01')"))
                db.execute(text("INSERT INTO org_licenses(license_id,tenant_id,branch_id,plan_id,activation_key_digest,status,valid_until) VALUES(2008,930105,2013,3,UNHEX(REPEAT('11',32)),'active','2027-11-05 17:48:29')"))
                db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,install_key_digest,platform,activation_claimed_at,installation_instance_id) VALUES(2005,930105,2013,2008,UNHEX(REPEAT('22',32)),'android','2026-01-01','aeb003b9-a553-4c97-8dce-ecdc7a82dfa4')"))
                db.execute(text("INSERT INTO org_auth_sessions(session_id,user_id,device_id,tenant_id,branch_id,current_refresh_hash,refresh_expires_at,session_expires_at) VALUES(:sid,2037,2005,930105,2013,UNHEX(REPEAT('33',32)),UTC_TIMESTAMP()+INTERVAL 1 DAY,UTC_TIMESTAMP()+INTERVAL 1 DAY)"),{'sid':str(uuid4())})
                original=db.execute(text('SELECT activation_key_digest,valid_until FROM org_licenses WHERE license_id=2008')).first()
                self.assertEqual(db.execute(forward).rowcount,1)
                self.assertEqual(db.execute(forward).rowcount,0)
                self.assertEqual(db.execute(rollback).rowcount,1)
                self.assertEqual(db.execute(rollback).rowcount,0)
                for deny,restore in [("UPDATE org_tenants SET branch_code='OTHER' WHERE branch_id=2013","UPDATE org_tenants SET branch_code='WR' WHERE branch_id=2013"),
                                     ("UPDATE org_tenants SET tenant_status='pending' WHERE branch_id=2013","UPDATE org_tenants SET tenant_status='active' WHERE branch_id=2013"),
                                     ("UPDATE org_devices SET status='disabled' WHERE device_id=2005","UPDATE org_devices SET status='active' WHERE device_id=2005"),
                                     ("UPDATE org_user_branches SET role_code='manager' WHERE user_id=2037","UPDATE org_user_branches SET role_code='owner' WHERE user_id=2037")]:
                    db.execute(text(deny));self.assertEqual(db.execute(forward).rowcount,0);db.execute(text(restore))
                self.assertEqual(db.execute(text('SELECT activation_key_digest,valid_until FROM org_licenses WHERE license_id=2008')).first(),original)
            finally:
                transaction.rollback()
