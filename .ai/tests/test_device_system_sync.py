"""Hourly system-sync API contract tests (synthetic DB only).

No live hosting, no billing writes, no production MariaDB or device access.
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app import create_app
from app.core.errors import ApiError
from app.core.feature_policy import Decision
from app.modules.devices import system_sync


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class _Connection:
    def __init__(self):
        self.device = {
            "platform": "android",
            "activation_claimed_at": datetime.now(timezone.utc),
            "status": "active",
            "revoked_at": None,
        }
        self.update_rows = []
        self.queries = []

    def execute(self, sql, params=None):
        self.queries.append((str(sql), params))
        if "FROM org_devices" in str(sql):
            return _Rows([self.device] if self.device else [])
        if "FROM org_system_notices" in str(sql):
            return _Rows(self.update_rows)
        raise AssertionError(f"Unexpected SQL: {sql}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Engine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self.connection


class SystemSyncTests(unittest.TestCase):
    def setUp(self):
        self.db = _Connection()
        self.scope = {"tid": 11, "bid": 22, "did": 33, "uid": 44}
        self.session = {
            "tenant_id": 11, "branch_id": 22, "device_id": 33,
            "user_id": 44, "role_code": "employee", "session_id": "session",
        }
        self.plan = {
            "license_valid_until": datetime.now(timezone.utc) + timedelta(days=45),
        }
        self.decisions = {
            "sales.view": Decision(True, "ROLE_GRANTED", "Allowed"),
            "cash.view": Decision(False, "ROLE_DENIED", "Denied"),
        }
        self.patches = [
            patch("app.modules.devices.system_sync.get_engine", return_value=_Engine(self.db)),
            patch("app.modules.devices.system_sync.load_business_policy",
                  side_effect=lambda db, session: (self.scope, self.plan, self.decisions)),
            patch("app.modules.devices.system_sync.inspect"),
        ]
        self.mocks = [p.start() for p in self.patches]
        self.mocks[-1].return_value.has_table.return_value = False
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_initial_and_unchanged_revisions(self):
        first = system_sync.snapshot(self.session, app_version="1.0.0")
        self.assertTrue(first["activated"])
        self.assertEqual(first["device_id"], 33)
        self.assertEqual(len(first["modules"]), 15)
        self.assertTrue(first["catalog_changed"])
        self.assertEqual(first["notices"], [])
        by_key = {row["module_key"]: row["enabled"] for row in first["modules"]}
        self.assertTrue(by_key["sales"])
        self.assertFalse(by_key["cash"])
        self.assertFalse(by_key["administration"])
        second = system_sync.snapshot(
            self.session, app_version="1.0.0",
            catalog_revision=first["catalog_revision"],
            notices_revision=first["notices_revision"],
        )
        self.assertFalse(second["catalog_changed"])
        self.assertFalse(second["notices_changed"])
        self.assertIsNone(second["modules"])
        self.assertIsNone(second["features"])
        self.assertIsNone(second["notices"])

    def test_renewal_only_inside_thirty_days(self):
        self.plan["license_valid_until"] = datetime.now(timezone.utc) + timedelta(days=29)
        result = system_sync.snapshot(self.session, app_version="1.0.0")
        self.assertEqual(len(result["notices"]), 1)
        notice = result["notices"][0]
        self.assertEqual(notice["kind"], "license_renewal")
        self.assertEqual(notice["dismiss_policy"], "repeat")
        self.assertEqual(notice["condition"]["max_days_remaining"], 30)

    def test_update_notice_until_version_and_optional_migration(self):
        self.mocks[-1].return_value.has_table.return_value = True
        self.db.update_rows = [{
            "notice_key": "pos-release", "title": "App update",
            "message": "Install a newer version",
            "target_version": "1.0.2", "dismiss_policy": "repeat",
            "starts_at": None, "ends_at": None,
        }]
        below = system_sync.snapshot(self.session, app_version="1.0.1")
        self.assertTrue(below["app_updates_configured"])
        self.assertEqual(below["notices"][0]["kind"], "app_update")
        self.assertEqual(below["notices"][0]["condition"]["until_app_version"], "1.0.2")
        current = system_sync.snapshot(self.session, app_version="1.0.2")
        self.assertEqual(current["notices"], [])

    def test_invalid_version_and_scope_and_revoked_device(self):
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session, app_version="../../secret")
        self.assertEqual(bad.exception.status, 400)
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session, catalog_revision="not-a-sha")
        self.assertEqual(bad.exception.status, 400)
        self.db.device["status"] = "revoked"
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session)
        self.assertEqual(bad.exception.status, 403)

    def test_route_requires_auth_and_rejects_unknown_query(self):
        client = create_app({"TESTING": True}).test_client()
        unauthed = client.get("/api/v1/devices/system-sync")
        self.assertEqual(unauthed.status_code, 401)
        with patch("app.modules.auth.service.authenticate_access_token",
                   return_value=self.session):
            wrong = client.get("/api/v1/devices/system-sync?device_id=999",
                               headers={"Authorization": "Bearer synthetic"})
            self.assertEqual(wrong.status_code, 400)
            ok = client.get("/api/v1/devices/system-sync?app_version=1.0.0",
                            headers={"Authorization": "Bearer synthetic"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json["data"]["device_id"], 33)


if __name__ == "__main__":
    unittest.main()
