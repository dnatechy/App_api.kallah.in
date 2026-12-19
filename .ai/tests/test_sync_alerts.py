import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.exc import DataError

import test_operational_sync as fixtures
from app.modules.sync import service, sync_alerts as alerts


class SyncAlertTests(unittest.TestCase):
    def test_mail_failure_retries_and_cooldown_preserves_later_events(self):
        with TemporaryDirectory() as tmp, patch.object(alerts, "send") as send:
            path = Path(tmp) / "state"
            event = [(1, 2, "device report", 90)]
            send.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                alerts.dispatch(path, event, 100, "mail")
            send.side_effect = None
            self.assertEqual(alerts.dispatch(path, event, 100, "mail"), 1)
            self.assertEqual(alerts.dispatch(path, event, 200, "mail"), 0)
            newer = [(1, 2, "device report", 101), (1, 3, "device report", 101)]
            self.assertEqual(alerts.dispatch(path, newer, 200, "mail"), 1)
            self.assertEqual(alerts.dispatch(path, newer, 200 + alerts.HOUR, "mail"), 1)
            self.assertEqual(alerts.dispatch(path, newer, 200 + 2 * alerts.HOUR, "mail"), 0)

    def test_no_mail_outside_tst_or_injected_headers(self):
        with patch.dict(os.environ, KALLAH_DEPLOY_ENV="dev"), patch.object(alerts.subprocess, "run") as run:
            with self.assertRaises(RuntimeError):
                alerts.deliver("test@example.org", test=True)
            with self.assertRaises(ValueError):
                alerts.send("test@example.org\nBcc:other@example.org", "test")
            run.assert_not_called()

    def test_reports_conflicts_and_expired_probes_only(self):
        with create_engine("sqlite://").begin() as db:
            db.exec_driver_sql("CREATE TABLE ops_revision_audit(tenant_id,branch_id,event_ms,aggregate_kind)")
            db.exec_driver_sql("CREATE TABLE ops_replica_log(tenant_id,branch_id,processed_ms,result_code)")
            db.exec_driver_sql("CREATE TABLE ops_device_commands(tenant_id,branch_id,expires_ms,status,parameters_json)")
            db.exec_driver_sql("INSERT INTO ops_revision_audit VALUES(1,2,9,'sync_issue_report'),(1,2,11,'sale')")
            db.exec_driver_sql("INSERT INTO ops_replica_log VALUES(1,2,10,'CONFLICT'),(1,3,10,'APPLIED')")
            db.exec_driver_sql("INSERT INTO ops_device_commands VALUES(1,4,11,'PENDING','Console probe branch'),"
                               "(1,4,21,'PENDING','Console probe branch'),(1,5,11,'COMPLETED','Console probe branch')")
            self.assertEqual(list(alerts.collect(db, 5, 20)), [
                (1,2,"device report",9), (1,2,"conflict or rejection",10),
                (1,4,"status check unanswered",11)])

    def test_data_error_rolls_back_first_bill_only(self):
        fixture = fixtures.FinancialSyncV2Tests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        commands = []
        for n in (1, 2):
            uid = f"sale-alert-{n}"
            rows = fixture.bill(uid=uid, product="104", paid=2500)
            body = json.dumps({"canonical_graph": {"version": 1, "rows": rows}}, sort_keys=True)
            commands.append(dict(operation_uid=f"alert-{n}", installation_sequence=n,
                                 aggregate_kind="sales_document", aggregate_uid=uid,
                                 base_revision=0, actor_uid="31", function_key="sales.billing.post_bill",
                                 policy_revision="pol-1", command_body=body,
                                 request_hash=hashlib.sha256(body.encode()).hexdigest()))
        apply = service._v2_apply_financial_graph
        def fail_first(*args, **kwargs):
            result = apply(*args, **kwargs)
            if args[3] == "sale-alert-1":
                raise DataError("private value", {}, ValueError())
            return result
        def submit():
            return fixture.client.post("/api/v1/sync/v2/commands", headers=fixture.headers_a,
                                       json={**fixture.scope, "partial_receipts": True, "commands": commands})
        original = commands[0]["request_hash"]
        commands[0]["request_hash"] = "0" * 64
        # Isolate a damaged body only after verifying the request scope.
        malformed = submit()
        self.assertEqual(malformed.status_code, 200, malformed.json)
        self.assertEqual(malformed.json["data"]["receipts"][0]["error_code"], "HASH_MISMATCH")
        self.assertEqual(malformed.json["data"]["receipts"][1]["status"], "APPLIED")
        commands[0]["request_hash"] = original
        # Fresh independent operation, not replay of the previous sibling.
        commands[1]["operation_uid"] = "alert-3"
        commands[1]["installation_sequence"] = 3
        commands[1]["aggregate_uid"] = "sale-alert-3"
        rows = fixture.bill(uid="sale-alert-3", product="104", paid=2500)
        fresh = json.dumps({"canonical_graph": {"version": 1, "rows": rows}}, sort_keys=True)
        commands[1].update(command_body=fresh, request_hash=hashlib.sha256(fresh.encode()).hexdigest())
        with patch.object(service, "_v2_apply_financial_graph", fail_first):
            response = submit()
        self.assertEqual(response.status_code, 200, response.json)
        self.assertNotIn("private value", response.get_data(as_text=True))
        self.assertEqual([r["status"] for r in response.json["data"]["receipts"]], ["HOLD","APPLIED"])
        replay = submit()
        self.assertEqual([r["status"] for r in replay.json["data"]["receipts"]], ["APPLIED","APPLIED"])
