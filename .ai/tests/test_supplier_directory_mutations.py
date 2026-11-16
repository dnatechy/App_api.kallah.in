"""Normal Supplier writes: explicit action grants, durable receipts, no QA flags."""
import unittest
from uuid import uuid4

from sqlalchemy import text, event
import test_supplier_directory_reads as directory_fixture
from test_supplier_workflow import FIELDS


class SupplierDirectoryMutationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = directory_fixture.SupplierDirectoryReadTests()
        self.fixture.setUp()
        self.base = self.fixture.base
        self.engine, self.client = self.base.engine, self.base.client
        for fid, code in ((502, 'supplier.create'), (503, 'supplier.update'), (504, 'supplier.archive')):
            self.base.sql("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only) "
                          "VALUES(" + str(fid) + ",'" + code + "','active',0)")

    def tearDown(self):
        self.fixture.tearDown()

    def grant(self):
        for fid in (502, 503, 504):
            self.base.sql('INSERT INTO org_plan_entitlements VALUES(2,' + str(fid) + ',1)')

    def operation(self, **changes):
        return dict(operation_id=str(uuid4()), local_sequence=1, actor_user_id=31,
                    action='create', client_record_id=str(uuid4()), supplier_id=None,
                    expected_version=0, fields=FIELDS.copy(), **changes)

    def post(self, operation):
        return self.client.post('/api/v1/supplier-directory/operations', json=operation,
                                headers={'Authorization': 'Bearer fixture'})

    def receipt(self, opid):
        return self.client.get('/api/v1/supplier-directory/receipts/' + opid,
                               headers={'Authorization': 'Bearer fixture'})

    def test_owner_needs_granular_grants_and_parent_view_even_with_legacy_manage(self):
        operation = self.operation()
        self.assertEqual(self.post(operation).status_code, 403)
        self.grant()
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,501,0)')
        denied = self.post(operation)
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json['error']['details']['reason_code'], 'PARENT_FEATURE_DENIED')
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_operations')).scalar(), 0)

    def test_create_edit_archive_replay_receipt_and_posted_history(self):
        self.grant()
        operation = self.operation()
        first = self.post(operation)
        self.assertEqual(first.status_code, 200, first.json)
        sid = first.json['data']['supplier_id']
        self.assertTrue(self.post(operation).json['data']['replayed'])
        edit = {**operation, 'operation_id': str(uuid4()), 'local_sequence': 2,
                'action': 'update', 'supplier_id': sid, 'expected_version': 1,
                'fields': {**FIELDS, 'supplier_name': 'Reviewed vendor'}}
        self.assertEqual(self.post(edit).status_code, 200)
        stale = {**edit, 'operation_id': str(uuid4()), 'local_sequence': 3}
        self.assertEqual(self.post(stale).status_code, 409)
        archive = {**edit, 'operation_id': str(uuid4()), 'local_sequence': 3,
                   'action': 'delete', 'expected_version': 2}
        # Attach a synthetic already-posted invoice; archiving must preserve it.
        self.base.sql('UPDATE ops_documents SET supplier_id=' + str(sid) + ' WHERE document_id=2')
        self.assertEqual(self.post(archive).status_code, 200)
        self.assertTrue(self.post(archive).json['data']['replayed'])
        self.assertEqual(self.receipt(archive['operation_id']).status_code, 200)
        self.assertEqual(self.fixture.get('/' + str(sid)).status_code, 404)
        history = self.base.get('/2').json['data']['document']
        self.assertEqual((history['grand_total_paise'], history['supplier_name']), (162500, 'Reviewed vendor'))
        with self.engine.connect() as db:
            row = db.execute(text('SELECT status,record_version FROM mst_suppliers WHERE supplier_id=:sid'), {'sid': sid}).first()
            self.assertEqual(tuple(row), ('deleted', 3))
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_operations')).scalar(), 3)
            self.assertEqual(db.execute(text("SELECT change_kind FROM ops_sync_changes ORDER BY change_seq DESC LIMIT 1")).scalar(), 'tombstone')
        self.base.sql('UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=504')
        self.assertEqual(self.receipt(archive['operation_id']).status_code, 403)

    def test_staff_requires_exact_action_scope_and_cannot_change_actor(self):
        self.grant()
        for index, role in enumerate(('manager', 'senior_employee', 'employee')):
            self.base.sql("UPDATE org_user_branches SET role_code='" + role + "'")
            self.base.sql('DELETE FROM org_tenant_role_permissions')
            operation = self.operation()
            self.assertEqual(self.post(operation).status_code, 403)
            for fid in (501, 502):
                self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'" + role + "'," + str(fid) + ',1)')
            denied_actor = {**operation, 'actor_user_id': 32}
            self.assertEqual(self.post(denied_actor).status_code, 403)
            operation['local_sequence'] = index + 1
            operation['fields']['supplier_code'] = 'STAFF-' + str(index)
            response = self.post(operation)
            self.assertEqual(response.status_code, 200, response.json)

    def test_receipt_failure_rolls_back_all_business_and_cursor_changes(self):
        self.grant()
        with self.engine.connect() as db:
            before = db.execute(text('SELECT count(*) FROM mst_suppliers')).scalar()
        def fail(connection, clause, *args):
            if str(clause).startswith('INSERT INTO ops_sync_operations'):
                raise RuntimeError('Synthetic receipt failure')
        event.listen(self.engine, 'before_execute', fail)
        try:
            self.assertEqual(self.post(self.operation()).status_code, 500)
        finally:
            event.remove(self.engine, 'before_execute', fail)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM mst_suppliers')).scalar(), before)
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_operations')).scalar(), 0)
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_changes')).scalar(), 0)
