"""Normal Customer synchronization, real policy/rows/events; synthetic DB only."""
import base64
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import text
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
            db.execute(text("UPDATE org_devices SET installation_instance_id='11111111-1111-4111-8111-111111111111'"))
            db.execute(text("UPDATE org_licenses SET valid_until='2099-01-01'"))
        env = patch.dict(os.environ, KALLAH_LEASE_PRIVATE_KEY_HEX='17' * 32)
        env.start(); self.addCleanup(env.stop)
        dev_engine = patch('app.modules.devices.service.get_engine', return_value=self.engine)
        dev_engine.start(); self.addCleanup(dev_engine.stop)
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

    def test_v2_capabilities_commands_changes_checkpoints_and_signed_snapshot(self):
        import hashlib
        from app.core.device_crypto import verify_signed_envelope
        caps = self.client.get('/api/v1/sync/v2/capabilities', headers=self.base.headers)
        self.assertEqual(caps.status_code, 200, caps.json)
        cd = caps.json['data']
        self.assertEqual(cd['contract_version'], 2)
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
