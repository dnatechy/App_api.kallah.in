"""CI-only verification of the exact reviewed staging DDL, including FKs/CHECKs.
No hosting use. Refuses connections unless GitHub Actions + exact localhost DB.
"""
import os
import base64
import hashlib
import hmac
import json
import secrets
import re
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from app.core.errors import ApiError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from app import create_app
from app.modules.sync import service as sync
from app.modules.auth import service as auth
from app.modules.devices import service as devices
from app.core.device_crypto import lease_public_key_hex
from maintenance.prepare_phase1_qa import build_fixture
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from app.modules.phase1 import service
from app.modules.suppliers import service as suppliers
from app.modules.inventory import stock
from maintenance.check_phase1_readiness import REQUIRED, INDEXES
from maintenance.inspect_pilot_schema import inspect as inspect_pilot_schema
from test_supplier_workflow import FIELDS

class Phase1ApprovedSchemaMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = os.getenv('KALLAH_PHASE0_MYSQL_TEST_URL')
        if not raw:
            raise unittest.SkipTest('No disposable approved-schema MySQL URL')
        url = make_url(raw)
        if os.getenv('GITHUB_ACTIONS') != 'true' or url.host != '127.0.0.1' or url.database != 'kallah_phase0_ci':
            raise RuntimeError('Refusing fixture DDL outside exact disposable CI schema')
        cls.engine = create_engine(url)
        cls.addClassCleanup(cls.engine.dispose)
        source = (Path(__file__).parents[2] / '.ai/database/staging/01_phase1_qa_FRESH_REVIEW_ONLY.sql').read_text(encoding='utf-8')
        tables = re.findall(r'CREATE TABLE IF NOT EXISTS (\w+)', source)
        # All identifiers are from the reviewed repository artifact, never URL/body input.
        with cls.engine.begin() as db:
            db.execute(text('SET FOREIGN_KEY_CHECKS=0'))
            for table in reversed(tables):
                db.execute(text('DROP TABLE IF EXISTS `' + table + '`'))
            db.execute(text('SET FOREIGN_KEY_CHECKS=1'))
        sql = re.sub(r'--[^\n]*', '', source)
        with cls.engine.begin() as db:
            for statement in sql.split(';'):
                if statement.strip():
                    db.execute(text(statement))
            migration = (Path(__file__).parents[2] / '.ai/database/migrations/20261117_device_replacement.sql').read_text(encoding='utf-8')
            for statement in re.sub(r'--[^\n]*', '', migration).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        cls.app = create_app()
        cls.app.config.update(APP_ENV='staging', TESTING=True, KALLAH_SYNC_PHASE0_ENABLED=True,
            KALLAH_PHASE1_INVENTORY_READ_ENABLED=True, KALLAH_PHASE1_STOCK_ENABLED=True,
            KALLAH_PHASE1_SUPPLIER_ENABLED=True, KALLAH_PHASE1_QA_ENABLED=True)

    def configure_pilot(self, activations, bodies):
        pass

    def test_exact_approved_schema_full_receipt_sale_cash_and_second_device(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.engine.begin() as db:
            report=inspect_pilot_schema(db)
            self.assertFalse(report["columns_not_visible_or_absent"])
            self.assertFalse(report["indexes_not_visible_or_absent"])
            found = {}
            for table, column in db.execute(text('SELECT table_name,column_name FROM information_schema.columns WHERE table_schema=DATABASE()')):
                found.setdefault(table, set()).add(column)
            for table, columns in REQUIRED.items():
                self.assertLessEqual(columns, found.get(table, set()), table)
            indexes = set(db.execute(text('SELECT table_name,index_name FROM information_schema.statistics WHERE table_schema=DATABASE()')).all())
            self.assertLessEqual(INDEXES, indexes)
            seed, credentials = build_fixture('kallah_phase0_ci', now.replace(tzinfo=timezone.utc) + timedelta(days=2))
            for statement in re.sub(r'--[^\n]*', '', seed).split(';'):
                if statement.strip():
                    db.execute(text(statement))
        environment = patch.dict(os.environ, {
            'KALLAH_DEVICE_TEST_ENABLED':'true',
            'APP_SECRET_KEY':secrets.token_hex(32),
            'KALLAH_SQLITE_KEK_HEX':secrets.token_hex(32),
            'KALLAH_LEASE_PRIVATE_KEY_HEX':secrets.token_hex(32),
        })
        environment.start()
        self.addCleanup(environment.stop)
        for module in (auth, devices, sync):
            engine_patch = patch.object(module, 'get_engine', return_value=self.engine)
            engine_patch.start()
            self.addCleanup(engine_patch.stop)
        client = self.app.test_client()
        bodies, activations, actors = [], [], []
        for device in credentials['devices']:
            body = {'email':credentials['email'], 'password':credentials['password'],
                'activation_key':credentials['activation_key'], 'installation_key':device['installation_key'],
                'platform':device['platform'], 'installation_instance_id':str(uuid4()),
                'activation_request_id':str(uuid4())}
            # Wrong credentials never claim a device. All successful sessions are
            # issued by the REAL activation handler, never inserted by fixtures.
            self.assertEqual(client.post('/api/v1/devices/activate', json={**body,'password':'wrong'}).status_code,401)
            response = client.post('/api/v1/devices/activate', json=body)
            self.assertEqual(response.status_code,200)
            data = response.get_json()['data']
            replay = client.post('/api/v1/devices/activate', json=body)
            self.assertEqual(replay.status_code,200)
            self.assertTrue(hmac.compare_digest(data['sqlite_key_hex'],replay.get_json()['data']['sqlite_key_hex']))
            self.assertEqual(client.post('/api/v1/devices/activate', json={**body,'installation_instance_id':str(uuid4())}).status_code,409)
            # Verify the original signed bytes against the public key. These are
            # ephemeral CI-only signing/wrapping secrets, never production keys.
            version,payload,signature=data['offline_lease'].split('.')
            self.assertEqual(version,'v1')
            raw=base64.urlsafe_b64decode(payload+'='*(-len(payload)%4))
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(lease_public_key_hex())).verify(
                base64.urlsafe_b64decode(signature+'='*(-len(signature)%4)),raw)
            claims=json.loads(raw)
            self.assertEqual((claims['v'],claims['device_id'],claims['tenant_id'],claims['branch_id'],claims['instance_id'],claims['plan']),
                (1,device['device_id'],7,11,body['installation_instance_id'],'diamond'))
            self.assertLessEqual(claims['issued_at'],int(datetime.now(timezone.utc).timestamp()))
            self.assertLess(int(datetime.now(timezone.utc).timestamp()),claims['expires_at'])
            self.assertLessEqual(claims['expires_at'],claims['license_expires_at'])
            self.assertLessEqual(claims['expires_at']-claims['issued_at'],86400)
            with self.app.app_context():
                actors.append(auth.authenticate_access_token(data['access_token']))
            bodies.append(body)
            activations.append(data)
        actor,other=actors
        self.configure_pilot(activations,bodies)
        headers={'Authorization':'Bearer '+activations[0]['access_token']}
        second_headers={'Authorization':'Bearer '+activations[1]['access_token']}
        with self.engine.connect() as db:
            stored=db.execute(text('SELECT device_id,wrapped_key,key_fingerprint FROM org_device_sqlite_keys ORDER BY device_id')).mappings().all()
            self.assertEqual(len(stored),2)
            for record,data in zip(stored,activations):
                self.assertEqual(len(record['wrapped_key']),60)
                self.assertTrue(hmac.compare_digest(record['key_fingerprint'],hashlib.sha256(bytes.fromhex(data['sqlite_key_hex'])).digest()))
        self.assertFalse(hmac.compare_digest(activations[0]['sqlite_key_hex'],activations[1]['sqlite_key_hex']))
        seq = 1
        def post(kind, payload):
            nonlocal seq
            seq += 1
            op = {'operation_id':str(uuid4()),'local_sequence':seq,'actor_user_id':31,'kind':kind,'payload':payload}
            response = client.post('/api/v1/phase1/operations', json=op, headers=headers)
            self.assertEqual(response.status_code,200)
            result = response.get_json()['data']
            retry = client.post('/api/v1/phase1/operations', json=op, headers=headers)
            self.assertEqual(retry.status_code,200)
            self.assertTrue(retry.get_json()['data']['replayed'])
            return result
        def lines(quantity, version):
            return [{'product_id':10,'quantity':quantity,'unit_price_paise':1200,'expected_balance_version':version}]
        with patch.object(sync, 'get_engine', return_value=self.engine), self.app.app_context():
            vendor_response=client.post('/api/v1/suppliers/operations', headers=headers, json={
                'operation_id':str(uuid4()),'local_sequence':1,'actor_user_id':31,'action':'create',
                'client_record_id':str(uuid4()),'supplier_id':None,'expected_version':0,'fields':FIELDS})
            self.assertEqual(vendor_response.status_code,200)
            vendor=vendor_response.get_json()['data']
            post('purchase_receipt', {'supplier_id':vendor['supplier_id'],'invoice':'QA001','lines':lines('2',0)})
            cash = post('cash_open', {'opening_paise':10000})['entity_id']
            post('sale_cash', {'cash_session_id':cash,'customer_id':None,'lines':lines('1',1)})
            post('sale_upi_pending', {'cash_session_id':None,'customer_id':None,'lines':lines('1',2)})
            post('cash_manual_in', {'session_id':cash,'amount_paise':500,'reason':'QA cash IN'})
            post('cash_manual_out', {'session_id':cash,'amount_paise':200,'reason':'QA cash OUT'})
            post('cash_close', {'session_id':cash,'counted_paise':11400})
            self.assertEqual(stock.read_stock(other,10)['on_hand_qty'],'1.000')
            state_response=client.get('/api/v1/phase1/state',headers=second_headers)
            self.assertEqual(state_response.status_code,200)
            state=state_response.get_json()['data']
            self.assertEqual(state['cash_sessions'][0]['expected_paise'],11500)
            self.assertEqual(state['cash_sessions'][0]['variance_paise'],-100)
            ledger = service.cash_ledger(other,cash,limit=2)
            self.assertTrue(ledger['has_more'])
            self.assertEqual(ledger['entries'][0]['document_id'],state['documents'][1]['document_id'])
            self.assertEqual(ledger['entries'][0]['amount_paise'],1200)
            final = service.cash_ledger(other,cash,after_entry_id=ledger['next_after_entry_id'],limit=2,snapshot=ledger['snapshot'])
            self.assertFalse(final['has_more'])
            self.assertEqual(final['entries'][0]['kind'],'manual_out')
            self.assertEqual(final['session']['expected_paise'],11500)
            history=service.document_history(other,'sale',limit=1)
            self.assertTrue(history['has_more'])
            self.assertEqual(history['documents'][0]['payments'][0]['status'],'pending')
            older=service.document_history(other,'sale',limit=1,before_document_id=history['next_before_document_id'],expected_revision=history['revision'])
            self.assertFalse(older['has_more'])
            self.assertEqual(older['documents'][0]['status'],'posted')
            purchases=service.document_history(other,'purchase',supplier_id=vendor['supplier_id'])
            self.assertEqual(len(purchases['documents']),1)
            self.assertEqual(purchases['documents'][0]['total_paise'],2400)


            self.assertIn('phase1_document', {c['entity_type'] for c in sync.pull(other)['changes']})
            post('branch_product_update',{'product_id':10,'selling_price_paise':1300,'is_available':False,'expected_record_version':1})
            product=service.branch_product_detail(other,10)
            self.assertEqual((product['selling_price_paise'],product['record_version'],product['is_available']),(1300,2,False))
            self.assertIn('branch_product',{c['entity_type'] for c in sync.pull(other)['changes']})
            movements=service.stock_movements(other,10,limit=1)
            self.assertTrue(movements['has_more'])
            self.assertEqual(movements['movements'][0]['quantity_change'],'-1.000')
            earlier=service.stock_movements(other,10,limit=1,before_movement_id=movements['next_before_movement_id'],expected_revision=movements['revision'])
            self.assertFalse(earlier['has_more'])
            self.assertEqual(earlier['movements'][0]['quantity_change'],'2.000')
            self.assertEqual(earlier['on_hand_qty'],'1.000')


        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),3)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_expenses')).scalar(),0)
            self.assertEqual(db.execute(text("SELECT count(*) FROM fin_payments WHERE direction='out'")).scalar(),0)

        def supplier_op(sequence, code, *, existing=None, name='Synthetic QA race'):
            return {'operation_id':str(uuid4()),'local_sequence':sequence,'actor_user_id':31,
                'action':'update' if existing else 'create','client_record_id':existing['client_record_id'] if existing else str(uuid4()),
                'supplier_id':existing['supplier_id'] if existing else None,'expected_version':existing['record_version'] if existing else 0,
                'fields':{**FIELDS,'supplier_code':code,'supplier_name':name}}
        def race(actors, operations):
            barrier=threading.Barrier(2)
            def send(index):
                with self.app.app_context():
                    barrier.wait(timeout=15)
                    try:return suppliers.post(actors[index],operations[index])
                    except ApiError as error:return error.code
            with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(send,[0,1]))
        with patch.object(sync,'get_engine',return_value=self.engine),self.app.app_context():
            identical=supplier_op(100,'QA-RACE-RETRY')
            result=race([actor,actor],[identical,identical])
            self.assertEqual(sorted(r['replayed'] for r in result),[False,True])
            result=race([actor,other],[supplier_op(101,'QA-RACE-CODE'),supplier_op(1,'QA-RACE-CODE')])
            self.assertEqual(sum(isinstance(r,dict) for r in result),1)
            self.assertIn('SUPPLIER_IDENTITY_CONFLICT',result)
            original=suppliers.detail(actor,vendor['supplier_id'])['supplier']
            result=race([actor,other],[supplier_op(102,original['supplier_code'],existing=original,name='QA first editor'),supplier_op(2,original['supplier_code'],existing=original,name='QA second editor')])
            self.assertEqual(sum(isinstance(r,dict) for r in result),1)
            self.assertIn('SUPPLIER_VERSION_CONFLICT',result)
            self.assertEqual(suppliers.detail(actor,vendor['supplier_id'])['supplier']['record_version'],2)
        with self.engine.connect() as db:
            for code in ['QA-RACE-RETRY','QA-RACE-CODE']:
                self.assertEqual(db.execute(text('SELECT count(*) FROM mst_suppliers WHERE tenant_id=7 AND supplier_code=:code'),{'code':code}).scalar(),1)
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)

        # Server-side feature revocation and expiry are enforced even with the
        # previously valid real access token; neither may post queued work.
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_plan_entitlements e JOIN org_features f USING(feature_id) SET e.is_enabled=0 WHERE f.feature_code='supplier.manage'"))
        denied=client.post('/api/v1/suppliers/operations',headers=headers,json=supplier_op(200,'QA-DENIED'))
        self.assertEqual(denied.status_code,403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_from=:start,valid_until=:end"),{'start':now-timedelta(days=2),'end':now-timedelta(days=1)})
        expired=client.get('/api/v1/phase1/state',headers=second_headers)
        self.assertEqual(expired.status_code,403)
        self.assertEqual(expired.get_json()['error']['code'],'LICENSE_EXPIRED')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),2)
            self.assertEqual(db.execute(text('SELECT count(*) FROM fin_cash_entries')).scalar(),3)


class ProductionPilotApprovedSchemaMysqlTests(Phase1ApprovedSchemaMysqlTests):
    """Same actual activation/workflow under production, global flags OFF.

    Inherits the exact destructive-CI guard; never executable against hosting.
    """
    def configure_pilot(self, activations, bodies):
        import tempfile
        import time
        from app.core import pilot
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_tenants SET branch_code='PILOT-QA' WHERE tenant_id=7"))
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path=Path(directory.name)/'policy.json'
        policy={'v':1,'approval_id':str(uuid4()),'issued_at':int(time.time())-1,
            'expires_at':int(time.time())+3600,'entries':[
                {'tenant_id':7,'branch_id':11,'user_id':31,'device_id':data['device_id'],
                 'license_id':1,'instance_id':body['installation_instance_id'],'features':sorted(pilot.FEATURES)}
                for data,body in zip(activations,bodies)]}
        path.write_text(json.dumps(policy),encoding='utf-8');path.chmod(0o600)
        self.app.config.update(APP_ENV='production',KALLAH_PHASE01_PILOT_ENABLED=True,
            KALLAH_PHASE01_PILOT_POLICY_FILE=str(path),
            KALLAH_PHASE01_PILOT_POLICY_SHA256=hashlib.sha256(path.read_bytes()).hexdigest())
        for flag in ('KALLAH_SYNC_PHASE0_ENABLED','KALLAH_PHASE1_INVENTORY_READ_ENABLED',
                     'KALLAH_PHASE1_STOCK_ENABLED','KALLAH_PHASE1_SUPPLIER_ENABLED','KALLAH_PHASE1_QA_ENABLED'):
            self.app.config[flag]=False
        # Both actual authenticated devices start here. No session bypass or
        # APP_ENV mutation is used to authorize any subsequent business call.
        client=self.app.test_client()
        headers={'Authorization':'Bearer '+activations[0]['access_token']}
        self.assertEqual(client.get('/api/v1/inventory/products',headers=headers).status_code,200)
        caps=client.get('/api/v1/sync/capabilities',headers=headers)
        self.assertEqual(caps.status_code,200)
        self.assertTrue(caps.get_json()['data']['feature_enabled'])
        # Immediate policy-file revocation blocks the same valid session.
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED']=False
        self.assertEqual(client.get('/api/v1/inventory/products',headers=headers).status_code,503)
        self.app.config['KALLAH_PHASE01_PILOT_ENABLED']=True
