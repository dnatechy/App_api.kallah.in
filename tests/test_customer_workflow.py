"""Normal Customer writes, actual scoped SQL/receipts and immutable bill links."""
import unittest
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import event, text
import test_purchase_reads as read_fixture

FIELDS = {'customer_code': 'C-SYNTHETIC', 'customer_name': 'Synthetic customer', 'contact_name': None,
          'phone_e164': '+919900000001', 'email': None, 'address_line': None, 'gstin': None, 'status': 'active'}


class CustomerWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.base = read_fixture.PurchaseReadTests()
        self.base.setUp()
        self.client, self.engine = self.base.client, self.base.engine
        self.headers = {'Authorization': 'Bearer fixture'}
        self.sequence = 500
        with self.engine.begin() as db:
            # Preserve the empty historical stub; this suite needs real identity
            # generation and canonical uniqueness, not a permissive mock schema.
            db.execute(text('ALTER TABLE mst_customers RENAME TO empty_customer_stub'))
            db.execute(text("""CREATE TABLE mst_customers(customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id BIGINT NOT NULL,branch_id BIGINT NOT NULL,client_record_id VARCHAR(36),
                customer_code VARCHAR(50) NOT NULL,customer_name VARCHAR(140) NOT NULL,contact_name VARCHAR(120),
                phone_e164 VARCHAR(20),email VARCHAR(191),address_line VARCHAR(255),gstin VARCHAR(15),
                marketing_opt_in INT NOT NULL DEFAULT 0,marketing_opt_in_at DATETIME,
                status VARCHAR(16) NOT NULL DEFAULT 'active',record_version BIGINT NOT NULL DEFAULT 1,
                UNIQUE(branch_id,customer_code),UNIQUE(branch_id,client_record_id))"""))
            for fid, code in enumerate(('customer.view', 'customer.manage', 'customer.contact_preferences',
                                        'customer.purchase_history', 'sales.view', 'sales.history'), 7500):
                db.execute(text("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only,min_plan_level) VALUES(:id,:code,'active',0,:tier)"),
                           {'id': fid, 'code': code, 'tier': 2 if code in ('customer.contact_preferences', 'customer.purchase_history') else 1})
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

    def create(self, code='C-SYNTHETIC'):
        op = self.op('customer_create', {'client_record_id': str(uuid4()), 'fields': {**FIELDS, 'customer_code': code}})
        result = self.post(op)
        self.assertEqual(result.status_code, 200, result.json)
        return op, result.json['data']['entity_id']

    def test_directory_and_profile_reauthorize_before_returning_sensitive_fields(self):
        from app.modules.business_counter import service
        from app.core.errors import ApiError
        _, cid = self.create()
        original = service.require_action
        for path in ('/customers', '/customers/'+str(cid)):
            calls=[]
            def current(db, session, code):
                calls.append(code)
                if len(calls)==2:
                    raise ApiError(403,'BUSINESS_READ_NOT_ALLOWED','Synthetic late revocation')
                return original(db,session,code)
            with patch.object(service,'require_action',side_effect=current):
                result=self.get(path)
            self.assertEqual(result.status_code,403,result.json)
            self.assertNotIn('data',result.json)
            self.assertEqual(calls,['customer.view','customer.view'])

    def test_create_edit_disable_archive_and_immutable_historical_bill(self):
        original, cid = self.create()
        self.assertTrue(self.post(original).json['data']['replayed'])
        detail = self.get('/customers/' + str(cid)).json['data']['customer']
        self.assertEqual((detail['tenant_id'], detail['branch_id'], detail['marketing_opt_in']), (7, 11, False))
        self.assertEqual(detail['client_record_id'], original['payload']['client_record_id'])
        update = self.op('customer_update', {'customer_id': cid, 'client_record_id': detail['client_record_id'],
                         'expected_version': 1, 'fields': {**FIELDS, 'customer_name': 'Changed reference', 'status': 'disabled'}})
        self.assertEqual(self.post(update).json['data']['record_version'], 2)
        self.base.sql('UPDATE ops_documents SET customer_id=' + str(cid) + ' WHERE document_id=5')
        archive = self.op('customer_archive', {'customer_id': cid, 'expected_version': 2})
        self.assertEqual(self.post(archive).status_code, 200)
        self.assertEqual(self.get('/customers/' + str(cid)).status_code, 404)
        self.assertEqual(self.get('/customers').json['data']['customers'], [])
        self.assertEqual(self.post(self.op('customer_update', {**update['payload'], 'expected_version': 3})).status_code, 404)
        history = self.get('/customers/' + str(cid) + '/history')
        self.assertEqual(history.status_code, 200, history.json)
        self.assertEqual([d['document_id'] for d in history.json['data']['documents']], [5])
        self.assertEqual(self.get('/business/receipts/' + original['operation_id']).json['data']['record_version'], 1)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT status FROM mst_customers WHERE customer_id=:cid'), {'cid': cid}).scalar(), 'deleted')
            self.assertEqual(db.execute(text('SELECT grand_total_amount FROM ops_documents WHERE document_id=5')).scalar(), 1625)
            self.assertEqual(db.execute(text("SELECT change_kind FROM ops_sync_changes WHERE origin_operation_id=:op"), {'op': archive['operation_id']}).scalar(), 'tombstone')

    def test_every_plan_core_crud_but_contact_preferences_require_explicit_tier_and_grant(self):
        for plan in ('mini', 'silver', 'gold', 'diamond'):
            self.base.sql("UPDATE org_plans SET plan_code='" + plan + "'")
            _, cid = self.create('C-' + plan)
            consent = self.op('customer_consent', {'customer_id': cid, 'expected_version': 1, 'marketing_opt_in': True})
            self.assertEqual(self.post(consent).status_code, 403 if plan == 'mini' else 200)
        self.base.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=7502")
        self.assertEqual(self.post(self.op('customer_consent', {'customer_id': cid, 'expected_version': 2, 'marketing_opt_in': False})).status_code, 403)
        self.assertEqual(self.get('/customers/' + str(cid)).json['data']['customer']['marketing_opt_in'], True)
        self.assertEqual(self.post(self.op('customer_update', {'customer_id': cid, 'expected_version': 2,
            'client_record_id': self.get('/customers/' + str(cid)).json['data']['customer']['client_record_id'],
            'fields': {**FIELDS, 'customer_code': 'C-diamond', 'marketing_opt_in': False}})).status_code, 400)

    def test_scope_identity_versions_payload_and_duplicate_code_are_enforced(self):
        original, cid = self.create()
        self.assertEqual(self.post({**original, 'payload': {**original['payload'], 'fields': {**FIELDS, 'customer_name': 'Changed replay'}}}).status_code, 409)
        self.assertEqual(self.post(self.op('customer_create', {'client_record_id': str(uuid4()), 'fields': FIELDS})).status_code, 409)
        for payload in ({'customer_id': cid, 'expected_version': 2}, {'customer_id': 9000, 'expected_version': 1}):
            self.assertIn(self.post(self.op('customer_archive', payload)).status_code, (404, 409))
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO mst_customers(tenant_id,branch_id,customer_code,customer_name,phone_e164) VALUES(7,12,'OTHER','Other branch',:phone)"), {'phone': FIELDS['phone_e164']})
        self.assertEqual(len(self.get('/customers').json['data']['customers']), 1)
        self.assertEqual([row['customer_id'] for row in self.get('/customers?search=%2B919900000001').json['data']['customers']], [cid])
        self.assertEqual(self.get('/customers?search=%25').json['data']['customers'], [])
        self.assertEqual(self.get('/customers?branch_id=12').status_code, 400)
        self.assertEqual(self.get('/customers/2').status_code, 404)
        self.assertEqual(self.post(self.op('customer_archive', {'customer_id': 2, 'expected_version': 1})).status_code, 404)

    def test_current_staff_grants_parent_branch_off_and_receipt_revocation(self):
        self.base.sql("UPDATE org_user_branches SET role_code='employee'")
        op = self.op('customer_create', {'client_record_id': str(uuid4()), 'fields': FIELDS})
        self.assertEqual(self.post(op).status_code, 403)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,0,'employee',7500,1),(7,11,0,'employee',7501,1)")
        self.assertEqual(self.post(op).status_code, 200)
        self.base.sql("INSERT INTO org_branch_feature_overrides VALUES(7,11,7500,0)")
        self.assertEqual(self.post(op).status_code, 403)
        self.assertEqual(self.get('/business/receipts/' + op['operation_id']).status_code, 403)
        self.base.sql("UPDATE org_user_branches SET role_code='owner'")
        self.assertEqual(self.get('/customers').status_code, 403)

    def test_late_receipt_failure_rolls_back_customer_and_cursor_then_retries_once(self):
        op = self.op('customer_create', {'client_record_id': str(uuid4()), 'fields': FIELDS})
        def fail(conn, cursor, statement, parameters, context, many):
            if statement.startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic final receipt failure')
        event.listen(self.engine, 'before_cursor_execute', fail)
        self.assertEqual(self.post(op).status_code, 500)
        event.remove(self.engine, 'before_cursor_execute', fail)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM mst_customers')).scalar(), 0)
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM ops_sync_changes')).scalar(), 0)
        self.assertEqual(self.post(op).status_code, 200)
        self.assertTrue(self.post(op).json['data']['replayed'])
        self.assertEqual(len(self.get('/customers').json['data']['customers']), 1)

    def test_contact_and_unknown_fields_are_validated_without_marketing_inference(self):
        for name, value in [('customer_name', ''), ('phone_e164', 'local-number'), ('email', 'invalid'), ('status', 'deleted'), ('gstin', 'bad'), ('customer_code', 'A\nB')]:
            op = self.op('customer_create', {'client_record_id': str(uuid4()), 'fields': {**FIELDS, name: value}})
            self.assertEqual(self.post(op).status_code, 400)
        _, cid = self.create()
        self.base.sql("INSERT INTO org_branch_feature_overrides VALUES(7,11,7504,0)")
        self.assertEqual(self.get('/customers/' + str(cid) + '/history').status_code, 403)
