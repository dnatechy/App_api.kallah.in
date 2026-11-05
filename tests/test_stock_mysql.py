"""Disposable localhost MySQL only: stock locking, idempotency and catalog token."""
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from sqlalchemy import text
from app.modules.inventory import stock
from app.modules.sync import service
from app.core.errors import ApiError
import test_phase0_mysql as mysql_fixture
import test_phase0_sync as catalog_fixture

class StockMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        mysql_fixture.Phase0MysqlConcurrencyTests.setUpClass()
        cls.engine = mysql_fixture.Phase0MysqlConcurrencyTests.engine
        cls.app = mysql_fixture.Phase0MysqlConcurrencyTests.app
        cls.app.config.update(APP_ENV="staging", KALLAH_PHASE1_STOCK_ENABLED=True,
            KALLAH_STOCK_ADJUSTMENT_POLICY={"approved": True, "roles": ["owner"],
                "plans": ["diamond"], "conflict": "reject_stale", "allow_negative": False})
        masters = catalog_fixture.SCHEMA.split("CREATE TABLE org_plans",1)[1].split("CREATE TABLE ops_sync_operations",1)[0]
        with cls.engine.begin() as db:
            for ddl in ("CREATE TABLE org_plans" + masters).split(";"):
                if ddl.strip():
                    db.execute(text(ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")))
            db.execute(text("CREATE TABLE IF NOT EXISTS org_devices(device_id BIGINT PRIMARY KEY,tenant_id BIGINT,branch_id BIGINT,license_id BIGINT)"))
            for ddl in [
                """CREATE TABLE IF NOT EXISTS ops_documents(document_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                tenant_id BIGINT UNSIGNED,branch_id BIGINT UNSIGNED,doc_type VARCHAR(24),doc_number VARCHAR(50),
                request_key VARCHAR(80),doc_status VARCHAR(24),created_by_user_id BIGINT UNSIGNED,
                document_note VARCHAR(255),posted_at DATETIME,UNIQUE KEY uq_request(branch_id,request_key)) ENGINE=InnoDB""",
                """CREATE TABLE IF NOT EXISTS ops_document_items(line_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                document_id BIGINT UNSIGNED,tenant_id BIGINT UNSIGNED,branch_id BIGINT UNSIGNED,line_number INT,
                product_id BIGINT UNSIGNED,product_name_snapshot VARCHAR(180),unit_symbol_snapshot VARCHAR(16),
                quantity DECIMAL(14,3),UNIQUE KEY uq_line(document_id,line_number)) ENGINE=InnoDB""",
                """CREATE TABLE IF NOT EXISTS inv_stock_movements(movement_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
                document_id BIGINT UNSIGNED,document_line_id BIGINT UNSIGNED,tenant_id BIGINT UNSIGNED,
                branch_id BIGINT UNSIGNED,product_id BIGINT UNSIGNED,movement_type VARCHAR(24),
                quantity_change DECIMAL(14,3),UNIQUE KEY uq_once(document_line_id,branch_id,movement_type)) ENGINE=InnoDB""",
                """CREATE TABLE IF NOT EXISTS inv_stock_balances(tenant_id BIGINT UNSIGNED,branch_id BIGINT UNSIGNED,
                product_id BIGINT UNSIGNED,on_hand_qty DECIMAL(14,3),balance_version INT UNSIGNED,
                PRIMARY KEY(branch_id,product_id)) ENGINE=InnoDB""",
            ]:
                db.execute(text(ddl))

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        with self.engine.begin() as db:
            for table in ("inv_stock_movements","inv_stock_balances","ops_document_items","ops_documents",
                          "org_devices","mst_branch_products","mst_products","mst_units","mst_categories","org_licenses","org_plans"):
                db.execute(text(f"DELETE FROM {table}"))
        self.base = mysql_fixture.Phase0MysqlConcurrencyTests()
        self.base.setUp()
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_plans VALUES(2,'diamond')"))
            db.execute(text("INSERT INTO org_licenses VALUES(1,7,11,2,'active')"))
            db.execute(text("INSERT INTO org_devices VALUES(101,7,11,1),(102,7,11,1)"))
            db.execute(text("INSERT INTO mst_categories VALUES(1,'Fixture','active')"))
            db.execute(text("INSERT INTO mst_units VALUES(1,'kg',3,'active')"))
            db.execute(text("INSERT INTO mst_products VALUES(10,'P10','Product','goods',1,'123',1,1,'active'),(20,'P20','Other','goods',1,'234',1,1,'active')"))
            db.execute(text("INSERT INTO mst_branch_products VALUES(7,11,10,'1.00',1,0,1),(7,11,20,'1.00',1,0,1)"))
            db.execute(text("INSERT INTO inv_stock_balances VALUES(7,11,10,0.000,0)"))

    def tearDown(self):
        self.base.tearDown()

    def operation(self):
        return {"operation_id": str(uuid4()),"local_sequence": 1,"product_id": 10,
            "quantity_change": "0.125","reason": "Fixture","expected_balance_version": 0}

    def actor(self, did):
        return {"tenant_id":7,"branch_id":11,"device_id":did,"user_id":31,"role_code":"owner"}

    def parallel(self, same):
        barrier = threading.Barrier(2)
        shared = self.operation()
        def send(i):
            with self.app.app_context():
                barrier.wait(timeout=10)
                try:
                    return stock.post_adjustment(self.actor(101 if same else 101+i), shared if same else self.operation())
                except ApiError as error:
                    return error.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(send, range(2)))

    def test_parallel_duplicate_has_one_movement_and_stable_receipt(self):
        results = self.parallel(True)
        self.assertEqual(sorted(r["replayed"] for r in results),[False,True])
        self.assertEqual(len({r["document_id"] for r in results}),1)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT count(*) FROM inv_stock_movements")).scalar(),1)
            self.assertEqual(str(db.execute(text("SELECT on_hand_qty FROM inv_stock_balances")).scalar()),'0.125')

    def test_two_devices_stale_version_cannot_silently_overwrite_stock(self):
        results = self.parallel(False)
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertIn('STOCK_VERSION_CONFLICT',results)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT balance_version FROM inv_stock_balances")).scalar(),1)

    def test_catalog_global_change_invalidates_continuation_on_mysql(self):
        with self.app.app_context():
            first = service.bootstrap(self.actor(101),limit=1)
            with self.engine.begin() as db:
                db.execute(text("UPDATE mst_products SET product_name='Changed' WHERE product_id=20"))
            with self.assertRaises(ApiError) as result:
                service.bootstrap(self.actor(101),after_product_id=10,limit=1,
                    expected_revision=0,expected_catalog_snapshot=first['catalog_snapshot'])
            self.assertEqual(result.exception.code,'REBOOTSTRAP_REQUIRED')


    def test_second_device_pull_after_stock_post_on_mysql(self):
        with self.app.app_context():
            operation = self.operation()
            posted = stock.post_adjustment(self.actor(101), operation)
            receipt=stock.lookup_receipt(self.actor(101),operation['operation_id'])
            self.assertEqual(receipt['document_id'],posted['document_id'])
            self.assertTrue(receipt['replayed'])
            with self.assertRaises(ApiError) as denied:
                stock.lookup_receipt(self.actor(102),operation['operation_id'])
            self.assertEqual(denied.exception.code,'RECEIPT_NOT_ALLOWED')

            pulled = service.pull(self.actor(102))
            self.assertEqual(pulled["next_cursor"], posted["change_seq"])
            self.assertEqual(pulled["changes"][0]["entity_type"], "stock_balance")
            self.assertEqual(pulled["changes"][0]["origin_operation_id"], operation["operation_id"])
            self.assertEqual(stock.read_stock(self.actor(102), 10)["on_hand_qty"], "0.125")
