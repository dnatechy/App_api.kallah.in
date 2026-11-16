"""Supplier fixtures only; no endpoint, migration or real credentials."""
import unittest
from sqlalchemy import text
from app.modules.suppliers.repository import read_suppliers
from app.core.errors import ApiError
import test_phase0_sync as fixture

SCHEMA = """CREATE TABLE mst_suppliers (
 supplier_id BIGINT PRIMARY KEY, tenant_id BIGINT NOT NULL,
 supplier_code VARCHAR(50) NOT NULL,supplier_name VARCHAR(140) NOT NULL,
 contact_name VARCHAR(120),phone_e164 VARCHAR(20),email VARCHAR(191),
 address_line VARCHAR(255),gstin VARCHAR(15),status VARCHAR(16),record_version BIGINT NOT NULL,client_record_id CHAR(36)
)"""
ROWS = """INSERT INTO mst_suppliers (supplier_id,tenant_id,supplier_code,supplier_name,contact_name,phone_e164,email,address_line,gstin,status,record_version) VALUES
 (1,7,'S1','Tea 100%_!','Person',NULL,NULL,NULL,NULL,'active',1),
 (2,7,'S2','Other branch private',NULL,NULL,NULL,NULL,NULL,'active',1),
 (3,7,'S3','Historical',NULL,NULL,NULL,NULL,NULL,'deleted',2),
 (4,8,'S4','Other tenant',NULL,NULL,NULL,NULL,NULL,'active',1),
 (5,7,'S5','Disabled',NULL,NULL,NULL,NULL,NULL,'disabled',3)"""
ACTOR = {**fixture.ACTOR, "permissions": ["supplier.read"], "plan_permissions": ["supplier.read"]}

class SupplierRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.Phase0SyncTests()
        self.base.setUp()
        self.app, self.engine = self.base.app, self.base.engine
        self.app.config["APP_ENV"] = "staging"
        with self.engine.begin() as db:
            db.execute(text(SCHEMA))
            db.execute(text(ROWS))

    def tearDown(self):
        self.base.tearDown()

    def read(self, actor=None, ids=frozenset({1,3,4,5}), **query):
        with self.app.app_context(), self.engine.connect() as db:
            return read_suppliers(db, ACTOR if actor is None else actor,
                                  authorized_supplier_ids=ids, **query)

    def error(self, code, fn):
        with self.assertRaises(ApiError) as caught:
            fn()
        self.assertEqual(caught.exception.code, code)

    def test_explicit_subset_tenant_scope_and_historical_status(self):
        page = self.read()
        self.assertEqual([r["supplier_id"] for r in page["suppliers"]], [1,3,5])
        self.assertEqual([r["status"] for r in page["suppliers"]], ["active","deleted","disabled"])
        self.assertEqual(self.read(ids=frozenset())["suppliers"], [])
        self.assertEqual(self.read(status="active")["suppliers"][0]["supplier_id"], 1)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM mst_suppliers")).scalar(), 5)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 0)

    def test_keyset_content_snapshot_invalidates_on_edit_and_scope_change(self):
        first = self.read(limit=1)
        query = dict(after_supplier_id=1, limit=1, expected_snapshot=first["supplier_snapshot"])
        self.assertEqual(self.read(**query)["suppliers"][0]["supplier_id"], 3)
        self.error("SUPPLIER_SNAPSHOT_CHANGED", lambda: self.read(ids=frozenset({1,3}), **query))
        with self.engine.begin() as db:
            db.execute(text("UPDATE mst_suppliers SET supplier_name='Edited' WHERE supplier_id=3"))
        self.error("SUPPLIER_SNAPSHOT_CHANGED", lambda: self.read(**query))
        self.error("SUPPLIER_SNAPSHOT_REQUIRED", lambda: self.read(after_supplier_id=1))

    def test_literal_search_and_invalid_queries(self):
        self.assertEqual(len(self.read(search="%_!")["suppliers"]), 1)
        self.assertEqual(self.read(search="' OR 1=1 --")["suppliers"], [])
        for query in ({"limit": 101}, {"after_supplier_id": True}, {"status":"all"},
                      {"search":"x"*141}, {"expected_snapshot":"bad"}):
            self.error("INVALID_INPUT", lambda q=query: self.read(**q))

    def test_no_role_or_plan_inference_and_no_production_testing_bypass(self):
        for field in ("permissions", "plan_permissions"):
            self.error("NOT_ALLOWED", lambda f=field: self.read(actor={**ACTOR, f:[]}))
        for role in ("employee", "senior_employee", "manager"):
            self.error("NOT_ALLOWED", lambda r=role: self.read(actor={**ACTOR,"role_code":r}))
        self.error("SUPPLIER_SCOPE_REQUIRED", lambda: self.read(ids=None))
        self.error("SUPPLIER_SCOPE_REQUIRED", lambda: self.read(ids=frozenset({True})))
        self.error("SUPPLIER_SCOPE_REQUIRED", lambda: self.read(ids=frozenset(range(1,1002))))
        self.error("BRANCH_REVOKED", lambda: self.read(actor={**ACTOR,"device_id":999}))
        self.app.config["APP_ENV"] = "production"
        self.error("SUPPLIER_READ_DISABLED", self.read)
