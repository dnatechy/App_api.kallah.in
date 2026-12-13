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


if __name__ == "__main__":
    unittest.main()
