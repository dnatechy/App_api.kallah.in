"""Unit tests for v1 final DEV features:
- Feedback R2 upload-url + complete + metadata archival + audit
- Overall bill discount on new sales and post-sale discount edits via v2 sync
- Customer-specific product price sync visibility on customers page
"""
import copy
import hashlib
import json
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import text

from app.modules.sync.service import V2_PAGE_DOMAINS
import test_operational_sync as ops_sync


class V1FinalFeaturesTests(unittest.TestCase):
    def test_customers_page_domains_include_sales_document(self):
        self.assertIn("sales_document", V2_PAGE_DOMAINS["customers"])

    def test_feedback_upload_url_and_complete_with_mock_r2(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        fake_r2 = MagicMock()
        fake_r2.generate_presigned_url.return_value = "https://r2.example.test/presigned-put"
        fake_r2.head_object.return_value = {"ContentLength": 2048}

        sha = hashlib.sha256(b"fake-mp4-bytes").hexdigest()
        with (
            patch("app.modules.feedback.service.get_r2_client", return_value=fake_r2),
            patch("app.modules.feedback.service.bucket_name", return_value="kallah-dev"),
            patch("app.modules.feedback.service.get_engine", return_value=base.engine),
        ):
            # Duration > 65s must be rejected.
            bad_dur = base.client.post(
                "/api/v1/feedback/upload-url",
                headers=base.headers_a,
                json={"extension": "mp4", "size_bytes": 2048, "sha256": sha, "duration_ms": 90000},
            )
            self.assertEqual(bad_dur.status_code, 400, bad_dur.json)

            # Valid 15fps <=60s ticket.
            res = base.client.post(
                "/api/v1/feedback/upload-url",
                headers=base.headers_a,
                json={"extension": "mp4", "size_bytes": 2048, "sha256": sha, "duration_ms": 18000},
            )
            self.assertEqual(res.status_code, 200, res.json)
            data = res.json["data"]
            self.assertEqual(data["bucket"], "kallah-dev")
            self.assertEqual(data["upload_url"], "https://r2.example.test/presigned-put")
            self.assertIn("/support-feedback/", data["object_key"])
            self.assertTrue(data["object_key"].endswith(".mp4"))
            self.assertTrue(data["metadata_key"].endswith(".json"))

            # Cross-scope key tamper must fail with 403.
            tampered = base.client.post(
                "/api/v1/feedback/complete",
                headers=base.headers_a,
                json={
                    "report_id": data["report_id"],
                    "object_key": "tenants/OTHER-B99/support-feedback/2026-12/bad.mp4",
                    "metadata_key": data["metadata_key"],
                    "sha256": sha,
                },
            )
            self.assertEqual(tampered.status_code, 403, tampered.json)

            # Valid completion writes sidecar metadata JSON and audit row.
            done = base.client.post(
                "/api/v1/feedback/complete",
                headers=base.headers_a,
                json={
                    "report_id": data["report_id"],
                    "object_key": data["object_key"],
                    "metadata_key": data["metadata_key"],
                    "sha256": sha,
                    "duration_ms": 18000,
                    "fps": 15,
                    "screen": "sales",
                    "app_version": "1.3.9",
                    "platform": "android",
                },
            )
            self.assertEqual(done.status_code, 200, done.json)
            self.assertTrue(done.json["data"]["reported"])
            fake_r2.put_object.assert_called_once()
            put_kwargs = fake_r2.put_object.call_args.kwargs
            self.assertEqual(put_kwargs["Key"], data["metadata_key"])
            meta = json.loads(put_kwargs["Body"].decode("utf-8"))
            self.assertEqual(meta["screen"], "sales")
            self.assertEqual(meta["fps"], 15)

            with base.engine.connect() as db:
                audit_cnt = db.execute(
                    text("SELECT COUNT(*) FROM ops_revision_audit WHERE aggregate_kind='feedback_report'")
                ).scalar_one()
                self.assertEqual(audit_cnt, 1)

    def test_overall_bill_discount_on_new_sale_and_post_sale_edit(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        # 1. New sale with subtotal 2500 paise (Rs 25), overall bill discount 500 paise (Rs 5), total 2000 (Rs 20).
        rows = base.bill(uid="sale-disc-1", product="104", paid=2500)
        rows[0]["row"]["discount_paise"] = 500
        rows[0]["row"]["total_paise"] = 2000
        rows[2]["row"]["amount_paise"] = 2000
        base.applied(base.send(rows, uid="sale-disc-1", seq=1))

        with base.engine.connect() as db:
            doc = db.execute(
                text(
                    "SELECT subtotal_amount, item_discount_amount, bill_discount_amount, grand_total_amount "
                    "FROM ops_documents WHERE doc_number='sale-disc-1'"
                )
            ).mappings().one()
            self.assertEqual(str(doc["subtotal_amount"]), "25.00")
            self.assertEqual(str(doc["item_discount_amount"]), "0.00")
            self.assertEqual(str(doc["bill_discount_amount"]), "5.00")
            self.assertEqual(str(doc["grand_total_amount"]), "20.00")

        # 2. Edit overall bill discount on already-posted sale from Rs 5 -> Rs 7 (total Rs 18, payment Rs 18).
        edited = copy.deepcopy(rows)
        edited[0]["row"]["discount_paise"] = 700
        edited[0]["row"]["total_paise"] = 1800
        edited[2]["row"]["amount_paise"] = 1800
        base.applied(
            base.send(
                edited,
                uid="sale-disc-1",
                seq=2,
                base_rev=1,
                key="sales.billing.apply_bill_discount",
            )
        )

        with base.engine.connect() as db:
            doc2 = db.execute(
                text(
                    "SELECT bill_discount_amount, grand_total_amount "
                    "FROM ops_documents WHERE doc_number='sale-disc-1'"
                )
            ).mappings().one()
            self.assertEqual(str(doc2["bill_discount_amount"]), "7.00")
            self.assertEqual(str(doc2["grand_total_amount"]), "18.00")
            pay_amt = db.execute(text("SELECT amount FROM fin_payments")).scalar_one()
            self.assertEqual(str(pay_amt), "18.00")

    def test_cash_sale_with_open_drawer_system_user_uid_syncs(self):
        """Regression for Moto BA0004/BA0005: open drawer with system:user:<tid>:<uid>."""
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        drawer_uid = "sess-sys-uid-1"
        drawer_row = base.entry(
            "fin_cash_sessions",
            drawer_uid,
            dict(
                drawer_code="SA0001",
                opened_by_user_uid="system:user:7:31",
                closed_by_user_uid=None,
                opening_paise=200000,
                closing_paise=None,
                status="OPEN",
                opened_at_ms=1700000000000,
                closed_at_ms=None,
            ),
        )
        # 1. Open register with system:user:<tid>:<uid>.
        base.applied(
            base.send(
                [drawer_row],
                kind="cash_register",
                uid=drawer_uid,
                seq=1,
                key="cash.register.open_register",
            )
        )
        # 2. Post a CASH sale referencing that open register (exactly as POS does).
        rows = base.bill(uid="sale-cash-open-drawer", product="104", paid=4000)
        rows[0]["row"]["sub_total_paise"] = 4000
        rows[0]["row"]["total_paise"] = 4000
        rows[1]["row"]["unit_price_paise"] = 4000
        rows[1]["row"]["line_total_paise"] = 4000
        rows[2]["row"]["method"] = "CASH"
        rows[2]["row"]["amount_paise"] = 4000
        rows[2]["row"]["cash_session_uid"] = drawer_uid
        rows.insert(0, copy.deepcopy(drawer_row))
        res = base.send(rows, uid="sale-cash-open-drawer", seq=2)
        base.applied(res)
        with base.engine.connect() as db:
            doc = db.execute(
                text("SELECT doc_status, grand_total_amount FROM ops_documents WHERE doc_number='sale-cash-open-drawer'")
            ).mappings().one()
            self.assertEqual(doc["doc_status"], "posted")
            self.assertEqual(str(doc["grand_total_amount"]), "40.00")

    def test_batch_partial_receipts_isolates_failing_command_without_blocking_siblings(self):
        """OneDrive-style per-command isolation: command #1 409 HOLD must not block command #2."""
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        # Command 1: malformed totals -> 409 HOLD
        bad_rows = base.bill(uid="sale-bad-1", product="104", paid=2500)
        bad_rows[0]["row"]["total_paise"] = 9999
        body1 = json.dumps({"canonical_graph": {"version": 1, "rows": bad_rows}}, sort_keys=True, separators=(",", ":"))
        hash1 = hashlib.sha256(body1.encode("utf-8")).hexdigest()

        # Command 2: completely valid independent bill
        good_rows = base.bill(uid="sale-good-2", product="104", paid=2500)
        body2 = json.dumps({"canonical_graph": {"version": 1, "rows": good_rows}}, sort_keys=True, separators=(",", ":"))
        hash2 = hashlib.sha256(body2.encode("utf-8")).hexdigest()

        res = base.client.post(
            "/api/v1/sync/v2/commands",
            headers=base.headers_a,
            json={
                **base.scope,
                "partial_receipts": True,
                "commands": [
                    {
                        "operation_uid": "op-bad-1",
                        "installation_sequence": 1,
                        "aggregate_kind": "sales_document",
                        "aggregate_uid": "sale-bad-1",
                        "base_revision": 0,
                        "actor_uid": "31",
                        "function_key": "sales.billing.post_bill",
                        "policy_revision": "pol-1",
                        "command_body": body1,
                        "request_hash": hash1,
                    },
                    {
                        "operation_uid": "op-good-2",
                        "installation_sequence": 2,
                        "aggregate_kind": "sales_document",
                        "aggregate_uid": "sale-good-2",
                        "base_revision": 0,
                        "actor_uid": "31",
                        "function_key": "sales.billing.post_bill",
                        "policy_revision": "pol-1",
                        "command_body": body2,
                        "request_hash": hash2,
                    },
                ],
            },
        )
        self.assertEqual(res.status_code, 200, res.json)
        receipts = res.json["data"]["receipts"]
        self.assertEqual(len(receipts), 2)
        self.assertEqual(receipts[0]["operation_uid"], "op-bad-1")
        self.assertEqual(receipts[0]["status"], "HOLD")
        self.assertEqual(receipts[0]["http_status"], 409)
        self.assertIn("reconcile", receipts[0]["error_message"])
        self.assertEqual(receipts[1]["operation_uid"], "op-good-2")
        self.assertEqual(receipts[1]["status"], "APPLIED")
        self.assertEqual(receipts[1]["server_revision"], 1)

    def test_void_posted_bill_syncs_cleanly(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        rows = base.bill(uid="sale-void-1", product="104", paid=2500)
        base.applied(base.send(rows, uid="sale-void-1", seq=1))

        voided = copy.deepcopy(rows)
        voided[0]["row"]["status"] = "VOID"
        voided[2]["row"]["payment_status"] = "CANCELLED"
        body = json.dumps(
            {"action": "void_bill", "canonical_graph": {"version": 1, "rows": voided}},
            sort_keys=True,
            separators=(",", ":"),
        )
        req_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        res = base.client.post(
            "/api/v1/sync/v2/commands",
            headers=base.headers_a,
            json={
                **base.scope,
                "commands": [
                    {
                        "operation_uid": "op-void-1",
                        "installation_sequence": 2,
                        "aggregate_kind": "sales_document",
                        "aggregate_uid": "sale-void-1",
                        "base_revision": 1,
                        "actor_uid": "31",
                        "function_key": "sales.billing.post_bill",
                        "policy_revision": "pol-1",
                        "command_body": body,
                        "request_hash": req_hash,
                    }
                ],
            },
        )
        base.applied(res)
        with base.engine.connect() as db:
            doc_status = db.execute(
                text("SELECT doc_status FROM ops_documents WHERE doc_number='sale-void-1'")
            ).scalar_one()
            pay_status = db.execute(text("SELECT payment_status FROM fin_payments")).scalar_one()
            self.assertEqual(doc_status, "cancelled")
            self.assertEqual(pay_status, "void")

    def test_sales_graph_respects_allow_negative_stock_branch_policy(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        with base.engine.begin() as db:
            db.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS ops_branch_settings ("
                    "tenant_id INT, branch_id INT, record_uid TEXT, setting_code TEXT, "
                    "owner_scope TEXT, config_version INT, value_json TEXT, "
                    "record_version INT, modified_at_ms BIGINT, deleted_at_ms BIGINT)"
                )
            )
            db.execute(
                text(
                    "UPDATE inv_stock_balances SET on_hand_qty='0.000' "
                    "WHERE tenant_id=7 AND branch_id=11 AND product_id=103"
                )
            )
            db.execute(
                text(
                    "INSERT INTO ops_branch_settings "
                    "(tenant_id, branch_id, record_uid, setting_code, owner_scope, config_version, value_json, record_version, modified_at_ms) "
                    "VALUES (7, 11, 'bset:11:inventory.stock_policy', 'inventory.stock_policy', 'BRANCH', 1, :vjson, 1, 1700000000000)"
                ),
                {"vjson": json.dumps({"allow_negative_stock": True})},
            )
        rows = base.bill(uid="sale-neg-stock", product="103", paid=2500)
        base.applied(base.send(rows, uid="sale-neg-stock", seq=1))
        with base.engine.connect() as db:
            qty = db.execute(
                text("SELECT on_hand_qty FROM inv_stock_balances WHERE product_id=103")
            ).scalar_one()
            self.assertEqual(str(qty), "-1.000")

    def test_multi_device_concurrent_customer_price_override_resolves_lww(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        price_uid = "cprice:" + hashlib.sha256(
            json.dumps(["7", "11", "host:customer:105", "host:item:104"], separators=(",", ":")).encode()
        ).hexdigest()

        # Device A overrides price to Rs 22 at record_version=1 (sale-a).
        rows_a = base.bill(uid="sale-lww-a", product="104", paid=2500, customer="host:customer:105")
        rows_a[0]["row"]["sub_total_paise"] = 2200
        rows_a[0]["row"]["total_paise"] = 2200
        rows_a[1]["row"]["unit_price_paise"] = 2200
        rows_a[1]["row"]["line_total_paise"] = 2200
        rows_a[1]["row"]["customer_price_override"] = 1
        rows_a[1]["row"]["customer_price_version"] = 0
        rows_a[2]["row"]["amount_paise"] = 2200
        rows_a.append(
            base.entry(
                "mst_customer_item_prices",
                price_uid,
                dict(
                    party_uid="host:customer:105",
                    item_uid="host:item:104",
                    unit_price_paise=2200,
                    source_sale_uid="sale-lww-a",
                    actor_uid="31",
                    record_version=1,
                    modified_at_ms=1700000000000,
                    deleted_at_ms=None,
                ),
            )
        )
        base.applied(base.send(rows_a, uid="sale-lww-a", seq=1))

        # Device B offline overrides same customer+item to Rs 21 ALSO at record_version=1 (later timestamp).
        rows_b = base.bill(uid="sale-lww-b", product="104", paid=2500, customer="host:customer:105")
        rows_b[0]["row"]["sub_total_paise"] = 2100
        rows_b[0]["row"]["total_paise"] = 2100
        rows_b[1]["row"]["unit_price_paise"] = 2100
        rows_b[1]["row"]["line_total_paise"] = 2100
        rows_b[1]["row"]["customer_price_override"] = 1
        rows_b[1]["row"]["customer_price_version"] = 0
        rows_b[2]["row"]["amount_paise"] = 2100
        rows_b.append(
            base.entry(
                "mst_customer_item_prices",
                price_uid,
                dict(
                    party_uid="host:customer:105",
                    item_uid="host:item:104",
                    unit_price_paise=2100,
                    source_sale_uid="sale-lww-b",
                    actor_uid="31",
                    record_version=1,
                    modified_at_ms=1700000005000,
                    deleted_at_ms=None,
                ),
            )
        )
        base.applied(base.send(rows_b, uid="sale-lww-b", seq=2))
        with base.engine.connect() as db:
            row = db.execute(
                text("SELECT unit_price_paise, record_version FROM mst_customer_item_prices WHERE record_uid=:u"),
                {"u": price_uid},
            ).mappings().one()
            self.assertEqual(int(row["unit_price_paise"]), 2100)
            self.assertEqual(int(row["record_version"]), 2)

    def test_conflict_receipt_returns_reason_and_force_overwrite_resolves_branch_setting(self):
        base = ops_sync.FinancialSyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)

        with base.engine.begin() as db:
            db.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS ops_branch_settings ("
                    "tenant_id INT, branch_id INT, record_uid TEXT, setting_code TEXT, "
                    "owner_scope TEXT, config_version INT, value_json TEXT, "
                    "record_version INT, modified_at_ms BIGINT, deleted_at_ms BIGINT)"
                )
            )
            db.execute(
                text(
                    "INSERT INTO ops_branch_settings "
                    "(tenant_id, branch_id, record_uid, setting_code, owner_scope, config_version, value_json, record_version, modified_at_ms) "
                    "VALUES (7, 11, 'bset:11:admin.business.receipt_template', 'admin.business.receipt_template', 'BRANCH', 1, '{\"header\":\"Old\"}', 1, 1700000000000)"
                )
            )
        # 1. Stale base_revision=0 returns CONFLICT with clear error_message
        body_stale = json.dumps(
            {
                "action": "upsert",
                "setting_code": "admin.business.receipt_template",
                "value": {"header": "New Moto Header"},
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        res1 = base.client.post(
            "/api/v1/sync/v2/commands",
            headers=base.headers_a,
            json={
                **base.scope,
                "commands": [
                    {
                        "operation_uid": "op-bset-stale-1",
                        "installation_sequence": 1,
                        "aggregate_kind": "branch_settings",
                        "aggregate_uid": "system:branch:11:admin.business.receipt_template",
                        "base_revision": 0,
                        "actor_uid": "31",
                        "function_key": "inventory.products.create_product",
                        "policy_revision": "pol-1",
                        "command_body": body_stale,
                        "request_hash": hashlib.sha256(body_stale.encode()).hexdigest(),
                    }
                ],
            },
        )
        self.assertEqual(res1.status_code, 200, res1.json)
        rec1 = res1.json["data"]["receipts"][0]
        self.assertEqual(rec1["status"], "CONFLICT")
        self.assertIn("Another device", rec1.get("error_message", ""))

        # 2. User taps Force Sync Mine (force_overwrite=True) -> cleanly applies & bumps version!
        body_force = json.dumps(
            {
                "action": "upsert",
                "setting_code": "admin.business.receipt_template",
                "value": {"header": "New Moto Header"},
                "force_overwrite": True,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        res2 = base.client.post(
            "/api/v1/sync/v2/commands",
            headers=base.headers_a,
            json={
                **base.scope,
                "commands": [
                    {
                        "operation_uid": "op-bset-force-2",
                        "installation_sequence": 2,
                        "aggregate_kind": "branch_settings",
                        "aggregate_uid": "system:branch:11:admin.business.receipt_template",
                        "base_revision": 0,
                        "actor_uid": "31",
                        "function_key": "inventory.products.create_product",
                        "policy_revision": "pol-1",
                        "command_body": body_force,
                        "request_hash": hashlib.sha256(body_force.encode()).hexdigest(),
                    }
                ],
            },
        )
        base.applied(res2)
        with base.engine.connect() as db:
            val = db.execute(
                text("SELECT value_json, config_version FROM ops_branch_settings WHERE setting_code='admin.business.receipt_template'")
            ).mappings().one()
            self.assertIn("New Moto Header", val["value_json"])
            self.assertEqual(int(val["config_version"]), 2)
            # Forced overwrite must record base_revision = new_rev - 1 in ops_replica_log
            # so peer devices never hit missing_predecessor when pulling /v2/changes.
            log_row = db.execute(
                text("SELECT base_revision, result_revision FROM ops_replica_log WHERE record_uid='op-bset-force-2'")
            ).mappings().one()
            self.assertEqual(int(log_row["base_revision"]), 1)
            self.assertEqual(int(log_row["result_revision"]), 2)

    def test_branch_settings_snapshot_canonical_uid_and_regional_alias_force_overwrite(self):
        from app.modules.sync import service as sync_service

        base = ops_sync.InventorySyncV2Tests()
        base.setUp()
        self.addCleanup(base.tearDown)
        scope = base._regional_setup()

        # 1. ops_branch_settings created with a legacy UUID record_uid must still
        #    snapshot with canonical bset:<bid>:<code> aggregate_uid so POS never starts at v0.
        with base.engine.begin() as db:
            db.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS ops_branch_settings ("
                    "tenant_id INT, branch_id INT, record_uid TEXT, setting_code TEXT, "
                    "owner_scope TEXT, config_version INT, value_json TEXT, "
                    "record_version INT, modified_at_ms BIGINT, deleted_at_ms BIGINT)"
                )
            )
            db.execute(
                text(
                    "INSERT INTO ops_branch_settings "
                    "(tenant_id, branch_id, record_uid, setting_code, owner_scope, config_version, value_json, record_version, modified_at_ms) "
                    "VALUES (7, 11, 'legacy-uuid-receipt-1', 'admin.business.receipt_template', 'BRANCH', 3, '{\"header\":\"KPS\"}', 3, 1700000000000)"
                )
            )
        snap = base.client.get(
            "/api/v1/sync/v2/snapshot",
            query_string={
                **scope,
                "stream": "general",
                "filter_version": 1,
            },
            headers=base.headers_a,
        )
        self.assertEqual(snap.status_code, 200, snap.json)
        bset_items = [
            it for it in snap.json["data"]["items"]
            if it["aggregate_kind"] == "branch_settings"
            and it["aggregate"]["setting_code"] == "admin.business.receipt_template"
        ]
        self.assertEqual(len(bset_items), 1)
        self.assertEqual(bset_items[0]["aggregate_uid"], "bset:11:admin.business.receipt_template")
        self.assertEqual(bset_items[0]["revision"], 3)

        # 2. Regional name alias duplicate returns CONFLICT normally,
        #    but succeeds cleanly when force_overwrite=True.
        fields = base._regional_fields()
        local = {"tid": 7, "bid": 11, "uid": 31}
        with base.engine.begin() as db:
            st1, rev1, _, _ = sync_service._v2_apply_regional_name(
                db, local, "rn-canonical-1", {"action": "upsert", "fields": fields}, 0, 1000
            )
            self.assertEqual((st1, rev1), ("APPLIED", 1))
            # Normal alias push without force_overwrite stays CONFLICT.
            st2, _, _, _ = sync_service._v2_apply_regional_name(
                db, local, "rn-alias-2", {"action": "upsert", "fields": fields}, 0, 2000
            )
            self.assertEqual(st2, "CONFLICT")
            # Force overwrite on alias cleanly updates canonical row to v2!
            updated_fields = {**fields, "regional_name": "பாதாம் பால்"}
            st3, rev3, agg3, _ = sync_service._v2_apply_regional_name(
                db,
                local,
                "rn-alias-2",
                {"action": "upsert", "fields": updated_fields, "force_overwrite": True},
                0,
                3000,
            )
            self.assertEqual((st3, rev3), ("APPLIED", 2))
            self.assertEqual(agg3["_canonical_aggregate_uid"], "rn-canonical-1")
            self.assertEqual(agg3["regional_name"], "பாதாம் பால்")


class RemoteSqliteRepairTests(unittest.TestCase):
    def test_validate_sqlite_repair_sql_safety_and_params(self):
        from app.core.errors import ApiError
        from app.modules.devices import service as device_service

        valid = device_service._validate_sqlite_repair_params({
            "statements": [
                {"sql": "UPDATE sal_bills SET sync_status = ? WHERE bill_uid = ?;", "args": ["SYNCED", "b-1"]},
                "SELECT bill_uid, sync_status FROM sal_bills WHERE note = 'A;B'",
            ],
            "trigger_sync": True,
            "reset_checkpoints": True,
            "reason": "Fix stuck bill sync state",
        })
        self.assertEqual(len(valid["statements"]), 2)
        self.assertEqual(valid["statements"][0]["sql"], "UPDATE sal_bills SET sync_status = ? WHERE bill_uid = ?")
        self.assertTrue(valid["reset_checkpoints"])

        for bad_sql in [
            "DROP TABLE sal_bills",
            "PRAGMA key = 'abc'",
            "ATTACH DATABASE '/tmp/x.db' AS x",
            "SELECT 1; DELETE FROM sal_bills",
            "UPDATE sal_bills SET status='PAID' -- comment",
            "DELETE FROM sal_bills /* comment */",
            "ALTER TABLE sal_bills ADD COLUMN x INT",
            "CREATE TABLE evil (id INT)",
        ]:
            with self.assertRaises(ApiError):
                device_service._validate_sqlite_repair_sql(bad_sql)

    def test_admin_queue_targeted_device_claim_and_result(self):
        import os
        from unittest.mock import patch
        from sqlalchemy import create_engine, text
        from app.modules.devices import service as device_service
        from app.core.device_crypto import verify_signed_envelope

        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as db:
            db.execute(text("""
                CREATE TABLE org_devices (
                    tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL,
                    device_id INTEGER PRIMARY KEY,
                    installation_instance_id TEXT,
                    status TEXT NOT NULL,
                    revoked_at TEXT,
                    activation_claimed_at TEXT
                )
            """))
            db.execute(text("""
                CREATE TABLE ops_device_commands (
                    tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL,
                    device_id INTEGER NOT NULL,
                    installation_uid TEXT NOT NULL,
                    request_uid TEXT NOT NULL,
                    command_uid TEXT NOT NULL,
                    requester_user_id INTEGER NOT NULL,
                    query_id TEXT NOT NULL,
                    query_version INTEGER NOT NULL,
                    purpose TEXT NOT NULL,
                    permission TEXT NOT NULL,
                    policy_revision TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    signed_envelope TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    reason TEXT,
                    result_json TEXT,
                    created_ms INTEGER NOT NULL,
                    expires_ms INTEGER NOT NULL,
                    claimed_ms INTEGER,
                    completed_ms INTEGER,
                    modified_at_ms INTEGER NOT NULL
                )
            """))
            db.execute(text("""
                INSERT INTO org_devices VALUES
                (7, 11, 41, 'inst-target-41', 'active', NULL, '2026-12-01T00:00:00Z'),
                (7, 11, 42, 'inst-other-42', 'active', NULL, '2026-12-01T00:00:00Z')
            """))

        test_priv_hex = "11" * 32
        with patch.dict(os.environ, {"KALLAH_LEASE_PRIVATE_KEY_HEX": test_priv_hex}), \
                patch.object(device_service, "get_engine", return_value=engine):
            with engine.begin() as db:
                queued = device_service.admin_create_device_sqlite_repair(
                    db,
                    {"installation_id": "adm-1"},
                    41,
                    {
                        "statements": [
                            {"sql": "DELETE FROM syn_replica_commands WHERE record_uid = ?", "args": ["op-stuck"]},
                        ],
                        "reset_checkpoints": True,
                        "reason": "Clear stuck outbox row",
                    },
                )
            self.assertEqual(queued["status"], "PENDING")
            self.assertEqual(queued["device_id"], 41)
            self.assertEqual(queued["installation_uid"], "inst-target-41")

            # Other device (42) must NOT receive device 41's repair command.
            with patch("app.core.business_access.load_business_policy",
                       return_value=({"tid": 7, "bid": 11, "did": 42, "uid": 1}, {}, {})):
                other_claim = device_service.claim_device_commands(
                    {}, {"installation_uid": "inst-other-42", "limit": "1"}
                )
            self.assertEqual(other_claim["commands"], [])

            # Targeted device (41) receives and verifies the signed cmd1. envelope.
            with patch("app.core.business_access.load_business_policy",
                       return_value=({"tid": 7, "bid": 11, "did": 41, "uid": 1}, {}, {})):
                with patch.object(device_service, "_command_time_ms", return_value=queued["created_ms"] + 3000):
                    target_claim = device_service.claim_device_commands(
                        {}, {"installation_uid": "inst-target-41", "limit": "1"}
                    )
            self.assertEqual(len(target_claim["commands"]), 1)
            envelope = target_claim["commands"][0]["signed_envelope"]
            decoded = verify_signed_envelope(envelope, "cmd1")
            self.assertEqual(decoded["query_id"], "device.sqlite_repair")
            self.assertEqual(decoded["device_uid"], "41")
            self.assertEqual(decoded["installation_uid"], "inst-target-41")

            # Device submits execution result; admin reads status & result.
            with patch("app.core.business_access.load_business_policy",
                       return_value=({"tid": 7, "bid": 11, "did": 41, "uid": 1}, {}, {})):
                receipt = device_service.submit_device_command_result(
                    {},
                    queued["command_uid"],
                    {
                        "request_uid": queued["request_uid"],
                        "command_uid": queued["command_uid"],
                        "installation_uid": "inst-target-41",
                        "tenant_uid": "7",
                        "branch_uid": "11",
                        "device_uid": "41",
                        "status": "COMPLETED",
                        "query_id": "device.sqlite_repair",
                        "query_version": 1,
                        "executed_ms": queued["created_ms"] + 50,
                        "fields": ["index", "kind", "ok", "affected_rows"],
                        "row_count": 1,
                        "truncated": False,
                        "rows": [{"index": 0, "kind": "DELETE", "ok": True, "affected_rows": 1}],
                    },
                )
            self.assertTrue(receipt["accepted"])

            with engine.connect() as db:
                status = device_service.admin_get_device_command(db, queued["request_uid"])
                listed = device_service.admin_list_device_commands(db, 41)
            self.assertEqual(status["status"], "COMPLETED")
            self.assertEqual(status["result"]["rows"][0]["affected_rows"], 1)
            self.assertEqual(len(listed["commands"]), 1)

    def test_snapshot_relay_only_lifts_limit_for_authenticated_backup(self):
        from app.modules.devices.routes import blueprint
        from app.core.errors import register_error_handlers
        from flask import Flask
        app = Flask(__name__)
        app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
        register_error_handlers(app)
        app.register_blueprint(blueprint, url_prefix="/api/v1")
        client = app.test_client()
        path = "/api/v1/devices/commands/test-id/snapshot-backup"
        self.assertEqual(client.post(path).status_code, 401)
        headers = {"Authorization": "Bearer fixture", "X-Snapshot-Request": "test-id",
                   "X-Snapshot-Installation": "inst", "X-Snapshot-SHA256": "hash"}
        with patch("app.modules.auth.service.authenticate_access_token", return_value={}), \
                patch("app.modules.devices.service.relay_device_backup", return_value={"ok": True}) as send:
            self.assertEqual(client.post(path, headers=headers, json={}).status_code, 415)
            self.assertEqual(client.post(path, headers=headers, content_type="application/octet-stream",
                                         data=b"").status_code, 413)
            with patch("app.modules.devices.service.relay_backup_part", return_value={"next_offset": 1}) as stage:
                self.assertEqual(client.post(path, headers=headers, json={"offset": 0}).status_code, 200)
                stage.assert_called_once_with({}, "test-id", {"offset": 0})
            send.assert_not_called()
            blob = b"x" * (app.config["MAX_CONTENT_LENGTH"] + 1)
            self.assertEqual(client.post(path, headers=headers, content_type="application/octet-stream",
                                         data=blob).status_code, 200)
            send.assert_called_once_with({}, "test-id", {"request_uid": "test-id",
                                         "installation_uid": "inst", "sha256": "hash"}, blob)
            self.assertEqual(app.config["MAX_CONTENT_LENGTH"], 2 * 1024 * 1024)

    def test_admin_db_snapshot_queue_upload_urls_and_download_urls(self):
        import os
        from unittest.mock import MagicMock, patch
        from sqlalchemy import create_engine, text
        from app.modules.devices import service as device_service
        from app.core.device_crypto import verify_signed_envelope

        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as db:
            db.execute(text("""
                CREATE TABLE org_devices (
                    tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL,
                    device_id INTEGER PRIMARY KEY,
                    installation_instance_id TEXT,
                    status TEXT NOT NULL,
                    revoked_at TEXT,
                    activation_claimed_at TEXT
                )
            """))
            db.execute(text("""
                CREATE TABLE ops_device_commands (
                    tenant_id INTEGER NOT NULL,
                    branch_id INTEGER NOT NULL,
                    device_id INTEGER NOT NULL,
                    installation_uid TEXT NOT NULL,
                    request_uid TEXT NOT NULL,
                    command_uid TEXT NOT NULL,
                    requester_user_id INTEGER NOT NULL,
                    query_id TEXT NOT NULL,
                    query_version INTEGER NOT NULL,
                    purpose TEXT NOT NULL,
                    permission TEXT NOT NULL,
                    policy_revision TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    signed_envelope TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    reason TEXT,
                    result_json TEXT,
                    created_ms INTEGER NOT NULL,
                    expires_ms INTEGER NOT NULL,
                    claimed_ms INTEGER,
                    completed_ms INTEGER,
                    modified_at_ms INTEGER NOT NULL
                )
            """))
            db.execute(text("""
                INSERT INTO org_devices VALUES
                (7, 11, 41, 'inst-snap-41', 'active', NULL, '2026-12-01T00:00:00Z')
            """))

        mock_r2 = MagicMock()
        mock_r2.generate_presigned_url.side_effect = (
            lambda op, Params, ExpiresIn: f"https://r2.example/{op}/{Params['Bucket']}/{Params['Key']}"
        )
        test_priv_hex = "22" * 32
        with patch.dict(os.environ, {"KALLAH_LEASE_PRIVATE_KEY_HEX": test_priv_hex}), \
                patch.object(device_service, "get_engine", return_value=engine), \
                patch("app.integrations.r2.get_r2_client", return_value=mock_r2), \
                patch("app.integrations.r2.bucket_name", return_value="kallah-dev"), \
                patch("app.integrations.r2.mutable_object_key", side_effect=lambda k: k):
            with engine.begin() as db:
                queued = device_service.admin_create_device_db_snapshot(
                    db,
                    {"installation_id": "adm-1"},
                    41,
                    {"include_raw_db": True, "include_backup": True, "reason": "Inspect sync issue"},
                )
            self.assertEqual(queued["query_id"], "device.upload_db_snapshot")
            self.assertEqual(queued["status"], "PENDING")

            with patch("app.core.business_access.load_business_policy",
                       return_value=({"tid": 7, "bid": 11, "did": 41, "uid": 1}, {}, {})):
                args = {"installation_uid": "inst-snap-41", "limit": "1"}
                start = queued["created_ms"]
                for poll, locked in ((start - 27, start + 2), (start, start + 2999),
                                     (start + 3000, queued["expires_ms"])):
                    with patch.object(device_service, "_command_time_ms", side_effect=[poll, locked]):
                        self.assertEqual(device_service.claim_device_commands({}, args)["commands"], [])
                with patch.object(device_service, "_command_time_ms", return_value=start + 3000):
                    claimed = device_service.claim_device_commands({}, args)
                    self.assertEqual(len(claimed["commands"]), 1)
                    self.assertEqual(device_service.claim_device_commands({}, args)["commands"], [])
                decoded = verify_signed_envelope(claimed["commands"][0]["signed_envelope"], "cmd1")
                self.assertEqual(decoded["query_id"], "device.upload_db_snapshot")

                urls = device_service.create_device_snapshot_upload_urls(
                    {"tenant_code": "K46680", "branch_code": "B46"},
                    queued["command_uid"],
                    {
                        "request_uid": queued["request_uid"],
                        "installation_uid": "inst-snap-41",
                        "db_size_bytes": 4096,
                        "backup_size_bytes": 2048,
                    },
                )
                self.assertEqual(urls["bucket"], "kallah-dev")
                self.assertTrue(urls["db_r2_key"].endswith("device_41.db"))
                self.assertTrue(urls["backup_r2_key"].endswith("device_41.kallahbackup"))
                self.assertIn("put_object", urls["db_upload_url"])
                self.assertIn("put_object", urls["backup_upload_url"])

                from app.core.errors import ApiError
                blob = b"encrypted-fixture"
                meta = dict(request_uid=queued["request_uid"], installation_uid="inst-snap-41",
                            sha256=hashlib.sha256(blob).hexdigest())
                scope = {"tenant_code": "K46680", "branch_code": "B46"}
                for bad in (dict(installation_uid="different"), dict(sha256="wrong"),
                            dict(request_uid="other-request")):
                    with self.assertRaises(ApiError):
                        device_service.relay_device_backup(scope, queued["command_uid"], {**meta, **bad}, blob)
                mock_r2.put_object.assert_not_called()
                relayed = device_service.relay_device_backup(scope, queued["command_uid"], meta, blob)
                self.assertEqual(relayed["backup_r2_key"], urls["backup_r2_key"])
                mock_r2.put_object.assert_called_once_with(Bucket="kallah-dev", Key=urls["backup_r2_key"],
                                                         Body=blob, ContentType="application/octet-stream")

                import tempfile, base64
                from pathlib import Path
                with tempfile.TemporaryDirectory() as td, patch.object(Path, "home", return_value=Path(td)):
                    spool = Path(td) / ".kallah-private"
                    spool.mkdir()
                    n = urls["backup_part_bytes"]
                    payload = b"a" * (4 * n) + b"end"
                    def send_part(offset, **changes):
                        part = {**meta, "size_bytes": len(payload), "offset": offset,
                                "sha256": hashlib.sha256(payload).hexdigest(),
                                "data": base64.b64encode(payload[offset:offset+n]).decode(), **changes}
                        return device_service.relay_backup_part(scope, queued["command_uid"], part)
                    mock_r2.put_object.reset_mock()
                    for offset in (n, -1, 1, len(payload)):
                        with self.assertRaises(ApiError):
                            send_part(offset)
                    for bad in (dict(installation_uid="other"), dict(data="invalid"), dict(size_bytes=8388609)):
                        with self.assertRaises(ApiError):
                            send_part(0, **bad)
                    for offset in (0, 0, n, 2*n, 3*n):
                        self.assertEqual(send_part(offset)["next_offset"], offset+n)
                    with self.assertRaises(ApiError):
                        send_part(4*n, sha256="0"*64)
                    mock_r2.put_object.assert_not_called()
                    for offset in range(0, len(payload), n):
                        result = send_part(offset)
                    self.assertEqual(result["backup_r2_key"], urls["backup_r2_key"])
                    self.assertEqual(list(spool.iterdir()), [])
                    mock_r2.put_object.assert_called_once_with(Bucket="kallah-dev", Key=urls["backup_r2_key"],
                                                              Body=payload, ContentType="application/octet-stream")

                receipt = device_service.submit_device_command_result(
                    {},
                    queued["command_uid"],
                    {
                        "request_uid": queued["request_uid"],
                        "command_uid": queued["command_uid"],
                        "installation_uid": "inst-snap-41",
                        "tenant_uid": "7",
                        "branch_uid": "11",
                        "device_uid": "41",
                        "status": "COMPLETED",
                        "query_id": "device.upload_db_snapshot",
                        "query_version": 1,
                        "executed_ms": queued["created_ms"] + 100,
                        "fields": ["ok", "bucket", "db_r2_key", "backup_r2_key"],
                        "row_count": 1,
                        "truncated": False,
                        "rows": [{
                            "ok": True,
                            "bucket": "kallah-dev",
                            "folder_prefix": urls["folder_prefix"],
                            "db_r2_key": urls["db_r2_key"],
                            "db_size_bytes": 4096,
                            "backup_r2_key": urls["backup_r2_key"],
                            "backup_size_bytes": 2048,
                        }],
                    },
                )
                self.assertTrue(receipt["accepted"])
                with self.assertRaises(ApiError):
                    device_service.relay_device_backup(scope, queued["command_uid"], meta, blob)
                self.assertEqual(mock_r2.put_object.call_count, 1)

            with engine.connect() as db:
                detail = device_service.admin_get_device_command(db, queued["request_uid"])
            self.assertEqual(detail["status"], "COMPLETED")
            self.assertIn("snapshot", detail)
            self.assertIn("get_object", detail["snapshot"]["db_download_url"])
            self.assertIn("get_object", detail["snapshot"]["backup_download_url"])


if __name__ == "__main__":
    unittest.main()
