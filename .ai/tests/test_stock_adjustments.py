"""Stock transaction fixtures only; no production database or approved live policy."""
import unittest
from uuid import uuid4
from sqlalchemy import text, event
from app.core.errors import ApiError
from app.modules.inventory import stock
import test_phase0_sync as fixtures
ACTOR = fixtures.ACTOR

POLICY = {"approved": True, "roles": ["owner"], "plans": ["diamond"],
          "conflict": "reject_stale", "allow_negative": False}
SCHEMA = [
"""CREATE TABLE ops_documents(document_id INTEGER PRIMARY KEY AUTOINCREMENT,
 tenant_id INTEGER,branch_id INTEGER,doc_type TEXT,doc_number TEXT,request_key TEXT,
 doc_status TEXT,created_by_user_id INTEGER,document_note TEXT,posted_at TEXT,
 UNIQUE(branch_id,request_key))""",
"""CREATE TABLE ops_document_items(line_id INTEGER PRIMARY KEY AUTOINCREMENT,
 document_id INTEGER,tenant_id INTEGER,branch_id INTEGER,line_number INTEGER,
 product_id INTEGER,product_name_snapshot TEXT,unit_symbol_snapshot TEXT,quantity TEXT,
 UNIQUE(document_id,line_number))""",
"""CREATE TABLE inv_stock_movements(movement_id INTEGER PRIMARY KEY AUTOINCREMENT,
 document_id INTEGER,document_line_id INTEGER,tenant_id INTEGER,branch_id INTEGER,
 product_id INTEGER,movement_type TEXT,quantity_change TEXT,
 UNIQUE(document_line_id,branch_id,movement_type))""",
"""CREATE TABLE inv_stock_balances(tenant_id INTEGER,branch_id INTEGER,
 product_id INTEGER,on_hand_qty TEXT,balance_version INTEGER,
 PRIMARY KEY(branch_id,product_id))""",
]

class StockAdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.base = fixtures.Phase0SyncTests()
        self.base.setUp()
        self.engine, self.app = self.base.engine, self.base.app
        self.app.config.update(APP_ENV="staging", KALLAH_PHASE1_STOCK_ENABLED=True,
                               KALLAH_STOCK_ADJUSTMENT_POLICY=POLICY)
        with self.engine.begin() as db:
            for ddl in SCHEMA:
                db.execute(text(ddl))
            db.execute(text("UPDATE mst_units SET quantity_decimals=3"))
            db.execute(text("INSERT INTO inv_stock_balances VALUES(7,11,10,'0.000',0)"))

    def tearDown(self):
        self.base.tearDown()

    def op(self, **changes):
        return {"operation_id": str(uuid4()), "local_sequence": 1, "product_id": 10,
                "quantity_change": "0.125", "reason": "Count correction",
                "expected_balance_version": 0, **changes}

    def post(self, op, actor=None):
        with self.app.app_context():
            return stock.post_adjustment(actor or ACTOR, op)

    def code(self, code, fn):
        with self.assertRaises(ApiError) as result:
            fn()
        self.assertEqual(result.exception.code, code)

    def test_exact_quantity_and_unit_precision(self):
        self.assertEqual(stock.quantity("99999999999.999"), stock.MAX_MILLI)
        self.assertEqual(stock.quantity("-0.001"), -1)
        self.assertEqual(stock.decimal_text(-1), "-0.001")
        for value in (1.2, True, "1e2", "0.0001", "100000000000", " 1", "NaN"):
            self.code("INVALID_QUANTITY", lambda v=value: stock.quantity(v))
        self.code("INVALID_QUANTITY", lambda: stock.quantity("0.001", 0))

    def test_post_and_duplicate_are_one_document_movement_and_receipt(self):
        op = self.op()
        first, replay = self.post(op), self.post(op)
        self.assertEqual(first["document_id"], replay["document_id"])
        self.assertEqual(first["change_seq"], replay["change_seq"])
        self.assertTrue(replay["replayed"])
        with self.app.app_context():
            result = stock.read_stock(ACTOR, 10)
        self.assertEqual(result["on_hand_qty"], "0.125")
        self.assertEqual(result["balance_version"], 1)
        with self.engine.connect() as db:
            for table in ("ops_documents", "ops_document_items", "inv_stock_movements", "ops_sync_operations"):
                self.assertEqual(db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar(), 1)
        self.code("OPERATION_CONFLICT", lambda: self.post({**op, "reason": "Changed"}))

    def test_stale_negative_unmapped_and_reconciliation_fail_closed(self):
        self.code("NEGATIVE_STOCK_BLOCKED", lambda: self.post(self.op(quantity_change="-1")))
        self.post(self.op())
        self.code("STOCK_VERSION_CONFLICT", lambda: self.post(self.op(local_sequence=2)))
        self.code("PRODUCT_UNAVAILABLE", lambda: self.post(self.op(product_id=30)))
        with self.engine.begin() as db:
            db.execute(text("UPDATE inv_stock_balances SET on_hand_qty='9.000'"))
        self.code("STOCK_RECONCILIATION_REQUIRED", lambda: self.post(self.op(local_sequence=2)))

    def test_scope_role_policy_and_production_gates(self):
        for role in ("employee", "senior_employee", "manager"):
            with self.subTest(role=role):
                self.code("NOT_ALLOWED", lambda r=role: self.post(self.op(), {**ACTOR, "role_code": r}))
        self.code("PRODUCT_UNAVAILABLE", lambda: self.post(self.op(), {**ACTOR, "tenant_id": 8, "branch_id": 12}))
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_plans VALUES(3,'silver')"))
            db.execute(text("INSERT INTO org_licenses VALUES(3,7,11,3,'active')"))
            db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id) VALUES(22,7,11,3)"))
        self.code("STOCK_NOT_ALLOWED", lambda: self.post(self.op(), {**ACTOR, "device_id": 22}))
        with self.app.app_context():
            from app.modules.sync import service
            self.assertEqual(service.bootstrap({**ACTOR, "device_id": 22})["plan"], "silver")
        self.app.config["KALLAH_STOCK_ADJUSTMENT_POLICY"] = None
        self.code("STOCK_POLICY_REQUIRED", lambda: self.post(self.op()))
        self.app.config["APP_ENV"] = "production"
        self.app.config["KALLAH_STOCK_ADJUSTMENT_POLICY"] = POLICY
        self.code("STOCK_DISABLED", lambda: self.post(self.op()))

    def test_second_device_pulls_posted_stock_and_applies_staging_plan_gate(self):
        from app.modules.sync import service
        operation = self.op()
        receipt = self.post(operation)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id) VALUES(22,7,11,1)"))
        with self.app.app_context():
            page = service.pull({**ACTOR, "device_id": 22})
            self.assertEqual(page["next_cursor"], receipt["change_seq"])
            self.assertEqual(page["changes"][0]["entity_type"], "stock_balance")
            self.assertEqual(page["changes"][0]["origin_operation_id"], operation["operation_id"])
            self.assertEqual(service.pull(ACTOR, cursor=page["next_cursor"])["changes"], [])
            self.app.config["KALLAH_PHASE1_STOCK_ENABLED"] = False
            self.code("STOCK_DISABLED", lambda: service.pull(ACTOR))
            self.app.config["KALLAH_PHASE1_STOCK_ENABLED"] = True
            with self.engine.begin() as db:
                db.execute(text("INSERT INTO org_plans VALUES(3,'silver')"))
                db.execute(text("INSERT INTO org_licenses VALUES(3,7,11,3,'active')"))
                db.execute(text("UPDATE org_devices SET license_id=3 WHERE device_id=22"))
            self.code("STOCK_NOT_ALLOWED", lambda: service.pull({**ACTOR, "device_id":22}))

    def test_pull_rejects_internal_and_empty_history_gaps(self):
        from app.modules.sync import service
        self.post(self.op())
        self.post(self.op(local_sequence=2, expected_balance_version=1))
        self.post(self.op(local_sequence=3, expected_balance_version=2))
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM ops_sync_changes WHERE change_seq=2"))
        with self.app.app_context():
            self.code("REBOOTSTRAP_REQUIRED", lambda: service.pull(ACTOR))
        with self.engine.begin() as db:
            db.execute(text("DELETE FROM ops_sync_changes"))
        with self.app.app_context():
            self.code("REBOOTSTRAP_REQUIRED", lambda: service.pull(ACTOR))

    def test_exact_depletion_to_zero_and_negative_rejection_preserve_ledger(self):
        self.post(self.op())
        self.post(self.op(local_sequence=2, expected_balance_version=1, quantity_change="-0.125"))
        self.code("NEGATIVE_STOCK_BLOCKED", lambda: self.post(self.op(
            local_sequence=3, expected_balance_version=2, quantity_change="-0.001")))
        with self.app.app_context():
            result = stock.read_stock(ACTOR, 10)
        self.assertEqual((result["on_hand_qty"], result["balance_version"]), ("0.000", 2))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM inv_stock_movements")).scalar(), 2)
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 2)

    def test_device_operation_and_sequence_collisions_never_post_again(self):
        operation = self.op()
        self.post(operation)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id) VALUES(22,7,11,1)"))
        self.code("OPERATION_CONFLICT", lambda: self.post(operation, {**ACTOR, "device_id": 22}))
        self.code("SEQUENCE_CONFLICT", lambda: self.post(self.op(expected_balance_version=1)))
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_documents")).scalar(), 1)
            self.assertEqual(db.execute(text("SELECT sync_revision FROM org_tenants WHERE branch_id=11")).scalar(), 1)

    def test_unapproved_pin_grant_and_actor_fields_cannot_authorize_or_mutate(self):
        # Future employee grant design is not accepted by the owner-only endpoint.
        for extra in ({"local_pin": "000000"}, {"offline_grant": "authz1.fixture.invalid"},
                      {"actor_user_id": 99}, {"role_code": "owner"},
                      {"grant_expires_at": 9999999999}):
            with self.subTest(field=next(iter(extra))):
                self.code("INVALID_OPERATION", lambda e=extra: self.post(self.op(**e)))
        with self.engine.connect() as db:
            for table in ("ops_documents", "ops_document_items", "inv_stock_movements",
                          "ops_sync_operations", "ops_sync_changes"):
                self.assertEqual(db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT balance_version FROM inv_stock_balances")).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT sync_revision FROM org_tenants WHERE branch_id=11")).scalar(), 0)

    def test_failure_before_receipt_rolls_back_document_ledger_balance_and_cursor(self):
        def fault(conn, clause, multiparams, params, execution_options):
            if str(clause).lstrip().startswith("INSERT INTO ops_sync_operations"):
                raise RuntimeError("Synthetic receipt write failure")
        event.listen(self.engine, "before_execute", fault)
        try:
            with self.assertRaises(RuntimeError):
                self.post(self.op())
        finally:
            event.remove(self.engine, "before_execute", fault)
        with self.engine.connect() as db:
            for table in ("ops_documents", "ops_document_items", "inv_stock_movements", "ops_sync_operations", "ops_sync_changes"):
                self.assertEqual(db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT balance_version FROM inv_stock_balances")).scalar(), 0)
            self.assertEqual(db.execute(text("SELECT sync_revision FROM org_tenants WHERE branch_id=11")).scalar(), 0)
