"""Focused Task 03 regressions: real Flask/signatures, isolated SQL doubles only."""
import json
import unittest
import test_platform_admin as security
from sqlalchemy import insert, update, select, func
from app.modules.platform_admin import management as m, tables as t, crypto as c


class ManagementRegressionTests(unittest.TestCase):
    def setUp(self):
        self.f=security.AdminSecurityTests();self.f.setUp()
        self.assertEqual(self.f.engine.dialect.name,'sqlite')
        self.f.mobile()

    def tearDown(self): self.f.tearDown()

    def call(self,path,body=None,method='POST'):
        return self.f.call(path,body,phone=True,method=method)

    def data(self,response): return self.f.data(response)

    def count(self,table,*where):
        with self.f.engine.connect() as db:
            return db.execute(select(func.count()).select_from(table).where(*where)).scalar_one()

    def error(self,response,status,code):
        self.assertEqual(response.status_code,status,response.get_json())
        result=response.get_json()
        self.assertEqual(result['error']['code'],code)
        self.assertRegex(result['request_id'],r'^[a-f0-9]{24}$')
        return result['error']

    def stage(self,name,changes,target=None):
        body={'resource':name,'operation':'update' if target else 'create',
            'changes':changes,'reason':'Synthetic regression','idempotency_key':c.uid()}
        if target:
            record=self.data(self.call('/'+name+'/'+target,method='GET'))
            body.update(target_id=target,expected_revision=record['revision'])
        return self.call('/approvals',body)

    def seed_device(self,did,status='active'):
        with self.f.engine.begin() as db:
            db.execute(insert(m.devices).values(device_id=did,tenant_id=1,branch_id=1,license_id=1,
                install_key_digest=bytes([did])*32,platform='android',status=status,updated_at=m.utc()))

    def test_01_six_creation_contracts_and_strict_server_allowlist(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(user_id=1,tenant_id=1,email='owner@qa.example.invalid',
                password_hash='!synthetic-unusable',status='active'))
            db.execute(insert(m.features).values(feature_id=1,feature_code='qa.feature',feature_name='Synthetic',
                feature_group='qa',is_system_owner_only=0,status='active'))
            db.execute(insert(m.branches).values(branch_id=2,tenant_id=1,tenant_code='T1',tenant_name='Test Tenant',
                branch_code='B2',branch_name='Second',branch_status='active',tenant_status='active'))
        contracts={
            'users':{'tenant_id':'1','email':'second@qa.example.invalid','status':'invited'},
            'branches':{'tenant_id':'1','branch_code':'QA3','branch_name':'Synthetic third'},
            'assignments':{'tenant_id':'1','branch_id':'1','user_id':'1','role_code':'employee',
                'status':'active','access_from':'2020-01-01T00:00:00Z','access_until':None},
            'licenses':{'tenant_id':'1','branch_id':'2','plan_id':'1','status':'draft'},
            'devices':{'tenant_id':'1','branch_id':'1','license_id':'1','platform':'android','device_label':'QA'},
            'permissions':{'tenant_id':'1','branch_id':0,'user_id':0,'role_code':'employee','feature_id':'1','is_allowed':False},
        }
        for name,values in contracts.items():
            with self.subTest(resource=name):
                self.error(self.stage(name,{**values,'unrelated_scope':None}),400,'INVALID_FIELDS')
                row=self.data(self.stage(name,values))
                self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed',t.audit.c.target_id==row['approval_id']),0)
                result=self.data(self.f.approve(row))
                record=self.data(self.call('/'+name+'/'+result['target_id'],method='GET'))
                self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed',t.audit.c.target_id==row['approval_id']),1)
                if name=='users':
                    self.assertEqual(record['status'],'invited')
                    self.assertNotIn('password_hash',record)
                    self.assertEqual(result['credential_setup'],'pending_private_operator_workflow_no_email_sent')
                if name=='permissions': self.assertEqual(record['branch_id'],'0')

    def test_02_disabled_plan_denies_create_and_enable_but_allows_revoke(self):
        self.seed_device(1,'disabled')
        with self.f.engine.begin() as db: db.execute(update(m.plans).values(status='disabled'))
        self.error(self.stage('devices',{'tenant_id':'1','branch_id':'1','license_id':'1','platform':'android'}),409,'PLAN_DISABLED')
        self.error(self.stage('devices',{'status':'active'},'1'),409,'PLAN_DISABLED')
        row=self.data(self.stage('devices',{'status':'revoked'},'1'))
        self.data(self.f.approve(row))
        self.assertEqual(self.data(self.call('/devices/1',method='GET'))['status'],'revoked')

    def test_03_plan_disabled_after_stage_rolls_back_signed_commit(self):
        row=self.data(self.stage('devices',{'tenant_id':'1','branch_id':'1','license_id':'1','platform':'android'}))
        with self.f.engine.begin() as db: db.execute(update(m.plans).values(status='disabled'))
        error=self.error(self.f.approve(row),409,'PLAN_DISABLED')
        self.assertNotIn('one_time_key',json.dumps(error))
        self.assertEqual(self.count(m.devices),0)
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.failed'),1)
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed'),0)

    def test_04_device_limit_uses_actual_unclaimed_registrations(self):
        self.seed_device(1);self.seed_device(2,'disabled')
        error=self.error(self.stage('devices',{'tenant_id':'1','branch_id':'1','license_id':'1','platform':'android'}),409,'DEVICE_LIMIT')
        details=error['details']
        self.assertEqual((details['plan_name'],details['device_limit'],details['active_registered']),('Mini',1,'1'))
        self.assertEqual((details['branch_id'],details['license_id']),('1','1'))
        self.assertNotIn('claimed',details)
        self.assertIn('Disable/revoke',error['message'])
        self.assertEqual(self.count(m.devices,m.devices.c.activation_claimed_at.is_not(None)),0)
        self.assertEqual(self.count(m.devices),2)

    def test_05_lower_cap_and_existing_active_count_context(self):
        with self.f.engine.begin() as db: db.execute(update(m.plans).values(device_limit=2))
        self.seed_device(1);self.seed_device(2)
        details=self.error(self.stage('plans',{'device_limit':1},'1'),409,'DEVICE_LIMIT')['details']
        self.assertEqual((details['device_limit'],details['proposed_device_limit'],details['active_registered']),(2,1,'2'))
        with self.f.engine.begin() as db: db.execute(update(m.plans).values(device_limit=1))
        details=self.error(self.stage('devices',{'device_label':'Renamed'},'1'),409,'DEVICE_LIMIT')['details']
        self.assertEqual(details['active_registered'],'2')  # Include the existing active target.

    def test_06_selected_license_plan_cap_context(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.plans).values(device_limit=2))
            db.execute(insert(m.plans).values(plan_id=2,plan_code='qa-small',plan_name='Synthetic smaller',device_limit=1,status='active'))
        self.seed_device(1);self.seed_device(2)
        details=self.error(self.stage('licenses',{'plan_id':'2'},'1'),409,'DEVICE_LIMIT')['details']
        self.assertEqual((details['plan_id'],details['device_limit'],details['active_registered']),('2',1,'2'))

    def test_07_invalid_caps_specific_and_other_error_envelopes_unchanged(self):
        for cap in (0,-1,101,True,None,'invalid'):
            self.error(self.stage('plans',{'device_limit':cap},'1'),400,'INVALID_LIMIT')
        response=self.f.web.get('/api/v1/devices/status',base_url='https://api.kallah.in')
        error=self.error(response,401,'AUTH_REQUIRED')
        self.assertEqual(set(error),{'code','message'})

    def test_08_code_and_exact_bigint_search_with_bound_queries(self):
        large=9007199254740993
        with self.f.engine.begin() as db:
            db.execute(update(m.plans).values(plan_name='Entry'))
            db.execute(insert(m.users).values(user_id=large,tenant_id=1,email='large@qa.example.invalid',password_hash='!unusable',status='invited'))
        for resource,query,wanted in [('tenants','T1','1'),('branches','B1','1'),('plans','mini','1'),
                                       ('tenants','1','1'),('users',str(large),str(large))]:
            with self.subTest(resource=resource,query=query):
                rows=self.data(self.call('/'+resource+'?q='+query,method='GET'))['items']
                self.assertIn(wanted,[row['id'] for row in rows])
                self.assertNotIn('password_hash',json.dumps(rows))
        for query in ('%25','%27%20OR%201%3D1--','99999999999999999999999999999'):
            self.assertEqual(self.data(self.call('/users?q='+query,method='GET'))['total'],0)


if __name__=='__main__': unittest.main()
