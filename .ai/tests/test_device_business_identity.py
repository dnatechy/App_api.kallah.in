"""Tenant/branch identity in activated-device responses.

No live MySQL, R2 or real device is contacted. The SQL engine is a scoped
in-memory test double and every credential/activation ID is synthetic.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from app.core.errors import ApiError
from app.modules.devices import service


class _Rows:
    def __init__(self, item=None):
        self.item = item

    def mappings(self):
        return self

    def first(self):
        return self.item


class _Connection:
    def __init__(self, actor, fingerprint):
        self.actor = actor
        self.fingerprint = fingerprint
        self.queries = []

    def execute(self, statement, parameters=None):
        sql = str(statement)
        self.queries.append((sql, parameters or {}))
        if "FROM org_devices d" in sql:
            if "d.install_key_digest=:install_digest" in sql:
                return _Rows(self.actor)
            if "WHERE d.device_id=:did" in sql:
                data = parameters or {}
                # Simulate the real composite device/tenant/branch WHERE clause.
                if (data.get("did"), data.get("tid"), data.get("bid")) == (
                    self.actor["device_id"],
                    self.actor["tenant_id"],
                    self.actor["branch_id"],
                ):
                    return _Rows(self.actor)
                return _Rows()
        if "SELECT wrapped_key,key_fingerprint" in sql:
            return _Rows({"wrapped_key": b"synthetic-wrapped-key",
                          "key_fingerprint": self.fingerprint})
        return _Rows()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _Engine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self.connection

    def begin(self):
        return self.connection


class DeviceBusinessIdentityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.instance_id = str(uuid4())
        self.request_id = str(uuid4())
        self.key = bytes.fromhex("ab" * 32)
        self.fingerprint = b"synthetic-fingerprint"
        self.actor = {
            "device_id": 42,
            "tenant_id": 11,
            "branch_id": 20,
            "license_id": 30,
            "platform": "android",
            "install_key_digest": bytes.fromhex("11" * 32),
            "device_status": "active",
            "revoked_at": None,
            "activation_claimed_at": self.now - timedelta(minutes=1),
            "installation_instance_id": self.instance_id,
            "activation_request_id": self.request_id,
            "license_status": "active",
            "valid_from": self.now - timedelta(days=1),
            "valid_until": self.now + timedelta(days=20),
            "tenant_status": "active",
            "branch_status": "active",
            "tenant_name": "Kavitha Tea Shop",
            "branch_name": "Main Counter",
            "branch_code": "MAIN",
            "business_type": "retail",
            "plan_code": "diamond",
            "device_limit": 6,
            "user_id": 7,
            "password_hash": "synthetic-not-real",
            "locked_until": None,
            "role_code": "owner",
        }
        self.db = _Connection(self.actor, self.fingerprint)
        self.engine = _Engine(self.db)

    def test_activation_returns_names_from_verified_license_scope(self):
        with (
            patch.object(service.auth, "require_test_mode"),
            patch.object(service, "get_engine", return_value=self.engine),
            patch.object(service, "check_password_hash", return_value=True),
            patch.object(service, "unwrap_device_key", return_value=self.key),
            patch.object(service, "key_fingerprint", return_value=self.fingerprint),
            patch.object(service.auth, "_initial_refresh",
                         return_value=("synthetic-refresh", b"0" * 32)),
            patch.object(service.auth, "_token", return_value="synthetic-access"),
            patch.object(service, "create_offline_lease", return_value={
                "offline_lease": "synthetic-lease",
                "offline_lease_expires_at": "2099-01-01T00:00:00+00:00",
            }),
        ):
            response = service.activate({
                "email": "owner@example.invalid",
                "password": "synthetic-password",
                "platform": "android",
                "activation_key": "K7MP-9XQR-4TBN-6WYZ",
                "installation_key": "ABCD-EFGH-JKLM-NPQR",
                "installation_instance_id": self.instance_id,
                "activation_request_id": self.request_id,
                "registered_device_id": 42,
            })

        self.assertTrue(response["activated"])
        self.assertEqual(
            (response["device_id"], response["tenant_id"], response["branch_id"]),
            (42, 11, 20),
        )
        self.assertEqual(response["tenant_name"], "Kavitha Tea Shop")
        self.assertEqual(response["branch_name"], "Main Counter")
        self.assertEqual(response["plan"], "diamond")
        self.assertEqual(response["sqlite_key_hex"], self.key.hex())
        self.assertEqual(
            response["installation_key_revision"],
            __import__("hashlib").sha256(
                b"kallah-install-key-revision-v1:" + self.actor["install_key_digest"]
            ).hexdigest(),
        )

        claim_sql, args = next(
            (q, p) for q, p in self.db.queries
            if "d.install_key_digest=:install_digest" in q
        )
        self.assertIn("t.tenant_name,t.branch_name", claim_sql)
        self.assertIn("l.activation_key_digest=:license_digest", claim_sql)
        self.assertIn("ub.role_code IN ('owner','manager','senior_employee','employee')", claim_sql)
        self.assertIn("ub.status='active'", claim_sql)
        self.assertIn("ub.tenant_id=d.tenant_id AND ub.branch_id=d.branch_id", claim_sql)
        self.assertIn("ub.access_from<=UTC_TIMESTAMP()", claim_sql)
        self.assertIn("ub.access_until>UTC_TIMESTAMP()", claim_sql)
        self.assertIn("l.branch_id=d.branch_id", claim_sql)
        self.assertEqual(len(args["install_digest"]), 32)
        self.assertEqual(len(args["license_digest"]), 32)
        self.assertNotIn("synthetic-password", str(args))

    def test_other_registered_device_keys_fail_before_claim_or_session(self):
        with (
            patch.object(service.auth, "require_test_mode"),
            patch.object(service, "get_engine", return_value=self.engine),
            patch.object(service, "check_password_hash", return_value=True),
        ):
            with self.assertRaises(ApiError) as raised:
                service.activate({
                    "email": "owner@example.invalid",
                    "password": "synthetic-password",
                    "platform": "android",
                    "activation_key": "K7MP-9XQR-4TBN-6WYZ",
                    "installation_key": "ABCD-EFGH-JKLM-NPQR",
                    "installation_instance_id": self.instance_id,
                    "activation_request_id": self.request_id,
                    "registered_device_id": 99,
                })
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.code, "DEVICE_REGISTRATION_MISMATCH")
        # Only the original scoped identity lookup is permitted on rejection.
        self.assertEqual(len(self.db.queries), 1)
        self.assertIn("d.install_key_digest=:install_digest", self.db.queries[0][0])

    def test_invalid_registered_device_type_rejected(self):
        with patch.object(service.auth, "require_test_mode"):
            with self.assertRaises(ApiError) as raised:
                service.activate({
                    "email": "owner@example.invalid",
                    "password": "synthetic-password",
                    "platform": "android",
                    "activation_key": "K7MP-9XQR-4TBN-6WYZ",
                    "installation_key": "ABCD-EFGH-JKLM-NPQR",
                    "installation_instance_id": self.instance_id,
                    "activation_request_id": self.request_id,
                    "registered_device_id": True,
                })
        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(raised.exception.code, "INVALID_INPUT")
        self.assertEqual(self.db.queries, [])

    def test_status_returns_current_name_for_authorized_activated_device(self):
        self.actor["tenant_name"] = "Kavitha Tea Shop - Updated"
        self.actor["branch_name"] = "Evening Counter"
        with (
            patch.object(service.auth, "require_test_mode"),
            patch.object(service, "get_engine", return_value=self.engine),
            patch.object(service, "create_offline_lease", return_value={
                "offline_lease": "synthetic-lease",
                "offline_lease_expires_at": "2099-01-01T00:00:00+00:00",
            }),
        ):
            status = service.get_status({
                "device_id": 42, "tenant_id": 11, "branch_id": 20,
            })
        self.assertEqual(status["tenant_name"], "Kavitha Tea Shop - Updated")
        self.assertEqual(status["branch_name"], "Evening Counter")
        self.assertEqual(
            status["installation_key_revision"],
            __import__("hashlib").sha256(
                b"kallah-install-key-revision-v1:" + self.actor["install_key_digest"]
            ).hexdigest(),
        )
        self.assertEqual((status["tenant_id"], status["branch_id"]), (11, 20))
        sql, args = next(
            (q, p) for q, p in self.db.queries
            if "WHERE d.device_id=:did" in q
        )
        self.assertIn("t.tenant_name,t.branch_name", sql)
        self.assertIn("d.tenant_id=:tid AND d.branch_id=:bid", sql)
        self.assertEqual(args, {"did": 42, "tid": 11, "bid": 20})


    def test_installation_key_rotation_changes_revision_for_same_device(self):
        def read_status():
            with (
                patch.object(service.auth, "require_test_mode"),
                patch.object(service, "get_engine", return_value=self.engine),
                patch.object(service, "create_offline_lease", return_value={
                    "offline_lease": "synthetic-lease",
                    "offline_lease_expires_at": "2099-01-01T00:00:00+00:00",
                }),
            ):
                return service.get_status({
                    "device_id": 42, "tenant_id": 11, "branch_id": 20,
                })

        first = read_status()
        self.actor["install_key_digest"] = bytes.fromhex("22" * 32)
        second = read_status()
        self.assertEqual(first["device_id"], second["device_id"])
        self.assertEqual(first["tenant_id"], second["tenant_id"])
        self.assertEqual(first["branch_id"], second["branch_id"])
        self.assertNotEqual(
            first["installation_key_revision"],
            second["installation_key_revision"],
        )

    def test_other_branch_or_revoked_device_cannot_retrieve_names(self):
        with (
            patch.object(service.auth, "require_test_mode"),
            patch.object(service, "get_engine", return_value=self.engine),
        ):
            with self.assertRaises(ApiError):
                service.get_status({
                    "device_id": 42, "tenant_id": 11, "branch_id": 99,
                })
            self.actor["device_status"] = "revoked"
            with self.assertRaises(ApiError):
                service.get_status({
                    "device_id": 42, "tenant_id": 11, "branch_id": 20,
                })


if __name__ == "__main__":
    unittest.main()
