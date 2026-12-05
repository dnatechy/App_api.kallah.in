"""Normal Customer synchronization, real policy/rows/events; synthetic DB only."""
import base64
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from app.core.device_crypto import lease_public_key_hex
from app.modules.sync import operational
import test_customer_workflow as fixture


class OperationalSyncTests(unittest.TestCase):
    def test_utf8_customer_wire_hash_matches_dart_contract_vector(self):
        import hashlib
        row = dict(customer_id=10, record_version=2,
                   client_record_id='11111111-1111-4111-8111-111111111111', customer_code='C-PROFILE',
                   customer_name='\u0ba4\u0bae\u0bbf\u0bb4\u0bcd "Trade"', contact_name=None, phone_e164=None,
                   email=None, address_line=None, gstin=None, status='active',
                   marketing_opt_in=False, marketing_opt_in_at=None)
        record = operational.record({'tid': 7, 'bid': 11}, row)
        self.assertEqual(record['sha256'], '8986f8625857e21dbf5eae4fd4b043956cb067915a5aeb831f7cc36039e3a4b8')
        digest = hashlib.sha256(('10:2:upsert:' + record['sha256'] + '\n').encode()).hexdigest()
        self.assertEqual(digest, '2c4ae08457c155601047ff98c5a831a6966006c412202f6856a5f32c2863e5a8')

    def setUp(self):
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client, self.engine = self.base.client, self.base.engine
        with self.engine.begin() as db:
            db.execute(text('ALTER TABLE org_devices ADD COLUMN installation_instance_id TEXT'))
            tenant_columns = {
                row[1] for row in db.execute(text('PRAGMA table_info(org_tenants)')).all()
            }
            if 'tenant_code' not in tenant_columns:
                db.execute(text('ALTER TABLE org_tenants ADD COLUMN tenant_code TEXT'))
            if 'branch_code' not in tenant_columns:
                db.execute(text('ALTER TABLE org_tenants ADD COLUMN branch_code TEXT'))
            db.execute(text(
                "UPDATE org_tenants SET tenant_code='T-7', branch_code='B-11'"
            ))
            db.execute(text("UPDATE org_devices SET installation_instance_id='11111111-1111-4111-8111-111111111111'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        sync_engine = patch('app.modules.sync.service.get_engine', return_value=self.engine)
        sync_engine.start(); self.addCleanup(sync_engine.stop)
        # Test-only: surface unexpected SQLite fixture SQL failures in CI.
        app = self.client.application
        app.config['PROPAGATE_EXCEPTIONS'] = True
        def rethrow_sqlite_error(error):
            raise error
        app.register_error_handler(OperationalError, rethrow_sqlite_error)
        grant = self.get('/lease')
        self.assertEqual(grant.status_code, 200, grant.json)
        self.revision = grant.json['data']['policy_revision']

    def get(self, suffix):
        return self.client.get('/api/v1/sync/operational' + suffix, headers=self.base.headers)

    def page(self, suffix='bootstrap', query=''):
        return self.get('/customers/' + suffix + '?policy_revision=' + self.revision + query)

    def test_signed_lease_has_only_current_bound_customer_read_no_write_authority(self):
        data = self.get('/lease').json['data']
        prefix, raw, signature = data['read_lease'].split('.')
        decode = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(lease_public_key_hex())).verify(decode(signature), decode(raw))
        claims = json.loads(decode(raw))
        self.assertEqual(prefix, 'read1')
        self.assertEqual(claims['scope'], dict(tenant_id=7, branch_id=11, device_id=21, user_id=31))
        self.assertEqual(claims['read_features'], ['customer.view'])
        self.assertEqual(claims['purpose'], 'offline_business_read')
        self.assertLessEqual(claims['expires_at'] - claims['issued_at'], 86400)
        self.assertFalse(data['write_authority'])
        self.assertNotIn('key', claims)
        online = self.base.get('/business/capabilities').json['data']
        self.assertEqual(claims['policy_revision'], online['policy_revision'])
        self.assertFalse(online['offline_authority'])
        self.assertEqual(online['offline_read_policy_version'], 2)

    def test_policy2_negotiation_does_not_bypass_admin_deny_or_assignment_revocation(self):
        first = self.get('/policy-v2')
        self.assertEqual(first.status_code, 200, first.json)
        before = first.json['data']['policy_revision']
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,7500,0)'))
        changed = self.get('/policy-v2')
        self.assertEqual(changed.status_code, 200, changed.json)
        data = changed.json['data']
        self.assertNotEqual(data['policy_revision'], before)
        self.assertFalse(data['write_authority'])
        raw = data['read_lease'].split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
        decisions = {row['feature_code']: row['allowed'] for row in claims['features']}
        self.assertFalse(decisions['customer.view'])
        self.assertFalse(decisions['customer.manage'])
        self.assertEqual(self.page().status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET status='revoked'"))
        self.assertEqual(self.get('/policy-v2').status_code, 403)
        self.assertEqual(self.base.get('/business/capabilities').status_code, 403)

    def test_full_policy_delivers_denies_without_customer_access_and_tracks_admin_changes(self):
        first = self.get('/policy')
        self.assertEqual(first.status_code, 200, first.json)
        def claims(response):
            token = response.json['data']['read_lease']
            prefix, raw, signature = token.split('.')
            decode = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(lease_public_key_hex())).verify(decode(signature), decode(raw))
            self.assertEqual(prefix, 'policy1')
            return json.loads(decode(raw))
        before = claims(first)
        online = self.base.get('/business/capabilities').json['data']
        self.assertEqual(before['features'], online['features'])
        self.assertEqual(before['policy_revision'], online['policy_revision'])
        self.assertEqual(before['purpose'], 'offline_effective_policy')
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,7500,0)'))
        denied = claims(self.get('/policy'))
        self.assertNotEqual(before['policy_revision'], denied['policy_revision'])
        decisions = {r['feature_code']: r['allowed'] for r in denied['features']}
        self.assertFalse(decisions['customer.view'])
        self.assertFalse(decisions['customer.manage'])
        self.assertEqual(self.get('/lease').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_branch_feature_overrides'))
        self.assertEqual(claims(self.get('/policy'))['policy_revision'], before['policy_revision'])
        self.assertEqual(self.get('/policy?branch_id=12').status_code, 400)
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET status='revoked'"))
        self.assertEqual(self.get('/policy').status_code, 403)

    def test_owner_user_deny_changes_signed_policy_and_blocks_direct_reads(self):
        before = self.base.get('/business/capabilities').json['data']
        self.assertTrue(next(f for f in before['features'] if f['feature_code'] == 'customer.view')['allowed'])
        self.assertEqual(self.base.get('/customers').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'owner',7500,0)"))
        current = self.base.get('/business/capabilities').json['data']
        denied = next(f for f in current['features'] if f['feature_code'] == 'customer.view')
        self.assertFalse(denied['allowed'])
        self.assertEqual(denied['reason_code'], 'ROLE_DENIED')
        self.assertNotEqual(current['policy_revision'], before['policy_revision'])
        self.assertEqual(self.base.get('/customers').status_code, 403)
        self.assertEqual(self.get('/lease').status_code, 403)
        self.assertEqual(self.get('/policy').status_code, 200)

    def test_full_policy_staff_deny_downgrade_and_late_change_are_not_stale_allows(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='employee'"))
        result = self.get('/policy')
        self.assertEqual(result.status_code, 200, result.json)
        revision = result.json['data']['policy_revision']
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',7500,1)"))
        self.assertNotEqual(self.get('/policy').json['data']['policy_revision'], revision)
        original = operational.load_business_policy
        count = 0
        def change(*args):
            nonlocal count
            count += 1
            result = original(*args)
            if count == 2:
                result[1]['plan_code'] = 'mini'
            return result
        with patch.object(operational, 'load_business_policy', side_effect=change):
            self.assertEqual(self.get('/policy').status_code, 409)


    def test_policy_v2_is_signed_and_offline_until_license_or_assignment_expiry(self):
        legacy = self.get('/policy')
        current = self.get('/policy-v2')
        self.assertEqual(legacy.status_code, 200, legacy.json)
        self.assertEqual(current.status_code, 200, current.json)

        def verified(response, expected_prefix, expected_version, expected_purpose):
            token = response.json['data']['read_lease']
            prefix, raw, signature = token.split('.')
            decode = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(lease_public_key_hex())).verify(
                decode(signature), decode(raw)
            )
            self.assertEqual(prefix, expected_prefix)
            claims = json.loads(decode(raw))
            self.assertEqual(claims['v'], expected_version)
            self.assertEqual(claims['purpose'], expected_purpose)
            return claims

        v1 = verified(legacy, 'policy1', 1, 'offline_effective_policy')
        v2 = verified(current, 'policy2', 2, 'offline_effective_policy_v2')
        self.assertLessEqual(v1['expires_at'] - v1['issued_at'], 86400)
        self.assertGreater(v2['expires_at'] - v2['issued_at'], 86400)
        self.assertEqual(v1['policy_revision'], v2['policy_revision'])
        self.assertEqual(v1['features'], v2['features'])
        self.assertFalse(current.json['data']['write_authority'])

        with self.engine.begin() as db:
            db.execute(text(
                "UPDATE org_user_branches SET access_until='2098-01-01 00:00:00'"
            ))
        bounded = verified(self.get('/policy-v2'), 'policy2', 2,
                           'offline_effective_policy_v2')
        self.assertLessEqual(
            bounded['expires_at'],
            int(datetime(2098, 1, 1, tzinfo=timezone.utc).timestamp()),
        )

    def test_bootstrap_pages_bound_snapshot_cursor_and_full_profiles_without_foreign_records(self):
        for code in ('A', 'B', 'C'):
            self.base.create(code)
        first = self.page(query='&limit=2')
        self.assertEqual(first.status_code, 200, first.json)
        data = first.json['data']
        self.assertTrue(data['has_more'])
        self.assertEqual(len(data['records']), 2)
        self.assertEqual(data['source_count'], 3)
        self.assertEqual(data['records'][0]['record']['phone_e164'], fixture.FIELDS['phone_e164'])
        continuation = '&after_id=' + str(data['next_after_id']) + '&expected_cursor=' + str(data['server_cursor']) + '&expected_snapshot=' + data['snapshot']
        last = self.page(query=continuation)
        self.assertEqual(last.status_code, 200, last.json)
        self.assertFalse(last.json['data']['has_more'])
        self.assertEqual(last.json['data']['snapshot'], data['snapshot'])
        self.base.create('D')
        self.assertEqual(self.page(query=continuation).status_code, 409)
        self.assertEqual(self.page(query='&after_id=1').status_code, 400)
        with patch.object(operational, 'MAX_CUSTOMERS', 1):
            self.assertEqual(self.page().status_code, 413)

    def test_change_feed_tombstone_replay_and_unlogged_change_digest_mismatch(self):
        _, cid = self.base.create()
        first = self.page().json['data']
        operation = self.base.op('customer_archive', {'customer_id': cid, 'expected_version': 1})
        self.assertEqual(self.base.post(operation).status_code, 200)
        result = self.page('pull', '&cursor=' + str(first['server_cursor']))
        self.assertEqual(result.status_code, 200, result.json)
        data = result.json['data']
        self.assertEqual(data['changes'][0]['change_kind'], 'tombstone')
        self.assertIsNone(data['changes'][0]['record'])
        self.assertEqual(data['changes'][0]['record_version'], 2)
        self.assertEqual(data['changes'], self.page('pull', '&cursor=' + str(first['server_cursor'])).json['data']['changes'])
        self.assertEqual(self.base.post(operation).status_code, 200)
        self.assertEqual(self.page('pull', '&cursor=' + str(data['next_cursor'])).json['data']['changes'], [])
        self.assertNotEqual(data['snapshot'], first['snapshot'])
        with self.engine.begin() as db:
            db.execute(text("UPDATE mst_customers SET record_version=3 WHERE customer_id=:id"), {'id': cid})
        changed = self.page('pull', '&cursor=' + str(data['next_cursor'])).json['data']
        self.assertEqual(changed['changes'], [])
        self.assertNotEqual(changed['snapshot'], data['snapshot'])

    def test_gap_current_scope_denial_unknown_query_and_late_policy_change_fail_closed(self):
        self.base.create()
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM ops_sync_changes'))
        self.assertEqual(self.page('pull', '&cursor=0').status_code, 409)
        for query in ('&tenant_id=8', '&branch_id=12', '&limit=0', '&limit=101', '&cursor=1&cursor=2'):
            self.assertEqual(self.page('pull', query).status_code, 400)
        self.assertEqual(self.get('/lease?branch_id=12').status_code, 400)
        self.assertEqual(self.get('/customers/unsupported').status_code, 404)
        with self.engine.begin() as db:
            db.execute(text('INSERT INTO org_branch_feature_overrides VALUES(7,11,7500,0)'))
        self.assertEqual(self.page().status_code, 403)
        self.assertEqual(self.get('/lease').status_code, 403)

    def test_staff_grant_deny_revocation_and_lease_expiry_bounds(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_user_branches SET role_code='employee'"))
        self.assertEqual(self.get('/lease').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',7500,1)"))
        self.assertEqual(self.get('/lease').status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',7500,0)"))
        self.assertEqual(self.get('/lease').status_code, 403)
        with self.engine.begin() as db:
            db.execute(text('DELETE FROM org_tenant_role_permissions WHERE is_allowed=0'))
            db.execute(text("UPDATE org_licenses SET valid_until='2020-01-01'"))
        self.assertEqual(self.get('/lease').status_code, 403)


class SyncV2AndDeviceCommandTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client, self.engine = self.base.client, self.base.engine
        self.inst = '11111111-1111-4111-8111-111111111111'
        with self.engine.begin() as db:
            # Session validation reads the same identity columns as the hosted schema.
            # Core identity columns are already part of the shared Phase-0 fixture.
            db.execute(text('ALTER TABLE org_devices ADD COLUMN installation_instance_id TEXT'))
            db.execute(text("UPDATE org_devices SET installation_instance_id=:inst"), {'inst': self.inst})
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            db.execute(text('ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT'))
            db.execute(text('ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0'))
            db.execute(text('ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0'))
            db.execute(text("""
                CREATE TABLE syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE ops_device_commands (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    device_id INTEGER NOT NULL, installation_uid TEXT NOT NULL,
                    request_uid TEXT NOT NULL, command_uid TEXT NOT NULL,
                    requester_user_id INTEGER NOT NULL, query_id TEXT NOT NULL,
                    query_version INTEGER NOT NULL, purpose TEXT NOT NULL,
                    permission TEXT NOT NULL, policy_revision TEXT NOT NULL,
                    parameters_json TEXT NOT NULL, signed_envelope TEXT NOT NULL,
                    status TEXT NOT NULL, reason TEXT, result_json TEXT,
                    created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL,
                    claimed_ms INTEGER, completed_ms INTEGER, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, command_uid)
                )
            """))
        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)


    def test_supplier_v2_persists_canonical_master_and_preserves_long_uid(self):
        from app.modules.sync import service
        from app.core.errors import ApiError
        scope = dict(tid=7, bid=11, uid=31, did=21)
        uid = "sup-" + "a" * 80
        with self.engine.begin() as db:
            initial_count = db.execute(text("SELECT COUNT(*) FROM mst_suppliers")).scalar()
            body = {"action": "upsert", "fields": {
                "table": "mst_parties", "uid_col": "party_uid", "uid_val": uid,
                "row": {"party_uid": uid, "party_type": "SUPPLIER",
                        "party_name": "Canonical Supplier", "phone": "9876543210",
                        "address_json": '{"address":"Test address"}', "is_active": 1}}}
            status, revision, image, before = service._v2_apply_module_domain(
                db, scope, "supplier", uid, body, 0, 100)
            self.assertEqual((status, revision, before), ("APPLIED", 1, None))
            self.assertEqual(image["row"]["party_uid"], uid)
            stored = db.execute(text("SELECT * FROM mst_suppliers WHERE supplier_name='Canonical Supplier'")).mappings().one()
            self.assertEqual(stored["supplier_name"], "Canonical Supplier")
            self.assertEqual(stored["phone_e164"], "+919876543210")
            self.assertEqual(len(stored["client_record_id"]), 36)
            self.assertEqual(image["row"]["address_json"], '{"address": "Test address"}')
            with self.assertRaises(ApiError) as denied:
                service._v2_apply_module_domain(db, scope, "supplier", uid, body, 1, 101,
                    function_key="suppliers.overview.open")
            self.assertEqual(denied.exception.code, "FUNCTION_ACTION_MISMATCH")
            body["fields"]["row"].update(party_name="Updated Supplier", is_active=0)
            status, revision, image, before = service._v2_apply_module_domain(
                db, scope, "supplier", uid, body, 1, 101)
            self.assertEqual((status, revision), ("APPLIED", 2))
            self.assertEqual(before["row"]["party_name"], "Canonical Supplier")
            self.assertEqual(image["row"]["party_name"], "Updated Supplier")
            self.assertEqual(image["row"]["is_active"], 0)
            stale = service._v2_apply_module_domain(db, scope, "supplier", uid, body, 1, 102)
            self.assertEqual(stale[0], "CONFLICT")
            self.assertEqual(db.execute(text("SELECT record_version FROM mst_suppliers WHERE supplier_id=:sid"), {"sid": stored["supplier_id"]}).scalar(), 2)
            # Snapshot recovery reads canonical masters even without retained log payloads.
            snapshot = service._v2_supplier_snapshot_items(db, scope, 102)
            current = next(item for item in snapshot if item["aggregate_uid"] == uid)
            self.assertEqual(current["aggregate"]["row"]["party_name"], "Updated Supplier")
            self.assertEqual(current["revision"], 2)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_replica_log")).scalar(), 0)
            db.execute(text("UPDATE syn_replica_identity SET server_revision=3"))
            ahead = service._v2_supplier_snapshot_items(db, scope, 103)
            current = next(item for item in ahead if item["aggregate_uid"] == uid)
            self.assertEqual(current["aggregate"]["unavailable"], "canonical_supplier_revision_missing")
            with self.assertRaises(ApiError):
                service._v2_apply_module_domain(db, scope, "supplier", uid, body, 3, 103)
            # Missing canonical parents require reconciliation instead of another insert.
            db.execute(text("UPDATE syn_replica_identity SET host_key='999',server_revision=2"))
            with self.assertRaises(ApiError) as caught:
                service._v2_apply_module_domain(db, scope, "supplier", uid, body, 2, 103)
            self.assertEqual(caught.exception.code, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED")
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM mst_suppliers")).scalar(), initial_count + 1)



    def test_supplier_canonical_uid_and_version_are_shared_only_within_tenant(self):
        from app.modules.sync import service
        scope = dict(tid=7, bid=11, uid=31, did=21)
        uid = "sup-shared-canonical"
        body = {"action": "upsert", "fields": {"table": "mst_parties",
            "uid_col": "party_uid", "uid_val": uid,
            "row": {"party_uid": uid, "party_type": "SUPPLIER",
                    "party_name": "Shared supplier", "is_active": 1}}}
        with self.engine.begin() as db:
            initial_count = db.execute(text("SELECT COUNT(*) FROM mst_suppliers")).scalar()
            first = service._v2_apply_module_domain(db, scope, "supplier", uid, body, 0, 100)
            self.assertEqual(first[:2], ("APPLIED", 1))
            other_branch = {**scope, "bid": 12}
            snapshot = service._v2_supplier_snapshot_items(db, other_branch, 101)
            self.assertEqual(next(r for r in snapshot if r["aggregate_uid"] == uid)["revision"], 1)
            changed = service._v2_apply_module_domain(
                db, other_branch, "supplier", uid, body, 1, 102)
            self.assertEqual(changed[:2], ("APPLIED", 2))
            snapshot = service._v2_supplier_snapshot_items(db, scope, 103)
            self.assertEqual(next(r for r in snapshot if r["aggregate_uid"] == uid)["revision"], 2)
            self.assertEqual(service._v2_supplier_snapshot_items(
                db, {**scope, "tid": 99, "bid": 99}, 104), [])
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM mst_suppliers")).scalar(),
                             initial_count + 1)

    def test_crm_group_v2_writes_canonical_rows_and_keeps_branch_scope(self):
        from app.core.errors import ApiError
        from app.modules.sync import service
        scope = dict(tid=7, bid=11, uid=31, did=21)
        with self.engine.begin() as db:
            db.execute(text("""CREATE TABLE IF NOT EXISTS crm_groups (
                tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                record_uid TEXT NOT NULL, group_code TEXT NOT NULL,
                name TEXT NOT NULL, group_kind TEXT NOT NULL, state TEXT NOT NULL,
                rule_ref TEXT, record_version INTEGER NOT NULL, modified_at_ms INTEGER NOT NULL,
                deleted_at_ms INTEGER, PRIMARY KEY(branch_id,record_uid))"""))
            db.execute(text("""INSERT INTO crm_groups VALUES
                (7,12,'group-source','GRP-1','Other branch','VIP','ACTIVE',NULL,9,1,NULL)"""))
            body = {"action": "upsert", "fields": {
                "table": "crm_groups", "uid_col": "record_uid", "uid_val": "group-source",
                "row": {"record_uid": "group-source", "group_code": "GRP-1",
                        "name": "Current branch", "group_kind": "SEGMENT", "state": "ACTIVE"}}}
            result = service._v2_apply_module_domain(
                db, scope, "crm_group", "group-source", body, 0, 10,
                function_key="customers.customer_groups.create_group")
            self.assertEqual(result[:2], ("APPLIED", 1))
            self.assertEqual(result[2]["row"]["name"], "Current branch")
            self.assertNotIn("branch_id", result[2]["row"])
            snapshot = service._v2_crm_group_snapshot_items(db, scope)
            self.assertEqual(len(snapshot), 1)
            self.assertEqual(snapshot[0]["aggregate"]["row"]["name"], "Current branch")
            self.assertEqual(db.execute(text(
                "SELECT name FROM crm_groups WHERE branch_id=12")).scalar(), "Other branch")
            stale = service._v2_apply_module_domain(
                db, scope, "crm_group", "group-source", body, 0, 11)
            self.assertEqual(stale[0], "CONFLICT")
            body["fields"]["row"]["branch_id"] = 12
            with self.assertRaises(ApiError):
                service._v2_apply_module_domain(
                    db, scope, "crm_group", "group-source", body, 1, 11)
            del body["fields"]["row"]["branch_id"]
            body["fields"]["row"]["group_kind"] = "WHOLESALE"
            with self.assertRaises(ApiError) as denied:
                service._v2_apply_module_domain(
                    db, scope, "crm_group", "group-source", body, 1, 11)
            self.assertEqual(denied.exception.code, "CLASSIFICATION_DENIED")

    def test_module_write_permission_cannot_be_borrowed_from_another_domain(self):
        from types import SimpleNamespace
        from app.modules.sync import service
        allowed = SimpleNamespace(allowed=True)
        decisions = {"customers.customer_directory.create_customer": allowed,
                     "suppliers.supplier_directory.create_supplier": allowed}
        owner = {"role_code": "owner", "user_id": 31}
        self.assertFalse(service._v2_authorize_module_command(
            decisions, owner, "supplier", "customers.customer_directory.create_customer"))
        self.assertTrue(service._v2_authorize_module_command(
            decisions, owner, "supplier", "suppliers.supplier_directory.create_supplier"))
        self.assertFalse(service._v2_authorize_module_command(
            decisions, {"role_code": "revoked", "user_id": 31}, "supplier",
            "suppliers.supplier_directory.create_supplier"))

    def test_module_intents_never_acknowledge_without_canonical_business_writes(self):
        from app.core.errors import ApiError
        from app.modules.sync import service
        with self.engine.begin() as db:
            for domain, action in (("cash_register", "open_register"),
                                   ("sales_document", "post"),
                                   ("asset_ops", "register_asset")):
                with self.assertRaises(ApiError) as caught:
                    service._v2_apply_module_domain(
                        db, dict(tid=7, bid=11, uid=31, did=21), domain,
                        "intent-only", {"action": action, "fields": {}}, 0, 1)
                self.assertEqual(caught.exception.status, 409)
                self.assertEqual(caught.exception.code, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED")
            # Unknown graphs are a retryable rollout hold, never a partial
            # Supplier/Group write or a terminal receipt.
            for domain in ("supplier", "crm_group", "sales_document"):
                with self.assertRaises(ApiError) as caught:
                    service._v2_apply_module_domain(
                        db, dict(tid=7, bid=11, uid=31, did=21), domain,
                        "graph-source", {"action": "upsert", "fields": {},
                                         "canonical_graph": {"version": 1, "rows": []}}, 0, 1)
                self.assertEqual(caught.exception.status, 409)
                self.assertEqual(caught.exception.code, "SYNC_V2_CANONICAL_PROJECTION_REQUIRED")
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM syn_replica_identity")).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_replica_log")).scalar(), 0)

    def test_v2_capabilities_commands_changes_checkpoints_and_signed_snapshot(self):
        import hashlib
        from app.core.device_crypto import verify_signed_envelope
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['contract_version'], 2)
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertTrue(cd['business_writes'])
        self.assertTrue(cd['device_commands'])
        self.assertEqual(cd['domains'], ['customer'])
        epoch = cd['epoch']
        self.assertTrue(epoch)

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        agg_uid = str(uuid4())
        op_uid = str(uuid4())
        cmd_body = json.dumps({
            'action': 'upsert',
            'fields': {
                'customer_code': 'C-V2-01',
                'customer_name': 'V2 Customer',
                'contact_name': None,
                'phone_e164': '+919876543210',
                'email': None,
                'address_line': None,
                'gstin': None,
                'status': 'active',
            },
        }, sort_keys=True, separators=(',', ':'))
        req_hash = hashlib.sha256(cmd_body.encode('utf-8')).hexdigest()
        cmd_payload = {
            **scope,
            'commands': [{
                'operation_uid': op_uid,
                'installation_sequence': 1,
                'aggregate_kind': 'customer',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'customer.manage',
                'policy_revision': 'rev1',
                'command_body': cmd_body,
                'request_hash': req_hash,
            }],
        }
        res = self.client.post('/api/v1/sync/v2/commands', json=cmd_payload, headers=self.base.headers)
        self.assertEqual(res.status_code, 200, res.json)
        self.assertEqual(res.json['data']['receipts'][0]['status'], 'APPLIED')

        # Idempotent replay returns same APPLIED receipt.
        replay = self.client.post('/api/v1/sync/v2/commands', json=cmd_payload, headers=self.base.headers)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json['data']['receipts'][0]['status'], 'APPLIED')

        # Unsupported domain is rejected.
        bad_body = json.dumps({'action': 'upsert'})
        bad_res = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': str(uuid4()),
                'installation_sequence': 2,
                'aggregate_kind': 'sales',
                'aggregate_uid': str(uuid4()),
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'sales.view',
                'policy_revision': 'rev1',
                'command_body': bad_body,
                'request_hash': hashlib.sha256(bad_body.encode()).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(bad_res.status_code, 200, bad_res.json)
        self.assertEqual(bad_res.json['data']['receipts'][0]['status'], 'REJECTED')

        # Pull changes.
        qs = f"installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50"
        changes = self.client.get(f'/api/v1/sync/v2/changes?{qs}', headers=self.base.headers)
        self.assertEqual(changes.status_code, 200, changes.json)
        self.assertEqual(len(changes.json['data']['changes']), 1)
        self.assertEqual(changes.json['data']['changes'][0]['aggregate']['customer_code'], 'C-V2-01')

        # Epoch mismatch returns 410 for snapshot recovery.
        bad_epoch_qs = qs.replace(epoch, 'wrong-epoch')
        self.assertEqual(self.client.get(f'/api/v1/sync/v2/changes?{bad_epoch_qs}', headers=self.base.headers).status_code, 410)

        # Acknowledge checkpoint.
        ack = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope, 'stream': 'general', 'filter_version': 1, 'applied_seq': 1,
        }, headers=self.base.headers)
        self.assertEqual(ack.status_code, 200, ack.json)
        self.assertEqual(ack.json['data']['applied_seq'], 1)

        # Signed snapshot recovery.
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=general&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['snapshot_uid'], sd['snapshot_uid'])
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        self.assertEqual(len(sd['items']), 1)

    def test_device_command_inbox_roundtrip_and_expiry(self):
        from app.core.device_crypto import verify_signed_envelope
        created = self.client.post('/api/v1/device-data/requests', json={
            'device_id': 21,
            'query_id': 'device.queue_summary',
            'parameters': {},
        }, headers=self.base.headers)
        self.assertEqual(created.status_code, 200, created.json)
        req_uid = created.json['data']['request_uid']
        cmd_uid = created.json['data']['command_uid']

        # Claim signed command from inbox.
        inbox = self.client.get(
            f'/api/v1/devices/commands?installation_uid={self.inst}&limit=1',
            headers=self.base.headers,
        )
        self.assertEqual(inbox.status_code, 200, inbox.json)
        cmds = inbox.json['data']['commands']
        self.assertEqual(len(cmds), 1)
        claim = verify_signed_envelope(cmds[0]['signed_envelope'], 'cmd1')
        self.assertEqual(claim['command_uid'], cmd_uid)
        self.assertEqual(claim['query_id'], 'device.queue_summary')

        # Second claim sees empty inbox.
        inbox2 = self.client.get(
            f'/api/v1/devices/commands?installation_uid={self.inst}&limit=1',
            headers=self.base.headers,
        )
        self.assertEqual(inbox2.json['data']['commands'], [])

        # Submit result.
        submit = self.client.post(f'/api/v1/devices/commands/{cmd_uid}/result', json={
            'request_uid': req_uid,
            'command_uid': cmd_uid,
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'status': 'COMPLETED',
            'query_id': 'device.queue_summary',
            'query_version': 1,
            'executed_ms': 1700000000000,
            'fields': ['pending_count'],
            'row_count': 1,
            'truncated': False,
            'rows': [{'pending_count': 0}],
        }, headers=self.base.headers)
        self.assertEqual(submit.status_code, 200, submit.json)
        self.assertTrue(submit.json['data']['accepted'])

        # Requester reads completed result.
        fetched = self.client.get(f'/api/v1/device-data/requests/{req_uid}', headers=self.base.headers)
        self.assertEqual(fetched.status_code, 200, fetched.json)
        self.assertEqual(fetched.json['data']['status'], 'COMPLETED')
        self.assertEqual(fetched.json['data']['result']['rows'], [{'pending_count': 0}])


class OwnerAdministrationAndSyncV2Tests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst = str(uuid4())
        self.staff_inst = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('install_key_digest', 'BLOB'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
                ('activated_at', 'TEXT'),
                ('updated_at', 'TEXT'),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            pcols = {c['name'] for c in inspect(db).get_columns('org_plans')}
            if 'device_limit' not in pcols:
                db.execute(text("ALTER TABLE org_plans ADD COLUMN device_limit INTEGER DEFAULT 3"))
            if 'plan_name' not in pcols:
                db.execute(text("ALTER TABLE org_plans ADD COLUMN plan_name TEXT DEFAULT 'Gold'"))
            lcols = {c['name'] for c in inspect(db).get_columns('org_licenses')}
            if 'activation_key_digest' not in lcols:
                db.execute(text("ALTER TABLE org_licenses ADD COLUMN activation_key_digest BLOB"))
            if 'updated_at' not in lcols:
                db.execute(text("ALTER TABLE org_licenses ADD COLUMN updated_at TEXT"))
            ubcols = {c['name'] for c in inspect(db).get_columns('org_user_branches')}
            if 'assignment_id' not in ubcols:
                db.execute(text("ALTER TABLE org_user_branches ADD COLUMN assignment_id INTEGER DEFAULT 1"))
            if 'updated_at' not in ubcols:
                db.execute(text("ALTER TABLE org_user_branches ADD COLUMN updated_at TEXT"))
            rpcols = {c['name'] for c in inspect(db).get_columns('org_tenant_role_permissions')}
            if 'updated_at' not in rpcols:
                db.execute(text("ALTER TABLE org_tenant_role_permissions ADD COLUMN updated_at TEXT"))
            fcols = {c['name'] for c in inspect(db).get_columns('org_features')}
            if 'feature_name' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN feature_name TEXT"))

            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_plans SET device_limit=3, plan_name='Gold' WHERE plan_id=:pid"
            ), {'pid': pid})
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, platform='android', "
                "device_label='Owner Tablet' WHERE device_id=21"
            ), {'inst': self.inst})
            # Add active staff member (user_id=32, senior_employee) + staff device (device_id=22)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(assignment_id,tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(2,7,11,32,'senior_employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Senior Staff Tablet','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.staff_inst})
            # Active session for senior_employee on device 22 + secondary owner session on device 22
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-staff',7,11,32,22,NULL,'2099-01-01','2099-01-01'),"
                "('sess-sec-owner',7,11,31,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Add admin.view + admin.manage + reports.diamond_only (sales.view already exists in fixture!)
            db.execute(text(
                "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_name,feature_group,status,min_plan_level,is_system_owner_only) "
                "VALUES(901,'admin.view','Admin View','Admin','active',1,0),"
                "(902,'admin.manage','Admin Manage','Admin','active',1,0),"
                "(904,'reports.diamond_only','Diamond Report','Reports & Analytics','active',4,0)"
            ))
            db.execute(text(
                "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) "
                "VALUES(:pid,901,1),(:pid,902,1),(:pid,904,0)"
            ), {'pid': pid})
            # Replication + administration Hosting tables
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS ops_branch_settings (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, setting_code TEXT NOT NULL,
                    owner_scope TEXT NOT NULL, config_version INTEGER NOT NULL,
                    value_json TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid)
                )
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_audit_logs (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER, branch_id INTEGER,
                    actor_user_id INTEGER, device_id INTEGER,
                    event_code TEXT NOT NULL, outcome TEXT NOT NULL,
                    reason_code TEXT
                )
            """))
            # Explicit owner device designation for device 21
            db.execute(text("""
                INSERT INTO ops_branch_settings
                (tenant_id, branch_id, record_uid, setting_code, owner_scope,
                 config_version, value_json, record_version, modified_at_ms)
                VALUES (7, 11, 'bset:11:owner', 'security.owner_device_id', 'BRANCH',
                        1, :vjson, 1, 1700000000000)
            """), {'vjson': json.dumps({'device_id': 21})})

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'staff-fixture':
                return {
                    'session_id': 'sess-staff', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'senior_employee',
                }
            if token == 'secondary-owner':
                return {
                    'session_id': 'sess-sec-owner', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 31, 'device_id': 22, 'role_code': 'owner',
                }
            if token == 'owner-2':
                return {
                    'session_id': 'owner-sess-2', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 31, 'device_id': 23, 'role_code': 'owner',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.staff_headers = {'Authorization': 'Bearer staff-fixture'}
        self.secondary_owner_headers = {'Authorization': 'Bearer secondary-owner'}

    def test_owner_device_management_permissions_and_v2_branch_settings_sync(self):
        import hashlib
        from app.core.device_crypto import verify_signed_envelope

        # 1. Senior Employee (device 22) AND Secondary Owner login (device 22) MUST be denied Owner Device endpoints.
        for hdrs in (self.staff_headers, self.secondary_owner_headers):
            denied = self.client.post('/api/v1/devices/owner/enroll', json={
                'device_label': 'Unauthorized Counter',
                'platform': 'android',
                'staff_user_id': 32,
                'role_code': 'employee',
                'reason': 'Not designated owner device',
            }, headers=hdrs)
            self.assertEqual(denied.status_code, 403, denied.json)
            self.assertEqual(denied.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Designated Owner Device (device 21) enrolls 3rd device within dynamic quota (2/3 -> 3/3).
        enrolled = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 3 Billing',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'senior_employee',
            'allowed_modules': ['sales'],
            'reason': 'New billing tablet',
        }, headers=self.base.headers)
        self.assertEqual(enrolled.status_code, 200, enrolled.json)
        ed = enrolled.json['data']
        new_device_id = ed['device_id']
        self.assertRegex(ed['one_time_install_key'], r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4})

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^[A-HJ-NP-Z2-9]{4}(?:-[A-HJ-NP-Z2-9]{4}){3}$')

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4})

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4})

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^[A-HJ-NP-Z2-9]{4}(?:-[A-HJ-NP-Z2-9]{4}){3}$')

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)
        self.assertEqual(ed['quota'], {'used': 3, 'limit': 3})

        # 3. 4th device enrollment MUST fail dynamically with DEVICE_LIMIT_REACHED.
        overflow = self.client.post('/api/v1/devices/owner/enroll', json={
            'device_label': 'Counter 4 Overflow',
            'platform': 'android',
            'staff_user_id': 32,
            'role_code': 'employee',
            'reason': 'Exceeds plan limit',
        }, headers=self.base.headers)
        self.assertEqual(overflow.status_code, 403, overflow.json)
        self.assertEqual(overflow.json['error']['code'], 'DEVICE_LIMIT_REACHED')

        # 4. Reassign newly enrolled device; protect primary Owner device (21).
        reassigned = self.client.post(f'/api/v1/devices/owner/{new_device_id}/assign', json={
            'staff_user_id': 32,
            'role_code': 'manager',
            'device_label': 'Counter 3 Manager Tablet',
            'reason': 'Promoted to manager',
        }, headers=self.base.headers)
        self.assertEqual(reassigned.status_code, 200, reassigned.json)
        self.assertEqual(reassigned.json['data']['role_code'], 'manager')

        protect_owner = self.client.post('/api/v1/devices/owner/21/revoke', json={
            'reason': 'Cannot revoke primary owner device',
        }, headers=self.base.headers)
        self.assertEqual(protect_owner.status_code, 409, protect_owner.json)
        self.assertEqual(protect_owner.json['error']['code'], 'OWNER_DEVICE_PROTECTED')

        # 5. Revoke test device (new_device_id) cleanly (leaving active emulators/devices untouched).
        revoked = self.client.post(f'/api/v1/devices/owner/{new_device_id}/revoke', json={
            'reason': 'Test device decommissioned',
        }, headers=self.base.headers)
        self.assertEqual(revoked.status_code, 200, revoked.json)
        self.assertEqual(revoked.json['data']['status'], 'revoked')

        # 6. License key rotation returns one-time key.
        rotated = self.client.post('/api/v1/devices/owner/license-rotate', json={
            'reason': 'Scheduled quarterly rotation',
        }, headers=self.base.headers)
        self.assertEqual(rotated.status_code, 200, rotated.json)
        self.assertRegex(rotated.json['data']['one_time_activation_key'],
                         r'^(?:LC|DA)-[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4})

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

)

        # 7. Owner updates role/function permissions within plan ceiling; blocks plan-exceeding grant.
        perm_ok = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'target_user_id': 0,
            'grants': {'sales.view': True},
            'reason': 'Enable sales view for branch managers',
        }, headers=self.base.headers)
        self.assertEqual(perm_ok.status_code, 200, perm_ok.json)
        self.assertEqual(perm_ok.json['data']['updated_count'], 1)

        perm_list = self.client.get(
            '/api/v1/devices/owner/permissions?role_code=manager&user_id=0',
            headers=self.base.headers,
        )
        self.assertEqual(perm_list.status_code, 200, perm_list.json)
        sales_entry = next(f for f in perm_list.json['data']['features'] if f['feature_code'] == 'sales.view')
        self.assertTrue(sales_entry['allowed'])

        perm_blocked = self.client.post('/api/v1/devices/owner/permissions', json={
            'target_role': 'manager',
            'grants': {'reports.diamond_only': True},
            'reason': 'Should fail plan ceiling',
        }, headers=self.base.headers)
        self.assertEqual(perm_blocked.status_code, 403, perm_blocked.json)
        self.assertEqual(perm_blocked.json['error']['code'], 'PLAN_DENIED')

        # 8. Branch settings direct PUT + GET + Business Sync v2 capabilities/commands/changes/conflict/snapshot!
        reject_printer = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'device.printer.bill',
            'value': {'name': 'Local USB Printer'},
        }, headers=self.base.headers)
        self.assertEqual(reject_printer.status_code, 400, reject_printer.json)

        saved_bset = self.client.put('/api/v1/devices/branch-settings', json={
            'setting_code': 'admin.business.invoice_numbering',
            'value': {'prefix': 'KLP', 'separator': '-', 'pad_width': 5, 'reset_yearly': True},
        }, headers=self.base.headers)
        self.assertEqual(saved_bset.status_code, 200, saved_bset.json)

        staff_reads = self.client.get('/api/v1/devices/branch-settings', headers=self.staff_headers)
        self.assertEqual(staff_reads.status_code, 200, staff_reads.json)
        self.assertEqual(
            staff_reads.json['data']['settings']['admin.business.invoice_numbering']['prefix'],
            'KLP',
        )

        # Business Sync v2 advertises customer + branch_settings + work_items!
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertIn('branch_settings', cd['domains'])
        self.assertIn('work_items', cd['domains'])
        epoch = cd['epoch']

        scope = {
            'installation_uid': self.inst,
            'tenant_uid': '7',
            'branch_uid': '11',
            'device_uid': '21',
            'epoch': epoch,
        }
        # Push a v2 branch_settings command and verify stale base_revision returns CONFLICT!
        agg_uid = 'bset:11:admin.business.tax_defaults'
        op1 = str(uuid4())
        body1 = json.dumps({
            'action': 'upsert',
            'setting_code': 'admin.business.tax_defaults',
            'value': {'gst_mode': 'GST_EXCLUSIVE', 'default_gst_percent': 12},
        }, sort_keys=True, separators=(',', ':'))
        r1 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op1,
                'installation_sequence': 1,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r1.status_code, 200, r1.json)
        self.assertEqual(r1.json['data']['receipts'][0]['status'], 'APPLIED')

        # Stale base_revision=0 on same aggregate_uid returns CONFLICT!
        op2 = str(uuid4())
        r2 = self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op2,
                'installation_sequence': 2,
                'aggregate_kind': 'branch_settings',
                'aggregate_uid': agg_uid,
                'base_revision': 0,
                'actor_uid': '31',
                'function_key': 'admin.manage',
                'policy_revision': 'rev1',
                'command_body': body1,
                'request_hash': hashlib.sha256(body1.encode('utf-8')).hexdigest(),
            }],
        }, headers=self.base.headers)
        self.assertEqual(r2.status_code, 200, r2.json)
        self.assertEqual(r2.json['data']['receipts'][0]['status'], 'CONFLICT')

        # Staff device pulls v2 changes and sees BOTH direct & v2 branch_settings changes!
        changes = self.client.get(
            f'/api/v1/sync/v2/changes?installation_uid={self.staff_inst}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=general&filter_version=1&after=0&limit=50',
            headers=self.staff_headers,
        )
        self.assertEqual(changes.status_code, 200, changes.json)
        codes = [c['aggregate']['setting_code'] for c in changes.json['data']['changes'] if c['aggregate_kind'] == 'branch_settings']
        self.assertIn('admin.business.invoice_numbering', codes)
        self.assertIn('admin.business.tax_defaults', codes)

        # Signed v2 snapshot includes branch_settings and verifies Ed25519 manifest!
        snap = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst}&tenant_uid=7&branch_uid=11&device_uid=21&epoch={epoch}&stream=page:administration&filter_version=1',
            headers=self.base.headers,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        sd = snap.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = {i['aggregate_kind'] for i in sd['items']}
        self.assertIn('branch_settings', snap_kinds)
        self.assertIn('work_items', snap_kinds)

    def test_single_and_multiple_owner_device_policy(self):
        from datetime import timedelta
        from app.modules.platform_admin import management as pm
        from app.modules.platform_admin import tables as pt
        from app.core.errors import ApiError

        # Provision a second active claimed Owner device #23 (simulating Windows Owner device #2019).
        # Revoke fixture secondary-owner session on device 22 so device 22 is strictly Senior Employee.
        owner2_inst = str(uuid4())
        with self.engine.begin() as db:
            pt.metadata.create_all(db)
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_modules (
                    module_id INTEGER PRIMARY KEY, module_code TEXT NOT NULL,
                    module_key TEXT NOT NULL, module_title TEXT NOT NULL,
                    feature_group TEXT, group_key TEXT, icon_key TEXT,
                    display_order INTEGER DEFAULT 1, status TEXT DEFAULT 'active'
                )
            """))
            fcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_features)")).all()}
            if 'module_id' not in fcols:
                db.execute(text("ALTER TABLE org_features ADD COLUMN module_id INTEGER"))
            db.execute(text("""
                INSERT OR IGNORE INTO org_modules
                (module_id, module_code, module_key, module_title, feature_group, group_key, icon_key, display_order, status)
                VALUES (1, 'admin', 'administration', 'Administration', 'Admin', 'BUSINESS MANAGEMENT', 'admin_panel_settings', 14, 'active')
            """))
            db.execute(text("UPDATE org_features SET module_id=1, feature_group='Admin'"))
            db.execute(text("UPDATE org_plans SET status='active'"))
            tcols = {r[1] for r in db.execute(text("PRAGMA table_info(org_tenants)")).all()}
            for col_name, col_def in (
                ('tenant_code', "TEXT DEFAULT 'T007'"),
                ('business_type', "TEXT DEFAULT 'retail'"),
                ('branch_code', "TEXT DEFAULT 'BR11'"),
                ('branch_name', "TEXT DEFAULT 'Main Branch'"),
                ('timezone_name', "TEXT DEFAULT 'Asia/Kolkata'"),
                ('created_at', "TEXT DEFAULT '2020-01-01'"),
                ('updated_at', "TEXT DEFAULT '2020-01-01'"),
                ('sync_revision', "INTEGER DEFAULT 0"),
            ):
                if col_name not in tcols:
                    db.execute(text(f"ALTER TABLE org_tenants ADD COLUMN {col_name} {col_def}"))
            lic_id = db.execute(text("SELECT license_id FROM org_licenses WHERE branch_id=11 LIMIT 1")).scalar_one()
            db.execute(text("UPDATE org_auth_sessions SET revoked_at='2020-01-02' WHERE session_id='sess-sec-owner'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01 00:00:00' WHERE branch_id=11"))
            db.execute(text("""
                INSERT INTO org_devices
                (device_id, tenant_id, branch_id, license_id, platform, device_label,
                 status, activation_claimed_at, installation_instance_id)
                VALUES (23, 7, 11, :lid, 'windows', 'Owner Windows PC',
                        'active', '2020-01-01', :inst)
            """), {"lid": lic_id, "inst": owner2_inst})
            db.execute(text("""
                INSERT INTO org_auth_sessions
                (session_id, tenant_id, branch_id, user_id, device_id,
                 revoked_at, refresh_expires_at, session_expires_at)
                VALUES ('owner-sess-2', 7, 11, 31, 23, NULL, '2099-01-01', '2099-01-01')
            """))

        owner2_headers = {'Authorization': 'Bearer owner-2'}

        orig_utc = __import__('app.modules.devices.system_sync', fromlist=['_utc'])._utc
        def _sqlite_utc(v):
            if isinstance(v, str):
                return datetime.fromisoformat(v.replace('Z', '+00:00')).replace(tzinfo=timezone.utc)
            return orig_utc(v)
        utc_patch = patch('app.modules.devices.system_sync._utc', side_effect=_sqlite_utc)
        utc_patch.start(); self.addCleanup(utc_patch.stop)

        # 1. Default Single mode: #21 is Primary Owner; #23 is DENIED Owner actions!
        sync2_single = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_single.status_code, 200, sync2_single.json)
        self.assertFalse(sync2_single.json['data']['is_owner_device'])
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['mode'], 'single')
        self.assertEqual(sync2_single.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21])
        rev_single = sync2_single.json['data']['catalog_revision']

        denied_single = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Secondary owner should fail in single mode',
        }, headers=owner2_headers)
        self.assertEqual(denied_single.status_code, 403, denied_single.json)
        self.assertEqual(denied_single.json['error']['code'], 'OWNER_DEVICE_REQUIRED')

        # 2. Platform Admin rejects adding non-Owner staff device #22 to additional_owner_device_ids!
        with self.engine.begin() as db:
            pol = pm.get_owner_device_policy(db, 11)
            self.assertEqual(pol['mode'], 'single')
            self.assertEqual(pol['primary_owner_device_id'], 21)
            rev = pol['revision']
            with self.assertRaises(ApiError) as cm:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': rev,
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [22]},
                    'reason': 'Try authorizing non-owner staff device',
                })
            self.assertEqual(cm.exception.code, 'NON_OWNER_DEVICE_DENIED')

            # Reject stale revision
            with self.assertRaises(ApiError) as cm_stale:
                pm.prepare_owner_device_policy(db, {
                    'resource': 'owner-device-policy', 'operation': 'update',
                    'target_id': '11', 'expected_revision': 'stale-rev',
                    'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                    'reason': 'Stale revision check',
                })
            self.assertEqual(cm_stale.exception.code, 'STALE_REVISION')

            # 3. Platform Admin switches branch to Multiple mode approving #23 alongside #21!
            prepared = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': rev,
                'changes': {'mode': 'multiple', 'primary_owner_device_id': 21, 'additional_owner_device_ids': [23]},
                'reason': 'Approve Windows Owner PC #23',
            })
            applied = pm.execute_owner_device_policy(db, prepared, actor_label='platform_admin:test')
            self.assertEqual(applied['record']['mode'], 'multiple')
            self.assertEqual(applied['record']['authorized_owner_device_ids'], [21, 23])

        # 4. System Sync revision advances and #23 is now authorized!
        sync2_multi = self.client.get('/api/v1/devices/system-sync?app_version=1.0.0', headers=owner2_headers)
        self.assertEqual(sync2_multi.status_code, 200, sync2_multi.json)
        self.assertTrue(sync2_multi.json['data']['is_owner_device'])
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['mode'], 'multiple')
        self.assertEqual(sync2_multi.json['data']['owner_device_policy']['authorized_owner_device_ids'], [21, 23])
        self.assertNotEqual(sync2_multi.json['data']['catalog_revision'], rev_single)

        allowed_multi = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Approved additional owner device works',
        }, headers=owner2_headers)
        self.assertEqual(allowed_multi.status_code, 200, allowed_multi.json)

        # 5. Platform Admin switches back to Single mode -> #23 immediately loses Owner authority!
        with self.engine.begin() as db:
            pol2 = pm.get_owner_device_policy(db, 11)
            prep_back = pm.prepare_owner_device_policy(db, {
                'resource': 'owner-device-policy', 'operation': 'update',
                'target_id': '11', 'expected_revision': pol2['revision'],
                'changes': {'mode': 'single', 'primary_owner_device_id': 21, 'additional_owner_device_ids': []},
                'reason': 'Revert to single owner mode',
            })
            pm.execute_owner_device_policy(db, prep_back, actor_label='platform_admin:test')

        denied_again = self.client.post('/api/v1/devices/owner/work-items', json={
            'source_kind': 'CATALOG_CHANGE', 'source_uid': 'reports.view',
            'action_code': 'REQUEST_CATALOG_CHANGE', 'reason': 'Should be denied after removal',
        }, headers=owner2_headers)
        self.assertEqual(denied_again.status_code, 403, denied_again.json)
        self.assertEqual(denied_again.json['error']['code'], 'OWNER_DEVICE_REQUIRED')


class InventorySyncV2Tests(unittest.TestCase):
    """End-to-end bi-directional Inventory Sync v2 tests (Device A -> API -> MariaDB -> Device B)."""

    def setUp(self):
        from sqlalchemy import inspect
        self.base = fixture.CustomerWorkflowTests()
        self.base.setUp()
        self.addCleanup(self.base.tearDown)
        self.client = self.base.client
        self.engine = self.base.engine
        self.inst_a = str(uuid4())
        self.inst_b = str(uuid4())
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
            cols = {c['name'] for c in inspect(db).get_columns('org_tenants')}
            if 'replica_epoch' not in cols:
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_epoch TEXT"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_floor_seq INTEGER DEFAULT 0"))
                db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 0"))
            dcols = {c['name'] for c in inspect(db).get_columns('org_devices')}
            for col, ddl in [
                ('installation_instance_id', 'TEXT'),
                ('platform', "TEXT DEFAULT 'android'"),
                ('device_label', "TEXT DEFAULT 'POS Device'"),
            ]:
                if col not in dcols:
                    db.execute(text(f"ALTER TABLE org_devices ADD COLUMN {col} {ddl}"))
            lic_row = db.execute(text(
                "SELECT license_id, plan_id FROM org_licenses WHERE branch_id=11 LIMIT 1"
            )).mappings().one()
            lid, pid = int(lic_row['license_id']), int(lic_row['plan_id'])
            db.execute(text(
                "UPDATE org_devices SET installation_instance_id=:inst, device_label='Device A' WHERE device_id=21"
            ), {'inst': self.inst_a})
            # Device B (staff/manager in same branch)
            db.execute(text(
                "INSERT OR IGNORE INTO org_users(user_id,tenant_id,email,status,locked_until) "
                "VALUES(32,7,'staff32@test.local','active',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_user_branches(tenant_id,branch_id,user_id,role_code,status,access_from,access_until) "
                "VALUES(7,11,32,'employee','active','2020-01-01',NULL)"
            ))
            db.execute(text(
                "INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform,device_label,status,activation_claimed_at,installation_instance_id) "
                "VALUES(22,7,11,:lid,'android','Device B','active','2020-01-01',:inst)"
            ), {'lid': lid, 'inst': self.inst_b})
            db.execute(text(
                "INSERT INTO org_auth_sessions(session_id,tenant_id,branch_id,user_id,device_id,revoked_at,refresh_expires_at,session_expires_at) "
                "VALUES('sess-inv-b',7,11,32,22,NULL,'2099-01-01','2099-01-01')"
            ))
            # Seed canonical 3-part Inventory features for Owner (plus read grant for Employee)
            inv_features = [
                (8001, 'inventory.overview.open'),
                (8002, 'inventory.products.list_products'),
                (8003, 'inventory.products.create_product'),
                (8004, 'inventory.products.selling_price'),
                (8005, 'inventory.products.cost_price'),
                (8006, 'inventory.products.product_lifecycle'),
                (8007, 'inventory.categories_units.list_categories'),
                (8008, 'inventory.categories_units.list_units'),
                (8009, 'inventory.categories_units.unit_conversion'),
                (8010, 'inventory.stock_balance.open'),
                (8011, 'inventory.stock_balance.reserved_available_quantity'),
                (8012, 'inventory.count_adjust.post_adjustment'),
                (8013, 'inventory.count_adjust.concurrency_and_permission_review'),
                (8014, 'inventory.stock_ledger.recent_movements'),
                (8015, 'inventory.stock_ledger.record_purchase_receipt'),
                (8016, 'inventory.stock_ledger.idempotent_posting'),
                (8017, 'inventory.reorder_alerts.low_stock_summary'),
            ]
            for fid, fcode in inv_features:
                db.execute(text(
                    "INSERT OR IGNORE INTO org_features(feature_id,feature_code,feature_group,status,min_plan_level,is_system_owner_only) "
                    "VALUES(:fid,:code,'Inventory','active',1,0)"
                ), {'fid': fid, 'code': fcode})
                db.execute(text(
                    "INSERT OR IGNORE INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(:pid,:fid,1)"
                ), {'pid': pid, 'fid': fid})
            # Grant Device B employee read-only inventory.overview.open (no write grants!)
            db.execute(text(
                "INSERT INTO org_tenant_role_permissions VALUES(7,11,32,'employee',8001,1)"
            ))
            # Create Hosting v2 + Inventory tables matching live MariaDB schema
            for tbl in (
                'inv_stock_cost_entries', 'inv_stock_reservations', 'mst_unit_conversions',
                'inv_stock_balances', 'inv_stock_movements', 'ops_document_items',
                'ops_documents', 'mst_branch_products', 'mst_products',
                'mst_categories', 'mst_units',
            ):
                db.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS syn_replica_identity (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, entity_kind TEXT NOT NULL,
                    entity_uid TEXT NOT NULL, host_key TEXT,
                    server_revision INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    stream_key TEXT NOT NULL, filter_version INTEGER NOT NULL,
                    epoch TEXT NOT NULL, applied_seq INTEGER NOT NULL,
                    snapshot_uid TEXT, confirmed_ms INTEGER,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_replica_log (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, installation_uid TEXT NOT NULL,
                    local_seq INTEGER NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, actor_uid TEXT NOT NULL,
                    policy_revision TEXT NOT NULL, base_revision INTEGER NOT NULL,
                    result_revision INTEGER, result_code TEXT NOT NULL,
                    request_hash TEXT NOT NULL, change_seq INTEGER,
                    event_body TEXT, processed_ms INTEGER NOT NULL,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    deleted_at_ms INTEGER, PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_revision_audit (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, aggregate_kind TEXT NOT NULL,
                    aggregate_uid TEXT NOT NULL, rev_no INTEGER NOT NULL,
                    actor_uid TEXT NOT NULL, device_ref TEXT NOT NULL,
                    operation_uid TEXT NOT NULL, event_ms INTEGER NOT NULL,
                    before_patch TEXT, after_patch TEXT,
                    record_version INTEGER DEFAULT 1, modified_at_ms INTEGER NOT NULL,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS ops_work_items (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, source_kind TEXT NOT NULL,
                    source_uid TEXT NOT NULL, action_code TEXT NOT NULL,
                    state TEXT NOT NULL, requested_by TEXT NOT NULL,
                    assignee_uid TEXT, peer_branch_ref TEXT, previous_uid TEXT,
                    reason TEXT, due_at_ms INTEGER, decided_by TEXT,
                    decided_at_ms INTEGER, amount_paise INTEGER,
                    request_key TEXT NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS mst_units (
                    unit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    unit_code TEXT NOT NULL UNIQUE, unit_name TEXT NOT NULL,
                    unit_symbol TEXT NOT NULL, quantity_decimals INTEGER NOT NULL DEFAULT 3,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_categories (
                    category_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category_code TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
                    parent_category_id INTEGER, sort_order INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_products (
                    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    product_code TEXT NOT NULL UNIQUE, barcode TEXT UNIQUE,
                    product_name TEXT NOT NULL, description TEXT,
                    category_id INTEGER NOT NULL, unit_id INTEGER NOT NULL,
                    product_type TEXT NOT NULL DEFAULT 'goods',
                    track_stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active')""",
                """CREATE TABLE IF NOT EXISTS mst_branch_products (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, selling_price TEXT NOT NULL DEFAULT '0.00',
                    cost_price_paise INTEGER NOT NULL DEFAULT 0,
                    reorder_level_milli INTEGER NOT NULL DEFAULT 0,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_visible_online INTEGER NOT NULL DEFAULT 0,
                    record_version INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS ops_documents (
                    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    doc_type TEXT NOT NULL, doc_number TEXT NOT NULL,
                    request_key TEXT NOT NULL, doc_status TEXT NOT NULL DEFAULT 'posted',
                    created_by_user_id INTEGER NOT NULL, document_note TEXT,
                    posted_at TEXT, client_created_ms INTEGER)""",
                """CREATE TABLE IF NOT EXISTS ops_document_items (
                    line_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL, line_number INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, product_name_snapshot TEXT NOT NULL,
                    unit_symbol_snapshot TEXT NOT NULL, quantity TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements (
                    movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id INTEGER NOT NULL, document_line_id INTEGER NOT NULL,
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, movement_type TEXT NOT NULL,
                    quantity_change TEXT NOT NULL, client_note TEXT)""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances (
                    branch_id INTEGER NOT NULL, tenant_id INTEGER NOT NULL,
                    product_id INTEGER NOT NULL, on_hand_qty TEXT NOT NULL DEFAULT '0.000',
                    balance_version INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (branch_id, product_id))""",
                """CREATE TABLE IF NOT EXISTS mst_unit_conversions (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    from_unit_uid TEXT NOT NULL, to_unit_uid TEXT NOT NULL,
                    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL,
                    effective_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_reservations (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, item_uid TEXT NOT NULL,
                    source_line_uid TEXT NOT NULL, bucket TEXT NOT NULL,
                    qty_milli INTEGER NOT NULL, state TEXT NOT NULL,
                    expires_ms INTEGER, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
                """CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
                    tenant_id INTEGER NOT NULL, branch_id INTEGER NOT NULL,
                    record_uid TEXT NOT NULL, movement_uid TEXT NOT NULL,
                    layer_ref TEXT NOT NULL, item_uid TEXT NOT NULL,
                    qty_delta_milli INTEGER NOT NULL, value_delta_paise INTEGER NOT NULL,
                    event_ms INTEGER NOT NULL, record_version INTEGER DEFAULT 1,
                    modified_at_ms INTEGER NOT NULL, deleted_at_ms INTEGER,
                    PRIMARY KEY (branch_id, record_uid))""",
            ]:
                db.execute(text(ddl))

        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
        ss_engine = patch('app.modules.devices.system_sync.get_engine', return_value=self.engine)
        ss_engine.start(); self.addCleanup(ss_engine.stop)
        orig_auth = __import__('app.modules.auth.service', fromlist=['authenticate_access_token']).authenticate_access_token

        def _fake_auth(token):
            if token == 'inv-device-b':
                return {
                    'session_id': 'sess-inv-b', 'tenant_id': 7, 'branch_id': 11,
                    'user_id': 32, 'device_id': 22, 'role_code': 'employee',
                }
            return orig_auth(token)

        auth_patch = patch('app.modules.auth.service.authenticate_access_token', side_effect=_fake_auth)
        auth_patch.start(); self.addCleanup(auth_patch.stop)
        self.headers_a = self.base.headers
        self.headers_b = {'Authorization': 'Bearer inv-device-b'}

    def _push(self, scope, headers, seq, kind, uid, fn_key, body_dict, base_rev=0, actor='31', op_uid=None):
        import hashlib
        cmd_body = json.dumps(body_dict, sort_keys=True, separators=(',', ':'))
        return self.client.post('/api/v1/sync/v2/commands', json={
            **scope,
            'commands': [{
                'operation_uid': op_uid or str(uuid4()),
                'installation_sequence': seq,
                'aggregate_kind': kind,
                'aggregate_uid': uid,
                'base_revision': base_rev,
                'actor_uid': actor,
                'function_key': fn_key,
                'policy_revision': 'rev-inv-1',
                'command_body': cmd_body,
                'request_hash': hashlib.sha256(cmd_body.encode('utf-8')).hexdigest(),
            }],
        }, headers=headers)

    def test_bidirectional_inventory_sync_all_8_domains_conflicts_and_auth(self):
        from app.core.device_crypto import verify_signed_envelope

        # 1. Capabilities advertises all 8 inv_* domains + work_items
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.headers_a)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['schema_min'], 7)
        self.assertEqual(cd['schema_max'], 10)
        self.assertNotIn('canonical_graph_version', cd)
        self.assertFalse({
            'supplier', 'supplier_catalog', 'crm_group', 'crm_engagement',
            'sales_document', 'order_document', 'purchase_document',
            'return_document', 'cash_register', 'credit_obligation',
            'expense_entry', 'staff_hr', 'branch_ops', 'asset_ops', 'report_def',
        }.intersection(cd['domains']))
        for dom in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost', 'work_items',
        ):
            self.assertIn(dom, cd['domains'], f'Missing domain {dom}')
        epoch = cd['epoch']
        scope_a = {
            'installation_uid': self.inst_a, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '21', 'epoch': epoch,
        }
        scope_b = {
            'installation_uid': self.inst_b, 'tenant_uid': '7',
            'branch_uid': '11', 'device_uid': '22', 'epoch': epoch,
        }

        # 2. Device A pushes Unit (PCS & BOX), Category (Parent + Child + Cycle Rejected), Product, Branch Item
        u_pcs, u_box = 'unit-pcs-1', 'unit-box-1'
        c_bev, c_tea = 'cat-bev-1', 'cat-tea-1'
        p_tea, bi_tea = 'item-tea-1', 'bi-tea-1'
        r = self._push(scope_a, self.headers_a, 1, 'inv_unit', u_pcs,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'PCS', 'unit_name': 'Pieces', 'unit_symbol': 'pcs', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 2, 'inv_unit', u_box,
                       'inventory.categories_units.list_units',
                       {'action': 'upsert', 'fields': {'unit_code': 'BOX', 'unit_name': 'Box', 'unit_symbol': 'box', 'decimal_precision': 0}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 3, 'inv_category', c_bev,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'sort_order': 1}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        r = self._push(scope_a, self.headers_a, 4, 'inv_category', c_tea,
                       'inventory.categories_units.list_categories',
                       {'action': 'upsert', 'fields': {'category_code': 'TEA', 'name': 'Tea', 'parent_category_uid': c_bev, 'parent_category_code': 'BEV', 'sort_order': 2}})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Cycle attempt: making c_bev child of c_tea MUST be REJECTED!
        r_cyc = self._push(scope_a, self.headers_a, 5, 'inv_category', c_bev,
                           'inventory.categories_units.list_categories',
                           {'action': 'upsert', 'fields': {'category_code': 'BEV', 'name': 'Beverages', 'parent_category_uid': c_tea, 'sort_order': 1}},
                           base_rev=1)
        self.assertEqual(r_cyc.json['data']['receipts'][0]['status'], 'REJECTED', r_cyc.json)

        # Product + Branch Item
        r = self._push(scope_a, self.headers_a, 6, 'inv_product', p_tea,
                       'inventory.products.create_product',
                       {'action': 'upsert', 'fields': {
                           'item_code': 'MASALA-TEA', 'item_name': 'Masala Tea',
                           'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                           'category_uid': c_tea, 'category_code': 'TEA', 'barcode': '8901234567890',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Duplicate barcode on another product MUST return CONFLICT
        r_bc = self._push(scope_a, self.headers_a, 7, 'inv_product', 'item-dup-bc',
                          'inventory.products.create_product',
                          {'action': 'upsert', 'fields': {
                              'item_code': 'DUP-TEA', 'item_name': 'Dup Tea',
                              'item_type': 'PRODUCT', 'unit_uid': u_pcs, 'unit_code': 'PCS',
                              'barcode': '8901234567890',
                          }})
        self.assertEqual(r_bc.json['data']['receipts'][0]['status'], 'CONFLICT', r_bc.json)

        r = self._push(scope_a, self.headers_a, 8, 'inv_branch_item', bi_tea,
                       'inventory.products.selling_price',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'selling_price_paise': 2550, 'cost_price_paise': 1200,
                           'reorder_level_milli': 5000, 'is_available': 1,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # 3. Stock Movements: OPENING (one-time), duplicate OPENING -> CONFLICT, ADJUSTMENT with expected_balance_milli
        mv_open = 'mv-open-1'
        r = self._push(scope_a, self.headers_a, 9, 'inv_stock_movement', mv_open,
                       'inventory.count_adjust.post_adjustment',
                       {'action': 'post', 'fields': {
                           'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                           'reason': 'OPENING', 'qty_delta_milli': 10000,
                           'movement_at_ms': 1700000001000, 'notes': 'Initial stock',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)
        # Second OPENING on same product -> CONFLICT
        r_dup_open = self._push(scope_a, self.headers_a, 10, 'inv_stock_movement', 'mv-open-2',
                                'inventory.count_adjust.post_adjustment',
                                {'action': 'post', 'fields': {
                                    'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                    'reason': 'OPENING', 'qty_delta_milli': 5000,
                                    'movement_at_ms': 1700000002000,
                                }})
        self.assertEqual(r_dup_open.json['data']['receipts'][0]['status'], 'CONFLICT', r_dup_open.json)
        # Stale expected_balance_milli (expects 5000 when actual is 10000) -> CONFLICT
        r_stale = self._push(scope_a, self.headers_a, 11, 'inv_stock_movement', 'mv-adj-stale',
                             'inventory.count_adjust.post_adjustment',
                             {'action': 'post', 'fields': {
                                 'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                                 'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                                 'expected_balance_milli': 5000,
                                 'movement_at_ms': 1700000003000, 'notes': 'Stale count',
                             }})
        self.assertEqual(r_stale.json['data']['receipts'][0]['status'], 'CONFLICT', r_stale.json)
        # Valid expected_balance_milli (10000 -> 8000) -> APPLIED
        r_adj = self._push(scope_a, self.headers_a, 12, 'inv_stock_movement', 'mv-adj-ok',
                           'inventory.count_adjust.post_adjustment',
                           {'action': 'post', 'fields': {
                               'item_uid': p_tea, 'item_code': 'MASALA-TEA',
                               'reason': 'ADJUSTMENT', 'qty_delta_milli': -2000,
                               'expected_balance_milli': 10000,
                               'movement_at_ms': 1700000004000, 'notes': 'Damaged 2 pcs',
                           }})
        self.assertEqual(r_adj.json['data']['receipts'][0]['status'], 'APPLIED', r_adj.json)

        # 4. Unit Conversion, Stock Reservation, Stock Cost Entry
        r = self._push(scope_a, self.headers_a, 13, 'inv_unit_conversion', 'conv-box-pcs',
                       'inventory.categories_units.unit_conversion',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'from_unit_uid': u_box, 'to_unit_uid': u_pcs,
                           'numerator': 12, 'denominator': 1, 'effective_ms': 1700000005000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 14, 'inv_stock_reservation', 'res-hold-1',
                       'inventory.stock_balance.reserved_available_quantity',
                       {'action': 'upsert', 'fields': {
                           'item_uid': p_tea, 'source_line_uid': 'order-line-1',
                           'bucket': 'ORDER_HOLD', 'qty_milli': 3000, 'state': 'ACTIVE',
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        r = self._push(scope_a, self.headers_a, 15, 'inv_stock_cost', 'cost-open-1',
                       'inventory.products.cost_price',
                       {'action': 'post', 'fields': {
                           'movement_uid': mv_open, 'layer_ref': 'OPEN:1',
                           'item_uid': p_tea, 'qty_delta_milli': 10000,
                           'value_delta_paise': 12000, 'event_ms': 1700000001000,
                       }})
        self.assertEqual(r.json['data']['receipts'][0]['status'], 'APPLIED', r.json)

        # Verify Hosting inv_stock_balances updated to 8.000
        with self.engine.begin() as db:
            bal = db.execute(text(
                "SELECT on_hand_qty FROM inv_stock_balances WHERE branch_id=11"
            )).scalar_one()
            self.assertEqual(str(bal), '8.000')

        # 5. Unauthorized staff write on Device B MUST be REJECTED!
        r_denied = self._push(scope_b, self.headers_b, 1, 'inv_product', 'item-unauth',
                              'inventory.products.create_product',
                              {'action': 'upsert', 'fields': {
                                  'item_code': 'UNAUTH', 'item_name': 'Unauth',
                                  'unit_uid': u_pcs, 'unit_code': 'PCS',
                              }}, actor='32')
        self.assertEqual(r_denied.status_code, 200, r_denied.json)
        self.assertEqual(r_denied.json['data']['receipts'][0]['status'], 'REJECTED', r_denied.json)

        # 6. Device B pulls ordered page:inventory stream and sees all 8 Inventory domains
        qs_b = f"installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1&after=0&limit=50"
        ch_b = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(ch_b.status_code, 200, ch_b.json)
        ch_list = ch_b.json['data']['changes']
        kinds_seen = [c['aggregate_kind'] for c in ch_list]
        for expected_kind in (
            'inv_unit', 'inv_category', 'inv_product', 'inv_branch_item',
            'inv_stock_movement', 'inv_unit_conversion',
            'inv_stock_reservation', 'inv_stock_cost',
        ):
            self.assertIn(expected_kind, kinds_seen)
        last_seq = ch_list[-1]['sequence']

        # Device B acknowledges checkpoint
        ack_b = self.client.post('/api/v1/sync/v2/checkpoints', json={
            **scope_b, 'stream': 'page:inventory', 'filter_version': 1, 'applied_seq': last_seq,
        }, headers=self.headers_b)
        self.assertEqual(ack_b.status_code, 200, ack_b.json)

        # 7. Device B downloads signed v2 snapshot in topological order and verifies Ed25519 signature
        snap_b = self.client.get(
            f'/api/v1/sync/v2/snapshot?installation_uid={self.inst_b}&tenant_uid=7&branch_uid=11&device_uid=22&epoch={epoch}&stream=page:inventory&filter_version=1',
            headers=self.headers_b,
        )
        self.assertEqual(snap_b.status_code, 200, snap_b.json)
        sd = snap_b.json['data']
        claims = verify_signed_envelope(sd['signed_manifest'], 'snap1')
        self.assertEqual(claims['digest_sha256'], sd['digest_sha256'])
        snap_kinds = [i['aggregate_kind'] for i in sd['items']]
        self.assertLess(snap_kinds.index('inv_unit'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_category'), snap_kinds.index('inv_product'))
        self.assertLess(snap_kinds.index('inv_product'), snap_kinds.index('inv_branch_item'))
        self.assertLess(snap_kinds.index('inv_branch_item'), snap_kinds.index('inv_stock_movement'))
        mv_snap = next(i for i in sd['items'] if i['aggregate_uid'] == mv_open)
        self.assertEqual(mv_snap['aggregate']['movement_at_ms'], 1700000001000)

        # 8. Locking/revoking Device B immediately blocks sync with 403!
        with self.engine.begin() as db:
            db.execute(text("UPDATE org_devices SET status='disabled' WHERE device_id=22"))
        locked_resp = self.client.get(f'/api/v1/sync/v2/changes?{qs_b}', headers=self.headers_b)
        self.assertEqual(locked_resp.status_code, 403, locked_resp.json)

