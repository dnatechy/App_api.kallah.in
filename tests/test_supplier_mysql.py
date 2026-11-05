"""Supplier query compatibility on localhost disposable CI database only."""
import unittest
from sqlalchemy import text
from app.modules.suppliers.repository import read_suppliers
from app.core.errors import ApiError
import test_stock_mysql as mysql_fixture
import test_supplier_repository as supplier_fixture

class SupplierMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mysql_fixture.StockMysqlTests.setUpClass()
        cls.engine = mysql_fixture.StockMysqlTests.engine
        cls.app = mysql_fixture.StockMysqlTests.app
        with cls.engine.begin() as db:
            db.execute(text(supplier_fixture.SCHEMA.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ") + " ENGINE=InnoDB"))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.base = mysql_fixture.StockMysqlTests()
        self.base.setUp()
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM mst_suppliers"))
            db.execute(text(supplier_fixture.ROWS))

    def tearDown(self):
        self.base.tearDown()

    def test_mysql_literal_search_keyset_scope_and_content_change(self):
        actor = {**self.base.actor(101), "permissions": ["supplier.read"],
                 "plan_permissions": ["supplier.read"]}
        with self.app.app_context(), self.engine.connect() as db:
            def read(**query):
                return read_suppliers(db, actor, authorized_supplier_ids=frozenset({1,3,4,5}), **query)
            first = read(limit=1)
            self.assertEqual([s["supplier_id"] for s in read()["suppliers"]], [1,3,5])
            self.assertEqual(read(search="%_!")["suppliers"][0]["supplier_id"], 1)
            self.assertEqual(read(after_supplier_id=1, limit=1,
                expected_snapshot=first["supplier_snapshot"])["suppliers"][0]["supplier_id"], 3)
            db.rollback()
            with self.engine.begin() as writer:
                writer.execute(text("UPDATE mst_suppliers SET supplier_name='Changed' WHERE supplier_id=3"))
            with self.assertRaises(ApiError) as caught:
                read(after_supplier_id=1, expected_snapshot=first["supplier_snapshot"])
            self.assertEqual(caught.exception.code, "SUPPLIER_SNAPSHOT_CHANGED")
