"""Disposable console contract tests. Run python -B -m unittest admin.sync.api.test_sync."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from sqlalchemy import text
from app.core.errors import ApiError
from .analysis import unpack, project, load_backup, comparison_revisions
from .resolution import statements
from . import hosting, catalog_comparison
sys.path.insert(0, str(Path(__file__).resolve().parents[3]/".ai/tests"))
import test_platform_admin as fixture


class CatalogTests(unittest.TestCase):
    def test_snapshot_keys_and_real_differences(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.create_function("CONCAT", 2, lambda x, y: x + str(y))
        db.executescript("""
            CREATE TABLE mst_units(unit_id);
            CREATE TABLE mst_categories(category_id);
            CREATE TABLE mst_products(product_id,unit_id);
            CREATE TABLE mst_branch_products(tenant_id,branch_id,product_id);
            CREATE TABLE syn_replica_identity(tenant_id,branch_id,entity_kind,host_key,entity_uid);
            CREATE TABLE mst_regional_names(tenant_id,branch_id,entity_type,record_uid,record_version,entity_uid,deleted_at_ms);
            INSERT INTO mst_units VALUES(1);
            INSERT INTO mst_categories VALUES(3);
            INSERT INTO mst_products VALUES(4,1),(5,1),(6,1),(7,1);
            INSERT INTO mst_branch_products VALUES(1,2,4),(1,2,5),(1,3,6),(2,2,7);
            INSERT INTO syn_replica_identity VALUES(1,2,'inv_product','5','custom');
            INSERT INTO mst_regional_names VALUES(1,2,'PRODUCT','a',3,'custom',NULL),
                (1,2,'PRODUCT','b',2,'host:item:4',NULL),(1,2,'PRODUCT','orphan',1,'host:item:6',NULL),
                (1,2,'PRODUCT','deleted',4,'host:item:6',99),(2,2,'PRODUCT','other',5,'custom',NULL);
        """)
        def read(conn, sql, params):
            return list(conn.execute(sql, params))
        original = [dict(kind="inv_product", uid="custom", revision=9)]
        with patch.dict(catalog_comparison.__globals__, fetch=read):
            rows = catalog_comparison(db, dict(t=1,b=2), original)
        self.assertEqual(len(original), 1)
        self.assertEqual({r["uid"]: r["revision"] for r in rows},
                         {"host:unit:1":1,"host:cat:3":1,"host:item:4":1,"custom":9,"a":3,"b":2,"deleted":4})


class SettingAliasTests(unittest.TestCase):
    def test_only_equivalent_settings_in_this_branch_coalesce(self):
        old = dict(kind="branch_settings", uid="setting:1:admin.business.receipt_template", revision=6)
        new = dict(old, uid="bset:1:admin.business.receipt_template")
        self.assertEqual(comparison_revisions([old], 1), [new])
        self.assertEqual(comparison_revisions([old, new], 1), [new])
        self.assertEqual(comparison_revisions([new, old], "1"), [new])
        stale = dict(old, revision=5)
        self.assertEqual(comparison_revisions([stale, new], 1), [stale, new])
        self.assertEqual(comparison_revisions([old], 2), [old])
        other = dict(old, kind="customer")
        self.assertEqual(comparison_revisions([other], 1), [other])


class SnapshotFailure(unittest.TestCase):
    def test_failed_upload_is_not_a_corrupt_backup(self):
        for error, label in (
            ("Snapshot failed (_ClientSocketException)", "connectivity"),
            ("secret/path", "could not create"),
        ):
            job = {"result_json": json.dumps({"rows": [{"ok": False, "error": error}]})}
            with self.assertRaises(ApiError) as caught:
                load_backup(job, {})
            self.assertEqual(caught.exception.code, "SNAPSHOT_UNAVAILABLE")
            self.assertIn(label, caught.exception.message)
            self.assertNotIn(error, caught.exception.message)


class Boundary(unittest.TestCase):
    def setUp(self):
        self.case = fixture.AdminSecurityTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.case.mobile()
        self.case.browser()
        self.scope = patch.dict(os.environ, {"KALLAH_DEPLOY_ENV":"dev"})
        self.scope.start()
        self.addCleanup(self.scope.stop)
        self.bucket = patch("admin.sync.api.bucket_name", return_value="kallah-dev")
        self.bucket.start()
        self.addCleanup(self.bucket.stop)
        with self.case.engine.begin() as db:
            db.execute(text("ALTER TABLE org_tenants ADD COLUMN replica_head_seq INTEGER DEFAULT 7"))
            db.execute(text("""INSERT INTO org_devices(device_id,tenant_id,branch_id,device_label,status,
                installation_instance_id,activation_claimed_at) VALUES(5,1,1,'Counter','active','inst','2026-12-01')"""))
            db.execute(text("""CREATE TABLE ops_device_commands (tenant_id,branch_id,device_id,
                installation_uid,request_uid,command_uid,requester_user_id,query_id,query_version,
                purpose,permission,policy_revision,parameters_json,signed_envelope,status,
                created_ms,expires_ms,claimed_ms,completed_ms,modified_at_ms,result_json,reason)"""))

    def call(self, path, data=None, **headers):
        return self.case.call("/sync-console/"+path, data, method="POST" if data else "GET",
            headers={"X-Kallah-Env":"dev", **headers})

    def test_main_and_scoped_login_do_not_replace_each_other(self):
        scoped = {"X-Kallah-Admin-UI":"scoped", "X-Kallah-Env":"dev"}
        original = self.case.call
        self.assertEqual(original("/me",method="GET",headers=scoped).status_code,401)
        def scoped_call(path,data=None,phone=False,method="POST",headers=None):
            return original(path,data,phone,method,headers if phone else {**scoped,**(headers or {})})
        with patch.object(self.case, "call", scoped_call):
            self.case.browser()
            self.case.data(self.case.call("/me",method="GET"))
            self.case.data(self.case.call("/logout",{}))
        self.assertEqual(original("/me",method="GET",headers=scoped).status_code,401)
        self.case.data(original("/me",method="GET"))

    def test_workspace_logout_and_csrf(self):
        from app.modules.platform_admin import tables as tables
        with self.case.engine.begin() as db:
            fp=db.execute(tables.devices.select()).mappings().first()["fingerprint"]
        self.case.web.set_cookie("__Host-kallah_workspace","prd."+"x"*43,domain="api.kallah.in")
        scoped={"X-Kallah-Admin-UI":"scoped","X-Kallah-Env":"dev"}
        with patch("requests.get") as probe, patch("requests.post") as revoke:
            probe.return_value.status_code=200
            probe.return_value.json.return_value={"data":dict(admin_id="1",role="platform_admin",
                kind="browser",fingerprint=fp,csrf_token="issuer",expires_at=1800000900)}
            me=self.case.data(self.case.call("/me",method="GET",headers=scoped))
            self.assertEqual(self.case.call("/logout",{},headers=scoped).status_code,403)
            revoke.assert_not_called()
            revoke.return_value.status_code=200
            self.case.data(self.case.call("/logout",{},headers={**scoped,"X-CSRF-Token":me["csrf_token"]}))
            self.assertEqual(revoke.call_args.args[0],"https://api.kallah.in/prd/api/v1/admin/logout")
            self.assertEqual(self.case.call("/me",method="GET",headers=scoped).status_code,401)

    def test_workspace_tiers(self):
        from app.modules.platform_admin import tables as tables
        with self.case.engine.begin() as db:
            fp=db.execute(tables.devices.select()).mappings().first()["fingerprint"]
        for issuer,target in (("prd","dev"),("prd","tst"),("dev","tst"),("tst","dev"),("dev","prd"),("tst","prd")):
            with self.subTest(issuer=issuer,target=target), patch.dict(os.environ,{"KALLAH_DEPLOY_ENV":target}), patch("requests.get") as probe:
                self.case.web.set_cookie("__Host-kallah_workspace",issuer+"."+"a"*43,domain="api.kallah.in")
                def me():
                    return self.case.call("/me",method="GET",headers={"X-Kallah-Env":target,"X-Kallah-Admin-UI":"scoped"})
                if target=="prd":
                    self.assertEqual(me().status_code,401)
                    probe.assert_not_called()
                    continue
                probe.return_value.status_code=200
                data=dict(admin_id="1",role="platform_admin",kind="browser",fingerprint=fp,
                          csrf_token="test",expires_at=1800000900)
                probe.return_value.json.return_value={"data":data}
                self.assertEqual(me().status_code,200)
                self.assertEqual(probe.call_args.args[0],"https://api.kallah.in/"+issuer+"/api/v1/admin/me")
                data["fingerprint"]="0"*64
                self.assertEqual(me().status_code,403)
                probe.return_value.status_code=401
                self.assertEqual(me().status_code,401)

    def test_otp_scope_and_csrf(self):
        self.assertEqual(self.case.data(self.call("branches"))["branches"][0]["branch_id"],"1")
        self.assertEqual(self.call("branches",**{"X-Kallah-Env":"prd"}).status_code,409)
        self.assertEqual(self.call("1/2").status_code,409)
        self.assertEqual(self.call("1/1/jobs",{"mode":"analyse"},**{"X-CSRF-Token":"bad"}).status_code,403)
        self.assertEqual(self.call("1/1/jobs",{"mode":"refresh","head":6,"confirm":True}).status_code,409)
        self.assertEqual(self.call("1/1/jobs",{"mode":"device","head":7,"proof":"bad","confirm":True}).status_code,409)
        self.assertEqual(self.call("1/1/jobs",{"mode":"sql"}).status_code,409)
        with patch("admin.sync.api.bucket_name",return_value="kallah"):
            self.assertEqual(self.call("1/1").status_code,403)

    def test_background_requests_cover_periodic_wake_without_duplicates(self):
        with patch("app.core.device_crypto.sign_device_command",return_value="test"):
            for mode in ("probe","refresh","analyse"):
                payload = dict(mode=mode,head=7,confirm=True)
                job = self.case.data(self.call("1/1/jobs",payload))["jobs"][0]
                again = self.case.data(self.call("1/1/jobs",payload))["jobs"][0]
                self.assertEqual(job["request"],again["request"])
                with self.case.engine.begin() as db:
                    ttl = db.execute(text("SELECT expires_ms-created_ms FROM ops_device_commands WHERE request_uid=:id"),
                                     {"id":job["request"]}).scalar_one()
                    self.assertEqual(ttl,1800000)

    def test_only_stale_claimed_snapshot_allows_new_analysis(self):
        with patch("app.core.device_crypto.sign_device_command", return_value="test"):
            for mode in ("analyse", "refresh"):
                def request():
                    data=self.case.data(self.call("1/1/jobs",dict(mode=mode,head=7,confirm=True)))
                    return data["jobs"][0]["request"]
                first=request()
                with self.case.engine.begin() as db:
                    db.execute(text("UPDATE ops_device_commands SET status='CLAIMED',claimed_ms=created_ms WHERE request_uid=:id"),{"id":first})
                self.assertEqual(request(),first)
                with self.case.engine.begin() as db:
                    db.execute(text("UPDATE ops_device_commands SET claimed_ms=created_ms-601000 WHERE request_uid=:id"),{"id":first})
                current=request()
                self.assertEqual(first!=current,mode=="analyse")
                self.assertEqual(request(),current)

    def test_signed_retry_and_session_binding(self):
        with patch("app.core.device_crypto.sign_device_command",return_value="test"):
            job=self.case.data(self.call("1/1/jobs",{"mode":"analyse"}))["jobs"][0]
            with self.case.engine.begin() as db:
                db.execute(text("CREATE TABLE syn_replica_identity(tenant_id,branch_id,entity_kind,entity_uid,server_revision)"))
                db.execute(text("UPDATE ops_device_commands SET status='COMPLETED',completed_ms=:ts"),
                           {"ts":int(__import__('time').time()*1000)})
            report={"commands":[dict(kind="sales_document",state="PENDING",uid="bill",base_revision=0,op="o",request_hash="h")]}
            with patch("admin.sync.api.load_backup",return_value=report):
                data=self.case.data(self.call("1/1/jobs/"+job["request"]))
            cmd=data["report"]["commands"][0]
            self.assertNotIn("request_hash",cmd)
            payload=dict(mode="retry",head=7,confirm=True,proof=cmd["proof"])
            self.assertEqual(self.call("1/1/jobs",payload).status_code,200)
            self.case.browser()
            self.assertEqual(self.call("1/1/jobs",payload).status_code,409)

    def test_reviewed_bill_job_rejects_stale_head_and_binds_snapshot(self):
        raw=json.dumps(dict(action="EDIT_POSTED_BILL",canonical_graph=dict(version=1,rows=[
            dict(table="pos_sales",uid_val="bill",row=dict(sale_uid="bill",status="POSTED")),
            dict(table="pos_sale_lines",uid_val="x",row=dict(sale_uid="bill",line_no=1))])))
        digest=hashlib.sha256(raw.encode()).hexdigest()
        def backup(job, ctx, *, reviewed=None):
            if reviewed is not None:
                self.assertEqual(reviewed["snapshot"],job["request_uid"])
                reviewed["raw"]=raw
            return {"commands":[dict(kind="sales_document",state="CONFLICT",uid="bill",base_revision=1,
                op="o",request_hash=digest,selectable=True,amount=2000,chain=[["o",digest,1,"CONFLICT"]])]}
        with patch("app.core.device_crypto.sign_device_command",return_value="test"), patch(
                "admin.sync.api.load_backup",side_effect=backup):
            job=self.case.data(self.call("1/1/jobs",{"mode":"analyse"}))["jobs"][0]
            with self.case.engine.begin() as db:
                db.execute(text("UPDATE ops_device_commands SET status='COMPLETED',completed_ms=:ts"),
                           {"ts":int(__import__('time').time()*1000)})
                db.execute(text("CREATE TABLE syn_replica_identity(tenant_id,branch_id,entity_kind,entity_uid,server_revision)"))
                db.execute(text("INSERT INTO syn_replica_identity VALUES(1,1,'sales_document','bill',2)"))
                db.execute(text("CREATE TABLE ops_replica_log(tenant_id,branch_id,aggregate_kind,aggregate_uid,result_revision,result_code,change_seq,deleted_at_ms,event_body)"))
                db.execute(text("INSERT INTO ops_replica_log VALUES(1,1,'sales_document','bill',2,'APPLIED',7,NULL,:raw)"),{"raw":raw})
            cmd=self.case.data(self.call("1/1/jobs/"+job["request"]))["report"]["commands"][0]
            payload=dict(mode="device",head=7,confirm=True,proof=cmd["proof"])
            self.assertEqual(self.call("1/1/jobs",dict(payload,head=6)).status_code,409)
            self.assertEqual(self.call("1/1/jobs",payload).status_code,200)
            self.assertEqual(self.call("1/1/jobs",payload).status_code,409)

    def test_missing_import_requires_unique_signed_creates(self):
        with patch("app.core.device_crypto.sign_device_command",return_value="test"):
            job=self.case.data(self.call("1/1/jobs",{"mode":"analyse"}))["jobs"][0]
            with self.case.engine.begin() as db:
                db.execute(text("UPDATE ops_device_commands SET status='COMPLETED',completed_ms=:ts"),
                           {"ts":int(__import__('time').time()*1000)})
            report={"commands":[dict(kind="customer",state="PENDING",uid="new",base_revision=0,op="o",request_hash="h",create=True)]}
            with patch("admin.sync.api.load_backup",return_value=report):
                data=self.case.data(self.call("1/1/jobs/"+job["request"]))
            token=data["report"]["commands"][0]["proof"]
            payload=dict(mode="missing",head=7,confirm=True,proof=[token])
            with patch("admin.sync.api.hosting",return_value=dict(bills=[],revisions=[dict(kind="customer",uid="new")])):
                self.assertEqual(self.call("1/1/jobs",payload).status_code,409)
            with patch("admin.sync.api.hosting",return_value=dict(bills=[],revisions=[])):
                self.assertEqual(self.call("1/1/jobs",dict(payload,proof=[token,token])).status_code,409)
                self.assertEqual(self.call("1/1/jobs",payload).status_code,200)

    def test_canonical_projection(self):
        with self.case.engine.begin() as db:
            for sql in [
                "CREATE TABLE mst_customers(tenant_id,branch_id,customer_id,client_record_id,customer_name,record_version)",
                "INSERT INTO mst_customers VALUES(1,1,3,NULL,'Legacy',4)",
                "CREATE TABLE mst_branch_products(tenant_id,branch_id,product_id,record_version)",
                "INSERT INTO mst_branch_products VALUES(1,1,45,2),(1,2,46,2)",
                "CREATE TABLE ops_documents(tenant_id,branch_id,document_id,doc_number,doc_status,grand_total_amount)",
                "INSERT INTO ops_documents VALUES(1,1,9,'B1','cancelled',10.25),(1,2,9,'foreign','posted',999)",
                "CREATE TABLE syn_replica_identity(tenant_id,branch_id,entity_kind,entity_uid,host_key,server_revision)",
                "INSERT INTO syn_replica_identity VALUES(1,1,'row:pos_sales','local','9',2),(1,1,'sales_document','local','local',2)",
                "CREATE TABLE ops_replica_log(tenant_id,branch_id,aggregate_kind,aggregate_uid,result_revision,event_body,result_code)",
                "CREATE TABLE ops_document_items(tenant_id,branch_id,document_id,line_number,product_name_snapshot,quantity,unit_price,line_total,deleted_at_ms)",
                "INSERT INTO ops_document_items VALUES(1,1,9,1,'Bread',1,10.25,10.25,NULL),(1,1,9,2,'Old',1,50,50,1)",
                "CREATE TABLE fin_payments(tenant_id,branch_id,document_id,payment_method,payment_status,amount)",
                "INSERT INTO fin_payments VALUES(1,1,9,'cash','void',10.25)"]:
                db.execute(text(sql))
            result=hosting(db,dict(t=1,b=1))
            self.assertEqual(len(result["bills"]),1)
            self.assertEqual(len(result["revisions"]),2)
            self.assertIn("host:bi:1:45",[r["uid"] for r in result["revisions"]])
            bill=result["bills"][0]
            self.assertEqual((bill["status"],bill["amount"],len(bill["lines"])),("VOID",1025,1))
            self.assertEqual(bill["payments"][0]["status"],"CANCELLED")

    def test_queue_and_snapshot_reuse(self):
        self.assertEqual(len(self.case.data(self.call("1/1"))["devices"]),1)
        with patch("app.core.device_crypto.sign_device_command",return_value="test"):
            for mode in ("probe","analyse"):
                a=self.case.data(self.call("1/1/jobs",{"mode":mode}))
                b=self.case.data(self.call("1/1/jobs",{"mode":mode}))
                self.assertEqual(a,b)
                uid=a["jobs"][0]["request"]
                self.assertEqual(self.case.data(self.call("1/1/jobs/"+uid))["status"],"PENDING")
                self.assertEqual(self.call("2/1/jobs/"+uid).status_code,409)


class Recovery(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
          CREATE TABLE org_branches(tenant_uid,branch_uid,branch_id);
          INSERT INTO org_branches VALUES ('1','7',8);
          CREATE TABLE syn_replica_commands(branch_id,installation_uid,record_uid,request_hash,aggregate_kind,
            aggregate_uid,base_revision,state,deleted_at_ms,modified_at_ms,local_seq,actor_uid,policy_revision,
            function_key,command_body,record_version,next_attempt_ms);
          INSERT INTO syn_replica_commands VALUES(8,'i','o','h','customer','c',1,'CONFLICT',NULL,1,1,'x',1,'f','{}',1,NULL);
          CREATE TABLE syn_replica_checkpoints(branch_id,installation_uid,stream_key,snapshot_uid,applied_seq,confirmed_ms);
          INSERT INTO syn_replica_checkpoints VALUES(8,'i','general','snap',1,1);
          CREATE TABLE syn_queue(branch_uid,direction,status TEXT NOT NULL,event_uid UNIQUE,table_name,
            record_uid,changes_json,device_uid,created_at);
          CREATE TABLE syn_replica_identity(branch_id,entity_kind,entity_uid,server_revision);
          CREATE TABLE pos_sales(branch_id,sale_id,sale_uid,sale_no,total_paise,status,sync_status,deleted_at_ms);
          INSERT INTO pos_sales VALUES(8,10,'uid','B1',2000,'POSTED','SYNCED',NULL),(9,20,'foreign','B2',50,'VOID','SYNCED',NULL);
          CREATE TABLE pos_sale_lines(sale_id,line_no,item_name_snapshot,qty_milli,unit_price_paise,line_total_paise,deleted_at_ms);
          INSERT INTO pos_sale_lines VALUES(10,1,'Bread',1000,2000,2000,NULL);
          CREATE TABLE fin_payments(sale_id,branch_id,method,payment_status,amount_paise,deleted_at_ms);
          INSERT INTO fin_payments VALUES(10,8,'CASH','CONFIRMED',2000,NULL);
        """)
        self.proof=dict(state="CONFLICT",kind="customer",t=1,b=7,inst="i",op="o",hash="h",uid="c",base=1)

    def apply(self,mode):
        with self.db:
            for op in statements(self.proof,mode,2,3):
                self.db.execute(op["sql"],op["args"])

    def test_archive_and_retry_exactly_once(self):
        self.apply("device")
        self.apply("device")
        self.assertEqual(self.db.execute("SELECT state,deleted_at_ms,base_revision FROM syn_replica_commands ORDER BY local_seq").fetchall(),
                         [("CONFLICT",3,1),("PENDING",None,2)])

    def test_use_hosting(self):
        self.apply("hosting")
        self.assertEqual(self.db.execute("SELECT snapshot_uid,applied_seq FROM syn_replica_checkpoints").fetchone(),(None,1))

    def test_restore_cash_to_hosting_draft_and_reject_replay(self):
        from .hosting_sale import restore, packetize
        self.db.executescript("""
          UPDATE syn_replica_commands SET aggregate_kind='sales_document',aggregate_uid='uid';
          ALTER TABLE syn_replica_identity ADD COLUMN modified_at_ms;
          INSERT INTO syn_replica_identity VALUES(8,'sales_document','uid',1,0);
          CREATE TABLE mst_items(item_uid,tenant_uid,item_id);
          INSERT INTO mst_items VALUES('it','1',3);
          CREATE TABLE mst_parties(party_uid,party_id,tenant_uid,branch_id);
          CREATE TABLE mst_customer_item_prices(branch_id,source_sale_uid,deleted_at_ms);
          CREATE TABLE pos_returns(sale_id);
          CREATE TABLE inv_stock_movements(sale_line_id);
        """)
        for table,columns in {
            "pos_sales":"resource_id customer_id sub_total_paise discount_paise tax_paise posted_at_ms last_updated",
            "pos_sale_lines":"sale_line_id sale_line_uid item_id unit_code_snapshot discount_paise tax_paise customer_price_override customer_price_version tax_rate_milli_pct sync_status last_updated",
            "fin_payments":"direction cash_session_id payment_uid last_updated sync_status occurred_at_ms reference_code",
        }.items():
            for col in columns.split():
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        self.db.executescript("""
          UPDATE fin_payments SET direction='IN',payment_uid='p';
          UPDATE pos_sale_lines SET sale_line_uid='old';
          CREATE UNIQUE INDEX line_uid ON pos_sale_lines(sale_line_uid);
          CREATE UNIQUE INDEX line_no ON pos_sale_lines(sale_id,line_no);
        """)
        proof=dict(self.proof,uid="uid",hostable=True,chain=[["o","h",1,"CONFLICT"]],
                   local_revision=1,amount=2000,d=2,sale_id=10)
        host=dict(uid="uid",revision=2,status="DRAFT",amount=1500,payments=[],
                  lines=[dict(name="Tea",qty=1000,price=1500,amount=1500)])
        event=dict(canonical_graph=dict(rows=[
            dict(table="pos_sales",row=dict(sale_uid="uid",status="DRAFT",total_paise=1500,
                sub_total_paise=1500,discount_paise=0,tax_paise=0)),
            dict(table="pos_sale_lines",row=dict(sale_uid="uid",sale_line_uid="new",item_uid="it",
                item_name_snapshot="Tea",qty_milli=1000,line_no=1,unit_price_paise=1500,line_total_paise=1500))]))
        def execute(data, missing=False):
            ops=restore(data,event,host,[],123)
            packets=packetize(ops,data,123)
            if not missing:
                for packet in packets:
                    with self.db:
                        for op in packet:
                            self.db.execute(op["sql"],op["args"])
            with self.db:
                for op in ops:
                    self.db.execute(op["sql"],op["args"]).fetchall()
        with self.assertRaises(sqlite3.DatabaseError):
            execute(proof, missing=True)
        with self.assertRaises(sqlite3.DatabaseError):
            execute(dict(proof,local_revision=0))
        self.db.execute("DELETE FROM syn_queue WHERE table_name='admin_bill_restore'")
        self.assertIsNone(self.db.execute("SELECT deleted_at_ms FROM syn_replica_commands").fetchone()[0])
        execute(proof)
        self.assertEqual(self.db.execute("SELECT status,total_paise FROM pos_sales ORDER BY branch_id").fetchall(),
                         [("DRAFT",1500),("VOID",50)])
        self.assertEqual(self.db.execute("SELECT payment_status,deleted_at_ms FROM fin_payments").fetchone(),("CANCELLED",123))
        self.assertEqual(self.db.execute("SELECT sale_line_uid FROM pos_sale_lines WHERE deleted_at_ms IS NULL").fetchall(),[("new",)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM syn_queue").fetchone()[0],0)
        with self.assertRaises(sqlite3.DatabaseError):
            execute(proof)

    def test_stale_or_financial_conflict(self):
        self.proof["hash"]="changed"
        self.apply("device")
        self.assertEqual(self.db.execute("SELECT deleted_at_ms FROM syn_replica_commands").fetchall(),[(None,)])
        self.proof["kind"]="sales_document"
        self.assertRaises(ApiError,self.apply,"device")

    def test_bill_proof_requires_matching_evidence(self):
        sale = dict(sale_uid="uid",sale_no="B1",status="POSTED",total_paise=2000)
        line = dict(line_no=1,item_name_snapshot="Bread",qty_milli=1000,unit_price_paise=2000,line_total_paise=2000)
        payment = dict(method="CASH",payment_status="CONFIRMED",amount_paise=2000)
        rows = [dict(table=k,row=v) for k,v in (("pos_sales",sale),("pos_sale_lines",line),("fin_payments",payment))]
        body=json.dumps(dict(action="EDIT_POSTED_BILL",canonical_graph=dict(version=1,rows=rows)))
        self.db.execute("UPDATE syn_replica_commands SET aggregate_kind='sales_document',aggregate_uid='uid',command_body=?,request_hash=?",
            (body,hashlib.sha256(body.encode()).hexdigest()))
        self.assertTrue(project(self.db,1,7,"i")["commands"][0]["selectable"])
        self.db.execute("UPDATE fin_payments SET amount_paise=1800")
        self.assertNotIn("selectable",project(self.db,1,7,"i")["commands"][0])

    def test_linked_sale_requeues_only_latest(self):
        self.db.execute("UPDATE syn_replica_commands SET aggregate_kind='sales_document',aggregate_uid='uid'")
        self.db.execute("""INSERT INTO syn_replica_commands VALUES
            (8,'i','o2','h2','sales_document','uid',2,'PENDING',NULL,1,2,'x',1,'f','latest',1,NULL)""")
        self.proof.update(kind="sales_document",uid="uid",amount=2000,selectable=True,
            chain=[["o","h",1,"CONFLICT"],["o2","wrong",2,"PENDING"]])
        self.apply("device")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM syn_replica_commands WHERE deleted_at_ms IS NULL").fetchone()[0],2)
        self.proof["chain"][1][1]="h2"
        self.apply("device")
        self.apply("device")
        self.assertEqual(self.db.execute("SELECT command_body,base_revision,state FROM syn_replica_commands WHERE deleted_at_ms IS NULL").fetchall(),[("latest",2,"PENDING")])
        self.assertRaises(ApiError,self.apply,"hosting")

    def test_four_linked_edits_reject_changed_review_then_requeue_latest_once(self):
        from app.modules.devices.service import _validate_sqlite_repair_params
        # Another till has already published revision 2 while this till was offline.
        for rev, amount in enumerate((143000, 100000, 95000, 2000), start=1):
            graph = [
                dict(table="pos_sales", row=dict(sale_uid="uid", sale_no="B1",
                     status="POSTED", total_paise=amount)),
                dict(table="pos_sale_lines", row=dict(line_no=1, item_name_snapshot="Bread",
                     qty_milli=1000, unit_price_paise=amount, line_total_paise=amount)),
                dict(table="fin_payments", row=dict(method="CASH", payment_status="CONFIRMED",
                     amount_paise=amount)),
            ]
            raw = json.dumps(dict(action="EDIT_POSTED_BILL", canonical_graph=dict(version=1, rows=graph)))
            digest = hashlib.sha256(raw.encode()).hexdigest()
            if rev == 1:
                self.db.execute("""UPDATE syn_replica_commands SET aggregate_kind='sales_document',
                    aggregate_uid='uid',command_body=?,request_hash=?""", (raw, digest))
            else:
                self.db.execute("""INSERT INTO syn_replica_commands VALUES
                    (8,'i',?,?,'sales_document','uid',?,'PENDING',NULL,1,?,'x',1,'f',?,1,NULL)""",
                    (f"o{rev}", digest, rev, rev, raw))
        cmd = project(self.db, 1, 7, "i")["commands"][0]
        self.assertEqual(len(cmd["chain"]), 4)
        proof = dict(self.proof, **cmd)
        self.assertRaises(ApiError, statements, proof, "device", 1, 3)
        ops = _validate_sqlite_repair_params(dict(statements=statements(proof, "device", 2, 3)))["statements"]

        def run():
            with self.db:
                for op in ops:
                    self.db.execute(op["sql"], op["args"])
            return self.db.execute("""SELECT command_body,base_revision,state FROM syn_replica_commands
                WHERE deleted_at_ms IS NULL""").fetchall()

        self.db.execute("UPDATE pos_sales SET total_paise=5000 WHERE sale_id=10")
        self.assertEqual(len(run()), 4)
        self.db.execute("UPDATE pos_sales SET total_paise=2000 WHERE sale_id=10")
        self.assertEqual(run(), [(raw, 2, "PENDING")])
        self.assertEqual(run(), [(raw, 2, "PENDING")])

    def test_reviewed_edit_preserves_peer_line_and_requeues_verified_body(self):
        from .resolution import prepare_edit, align_lines
        from app.modules.devices.service import _validate_sqlite_repair_params
        self.db.execute("ALTER TABLE pos_sale_lines ADD COLUMN sale_line_uid")
        self.db.execute("UPDATE pos_sale_lines SET sale_line_uid='local'")
        sale = dict(sale_uid="uid",sale_no="B1",status="POSTED",total_paise=2000)
        line = dict(sale_uid="uid",sale_line_uid="local",line_no=1,item_name_snapshot="Bread",
                    qty_milli=1000,unit_price_paise=2000,line_total_paise=2000)
        pay = dict(method="CASH",payment_status="CONFIRMED",amount_paise=2000)
        rows = [dict(table=k,row=v,uid_val=u) for k,v,u in (
            ("pos_sales",sale,"uid"),("pos_sale_lines",line,"local"),("fin_payments",pay,"pay"))]
        raw = json.dumps(dict(action="EDIT_POSTED_BILL",canonical_graph=dict(version=1,rows=rows)))
        self.db.execute("""UPDATE syn_replica_commands SET aggregate_kind='sales_document',
            aggregate_uid='uid',command_body=?,request_hash=?""",(raw,hashlib.sha256(raw.encode()).hexdigest()))
        proof = dict(self.proof, **project(self.db,1,7,"i")["commands"][0])
        project(self.db,1,7,"i",reviewed=proof)
        rows[1].update(uid_val="peer",row=dict(line,sale_line_uid="peer",unit_price_paise=1000,line_total_paise=1000))
        unsafe = rows + [dict(table="inv_stock_movements",uid_val="peer-only")]
        self.assertRaises(ApiError, prepare_edit, proof, dict(canonical_graph=dict(rows=unsafe)),3)
        prepare_edit(proof,dict(canonical_graph=dict(rows=rows)),3)
        proof["d"] = 42
        self.db.execute("""CREATE TRIGGER capture AFTER UPDATE OF line_no ON pos_sale_lines
            WHEN NOT EXISTS (SELECT 1 FROM syn_queue WHERE direction='PULL' AND status='APPLYING')
            BEGIN INSERT INTO syn_queue(branch_uid,direction,status) VALUES('7','PUSH','PENDING'); END""")
        ops = statements(proof,"device",2,3)
        ops.append(dict(sql="SELECT changes() AS inserted",args=[]))
        ops.extend(align_lines(proof,ops[1]["args"][0]))
        for expected in (1,0):
            with self.db:
                for op in _validate_sqlite_repair_params(dict(statements=ops))["statements"]:
                    cursor=self.db.execute(op["sql"],op["args"])
                    if cursor.description:
                        self.assertEqual(cursor.fetchone()[0],expected)
        self.assertEqual(self.db.execute("SELECT line_no FROM pos_sale_lines").fetchone()[0],2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM syn_queue").fetchone()[0],0)
        body,digest=self.db.execute("SELECT command_body,request_hash FROM syn_replica_commands WHERE deleted_at_ms IS NULL").fetchone()
        self.assertEqual(hashlib.sha256(body.encode()).hexdigest(),digest)
        self.assertTrue(json.loads(body)["canonical_graph"]["rows"][-1]["deleted"])

    def test_repair_only_acked_admin_renumber_echo(self):
        from .resolution import reconcile_renumbered_lines
        from app.modules.devices.service import _validate_sqlite_repair_params
        self.db.execute("ALTER TABLE pos_sale_lines ADD COLUMN sale_line_uid")
        self.db.execute("UPDATE pos_sale_lines SET sale_line_uid='line',line_no=5")
        self.db.execute("UPDATE syn_replica_commands SET aggregate_kind='sales_document',aggregate_uid='uid',deleted_at_ms=5")
        self.db.execute("INSERT INTO syn_replica_identity VALUES(8,'sales_document','uid',3)")
        raw=json.dumps(dict(canonical_graph=dict(rows=[dict(table="pos_sale_lines",uid_val="line",
            row=dict(sale_uid="uid",line_no=5))])))
        self.db.execute("""INSERT INTO syn_replica_commands VALUES(8,'i','r','h','sales_document','uid',
            2,'PENDING',NULL,5,2,'x',1,'f',?,1,NULL)""",(raw,))
        old=dict(line_no=2,sale_line_uid="line",qty_milli=1000)
        for qty in (1000,2000):
            event=json.dumps(dict(op="UPDATE",old=old,new=dict(old,line_no=5,qty_milli=qty)))
            self.db.execute("""INSERT INTO syn_queue VALUES('7','PUSH','PENDING',?,'pos_sale_lines','line',?,'42',6)""",
                            (str(qty),event))
        def run(t=1,b=7,d=42,i="i"):
            stmt=reconcile_renumbered_lines(t,b,d,i)
            _validate_sqlite_repair_params(dict(statements=[stmt]))
            return self.db.execute(stmt["sql"],stmt["args"]).rowcount
        self.assertEqual(run(),0)
        self.db.execute("UPDATE syn_replica_commands SET state='APPLIED' WHERE record_uid='r'")
        self.assertEqual([run(t=2),run(b=8),run(d=43),run(i="other")],[0]*4)
        self.db.execute("UPDATE syn_replica_identity SET server_revision=2")
        self.assertEqual(run(),0)
        self.db.execute("UPDATE syn_replica_identity SET server_revision=3")
        self.assertEqual([run(),run()],[1,0])
        self.assertEqual(self.db.execute("SELECT event_uid FROM syn_queue WHERE status='PENDING'").fetchall(),[("2000",)])

    def test_archived_item_is_never_importable(self):
        raw=json.dumps(dict(action="archive",fields=dict(item_code="A")))
        self.db.execute("UPDATE syn_replica_commands SET command_body=?,request_hash=?,aggregate_kind='inv_branch_item',base_revision=0,state='PENDING'",
            (raw,hashlib.sha256(raw.encode()).hexdigest()))
        self.assertNotIn("create",project(self.db,1,7,"i")["commands"][0])

    def test_local_scope(self):
        report=project(self.db,1,7,"i")
        self.assertEqual(len(report["bills"]),1)
        self.assertEqual(report["bills"][0]["payments"][0]["amount"],2000)
        self.assertEqual(report["bills"][0]["lines"][0]["name"],"Bread")
        self.assertRaises(ApiError,project,self.db,1,2,"i")

    def test_no_stale_green_after_restore_or_snapshot_reset(self):
        self.db.execute("INSERT INTO syn_replica_checkpoints VALUES(8,'other','general','old',999,1)")
        self.assertEqual([r["applied_seq"] for r in project(self.db,1,7,"i")["cursors"]],[1])
        self.apply("hosting")
        self.assertEqual(project(self.db,1,7,"i")["cursors"], [])

    def test_backup_manifest(self):
        db=b"fixture"
        meta=json.dumps(dict(tenant_uid="1",branch_uid="7",device_id=5,byte_size=len(db),
            sha256=hashlib.sha256(db).hexdigest())).encode()
        header=json.dumps(dict(entries=[dict(path="db/local",size=len(db)),dict(path="manifest.json",size=len(meta))])).encode()
        raw=b"KMBA"+len(header).to_bytes(4,"big")+header+db+meta
        self.assertEqual(unpack(gzip.compress(raw),1,7,5),db)
        self.assertRaises(ApiError,unpack,gzip.compress(raw),1,7,6)
        self.assertRaises(ApiError,unpack,gzip.compress(raw.replace(b"fixture",b"altered")),1,7,5)
