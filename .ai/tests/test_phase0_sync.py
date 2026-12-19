"""Phase-0 SQL isolation/idempotency tests, SQLite-only, NO hosting access.

SQLite cannot prove MySQL FOR UPDATE concurrency behavior. Run separate
staging MySQL concurrent-writer acceptance before enabling production sync.
"""
import unittest
from unittest.mock import patch
from uuid import uuid4

import sqlite3
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from app import create_app
from app.modules.sync import service
from app.core.errors import ApiError


SCHEMA = """
CREATE TABLE org_tenants (
 tenant_id INTEGER NOT NULL, branch_id INTEGER PRIMARY KEY,
 tenant_name TEXT, branch_name TEXT,
 tenant_code TEXT, branch_code TEXT,
 tenant_status TEXT NOT NULL, branch_status TEXT NOT NULL,
 sync_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE org_plans (plan_id INTEGER PRIMARY KEY, plan_code TEXT);
CREATE TABLE org_licenses (
 license_id INTEGER PRIMARY KEY, tenant_id INTEGER, branch_id INTEGER,
 plan_id INTEGER, status TEXT
);
CREATE TABLE org_devices (
 device_id INTEGER PRIMARY KEY, tenant_id INTEGER, branch_id INTEGER, license_id INTEGER,
 platform TEXT
);
CREATE TABLE mst_categories (
 category_id INTEGER PRIMARY KEY, category_name TEXT, status TEXT
);
CREATE TABLE mst_units (
 unit_id INTEGER PRIMARY KEY, unit_symbol TEXT, quantity_decimals INTEGER,
 status TEXT
);
CREATE TABLE mst_products (
 product_id INTEGER PRIMARY KEY, product_code TEXT, product_name TEXT,
 product_type TEXT, track_stock INTEGER, barcode TEXT,
 category_id INTEGER, unit_id INTEGER, status TEXT
);
CREATE TABLE mst_branch_products (
 tenant_id INTEGER, branch_id INTEGER, product_id INTEGER,
 selling_price TEXT, is_available INTEGER, is_visible_online INTEGER,
 record_version INTEGER
);
CREATE TABLE ops_sync_operations (
 tenant_id INTEGER, branch_id INTEGER, device_id INTEGER, user_id INTEGER,
 operation_id TEXT, local_sequence INTEGER, request_sha256 BLOB,
 entity_type TEXT, entity_key TEXT, operation_kind TEXT,
 process_status TEXT, result_code TEXT, result_entity_key TEXT,
 last_change_seq INTEGER,
 PRIMARY KEY(branch_id, operation_id),
 UNIQUE(device_id, local_sequence)
);
CREATE TABLE ops_sync_changes (
 tenant_id INTEGER, branch_id INTEGER, change_seq INTEGER,
 entity_type TEXT, entity_key TEXT, record_version INTEGER,
 change_kind TEXT, origin_operation_id TEXT, changed_at TIMESTAMP,
 PRIMARY KEY(branch_id, change_seq)
);
"""

ACTOR = {
    "tenant_id": 7, "branch_id": 11, "device_id": 21, "user_id": 31,
    "role_code": "owner",
}


class Phase0SyncTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False, "detect_types": sqlite3.PARSE_DECLTYPES})
        with self.engine.begin() as db:
            for statement in SCHEMA.strip().split(";"):
                if statement.strip():
                    db.execute(text(statement))
            db.execute(text("""
               INSERT INTO org_tenants
                 (tenant_id,branch_id,tenant_name,branch_name,tenant_code,branch_code,tenant_status,branch_status,sync_revision)
               VALUES
                 (7,11,'A Tea Shop','Counter One','TEA001','BR001','active','active',0),
                 (8,12,'Other Tenant','Private Branch','OTHER001','BR002','active','active',0)
            """))
            db.execute(text("INSERT INTO org_plans VALUES (2,'diamond')"))
            db.execute(text("""
                INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,platform)
                VALUES(21,7,11,1,'android')
            """))
            db.execute(text("""
                INSERT INTO org_licenses VALUES
                  (1,7,11,2,'active'),(2,8,12,2,'active')
            """))
            db.execute(text("""
                INSERT INTO mst_categories VALUES (1,'Snacks','active')
            """))
            db.execute(text("""
                INSERT INTO mst_units VALUES (1,'pcs',0,'active')
            """))
            db.execute(text("""
                INSERT INTO mst_products VALUES
                (10,'T001','Tea','goods',1,'123',1,1,'active'),
                (20,'S001','Samosa','goods',1,'456',1,1,'active'),
                (30,'SECRET','Other Shop','goods',1,'999',1,1,'active')
            """))
            db.execute(text("""
                INSERT INTO mst_branch_products VALUES
                (7,11,10,'12.00',1,0,1),
                (7,11,20,'18.00',1,1,1),
                (8,12,30,'100.00',1,0,1)
            """))
        self.engine_patch = patch.object(service, "get_engine", return_value=self.engine)
        self.engine_patch.start()
        self.app = create_app({
            "TESTING": True, "APP_ENV": "development", "KALLAH_SYNC_PHASE0_ENABLED": True,
            "PLATFORM_ADMIN_ENABLED": False,
        })
        self.client = self.app.test_client()
        self.actor = ACTOR.copy()
        self.auth_patch = patch(
            "app.modules.auth.service.authenticate_access_token",
            side_effect=lambda token: self.actor.copy())
        self.auth_patch.start()

    def tearDown(self):
        self.auth_patch.stop()
        self.engine_patch.stop()
        self.engine.dispose()

    def get(self, path):
        return self.client.get("/api/v1/sync/" + path,
                               headers={"Authorization": "Bearer fake-unit-test"})

    def post(self, items):
        return self.client.post("/api/v1/sync/push",
            json={"operations": items},
            headers={"Authorization": "Bearer fake-unit-test"})

    def op(self, nonce="test_1", sequence=1, operation_id=None):
        return {
            "operation_id": operation_id or str(uuid4()),
            "local_sequence": sequence,
            "entity_type": "sync_probe",
            "operation_kind": "update",
            "payload": {"nonce": nonce},
        }

    def test_01_default_off_and_missing_auth(self):
        self.assertEqual(self.client.get("/api/v1/sync/pull").status_code, 401)
        self.app.config["KALLAH_SYNC_PHASE0_ENABLED"] = False
        self.assertEqual(self.get("pull").status_code, 503)
        self.assertEqual(self.post([self.op()]).status_code, 503)
        self.app.config["KALLAH_SYNC_PHASE0_ENABLED"] = True
        self.actor["role_code"] = "employee"
        self.assertEqual(self.get("bootstrap").status_code, 403)

    def test_01b_authenticated_capabilities_and_production_guard(self):
        response = self.get("capabilities")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["api_feature"], "phase0_sync_probe")
        self.assertFalse(data["business_writes"])
        self.assertTrue(data["feature_enabled"])
        self.app.config["APP_ENV"] = "production"
        self.app.config["TESTING"] = False
        disabled = self.get("capabilities")
        self.assertEqual(disabled.status_code, 200)
        self.assertFalse(disabled.get_json()["data"]["feature_enabled"])
        self.assertEqual(self.get("pull").status_code, 503)
        self.assertEqual(self.post([self.op()]).status_code, 503)
        self.app.config["TESTING"] = True
        self.actor["role_code"] = "employee"
        self.assertEqual(self.get("capabilities").status_code, 403)

    def test_02_bootstrap_scoped_and_paginated(self):
        response = self.get("bootstrap?limit=1")
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()["data"]
        self.assertEqual((data["tenant_id"], data["branch_id"]), (7, 11))
        self.assertEqual((data["tenant_name"], data["branch_name"]),
                         ("A Tea Shop", "Counter One"))
        self.assertEqual([p["product_id"] for p in data["products"]], [10])
        self.assertTrue(data["has_more"])
        self.assertEqual(data["server_cursor"], 0)
        next_page = self.get(
            "bootstrap?limit=1&after_product_id=10&expected_revision=0"
            "&expected_catalog_snapshot=" + data["catalog_snapshot"])
        self.assertEqual(next_page.status_code, 200, next_page.get_json())
        products = next_page.get_json()["data"]["products"]
        self.assertEqual([p["product_id"] for p in products], [20])
        self.assertFalse(next_page.get_json()["data"]["has_more"])
        self.assertNotIn("Other Shop", str(next_page.get_json()))

    def test_03_push_replay_cursor_and_state_survive_new_connection(self):
        request = self.op()
        first = self.post([request])
        self.assertEqual(first.status_code, 200, first.get_json())
        receipt = first.get_json()["data"]["receipts"][0]
        self.assertEqual(receipt["change_seq"], 1)
        self.assertFalse(receipt["replayed"])
        again = self.post([request]).get_json()["data"]["receipts"][0]
        self.assertEqual(again["change_seq"], 1)
        self.assertTrue(again["replayed"])
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 1)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_changes")).scalar(), 1)
            self.assertEqual(db.execute(text("SELECT sync_revision FROM org_tenants WHERE branch_id=11")).scalar(), 1)
        pulled = self.get("pull?cursor=0&limit=1")
        self.assertEqual(pulled.status_code, 200, pulled.get_json())
        state = pulled.get_json()["data"]
        self.assertEqual(state["next_cursor"], 1)
        self.assertEqual(len(state["changes"]), 1)
        self.assertEqual(state["changes"][0]["entity_key"], "probe:test_1")
        self.assertFalse(state["has_more"])
        self.assertEqual(self.get("pull?cursor=1").get_json()["data"]["changes"], [])

    def test_04_idempotency_mismatch_does_not_commit(self):
        op = self.op()
        self.assertEqual(self.post([op]).status_code, 200)
        altered = self.op("different", 1, op["operation_id"])
        error = self.post([altered])
        self.assertEqual(error.status_code, 409, error.get_json())
        self.assertEqual(error.get_json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_changes")).scalar(), 1)
        self.assertEqual(self.post([self.op(nonce="\n")]).status_code, 400)

    def test_05_batch_next_cursor_and_rebootstrap_after_gap(self):
        ops = [self.op("a", 1), self.op("b", 2), self.op("c", 3)]
        self.assertEqual(self.post(ops).status_code, 200)
        page = self.get("pull?limit=2").get_json()["data"]
        self.assertEqual([c["change_seq"] for c in page["changes"]], [1, 2])
        self.assertTrue(page["has_more"])
        final = self.get("pull?cursor=2").get_json()["data"]
        self.assertEqual([c["change_seq"] for c in final["changes"]], [3])
        self.assertEqual(self.get("bootstrap?expected_revision=0").status_code, 409)
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM ops_sync_changes WHERE change_seq=1"))
        self.assertEqual(self.get("pull?cursor=0").status_code, 409)

    def test_06_no_cross_tenant_or_wrong_branch(self):
        request = self.op()
        self.actor["branch_id"] = 12
        self.assertEqual(self.get("bootstrap").status_code, 403)
        self.assertEqual(self.post([request]).status_code, 403)
        self.assertEqual(self.get("pull").status_code, 403)
        self.actor["branch_id"] = 11
        self.actor["tenant_id"] = 8
        self.assertEqual(self.get("bootstrap").status_code, 403)
        self.assertEqual(self.post([request]).status_code, 403)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 0)

    def test_07b_phase1_inventory_read_only_and_flag(self):
        self.app.config["KALLAH_PHASE1_INVENTORY_READ_ENABLED"] = True
        response = self.client.get(
            "/api/v1/inventory/products?limit=1",
            headers={"Authorization": "Bearer fake-unit-test"})
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()["data"]
        self.assertEqual(data["entity_type"], "branch_products")
        self.assertEqual([v["product_id"] for v in data["products"]], [10])
        self.assertTrue(data["has_more"])
        next_page = self.client.get(
            "/api/v1/inventory/products?limit=1&after_product_id=10&expected_revision=0"
            "&expected_catalog_snapshot=" + data["catalog_snapshot"],
            headers={"Authorization": "Bearer fake-unit-test"})
        self.assertEqual([v["product_id"] for v in
            next_page.get_json()["data"]["products"]], [20])
        self.assertNotIn("Other Shop", str(next_page.get_json()))
        self.assertEqual(self.client.post(
            "/api/v1/inventory/products", json={"product_name": "Fake"},
            headers={"Authorization": "Bearer fake-unit-test"}).status_code, 405)

        self.actor["role_code"] = "employee"
        denied = self.client.get("/api/v1/inventory/products",
            headers={"Authorization": "Bearer fake-unit-test"})
        self.assertEqual(denied.status_code, 403)
        self.actor["role_code"] = "owner"
        self.app.config["KALLAH_PHASE1_INVENTORY_READ_ENABLED"] = False
        disabled = self.client.get("/api/v1/inventory/products",
            headers={"Authorization": "Bearer fake-unit-test"})
        self.assertEqual(disabled.status_code, 503)
        self.app.config["KALLAH_PHASE1_INVENTORY_READ_ENABLED"] = True
        self.app.config["APP_ENV"] = "production"
        self.app.config["TESTING"] = False
        in_prod = self.client.get("/api/v1/inventory/products",
            headers={"Authorization": "Bearer fake-unit-test"})
        self.assertEqual(in_prod.status_code, 503)

    def test_07_reject_business_writes_and_invalid_envelopes(self):
        wrong = self.op()
        wrong["entity_type"] = "sale"
        self.assertEqual(self.post([wrong]).status_code, 403)
        self.assertEqual(self.post([]).status_code, 400)
        self.assertEqual(self.post([self.op(sequence=0)]).status_code, 400)
        self.assertEqual(self.get("pull?limit=1000").status_code, 400)
        self.assertEqual(self.get("pull?cursor=-1").status_code, 400)
        self.assertEqual(self.get("bootstrap?after_product_id=-1").status_code, 400)
        self.assertEqual(self.get("bootstrap?limit=0").status_code, 400)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 0)


    def test_catalog_snapshot_rejects_global_edits_without_branch_revision(self):
        first = self.get("bootstrap?limit=1").get_json()["data"]
        self.assertIn("catalog_snapshot", first)
        snapshot = first["catalog_snapshot"]
        with self.engine.begin() as db:
            db.execute(text("UPDATE mst_products SET product_name='Updated' WHERE product_id=20"))
        result = self.get("bootstrap?limit=1&after_product_id=10&expected_revision=0"
                          "&expected_catalog_snapshot=" + snapshot)
        self.assertEqual(result.status_code, 409, result.get_json())
        self.assertEqual(result.get_json()["error"]["code"], "REBOOTSTRAP_REQUIRED")

    def test_catalog_snapshot_includes_category_unit_price_and_removals(self):
        for sql in (
            "UPDATE mst_categories SET category_name='New category' WHERE category_id=1",
            "UPDATE mst_units SET unit_symbol='unit' WHERE unit_id=1",
            "UPDATE mst_branch_products SET selling_price='19.00' WHERE product_id=20",
            "UPDATE mst_products SET status='inactive' WHERE product_id=20",
            "DELETE FROM mst_branch_products WHERE product_id=10",
        ):
            with self.subTest(sql=sql):
                first = self.get("bootstrap?limit=1").get_json()["data"]
                with self.engine.begin() as db:
                    db.execute(text(sql))
                result = self.get("bootstrap?limit=1&after_product_id=10&expected_revision=0"
                                "&expected_catalog_snapshot=" + first["catalog_snapshot"])
                self.assertEqual(result.status_code, 409, result.get_json())

    def test_catalog_continuation_requires_snapshot(self):
        result = self.get("bootstrap?limit=1&after_product_id=10&expected_revision=0")
        self.assertEqual(result.status_code, 400, result.get_json())

if __name__ == "__main__":
    unittest.main()
