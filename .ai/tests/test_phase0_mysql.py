"""Disposable MySQL 8 concurrency tests; NEVER connects to production.

Requires KALLAH_PHASE0_MYSQL_TEST_URL containing an ephemeral CI-only schema.
Skipping this test without the URL is explicit and reported by unittest.
"""
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text

from app import create_app
from app.modules.sync import service
from app.core.errors import ApiError


def operation(seq, nonce=None, opid=None):
    return {
        "operation_id": opid or str(uuid4()),
        "local_sequence": seq,
        "entity_type": "sync_probe",
        "operation_kind": "update",
        "payload": {"nonce": nonce or f"probe_{seq}"},
    }


class Phase0MysqlConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("KALLAH_PHASE0_MYSQL_TEST_URL")
        if not url:
            raise unittest.SkipTest("No disposable Phase-0 MySQL test URL provided")
        if not url.startswith("mysql+pymysql://") or "127.0.0.1" not in url:
            raise RuntimeError("CI test only: refusing non-local DB URL")
        cls.engine = create_engine(
            url, pool_size=12, max_overflow=4,
            pool_pre_ping=True, future=True)
        with cls.engine.begin() as db:
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS org_tenants (
                  branch_id BIGINT UNSIGNED PRIMARY KEY,
                  tenant_id BIGINT UNSIGNED NOT NULL,
                  tenant_status VARCHAR(24) NOT NULL,
                  branch_status VARCHAR(24) NOT NULL,
                  tenant_name VARCHAR(100) NOT NULL,
                  branch_name VARCHAR(100) NOT NULL,
                  sync_revision BIGINT UNSIGNED NOT NULL DEFAULT 0
                ) ENGINE=InnoDB
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS ops_sync_operations (
                  operation_row_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
                  tenant_id BIGINT UNSIGNED NOT NULL,
                  branch_id BIGINT UNSIGNED NOT NULL,
                  device_id BIGINT UNSIGNED NOT NULL,
                  user_id BIGINT UNSIGNED NOT NULL,
                  operation_id CHAR(36) NOT NULL,
                  local_sequence BIGINT UNSIGNED NOT NULL,
                  request_sha256 BINARY(32) NOT NULL,
                  entity_type VARCHAR(40) NOT NULL,
                  entity_key VARCHAR(128),
                  operation_kind VARCHAR(16) NOT NULL,
                  process_status VARCHAR(24) NOT NULL,
                  result_code VARCHAR(40) NOT NULL,
                  result_entity_key VARCHAR(128),
                  last_change_seq BIGINT UNSIGNED,
                  UNIQUE KEY uq_op_branch (branch_id,operation_id),
                  UNIQUE KEY uq_op_device_seq (device_id,local_sequence)
                ) ENGINE=InnoDB
            """))
            db.execute(text("""
                CREATE TABLE IF NOT EXISTS ops_sync_changes (
                  tenant_id BIGINT UNSIGNED NOT NULL,
                  branch_id BIGINT UNSIGNED NOT NULL,
                  change_seq BIGINT UNSIGNED NOT NULL,
                  entity_type VARCHAR(40) NOT NULL,
                  entity_key VARCHAR(128) NOT NULL,
                  record_version BIGINT UNSIGNED,
                  change_kind VARCHAR(24) NOT NULL,
                  origin_operation_id CHAR(36),
                  PRIMARY KEY (branch_id,change_seq)
                ) ENGINE=InnoDB
            """))
        cls.app = create_app({
            "TESTING": True, "APP_ENV": "development", "KALLAH_SYNC_PHASE0_ENABLED": True,
            "PLATFORM_ADMIN_ENABLED": False,
        })

    @classmethod
    def tearDownClass(cls):
        # Only the disposable CI schema, never MilesWeb or shared database.
        cls.engine.dispose()

    def setUp(self):
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM ops_sync_changes"))
            db.execute(text("DELETE FROM ops_sync_operations"))
            db.execute(text("DELETE FROM org_tenants"))
            db.execute(text("""
                INSERT INTO org_tenants(branch_id,tenant_id,tenant_status,
                    branch_status,tenant_name,branch_name,sync_revision)
                VALUES(11,7,'active','active','Test Shop','Main Branch',0)
            """))
        self.patch = patch.object(service, "get_engine", return_value=self.engine)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def actor(self, did):
        return {"tenant_id": 7, "branch_id": 11, "device_id": did,
                "user_id": 31, "role_code": "owner"}

    def test_parallel_device_operations_have_contiguous_commit_order(self):
        barrier = threading.Barrier(8)

        def send(i):
            with self.app.app_context():
                barrier.wait(timeout=10)
                return service.push(self.actor(100 + i), [
                    operation(1, nonce=f"concurrent_{i}")
                ])["receipts"][0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(send, range(8)))
        self.assertEqual(
            sorted(r["change_seq"] for r in receipts), list(range(1, 9)))
        self.assertTrue(all(not r["replayed"] for r in receipts))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text(
                "SELECT sync_revision FROM org_tenants WHERE branch_id=11"
            )).scalar_one(), 8)
            self.assertEqual(db.execute(text(
                "SELECT COUNT(*) FROM ops_sync_operations"
            )).scalar_one(), 8)
            self.assertEqual([r[0] for r in db.execute(text(
                "SELECT change_seq FROM ops_sync_changes ORDER BY change_seq"
            ))], list(range(1, 9)))

    def test_parallel_duplicate_reuses_only_one_receipt(self):
        op = operation(1, nonce="same_device")
        barrier = threading.Barrier(2)

        def send():
            with self.app.app_context():
                barrier.wait(timeout=10)
                return service.push(self.actor(100), [op])["receipts"][0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(lambda _: send(), range(2)))
        self.assertEqual(sorted(r["replayed"] for r in receipts), [False, True])
        self.assertEqual({r["change_seq"] for r in receipts}, {1})
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text(
                "SELECT COUNT(*) FROM ops_sync_operations")).scalar_one(), 1)
            self.assertEqual(db.execute(text(
                "SELECT sync_revision FROM org_tenants WHERE branch_id=11"
            )).scalar_one(), 1)


if __name__ == "__main__":
    unittest.main()
