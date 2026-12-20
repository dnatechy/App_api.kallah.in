"""Focused Task 03 regressions: real Flask/signatures, isolated SQL doubles only."""
import json
import unittest
from datetime import timedelta
import test_platform_admin as security
from sqlalchemy import insert, update, select, func, event
from werkzeug.security import check_password_hash, generate_password_hash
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
        if name == 'users' and target is None:
            changes = {**changes, 'password': 'SyntheticTestPassword123!'}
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

    def test_permission_catalog_listing_batches_revisions_without_changing_hashes(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.features), [
                dict(feature_id=1000+i, feature_code=f'qa.batch.revision.{i}',
                     feature_name=f'Batch regression {i}', feature_group='qa',
                     is_system_owner_only=0, status='active')
                for i in range(51)
            ])
            db.execute(insert(t.versions), [
                dict(resource_key='features:1000', revision=7),
                dict(resource_key='features:1050', revision=9),
            ])
            statements = []
            def capture(conn, cursor, statement, parameters, context, executemany):
                if 'org_admin_record_versions' in statement.lower():
                    statements.append(statement)
            event.listen(db, 'before_cursor_execute', capture)
            try:
                pages = [
                    m.listing(db, 'features', {'page': page, 'page_size': 50,
                        'q': 'qa.batch.revision.'})
                    for page in (1, 2)
                ]
                self.assertEqual(len(statements), 2)
                self.assertEqual([len(p['items']) for p in pages], [50, 1])
                self.assertEqual([p['total'] for p in pages], [51, 51])
            finally:
                event.remove(db, 'before_cursor_execute', capture)
            for page in pages:
                for item in page['items']:
                    row = db.execute(select(m.features).where(
                        m.features.c.feature_id == int(item['id']))).mappings().one()
                    self.assertEqual(item, m.project(db, 'features', dict(row)))

    def test_module_catalog_metadata_requires_signed_approval(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.modules).values(
                module_id=901, module_code='sales', module_key='sales',
                module_title='Sales & Billing', feature_group='Sales & Billing',
                group_key='YOUR SHOP', icon_key='point_of_sale',
                display_order=3, status='active', created_at=m.utc(), updated_at=m.utc()))
        before = self.data(self.call('/modules/901', method='GET'))
        staged = self.data(self.stage('modules', {
            'module_title': 'Billing & Sales', 'icon_key': 'point_of_sale',
            'group_key': 'YOUR SHOP', 'display_order': 2,
        }, '901'))
        self.assertEqual(staged['status'], 'pending')
        self.assertEqual(self.data(self.call('/modules/901', method='GET'))['module_title'],
                         before['module_title'])
        completed = self.data(self.f.approve(staged))
        self.assertEqual(completed['status'], 'completed')
        updated = self.data(self.call('/modules/901', method='GET'))
        self.assertEqual((updated['module_title'], updated['display_order']),
                         ('Billing & Sales', '2'))
        self.error(self.stage('modules', {'module_code': 'changed_identity'}, '901'),
                   400, 'INVALID_FIELDS')
        self.error(self.call('/approvals', {
            'resource': 'modules', 'operation': 'create',
            'changes': {'module_code': 'new_module'}, 'reason': 'No new module identity',
            'idempotency_key': c.uid(),
        }), 400, 'OPERATION_UNSUPPORTED')

    def test_01_six_creation_contracts_and_strict_server_allowlist(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.plans).where(m.plans.c.plan_id==1).values(device_limit=4))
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
                    self.assertEqual(record['status'],'active')
                    self.assertNotIn('password_hash',record)
                    self.assertEqual(result['credential_setup'],'password_configured_active_no_email_sent')
                if name=='permissions': self.assertEqual(record['branch_id'],'0')

    def test_password_only_user_reset_requires_signed_approval_and_preserves_identity(self):
        old_password = 'SyntheticOldPassword123!'
        new_password = 'SyntheticNewPassword123!'
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=91, tenant_id=1, email='staff-reset@qa.example.invalid',
                password_hash=generate_password_hash(old_password, method='scrypt'),
                status='active'))
        staged = self.data(self.stage('users', {'password': new_password}, '91'))
        self.assertEqual(staged['status'], 'pending')
        self.assertEqual(staged['change']['changes'], {'password_configured': True})
        self.assertNotIn(new_password, json.dumps(staged))
        self.assertNotIn('_password_hash', json.dumps(staged))
        self.assertEqual(self.count(t.audit, t.audit.c.event=='change.committed'), 0)
        with self.f.engine.connect() as db:
            before = db.execute(select(m.users).where(m.users.c.user_id==91)).mappings().one()
        self.assertTrue(check_password_hash(before['password_hash'], old_password))
        self.assertFalse(check_password_hash(before['password_hash'], new_password))

        completed = self.data(self.f.approve(staged))
        self.assertEqual(completed['status'], 'completed')
        with self.f.engine.connect() as db:
            after = db.execute(select(m.users).where(m.users.c.user_id==91)).mappings().one()
        self.assertFalse(check_password_hash(after['password_hash'], old_password))
        self.assertTrue(check_password_hash(after['password_hash'], new_password))
        self.assertEqual((after['email'], after['status'], after['tenant_id']),
                         ('staff-reset@qa.example.invalid', 'active', 1))
        self.assertNotIn('password_hash', self.data(self.call('/users/91', method='GET')))
        self.assertNotIn(new_password, json.dumps(completed))
        self.assertEqual(self.count(t.audit, t.audit.c.event=='change.committed',
                                    t.audit.c.target_id==staged['approval_id']), 1)

    def test_password_only_reset_rejects_bad_password_immutable_fields_and_stale_revision(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=92, tenant_id=1, email='second-reset@qa.example.invalid',
                password_hash=generate_password_hash('OriginalPassword123!', method='scrypt'),
                status='active'))
        self.error(self.stage('users', {'password': 'short'}, '92'), 400, 'PASSWORD_REQUIRED')
        self.error(self.stage('users', {'password': 'ValidNewPassword123!',
                                        'tenant_id': '4'}, '92'), 400, 'INVALID_FIELDS')
        self.error(self.stage('users', {}, '92'), 400, 'INVALID_FIELDS')
        staged = self.data(self.stage('users', {'password': 'ValidNewPassword123!'}, '92'))
        with self.f.engine.begin() as db:
            db.execute(update(m.users).where(m.users.c.user_id==92)
                       .values(status='disabled'))
        self.error(self.f.approve(staged), 409, 'STALE_REVISION')
        with self.f.engine.connect() as db:
            user = db.execute(select(m.users).where(m.users.c.user_id==92)).mappings().one()
        self.assertEqual(user['status'], 'disabled')
        self.assertTrue(check_password_hash(user['password_hash'], 'OriginalPassword123!'))
        self.assertFalse(check_password_hash(user['password_hash'], 'ValidNewPassword123!'))
        self.assertEqual(self.count(t.audit, t.audit.c.event=='change.committed',
                                    t.audit.c.target_id==staged['approval_id']), 0)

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


    def test_09_mini_one_registered_user_and_one_branch_member(self):
        # An invited Owner created during initial tenant setup also occupies a seat.
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(user_id=1, tenant_id=1,
                email='owner@qa.example.invalid', password_hash='!pending', status='invited'))
            db.execute(insert(m.assignments).values(assignment_id=1, tenant_id=1,
                branch_id=1, user_id=1, role_code='owner', status='active',
                access_from=m.utc()))
            db.execute(insert(m.users).values(user_id=2, tenant_id=1,
                email='old-extra@qa.example.invalid', password_hash='!pending', status='disabled'))
        error=self.error(self.stage('users',{'tenant_id':'1',
            'email':'new@qa.example.invalid','status':'invited'}),409,'USER_LIMIT')
        self.assertEqual((error['details']['user_limit'],
                          error['details']['registered_users'],
                          error['details']['plan_name']),(1,'1','Mini'))
        # Every newly provisioned user is active; a supplied disabled status cannot bypass the cap.
        self.error(self.stage('users',{'tenant_id':'1',
            'email':'bypass@qa.example.invalid','status':'disabled'}),409,'USER_LIMIT')
        self.error(self.stage('users',{'status':'active'},'2'),409,'USER_LIMIT')
        self.error(self.stage('assignments',{'tenant_id':'1','branch_id':'1',
            'user_id':'2','role_code':'employee','status':'active',
            'access_from':'2020-01-01T00:00:00Z'}),409,'USER_LIMIT')
        self.assertEqual(self.count(m.assignments),1)
        self.assertEqual(self.count(m.users),2)

    def test_10_upgrade_license_plan_allows_more_users_and_roles(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(user_id=1,tenant_id=1,
                email='owner@qa.example.invalid',password_hash='!pending',status='invited'))
            db.execute(insert(m.assignments).values(assignment_id=1,tenant_id=1,
                branch_id=1,user_id=1,role_code='owner',status='active',access_from=m.utc()))
            db.execute(insert(m.plans).values(plan_id=2,plan_code='silver',
                plan_name='Silver',device_limit=2,status='active'))
        # Correct upgrade path: edit existing branch license plan_id.
        upgrade=self.data(self.stage('licenses',{'plan_id':'2'},'1'))
        self.data(self.f.approve(upgrade))
        lic=self.data(self.call('/licenses/1',method='GET'))
        self.assertEqual(lic['plan_id'],'2')
        user=self.data(self.f.approve(self.data(self.stage('users',
            {'tenant_id':'1','email':'new@qa.example.invalid','status':'invited'}))))
        self.assertEqual(user['record']['status'],'active')
        added=self.data(self.stage('assignments',{'tenant_id':'1','branch_id':'1',
            'user_id':user['target_id'],'role_code':'employee',
            'access_from':'2020-01-01T00:00:00Z'}))
        self.data(self.f.approve(added))
        self.assertEqual(self.count(m.assignments),2)
        # Downgrade must be denied while two identities and roles occupy seats.
        result=self.error(self.stage('licenses',{'plan_id':'1'},'1'),409,'USER_LIMIT')
        self.assertEqual(result['details']['user_limit'],1)
        self.assertEqual(self.data(self.call('/licenses/1',method='GET'))['plan_id'],'2')

    def test_11_downgrade_after_user_and_role_disable(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.plans).values(plan_id=2,plan_code='silver',
                plan_name='Silver',device_limit=2,status='active'))
            db.execute(update(m.licenses).values(plan_id=2))
            for uid in (1,2):
                db.execute(insert(m.users).values(user_id=uid,tenant_id=1,
                    email=f'user{uid}@qa.example.invalid',password_hash='!pending',status='invited'))
                db.execute(insert(m.assignments).values(assignment_id=uid,
                    tenant_id=1,branch_id=1,user_id=uid,role_code='employee',
                    status='active',access_from=m.utc()))
        self.error(self.stage('licenses',{'plan_id':'1'},'1'),409,'USER_LIMIT')
        self.data(self.f.approve(self.data(self.stage('assignments',{'status':'disabled'},'2'))))
        self.data(self.f.approve(self.data(self.stage('users',{'status':'disabled'},'2'))))
        self.data(self.f.approve(self.data(self.stage('licenses',{'plan_id':'1'},'1'))))
        self.assertEqual(self.data(self.call('/licenses/1',method='GET'))['plan_id'],'1')
        self.assertEqual(self.count(m.users,m.users.c.status != 'disabled'),1)

    def test_12_staged_new_user_revalidated_at_commit(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.plans).values(plan_id=2,plan_code='silver',
                plan_name='Silver',device_limit=2,status='active'))
            db.execute(update(m.licenses).values(plan_id=2))
            db.execute(insert(m.users).values(user_id=1,tenant_id=1,
                email='owner@qa.example.invalid',password_hash='!pending',status='invited'))
        staged=self.data(self.stage('users',{'tenant_id':'1',
            'email':'new@qa.example.invalid','status':'invited'}))
        self.data(self.f.approve(self.data(self.stage('licenses',{'plan_id':'1'},'1'))))
        self.error(self.f.approve(staged),409,'USER_LIMIT')
        self.assertEqual(self.count(m.users),1)
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.failed'),1)

    def test_13_two_mini_branches_have_two_total_user_seats(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.branches).values(branch_id=2,tenant_id=1,
                tenant_code='T1',tenant_name='Test Tenant',
                branch_code='B2',branch_name='Second',branch_status='active',
                tenant_status='active',timezone_name='UTC'))
            db.execute(insert(m.licenses).values(license_id=2,tenant_id=1,
                branch_id=2,plan_id=1,status='active',
                activation_key_digest=b'z'*32,valid_from=m.utc(),
                valid_until=m.utc()+timedelta(days=30)))
            db.execute(insert(m.users).values(user_id=1,tenant_id=1,
                email='owner@qa.example.invalid',password_hash='!pending',status='invited'))
            db.execute(insert(m.assignments).values(assignment_id=1,tenant_id=1,
                branch_id=1,user_id=1,role_code='owner',status='active',access_from=m.utc()))
        user=self.data(self.f.approve(self.data(self.stage('users',
            {'tenant_id':'1','email':'second@qa.example.invalid','status':'invited'}))))
        uid=user['target_id']
        self.error(self.stage('users',{'tenant_id':'1',
            'email':'third@qa.example.invalid','status':'invited'}),409,'USER_LIMIT')
        self.error(self.stage('assignments',{'tenant_id':'1','branch_id':'1',
            'user_id':uid,'role_code':'employee','access_from':'2020-01-01T00:00:00Z'}),409,'USER_LIMIT')
        self.data(self.f.approve(self.data(self.stage('assignments',{
            'tenant_id':'1','branch_id':'2','user_id':uid,'role_code':'employee',
            'access_from':'2020-01-01T00:00:00Z'}))))
        self.assertEqual(self.count(m.assignments),2)



    def test_14_create_new_plan_with_approval_and_upgrade_license(self):
        # A platform admin must never need raw SQL just to add an unavailable plan.
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=1, tenant_id=1, email='owner@qa.example.invalid',
                password_hash='!pending', status='invited'))
            db.execute(insert(m.assignments).values(
                assignment_id=1, tenant_id=1, branch_id=1, user_id=1,
                role_code='owner', status='active', access_from=m.utc()))
            db.execute(insert(m.features).values(
                feature_id=1, feature_code='qa.purchases',
                feature_name='Purchases', feature_group='qa',
                is_system_owner_only=0, status='active'))
        # Existing Mini is immutable until an approved update; duplicate code denied.
        self.error(self.stage('plans', {
            'plan_code':'mini', 'plan_name':'Duplicate Mini',
            'device_limit':1, 'status':'active',
        }), 409, 'DUPLICATE_PLAN')
        self.error(self.stage('plans', {
            'plan_code':'silver', 'plan_name':'Silver', 'device_limit':0,
            'status':'active',
        }), 400, 'INVALID_LIMIT')
        staged=self.data(self.stage('plans', {
            'plan_code':'silver', 'plan_name':'Silver',
            'device_limit':2, 'status':'active',
            'enabled_features':[1],
        }))
        self.assertEqual(self.count(m.plans),1)
        result=self.data(self.f.approve(staged))
        created_id=result['target_id']
        created=self.data(self.call('/plans/'+created_id, method='GET'))
        self.assertEqual(created['plan_code'],'silver')
        self.assertEqual(created['device_limit'],'2')
        self.assertEqual(created['enabled_features'],[1])
        self.assertEqual(self.count(m.plans),2)
        # Upgrade only this branch's license; global Mini record is unchanged.
        upgrade=self.data(self.stage('licenses',{'plan_id':created_id},'1'))
        self.data(self.f.approve(upgrade))
        self.assertEqual(self.data(self.call('/licenses/1',method='GET'))['plan_id'],created_id)
        self.assertEqual(self.data(self.call('/plans/1',method='GET'))['plan_code'],'mini')
        self.assertEqual(self.data(self.call('/plans/1',method='GET'))['device_limit'],'1')
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed'),2)


    def test_15_one_approval_upgrades_mini_to_missing_silver(self):
        # Source plan is the only existing tier: no operator SQL needed.
        with self.f.engine.begin() as db:
            db.execute(insert(m.features).values(
                feature_id=13, feature_code='qa.sale', feature_name='Sales',
                feature_group='sales', is_system_owner_only=0, status='active'))
            db.execute(insert(m.entitlements).values(
                plan_id=1, feature_id=13, is_enabled=1, updated_at=m.utc()))
        self.assertEqual(self.count(m.plans), 1)
        stage=self.data(self.stage('licenses', {'plan_code':'silver'}, '1'))
        self.assertEqual(self.count(m.plans), 1)
        self.assertEqual(stage['change']['changes'], {'plan_code':'silver'})
        result=self.data(self.f.approve(stage))
        self.assertEqual(result['resource'], 'licenses')
        self.assertEqual(self.count(m.plans), 2)
        with self.f.engine.connect() as db:
            created=db.execute(select(m.plans).where(
                m.plans.c.plan_code == 'silver')).mappings().one()
            self.assertEqual(created['device_limit'], 2)
            self.assertEqual(created['plan_name'], 'Silver')
            self.assertEqual(db.execute(select(m.entitlements.c.is_enabled).where(
                m.entitlements.c.plan_id == created['plan_id'],
                m.entitlements.c.feature_id == 13)).scalar_one(), 1)
        self.assertEqual(self.data(self.call('/licenses/1', method='GET'))['plan_id'],
                         str(created['plan_id']))
        self.assertEqual(self.data(self.call('/plans/1', method='GET'))['plan_code'], 'mini')
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed'),1)

    def test_16_selected_plan_code_is_strict_and_commit_revalidates(self):
        # Invalid or code+ID plan override must never change data.
        self.error(self.stage('licenses', {'plan_code':'platinum'}, '1'),
                   400, 'INVALID_INPUT')
        self.error(self.stage('licenses', {'plan_code':'silver','plan_id':'1'}, '1'),
                   400, 'INVALID_FIELDS')
        staged=self.data(self.stage('licenses', {'plan_code':'silver'}, '1'))
        with self.f.engine.begin() as db:
            db.execute(insert(m.plans).values(
                plan_id=2, plan_code='silver', plan_name='Silver',
                device_limit=2, status='disabled', created_at=m.utc(),
                updated_at=m.utc()))
        self.error(self.f.approve(staged), 409, 'PLAN_DISABLED')
        self.assertEqual(self.data(self.call('/licenses/1', method='GET'))['plan_id'], '1')
        self.assertEqual(self.count(m.plans), 2)
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.failed'),1)


    def test_17_plan_code_downgrade_rejects_over_limit_users(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.plans).values(
                plan_id=2, plan_code='silver', plan_name='Silver',
                device_limit=2, status='active',
                created_at=m.utc(), updated_at=m.utc()))
            db.execute(update(m.licenses).values(plan_id=2))
            for uid in (1,2):
                db.execute(insert(m.users).values(
                    user_id=uid, tenant_id=1,
                    email=f'user{uid}@qa.example.invalid',
                    password_hash='!pending', status='invited'))
                db.execute(insert(m.assignments).values(
                    assignment_id=uid, tenant_id=1, branch_id=1,
                    user_id=uid, role_code='employee', status='active',
                    access_from=m.utc()))
        error=self.error(
            self.stage('licenses', {'plan_code':'mini'}, '1'),
            409, 'USER_LIMIT')
        self.assertEqual(error['details']['user_limit'], 1)
        self.assertEqual(self.data(self.call('/licenses/1', method='GET'))['plan_id'], '2')

    def test_18_soft_delete_user_preserves_sql_but_hides_every_default_list(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=2, tenant_id=1, email='accidental@qa.example.invalid',
                password_hash='!unusable', status='disabled'))
            db.execute(insert(m.assignments).values(
                assignment_id=2, user_id=2, tenant_id=1, branch_id=1,
                role_code='employee', status='disabled', access_from=m.utc()))
        pending=self.data(self.stage('users', {'status':'deleted'}, '2'))
        self.assertEqual(self.count(m.users), 1)
        result=self.data(self.f.approve(pending))
        self.assertEqual(result['record']['status'], 'deleted')
        self.assertEqual(self.count(m.users,m.users.c.status=='deleted'),1)
        self.assertEqual(self.count(m.assignments),1)
        self.assertEqual(self.data(self.call('/users',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/assignments',method='GET'))['total'],0)
        self.error(self.call('/users/2',method='GET'),404,'NOT_FOUND')
        # Even query filters cannot reveal an archived record.
        self.assertEqual(self.data(self.call('/users?status=deleted',method='GET'))['total'],0)
        # Existing archived records cannot be restored via the Admin API.
        with self.f.engine.connect() as db:
            revision=m.detail(db,'users','2')['revision']
        self.error(self.call('/approvals',{
            'resource':'users','operation':'update','target_id':'2',
            'expected_revision':revision,'reason':'Attempt restoration',
            'changes':{'status':'active'},'idempotency_key':c.uid(),
        }),409,'RECORD_DELETED')
        # A trusted operator may restore through a separate reviewed DB recovery.
        with self.f.engine.begin() as db:
            db.execute(update(m.users).where(m.users.c.user_id==2)
                       .values(status='disabled'))
        self.assertEqual(self.data(self.call('/users',method='GET'))['total'],1)
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed'),1)

    def test_19_archived_assignment_is_hidden_and_no_longer_active(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=2,tenant_id=1,email='staff@qa.example.invalid',
                password_hash='!unusable',status='active'))
            db.execute(insert(m.assignments).values(
                assignment_id=2,user_id=2,tenant_id=1,branch_id=1,
                role_code='employee',status='active',access_from=m.utc()))
        self.data(self.f.approve(self.data(self.stage('assignments',
            {'status':'deleted'},'2'))))
        self.assertEqual(self.count(m.assignments,m.assignments.c.status=='deleted'),1)
        self.assertEqual(self.data(self.call('/assignments',method='GET'))['total'],0)
        self.error(self.call('/assignments/2',method='GET'),404,'NOT_FOUND')

    def test_20_archiving_only_owner_is_blocked(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=1,tenant_id=1,email='owner@qa.example.invalid',
                password_hash='!unusable',status='active'))
            db.execute(insert(m.assignments).values(
                assignment_id=1,user_id=1,tenant_id=1,branch_id=1,
                role_code='owner',status='active',access_from=m.utc()))
        self.error(self.stage('users',{'status':'deleted'},'1'),409,'LAST_OWNER')
        self.assertEqual(self.count(m.users,m.users.c.status=='active'),1)

    def test_21_archived_tenant_hides_branch_scope_and_denies_new_users(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=2,tenant_id=1,email='existing@qa.example.invalid',
                password_hash='!unusable',status='disabled'))
        self.data(self.f.approve(self.data(self.stage('tenants',
            {'tenant_status':'deleted'},'1'))))
        self.assertEqual(self.data(self.call('/tenants',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/branches',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/users',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/licenses',method='GET'))['total'],0)
        self.error(self.call('/tenants/1',method='GET'),404,'NOT_FOUND')
        self.assertEqual(self.count(m.branches,m.branches.c.tenant_status=='deleted'),1)
        self.error(self.stage('users',{'tenant_id':'1',
            'email':'new@qa.example.invalid'}),409,'TENANT_DELETED')

    def test_22_in_use_plan_cannot_be_archived(self):
        self.error(self.stage('plans', {'status':'deleted'},'1'),
                   409,'PLAN_IN_USE')
        self.assertEqual(self.count(m.plans),1)
        self.assertEqual(self.count(m.plans,m.plans.c.status=='active'),1)

    def test_23_localhost_browser_origin_denied_without_bypassing_phone(self):
        self.f.mobile()
        result=self.call('/browser-login/start',{},method='POST',
                         )
        self.data(result)
        rejected=self.f.web.post('/api/v1/admin/browser-login/start',
            json={},base_url='https://api.kallah.in',
            headers={'Origin':'http://localhost:57950'})
        self.error(rejected,403,'ORIGIN_DENIED')

    def test_24_archived_branch_hides_linked_license_and_device(self):
        self.seed_device(2, 'disabled')
        self.data(self.f.approve(self.data(self.stage(
            'branches', {'branch_status':'deleted'}, '1'))))
        self.assertEqual(self.count(m.branches, m.branches.c.branch_status=='deleted'),1)
        self.assertEqual(self.count(m.licenses),1)
        self.assertEqual(self.count(m.devices),1)
        self.assertEqual(self.data(self.call('/branches',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/licenses',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/devices',method='GET'))['total'],0)
        self.error(self.call('/branches/1',method='GET'),404,'NOT_FOUND')
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=2,tenant_id=1,email='staff@qa.example.invalid',
                password_hash='!unusable',status='disabled'))
        self.error(self.stage('assignments',{'tenant_id':'1',
            'branch_id':'1','user_id':'2','role_code':'employee',
            'access_from':'2020-01-01T00:00:00Z'}),409,'BRANCH_DELETED')

    def test_25_deleted_status_requires_a_status_only_change(self):
        self.error(self.stage('plans',{'status':'deleted',
            'plan_name':'Changed during archive'},'1'),400,'INVALID_FIELDS')
        self.assertEqual(self.count(m.plans,m.plans.c.status=='active'),1)


    def _transfer_fixture(self, cap=2):
        now = m.utc()
        with self.f.engine.begin() as db:
            db.execute(update(m.plans).where(
                m.plans.c.plan_id == 1).values(device_limit=cap))
            db.execute(insert(m.branches).values(
                branch_id=2,tenant_id=1,tenant_code='T1',tenant_name='Test Tenant',
                branch_code='B2',branch_name='Destination',
                branch_status='active',tenant_status='active',
                timezone_name='Asia/Kolkata'))
            db.execute(insert(m.licenses).values(
                license_id=2,tenant_id=1,branch_id=2,
                plan_id=1,status='active',activation_key_digest=b'z'*32,
                valid_from=now-timedelta(days=1),
                valid_until=now+timedelta(days=365)))
            db.execute(insert(m.users).values(
                user_id=1,tenant_id=1,email='staff@qa.example.invalid',
                password_hash='!pending',status='invited'))
            db.execute(insert(m.assignments).values(
                assignment_id=1,user_id=1,tenant_id=1,branch_id=1,
                role_code='employee',status='active',
                access_from=now-timedelta(days=1),created_at=now,updated_at=now))

    def _transfer_stage(self, mode, end=None):
        start = (m.utc()-timedelta(seconds=5)).replace(
            tzinfo=__import__('datetime').timezone.utc).isoformat()
        old=self.data(self.call('/assignments/1',method='GET'))
        return self.call('/approvals', {
            'resource':'assignments','operation':'transfer','target_id':'1',
            'expected_revision':old['revision'],
            'changes':{'destination_branch_id':'2','starts_at':start,
                       'ends_at':end,'mode':mode},
            'reason':'Synthetic staff transfer',
            'idempotency_key':c.uid(),
        })

    def test_18_global_catalog_includes_four_tiers_and_correct_counts(self):
        data=self.data(self.call('/plans/overview',method='GET'))
        self.assertEqual([x['code'] for x in data['items']],
                         ['mini','silver','gold','diamond'])
        self.assertEqual((data['items'][0]['configured'],
                          data['items'][0]['branch_count'],
                          data['items'][0]['active_devices']),(True,1,0))
        self.assertFalse(data['items'][1]['configured'])
        self.seed_device(1,'active')
        self.seed_device(2,'disabled')
        data=self.data(self.call('/plans/overview',method='GET'))
        self.assertEqual(data['items'][0]['active_devices'],1)
        self.assertEqual(data['items'][0]['claimed_devices'],0)

    def test_19_temporary_transfer_is_atomic_and_branch_views_follow_windows(self):
        self._transfer_fixture()
        end = (m.utc()+timedelta(days=2)).replace(
            tzinfo=__import__('datetime').timezone.utc).isoformat()
        staged=self.data(self._transfer_stage('temporary',end))
        self.assertEqual(self.count(m.assignments),1)
        result=self.data(self.f.approve(staged))
        self.assertEqual(result['status'],'completed')
        self.assertEqual(self.count(m.assignments),3)
        a=self.data(self.call('/users?branch_id=1&tenant_id=1',method='GET'))
        b=self.data(self.call('/users?branch_id=2&tenant_id=1',method='GET'))
        self.assertEqual(a['total'],0)
        self.assertEqual(b['total'],1)
        self.assertEqual(self.data(self.call(
            '/assignments?branch_id=1&effective_only=1',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call(
            '/assignments?branch_id=2&effective_only=1',method='GET'))['total'],1)
        with self.f.engine.connect() as db:
            rows=db.execute(select(m.assignments).order_by(
                m.assignments.c.assignment_id)).mappings().all()
        self.assertEqual([x['branch_id'] for x in rows],[1,2,1])
        self.assertEqual(rows[0]['access_until'],rows[1]['access_from'])
        self.assertEqual(rows[1]['access_until'],rows[2]['access_from'])
        self.assertEqual(self.count(t.audit,t.audit.c.event=='change.committed'),1)

    def test_20_permanent_transfer_keeps_user_out_of_source(self):
        self._transfer_fixture()
        staged=self.data(self._transfer_stage('permanent',None))
        self.data(self.f.approve(staged))
        self.assertEqual(self.count(m.assignments),2)
        self.assertEqual(self.data(self.call('/users?branch_id=1',method='GET'))['total'],0)
        self.assertEqual(self.data(self.call('/users?branch_id=2',method='GET'))['total'],1)
        with self.f.engine.connect() as db:
            self.assertEqual(m.active_branch_user_count(db,1),0)
            self.assertEqual(m.active_branch_user_count(db,2),1)

    def test_21_transfer_cannot_bypass_target_branch_plan_capacity(self):
        self._transfer_fixture(cap=1)
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=2,tenant_id=1,email='other@qa.example.invalid',
                password_hash='!pending',status='invited'))
            db.execute(insert(m.assignments).values(
                assignment_id=2,user_id=2,tenant_id=1,branch_id=2,
                role_code='owner',status='active',
                access_from=m.utc()-timedelta(days=1)))
        self.error(self._transfer_stage('permanent',None),409,'USER_LIMIT')
        self.assertEqual(self.count(m.assignments),2)


if __name__=='__main__': unittest.main()
