"""Platform Admin branch sync console. All endpoints inherit the existing Admin boundary."""
import json
from . import resolution
import os
import time
from decimal import Decimal

from flask import request
from sqlalchemy import text
from itsdangerous import URLSafeTimedSerializer, BadData

from app.core.database import current_db_env
from app.core.errors import ApiError
from app.integrations.r2 import bucket_name
from app.modules.devices import service as devices
from app.modules.platform_admin import service as auth
from .resolution import fields
from .analysis import MAX_ROWS, comparison_revisions, load_backup, require


def now():
    return int(time.time() * 1000)


def guard():
    env = os.environ.get("KALLAH_DEPLOY_ENV")
    if (env not in ("dev", "tst", "prd") or env != current_db_env()
            or request.headers.get("X-Kallah-Env") != env
            or bucket_name() != {"dev": "kallah-dev", "tst": "kallah-tst", "prd": "kallah"}[env]):
        raise ApiError(403, "ENVIRONMENT_MISMATCH", "Select the matching Admin environment")
    return env


def fetch(db, sql, params):
    result = db.execute(text(sql), params).mappings().fetchmany(MAX_ROWS + 1)
    require(len(result) <= MAX_ROWS, "Too many records for one view")
    return [dict(row) for row in result]


def branches(db, actor):
    rows = fetch(db, """SELECT tenant_id,tenant_name,branch_id,branch_name,branch_code,branch_status
        FROM org_tenants ORDER BY tenant_name,branch_name""", {})
    for row in rows:
        for k in ("tenant_id", "branch_id"):
            row[k] = str(row[k])
    return {"environment": guard(), "branches": rows}


def context(db, tid, bid):
    guard()
    p = dict(t=tid, b=bid)
    row = fetch(db, """SELECT tenant_id,branch_id,tenant_code,branch_code,replica_head_seq,
        tenant_status,branch_status FROM org_tenants WHERE tenant_id=:t AND branch_id=:b""", p)
    require(len(row) == 1, "Branch not found")
    return p, row[0]


def inventory(db, p):
    return fetch(db, """SELECT d.device_id,d.device_label,d.status,d.installation_instance_id inst,
        d.revoked_at,d.activation_claimed_at,
        (SELECT MAX(c.completed_ms) FROM ops_device_commands c
         WHERE c.tenant_id=d.tenant_id AND c.branch_id=d.branch_id AND c.device_id=d.device_id
           AND c.installation_uid=d.installation_instance_id AND c.status='COMPLETED') last_response
        FROM org_devices d WHERE d.tenant_id=:t AND d.branch_id=:b ORDER BY d.device_id""", p)


def active(d):
    return bool(d["status"] == "active" and d["inst"] and not d["revoked_at"] and d["activation_claimed_at"])


def hosting(db, p):
    bills = fetch(db, """SELECT i.entity_uid uid,d.doc_number label,d.doc_status status,
        d.grand_total_amount amount,a.server_revision revision,d.document_id
        FROM syn_replica_identity i JOIN ops_documents d ON d.tenant_id=i.tenant_id
        AND d.branch_id=i.branch_id AND i.host_key=CAST(d.document_id AS CHAR)
        LEFT JOIN syn_replica_identity a ON a.tenant_id=i.tenant_id AND a.branch_id=i.branch_id
        AND a.entity_kind='sales_document' AND a.entity_uid=i.entity_uid
        WHERE i.tenant_id=:t AND i.branch_id=:b AND i.entity_kind='row:pos_sales'""", p)
    index = {}
    for b in bills:
        index[b.pop("document_id")] = b
        b["amount"] = int(Decimal(str(b["amount"])) * 100)
        b["status"] = {"posted":"POSTED","cancelled":"VOID","draft":"DRAFT"}.get(b["status"], b["status"])
        b.update(lines=[], payments=[])
    for r in fetch(db, """SELECT document_id,line_number,product_name_snapshot,quantity,unit_price,line_total
        FROM ops_document_items WHERE tenant_id=:t AND branch_id=:b AND deleted_at_ms IS NULL
        ORDER BY line_number""", p):
        if r["document_id"] in index:
            index[r["document_id"]]["lines"].append(dict(number=r["line_number"],name=r["product_name_snapshot"],
                qty=int(Decimal(str(r["quantity"]))*1000),price=int(Decimal(str(r["unit_price"]))*100),
                amount=int(Decimal(str(r["line_total"]))*100)))
    for r in fetch(db, """SELECT document_id,payment_method,payment_status,amount FROM fin_payments
        WHERE tenant_id=:t AND branch_id=:b ORDER BY payment_method,payment_status,amount""", p):
        if r["document_id"] in index:
            index[r["document_id"]]["payments"].append(dict(method=r["payment_method"].upper(),
                status={"void":"CANCELLED","failed":"CANCELLED"}.get(r["payment_status"],r["payment_status"].upper()),
                amount=int(Decimal(str(r["amount"]))*100)))
    revisions = fetch(db, """SELECT entity_kind kind,entity_uid uid,server_revision revision
        FROM syn_replica_identity WHERE tenant_id=:t AND branch_id=:b AND entity_kind NOT LIKE 'row:%'
        AND entity_kind!='sales_document'""", p)
    # Mirror snapshot identifiers even before the first replica write.
    from app.modules.business_counter.customer import legacy_client
    by_key = {(r["kind"],r["uid"]):r for r in revisions}
    for row in fetch(db, """SELECT c.customer_id,c.client_record_id,c.customer_name,c.record_version
        FROM mst_customers c LEFT JOIN syn_replica_identity i ON i.tenant_id=c.tenant_id
        AND i.branch_id=c.branch_id AND i.entity_kind='customer' AND i.host_key=CAST(c.customer_id AS CHAR)
        WHERE c.tenant_id=:t AND c.branch_id=:b AND i.entity_uid IS NULL""", p):
        uid = row["client_record_id"] or legacy_client(dict(tid=p["t"],bid=p["b"]),row["customer_id"])
        by_key.setdefault(("customer",uid),dict(kind="customer",uid=uid,
            revision=int(row["record_version"]),fields=fields(row)))
    mapped = {str(r["host_key"]) for r in fetch(db, """SELECT host_key FROM syn_replica_identity
        WHERE tenant_id=:t AND branch_id=:b AND entity_kind='inv_branch_item'""",p)}
    for row in fetch(db, """SELECT product_id,record_version FROM mst_branch_products
        WHERE tenant_id=:t AND branch_id=:b""",p):
        key = f"{p['b']}:{row['product_id']}"
        if key not in mapped:
            uid = "host:bi:"+key
            by_key.setdefault(("inv_branch_item",uid),dict(kind="inv_branch_item",uid=uid,
                revision=int(row["record_version"] or 1)))
    revisions = list(by_key.values())
    for r in fetch(db, """SELECT l.aggregate_kind kind,l.aggregate_uid uid,l.event_body
        FROM ops_replica_log l JOIN syn_replica_identity i ON i.tenant_id=l.tenant_id
        AND i.branch_id=l.branch_id AND i.entity_kind=l.aggregate_kind AND i.entity_uid=l.aggregate_uid
        AND i.server_revision=l.result_revision WHERE l.tenant_id=:t AND l.branch_id=:b
        AND l.aggregate_kind IN ('customer','supplier','inv_unit','inv_category','inv_product')
        AND l.result_code='APPLIED' AND l.event_body IS NOT NULL""",p):
        by_key[(r["kind"],r["uid"])]["fields"] = fields(json.loads(r["event_body"]))
    return dict(bills=bills, revisions=revisions)


def catalog_comparison(db, p, revisions):
    """Mirror POS snapshot keys for display only. Never authorize recovery from these."""
    index = {(r["kind"], r["uid"]): r for r in revisions}
    # Units and categories are shared dictionaries. Products require branch membership.
    for kind, prefix, source in (
        ("inv_unit", "host:unit:", "SELECT unit_id AS id FROM mst_units"),
        ("inv_category", "host:cat:", "SELECT category_id AS id FROM mst_categories"),
        ("inv_product", "host:item:", """SELECT m.product_id AS id FROM mst_products m
            JOIN mst_units u ON u.unit_id=m.unit_id
            JOIN mst_branch_products b ON b.product_id=m.product_id
            WHERE b.tenant_id=:t AND b.branch_id=:b"""),
    ):
        sql = f"""SELECT d.id FROM ({source}) d WHERE NOT EXISTS (
            SELECT 1 FROM syn_replica_identity i WHERE i.tenant_id=:t AND i.branch_id=:b
            AND i.entity_kind=:kind AND i.host_key=CAST(d.id AS CHAR))"""
        for row in fetch(db, sql, dict(p, kind=kind)):
            uid = prefix + str(row["id"])
            index.setdefault((kind, uid), dict(kind=kind, uid=uid, revision=1))
    kind = "regional_name_product"
    for row in fetch(db, """SELECT r.record_uid, r.record_version FROM mst_regional_names r
        WHERE r.tenant_id=:t AND r.branch_id=:b AND r.entity_type='PRODUCT'
        AND (r.deleted_at_ms IS NOT NULL OR EXISTS (
            SELECT 1 FROM mst_branch_products b LEFT JOIN syn_replica_identity i
            ON i.tenant_id=b.tenant_id AND i.branch_id=b.branch_id AND i.entity_kind='inv_product'
            AND i.host_key=CAST(b.product_id AS CHAR)
            WHERE b.tenant_id=:t AND b.branch_id=:b
            AND (r.entity_uid=CONCAT('host:item:',b.product_id) OR r.entity_uid=i.entity_uid)))""", p):
        uid = row["record_uid"]
        index[(kind, uid)] = dict(kind=kind, uid=uid, revision=int(row["record_version"]))
    return list(index.values())


def ticket(actor):
    return URLSafeTimedSerializer(auth.secret(), salt="sync-review:"+guard()+":"+actor["session_id"])


def register(bp, authenticated, body):
    root = "/sync-console"
    bp.get(root + "/branches")(authenticated()(branches))
    path = root + "/<int:tid>/<int:bid>"

    @bp.get(path)
    @authenticated()
    def branch_summary(db, actor, tid, bid):
        p, ctx = context(db, tid, bid)
        return dict(head=ctx["replica_head_seq"], devices=[
            dict(id=str(d["device_id"]), label=d["device_label"], active=active(d),
                 last=d["last_response"]) for d in inventory(db,p)])

    @bp.get(path + "/hosting")
    @authenticated()
    def branch_hosting(db, actor, tid, bid):
        p, ctx = context(db, tid, bid)
        report = hosting(db, p)
        report["revisions"] = comparison_revisions(catalog_comparison(db, p, report["revisions"]), bid)
        return dict(head=ctx["replica_head_seq"], **report)

    @bp.post(path + "/jobs")
    @authenticated()
    def launch(db, actor, tid, bid):
        p, ctx = context(db, tid, bid)
        data = body()
        kind = data.get("mode")
        require(kind in ("missing", "probe", "analyse", "refresh", "retry", "device", "hosting"), "Invalid request")
        require(ctx["branch_status"] == ctx["tenant_status"] == "active", "Branch is inactive")
        targets = [d for d in inventory(db,p) if active(d)]
        if kind == "analyse" and data.get("target") is not None:
            targets = [d for d in targets if str(d["device_id"]) == str(data["target"])]
            require(len(targets)==1, "Device not available")
        batches = {}
        if kind == "missing":
            require(data.get("confirm") is True and str(data.get("head")) == str(ctx["replica_head_seq"]),
                    "Branch changed. Analyse again.")
            tokens = data.get("proof")
            require(isinstance(tokens,list) and 1 <= len(tokens) <= 200,"Select up to 200 records")
            view = hosting(db,p)
            seen = {(r["kind"],r["uid"]) for r in view["revisions"]}
            seen.update(("sales_document",r["uid"]) for r in view["bills"])
            for token in tokens:
                try:
                    item = ticket(actor).loads(token,max_age=600)
                except (BadData,TypeError):
                    raise ApiError(409,"STALE_REVIEW","Analyse again before importing") from None
                key = item["kind"],item["uid"]
                require((item["t"],item["b"]) == (tid,bid) and item["head"] == ctx["replica_head_seq"]
                    and item["state"] == "PENDING" and item["base"] == 0 and key not in seen
                    and item.get("create"),"Record changed or already present. Analyse again.")
                seen.add(key)
                batches.setdefault((item["d"],item["inst"]),[]).append(item)
            targets = [d for d in targets if (d["device_id"],d["inst"]) in batches]
            require(len(targets)==len(batches),"Device activation changed")
        require(targets, "No activated devices")
        if kind in ("retry","refresh","device","hosting"):
            require(data.get("confirm") is True, "Confirm this action")
            require(str(data.get("head")) == str(ctx["replica_head_seq"]), "Branch changed. Analyse again.")
        proof = None
        if kind in ("retry","device","hosting"):
            try:
                proof = ticket(actor).loads(data.get("proof") or "", max_age=600)
            except BadData:
                raise ApiError(409, "STALE_REVIEW", "Analyse again before retrying") from None
            require((proof["t"],proof["b"]) == (tid,bid))
            targets = [d for d in targets if d["device_id"] == proof["d"] and d["inst"] == proof["inst"]]
            require(len(targets) == 1)
            rev = fetch(db, """SELECT server_revision FROM syn_replica_identity WHERE tenant_id=:t
                AND branch_id=:b AND entity_kind=:kind AND entity_uid=:uid""", {**p,**proof})
            current = rev[0]["server_revision"] if rev else 0
            if proof["kind"] == "sales_document" and kind != "retry":
                require(proof.get("chain") and (proof.get("hostable") if kind=="hosting" else proof.get("selectable")))
            if kind=="retry":
                require(proof["state"]=="PENDING" and current == proof["base"],
                        "Hosting has another version. Retry cannot overwrite it.")
            else:
                require(proof["head"] == ctx["replica_head_seq"] and (proof["selectable"]
                        or (kind=="hosting" and proof.get("hostable"))),
                        "Reanalyse before resolving this conflict")
        jobs = []
        for d in targets:
            did = int(d["device_id"])
            old = fetch(db, """SELECT request_uid FROM ops_device_commands WHERE tenant_id=:t
                AND branch_id=:b AND device_id=:d AND installation_uid=:inst AND status IN ('PENDING','CLAIMED')
                AND expires_ms>:now AND parameters_json LIKE :reason
                AND NOT (:analysis=1 AND query_id='device.upload_db_snapshot'
                    AND status='CLAIMED' AND claimed_ms IS NOT NULL
                    AND (claimed_ms<=:stale OR (created_ms<=:stale AND claimed_ms<=:grace)))
                ORDER BY created_ms DESC LIMIT 1""",
                # A killed client cannot claim the old snapshot twice. Allow a fresh
                # explicit analysis after the five-minute console window, without
                # replaying repairs or extending the old command authorization.
                {**p,"d":did,"inst":d["inst"],"now":now(),"reason":"%Console "+kind+" %",
                 "analysis":int(kind=="analyse"),"stale":now()-300000,"grace":now()-120000})
            if old:
                require(kind in ("probe","analyse","refresh"), "Request already queued. Check devices first.")
                job = old[0]
            elif kind == "analyse":
                job = devices.admin_create_device_db_snapshot(db,actor,did,dict(
                    include_backup=True,include_raw_db=False,ttl_seconds=1800,reason="Console analyse branch"))
            else:
                statements = []
                if kind == "refresh":
                    statements.append(resolution.reconcile_renumbered_lines(tid,bid,did,d["inst"]))
                if kind == "missing":
                    group = batches[(did,d["inst"])]
                    for start in range(0,len(group),20):
                        chunk = group[start:start+20]
                        matches = " OR ".join(["(record_uid=? AND request_hash=? AND aggregate_kind=? AND aggregate_uid=?)"]*len(chunk))
                        statements.append(dict(sql="""UPDATE syn_replica_commands SET next_attempt_ms=NULL
                            WHERE branch_id IN (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)
                            AND installation_uid=? AND state='PENDING' AND deleted_at_ms IS NULL
                            AND base_revision=0 AND (""" + matches + ")",
                            args=[str(tid),str(bid),d["inst"],*[x[k] for x in chunk for k in ("op","hash","kind","uid")]]))
                if kind in ("hosting","device"):
                    if proof["kind"] == "sales_document":
                        require(proof.get("snapshot"), "Refresh the device snapshot")
                        snapshot = job_progress(db, actor, tid, bid, proof["snapshot"])
                        require(isinstance(snapshot, tuple) and snapshot[1]["device_id"] == did
                                and snapshot[1]["installation_uid"] == proof["inst"])
                        try:
                            proof["restore_hosting"] = kind == "hosting"
                            load_backup(snapshot[1], ctx, reviewed=proof)
                        except ApiError:
                            raise
                        except Exception:
                            raise ApiError(409,"BACKUP_UNAVAILABLE","Request a fresh analysis.") from None
                        saved = fetch(db, """SELECT event_body FROM ops_replica_log
                            WHERE tenant_id=:t AND branch_id=:b AND aggregate_kind='sales_document'
                            AND aggregate_uid=:uid AND result_revision=:rev AND result_code='APPLIED'
                            AND change_seq IS NOT NULL AND deleted_at_ms IS NULL""",
                            {**p, "uid":proof["uid"], "rev":current})
                        require(len(saved)==1 and saved[0]["event_body"] and proof.get("raw"),
                                "Complete bill history required")
                        try:
                            event = json.loads(saved[0]["event_body"])
                            if kind == "hosting":
                                from .hosting_sale import restore
                                bill, = [x for x in hosting(db,p)["bills"] if x["uid"]==proof["uid"]]
                                prices = fetch(db, """SELECT record_uid,party_uid,item_uid,unit_price_paise,
                                    source_sale_uid,actor_uid,record_version,modified_at_ms,deleted_at_ms
                                    FROM mst_customer_item_prices WHERE tenant_id=:t AND branch_id=:b
                                    AND source_sale_uid=:uid""", {**p,"uid":proof["uid"]})
                                for pair in proof["price_keys"]:
                                    prices.extend(fetch(db, """SELECT record_uid,party_uid,item_uid,unit_price_paise,
                                        source_sale_uid,actor_uid,record_version,modified_at_ms,deleted_at_ms
                                        FROM mst_customer_item_prices WHERE tenant_id=:t AND branch_id=:b
                                        AND party_uid=:party_uid AND item_uid=:item_uid AND source_sale_uid<>:uid""",
                                        {**p,**pair,"uid":proof["uid"]}))
                                statements = restore(proof,event,bill,prices,now())
                            else:
                                resolution.prepare_edit(proof, event, now())
                        except (KeyError, TypeError, ValueError, AttributeError):
                            raise ApiError(409,"STALE_REVIEW","Incomplete bill history. Analyse again.") from None
                    if not statements:
                        statements = resolution.statements(proof,kind,current,now())
                    if kind == "device":
                        # Android rawInsert returns last_insert_id even for some no-op inserts.
                        statements.append(dict(sql="SELECT changes() AS inserted",args=[]))
                        statements.extend(resolution.align_lines(proof, statements[1]["args"][0]))
                elif proof:
                    statements.append(dict(sql="""UPDATE syn_replica_commands SET next_attempt_ms=NULL
                        WHERE branch_id IN (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)
                        AND installation_uid=? AND record_uid=? AND request_hash=? AND aggregate_kind=?
                        AND aggregate_uid=? AND base_revision=? AND state='PENDING' AND deleted_at_ms IS NULL""",
                        args=[str(tid),str(bid),d["inst"],proof["op"],proof["hash"],proof["kind"],proof["uid"],proof["base"]]))
                statements.append(dict(sql="""SELECT COUNT(*) pending,
                    COALESCE(SUM(CASE WHEN state!='PENDING' THEN 1 ELSE 0 END),0) held,
                    (SELECT COUNT(*) FROM syn_queue WHERE direction='PUSH' AND branch_uid=? AND status!='SYNCED') legacy,
                    (SELECT MAX(applied_seq) FROM syn_replica_checkpoints WHERE stream_key='general'
                     AND installation_uid=? AND snapshot_uid IS NOT NULL AND confirmed_ms IS NOT NULL AND branch_id IN
                     (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)) cursor_seq
                    FROM syn_replica_commands WHERE state!='APPLIED' AND deleted_at_ms IS NULL
                    AND branch_id IN (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)""",
                    args=[str(bid),d["inst"],str(tid),str(bid),str(tid),str(bid)]))
                restoring = kind=="hosting" and proof["kind"]=="sales_document"
                if restoring:
                    from .hosting_sale import packetize
                    statements[-1] = dict(sql="""SELECT count(*) pending,coalesce(sum(state!='PENDING'),0) held,
                        0 legacy,NULL cursor_seq FROM syn_replica_commands WHERE state!='APPLIED'
                        AND deleted_at_ms IS NULL AND branch_id=(SELECT branch_id FROM pos_sales WHERE sale_id=?)""",
                        args=[proof["sale_id"]])
                    for packet in packetize(statements,proof,now()):
                        staged = devices.admin_create_device_sqlite_repair(db,actor,did,dict(
                            statements=packet,trigger_sync=False,reset_checkpoints=False,
                            ttl_seconds=120,reason="Console bill data"))
                        require((staged["tenant_id"],staged["branch_id"],staged["installation_uid"]) ==
                                (tid,bid,d["inst"]))
                        check_size(db,staged)
                        # Inbox FIFO orders by created_ms, including on fast hosts.
                        time.sleep(0.002)
                job = devices.admin_create_device_sqlite_repair(db,actor,did,dict(
                    statements=statements,trigger_sync=kind!="probe" and not restoring,reset_checkpoints=False,
                    # A sleeping Android client may poll only on its 15-minute job.
                    # Never extend the authorization window for repairs.
                    ttl_seconds=1800 if kind in ("probe","refresh") else 120,reason="Console "+kind+" branch"))
                if restoring:
                    check_size(db,job)
            if not old:
                require((job["tenant_id"],job["branch_id"],job["installation_uid"]) == (tid,bid,d["inst"]))
            auth.audit(db,"sync."+kind,str(job["request_uid"]),"queued",actor)
            jobs.append(dict(id=str(did),request=job["request_uid"]))
        return dict(jobs=jobs)

    def check_size(db, job):
        row, = fetch(db,"SELECT length(signed_envelope) n FROM ops_device_commands WHERE request_uid=:r",
                     {"r":job["request_uid"]})
        require(row["n"] < 15800, "Bill exceeds device response limit")

    def job_progress(db,actor,tid,bid,rid):
        p,ctx=context(db,tid,bid)
        jobs=fetch(db,"""SELECT c.device_id,c.request_uid,c.query_id,c.status,c.completed_ms,c.expires_ms,
            c.installation_uid,c.result_json,c.parameters_json FROM ops_device_commands c JOIN org_devices d
            ON c.device_id=d.device_id AND d.tenant_id=c.tenant_id AND d.branch_id=c.branch_id
            AND c.installation_uid=d.installation_instance_id WHERE c.tenant_id=:t AND c.branch_id=:b
            AND c.request_uid=:rid AND d.status='active' AND d.revoked_at IS NULL""",{**p,"rid":rid})
        require(len(jobs)==1)
        j=jobs[0]
        reason=json.loads(j["parameters_json"]).get("reason","")
        require(reason in {"Console "+k+" branch" for k in ("probe","analyse","retry","refresh","device","hosting","missing")})
        if j["status"]!="COMPLETED":
            return {"status":"EXPIRED" if j["expires_ms"]<now() else j["status"]}
        require(j["completed_ms"] >= now()-600000,"Snapshot expired. Analyse again.")
        result=dict(status="COMPLETED",at=j["completed_ms"],head=ctx["replica_head_seq"])
        if j["query_id"]=="device.sqlite_repair":
            rows=json.loads(j["result_json"])["rows"]
            require(rows and all(r.get("ok") is True for r in rows),"Device rejected this check")
            stats=rows[-1]["rows"][0]
            result["stats"]={k:stats[k] for k in ("pending","held","legacy","cursor_seq")}
            if len(rows)>1 and reason!="Console refresh branch":
                result["matched"]=rows[0].get("affected_rows",0)>0
                if reason=="Console device branch":
                    result["matched"] = (result["matched"] and len(rows) >= 4
                        and rows[2].get("rows")==[{"inserted":1}]
                        and (len(rows)==4 or (
                            len(rows)==8 and rows[3].get("kind")=="INSERT"
                            and rows[4].get("affected_rows",0)>0
                            and rows[5].get("affected_rows")==rows[6].get("affected_rows")==1)
                            or all(r.get("affected_rows")==1 for r in rows[3:-1])))
                elif reason=="Console hosting branch":
                    if len(rows)>3 and rows[-2].get("kind")=="DELETE":
                        # The last two writes remove one pull marker and 1-3 data packets.
                        result["matched"] = (result["matched"] and rows[-3].get("kind")=="DELETE"
                            and rows[-3].get("affected_rows")==1 and 1<=rows[-2].get("affected_rows",0)<=3)
                    else:
                        result["matched"]=result["matched"] and rows[-2].get("affected_rows")==1
            if reason=="Console missing branch":
                result["matched"]=all(r.get("affected_rows",0)>0 for r in rows[:-1])
            return result
        require(j["query_id"]=="device.upload_db_snapshot" and reason=="Console analyse branch")
        return result,j,ctx

    @bp.get(path + "/jobs/<rid>")
    def console_result(tid,bid,rid):
        # Release the platform account lock before any R2 or SQLCipher IO.
        from app.core.response import success
        with auth.transaction() as db:
            actor = auth.authenticate(db)
            data = job_progress(db,actor,tid,bid,rid)
            if isinstance(data,dict):
                return success(data)
            result,job,ctx = data
            auth.audit(db,"sync.read",rid,"requested",actor)
        try:
            report = load_backup(job,ctx)
        except ApiError:
            raise
        except Exception:
            raise ApiError(409,"BACKUP_UNAVAILABLE","Cannot verify this snapshot. Request a fresh analysis.") from None
        signer = ticket(actor)
        for cmd in report["commands"]:
            op, digest = cmd.pop("op"), cmd.pop("request_hash")
            if cmd["state"]=="PENDING" or (cmd["state"]=="CONFLICT" and (cmd.get("selectable") or cmd.get("hostable"))):
                cmd["proof"] = signer.dumps(dict(t=tid,b=bid,d=job["device_id"],inst=job["installation_uid"],
                    snapshot=rid,kind=cmd["kind"],uid=cmd["uid"],op=op,hash=digest,base=cmd["base_revision"],
                    state=cmd["state"],create=cmd.get("create",False),chain=cmd.pop("chain",None),amount=cmd.get("amount"),head=ctx["replica_head_seq"],selectable=cmd.get("selectable",False),
                    hostable=cmd.get("hostable",False),local_revision=cmd.get("local_revision")))
        return success({**result,"report":report})
