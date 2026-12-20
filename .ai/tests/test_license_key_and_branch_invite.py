"""Regression checks for encrypted license reveal and atomic branch invitation.

Uses synthetic in-memory SQLite only; never touches production KALLAH SQL.
"""
import hashlib
import unittest
from datetime import timedelta

from sqlalchemy import insert, select, update, func
import test_platform_admin as security
from app.modules.platform_admin import management as m, crypto as c


class LicenseAndBranchInviteTests(unittest.TestCase):
    def setUp(self):
        self.f = security.AdminSecurityTests()
        self.f.setUp()
        self.f.mobile()

    def tearDown(self):
        self.f.tearDown()

    def call(self, path, body=None, method='POST'):
        return self.f.call(path, body, phone=True, method=method)

    def data(self, response):
        return self.f.data(response)

    def stage_create(self, resource, changes):
        return self.data(self.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': resource,
            'operation': 'create', 'changes': changes, 'reason': 'QA reviewed create',
        }))

    def test_legacy_digest_never_discloses_or_fakes_key(self):
        response = self.call('/licenses/1/reveal-challenge', {})
        self.assertEqual(response.status_code, 409, response.get_json())
        self.assertEqual(response.get_json()['error']['code'],
                         'LEGACY_KEY_NOT_RECOVERABLE')
        self.assertNotIn('activation_key', self.data(self.call('/licenses/1', method='GET')))
        self.assertNotIn('activation_key_wrapped', self.data(self.call('/licenses/1', method='GET')))

    def test_rotation_stores_ciphertext_and_requires_fresh_signed_reveal(self):
        approval = self.f.stage(operation='rotate-key', resource='licenses',
                                target='1', changes={}, phone=True)
        rotated = self.data(self.f.approve(approval))
        issued = rotated['one_time_key']['value']
        self.assertEqual(issued.partition('-')[0], m.license_key_prefix())
        self.assertRegex(issued, r'^L[DTPC](-[A-HJ-NP-Z2-9]{4}){2}$')
        with self.f.engine.connect() as db:
            row = db.execute(select(m.licenses)).mappings().one()
            self.assertNotIn(issued.encode(), bytes(row['activation_key_wrapped']))
            self.assertEqual(hashlib.sha256(issued.encode()).digest(),
                             bytes(row['activation_key_digest']))
        record = self.data(self.call('/licenses/1', method='GET'))
        self.assertNotIn('activation_key_wrapped', record)
        self.assertNotIn('activation_key', record)

        challenged = self.data(self.call('/licenses/1/reveal-challenge', {}))
        self.assertNotIn('activation_key', challenged)
        self.assertEqual(self.call('/licenses/1/reveal', {
            'challenge_id': challenged['challenge_id'],
            'biometric_success': True,
        }).status_code, 401)
        proof = self.f.signed(challenged)
        self.assertEqual(self.data(self.call('/licenses/1/reveal', proof))['activation_key'],
                         issued)
        self.assertEqual(self.call('/licenses/1/reveal', proof).status_code, 409)

    def test_browser_commit_never_returns_license_plaintext(self):
        self.f.browser()
        staged = self.f.stage(operation='rotate-key', resource='licenses',
                              target='1', changes={}, phone=False)
        confirm_code = self.data(self.f.approve(staged))['code']
        outcome = self.f.call('/approvals/' + staged['approval_id'] + '/commit',
                              {'code': confirm_code})
        committed = self.data(outcome)
        self.assertNotIn('one_time_key', committed)
        self.assertNotIn('activation_key', committed)
        with self.f.engine.connect() as db:
            self.assertIsNotNone(
                db.execute(select(m.licenses.c.activation_key_wrapped)).scalar_one())
        # The original browser session cannot reach the mobile-only reveal.
        self.assertEqual(
            self.f.call('/licenses/1/reveal-challenge', {}, phone=False).status_code,
            403)

    def test_branch_user_create_and_assignment_share_one_commit(self):
        with self.f.engine.begin() as db:
            db.execute(update(m.plans).values(device_limit=2))
            db.execute(insert(m.users).values(
                user_id=1, tenant_id=1, email='owner@qa.example.invalid',
                password_hash='!never-valid', status='invited'))
            db.execute(insert(m.assignments).values(
                assignment_id=1, tenant_id=1, branch_id=1, user_id=1,
                role_code='owner', status='active', access_from=m.utc()))
        changes = {
            'tenant_id': '1', 'branch_id': '1',
            'email': 'new-staff@qa.example.invalid',
            'password': 'SyntheticStaffPassword123!',
            'status': 'active', 'role_code': 'employee',
            'access_from': '2026-10-01T00:00:00+00:00',
        }
        request = self.stage_create('users', changes)
        with self.f.engine.connect() as db:
            self.assertEqual(db.execute(select(func.count()).select_from(m.users)).scalar_one(), 1)
            self.assertEqual(db.execute(select(func.count()).select_from(m.assignments)).scalar_one(), 1)
        approved = self.data(self.f.approve(request))
        uid = int(approved['target_id'])
        self.assertEqual(approved['record']['status'], 'active')
        self.assertNotIn('password_hash', approved['record'])
        # password_configured=True is non-secret metadata. Assert neither
        # the actual credential nor an unredacted raw password field appears
        # in any persisted approval/audit request.
        self.assertNotIn(changes['password'], str(request))
        self.assertNotIn("'password':", str(request))
        self.assertNotIn('_password_hash', str(request))
        with self.f.engine.connect() as db:
            row = db.execute(select(m.assignments).where(m.assignments.c.user_id == uid)).mappings().one()
            self.assertEqual(row['branch_id'], 1)
            self.assertEqual(row['role_code'], 'employee')

        # Another user would exceed both branch seats and tenant identity capacity.
        exceeded = self.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': 'users', 'operation': 'create',
            'changes': {**changes, 'email': 'third@qa.example.invalid'},
            'reason': 'Seat cap QA',
        })
        self.assertEqual(exceeded.status_code, 409, exceeded.get_json())
        self.assertEqual(exceeded.get_json()['error']['code'], 'USER_LIMIT')

    def test_branch_invite_rejected_when_branch_is_full(self):
        with self.f.engine.begin() as db:
            db.execute(insert(m.users).values(
                user_id=1, tenant_id=1, email='owner@qa.example.invalid',
                password_hash='!never-valid', status='invited'))
            db.execute(insert(m.assignments).values(
                assignment_id=1, tenant_id=1, branch_id=1, user_id=1,
                role_code='owner', status='active', access_from=m.utc()))
        response = self.call('/approvals', {
            'idempotency_key': c.uid(), 'resource': 'users', 'operation': 'create',
            'reason': 'No space', 'changes': {
                'tenant_id': '1', 'branch_id': '1',
                'email': 'denied@qa.example.invalid',
                'password': 'SyntheticStaffPassword123!',
                'status': 'active', 'role_code': 'employee',
                'access_from': '2026-10-01T00:00:00+00:00',
            },
        })
        self.assertEqual(response.status_code, 409, response.get_json())
        self.assertEqual(response.get_json()['error']['code'], 'USER_LIMIT')


if __name__ == '__main__':
    unittest.main()
