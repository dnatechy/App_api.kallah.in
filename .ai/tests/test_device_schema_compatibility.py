"""Existing registered devices remain readable before an optional ALTER.

All schema changes below are confined to a newly created in-memory fixture.
"""
import unittest
from sqlalchemy import insert, text

import test_platform_admin as admin
from app.modules.platform_admin import management as m, crypto as c


class DeviceSchemaCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.f = admin.AdminSecurityTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.f.mobile()
        with self.f.engine.begin() as db:
            db.execute(text(
                'CREATE TABLE IF NOT EXISTS org_auth_sessions('
                'session_id TEXT PRIMARY KEY, tenant_id INTEGER, branch_id INTEGER, '
                'user_id INTEGER, device_id INTEGER, revoked_at DATETIME)'
            ))
            db.execute(insert(m.devices).values(device_id=1, tenant_id=1,
                branch_id=1, license_id=1, platform='android', status='active',
                install_key_digest=b'x' * 32, device_label='Existing POS',
                activation_claimed_at=m.utc(), installation_instance_id=c.uid(),
                activation_request_id=c.uid()))
            db.execute(text('ALTER TABLE org_devices DROP COLUMN replaces_device_id'))

    def test_existing_branch_devices_detail_numeric_search_and_rotation_work(self):
        for query in ('', '&q=1', '&q=Existing'):
            result = self.f.data(self.f.call(
                '/devices?tenant_id=1&branch_id=1&sort=device_label' + query,
                method='GET', phone=True))
            self.assertEqual(result['total'], 1)
            self.assertEqual(result['items'][0]['device_id'], '1')
            self.assertNotIn('install_key_digest', result['items'][0])
        detail = self.f.data(self.f.call('/devices/1', method='GET', phone=True))
        self.assertEqual(detail['device_label'], 'Existing POS')
        pending = self.f.stage('rotate-key', 'devices', changes={}, phone=True)
        committed = self.f.data(self.f.approve(pending))
        self.assertEqual(committed['target_id'], '1')
        self.assertIsNone(committed['record']['installation_instance_id'])

    def test_only_replacement_is_blocked_until_additive_migration(self):
        detail = self.f.data(self.f.call('/devices/1', method='GET', phone=True))
        response = self.f.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': 'devices',
            'operation': 'replace-device', 'target_id': '1',
            'expected_revision': detail['revision'], 'changes': {},
            'reason': 'Reviewed replacement'}, phone=True)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json['error']['code'], 'DEVICE_REPLACEMENT_SCHEMA_REQUIRED')
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT COUNT(*) FROM org_devices')).scalar_one(), 1)

    def test_missing_mandatory_column_still_fails_instead_of_returning_empty(self):
        with self.f.engine.begin() as db:
            db.execute(text('ALTER TABLE org_devices DROP COLUMN activation_request_id'))
        response = self.f.call('/devices?tenant_id=1&branch_id=1', method='GET', phone=True)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json['error']['code'], 'ADMIN_UNAVAILABLE')
