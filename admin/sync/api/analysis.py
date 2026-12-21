"""Read only the approved projections of an authenticated branch backup."""
import gzip
import hashlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

from app.core.errors import ApiError
from app.integrations.r2 import get_r2_client, bucket_name, mutable_object_key

LIMIT = 64 * 1024 * 1024
MAX_ROWS = 25000


def require(condition, message="Backup failed integrity or scope checks"):
    if not condition:
        raise ApiError(409, "REVIEW_REQUIRED", message)


def unpack(blob, tenant, branch, device):
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        require(stream.read(4) == b"KMBA")
        size = int.from_bytes(stream.read(4), "big")
        require(0 < size <= 65536)
        files = json.loads(stream.read(size))["entries"]
        require(len(files) == 2 and files[0]["path"].startswith("db/")
                and files[1]["path"] == "manifest.json")
        length, meta = files[0]["size"], files[1]["size"]
        require(0 < length <= LIMIT and 0 < meta <= 65536)
        encrypted = stream.read(length)
        manifest = json.loads(stream.read(meta))
        require(not stream.read(1) and len(encrypted) == length == manifest["byte_size"])
        require([str(manifest[k]) for k in ("tenant_uid", "branch_uid", "device_id")]
                == list(map(str, (tenant, branch, device))))
        require(hashlib.sha256(encrypted).hexdigest() == manifest["sha256"])
        return encrypted


def comparison_revisions(rows, branch):
    """Mirror the snapshot setting UID without changing stored IDs or repair proofs."""
    prefix = f"setting:{branch}:"
    current = {r["uid"]: r["revision"] for r in rows
               if r["kind"] == "branch_settings" and r["uid"].startswith("bset:")}
    result = []
    for row in rows:
        uid = row["uid"]
        if row["kind"] == "branch_settings" and uid.startswith(prefix) and len(uid) > len(prefix):
            canonical = "bset:" + uid[len("setting:"):]
            if canonical not in current:
                row = dict(row, uid=canonical)
            elif row["revision"] == current[canonical]:
                continue
            # Keep both IDs visible if their revisions genuinely diverge.
        result.append(row)
    return result


def project(db, tenant, branch, installation, *, reviewed=None):
    def rows(sql, args=()):
        cursor = db.execute(sql, args)
        fields = [d[0] for d in cursor.description]
        data = cursor.fetchmany(MAX_ROWS + 1)
        require(len(data) <= MAX_ROWS, "Branch exceeds interactive scan limit. Nothing was changed.")
        return [dict(zip(fields, row)) for row in data]

    scope = rows("SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?",
                 (str(tenant), str(branch)))
    require(len(scope) == 1)
    bid = (scope[0]["branch_id"],)
    from .resolution import EDITABLE, fields
    commands = rows("""SELECT aggregate_kind kind,aggregate_uid uid,state,record_uid op,
        request_hash,base_revision, next_attempt_ms,command_body FROM syn_replica_commands
        WHERE branch_id=? AND deleted_at_ms IS NULL AND state!='APPLIED' ORDER BY base_revision,local_seq""", bid)
    sales = {}
    for cmd in commands:
        raw = cmd.pop("command_body")
        if cmd["kind"] == "sales_document":
            sales.setdefault(cmd["uid"], []).append((cmd, raw))
        if cmd["kind"] in EDITABLE:
            payload = json.loads(raw)
            cmd["fields"] = fields(payload)
            values = payload.get("fields",payload)
            cmd["selectable"] = bool(cmd["fields"] and not payload.get("force_overwrite")
                and payload.get("action") not in ("delete","remove","archive")
                and isinstance(values,dict) and not values.get("deleted") and not payload.get("canonical_graph")
                and hashlib.sha256(raw.encode()).hexdigest() == cmd["request_hash"])
    legacy = rows("""SELECT COUNT(*) n FROM syn_queue WHERE branch_uid=?
        AND direction='PUSH' AND status!='SYNCED'""", (str(branch),))[0]["n"]
    cursors = rows("""SELECT stream_key,applied_seq,confirmed_ms FROM syn_replica_checkpoints
        WHERE branch_id=? AND installation_uid=? AND snapshot_uid IS NOT NULL
        AND stream_key IN ('general','page:sales') ORDER BY applied_seq DESC""", (*bid,installation))
    bills = rows("""SELECT s.sale_uid uid,s.sale_no label,s.total_paise amount,s.status,
        s.sync_status sync,COALESCE(i.server_revision,0) revision
        FROM pos_sales s LEFT JOIN syn_replica_identity i ON i.branch_id=s.branch_id
        AND i.entity_kind='sales_document' AND i.entity_uid=s.sale_uid
        WHERE s.branch_id=? AND s.deleted_at_ms IS NULL""", bid)
    for bill in bills:
        bill["lines"], bill["payments"] = [], []
    index = {b["uid"]: b for b in bills}
    for line in rows("""SELECT s.sale_uid uid,l.line_no number,l.item_name_snapshot name,
        l.qty_milli qty,l.unit_price_paise price,l.line_total_paise amount
        FROM pos_sale_lines l JOIN pos_sales s ON l.sale_id=s.sale_id
        WHERE s.branch_id=? AND s.deleted_at_ms IS NULL AND l.deleted_at_ms IS NULL
        ORDER BY l.line_no""", bid):
        index[line.pop("uid")]["lines"].append(line)
    for pay in rows("""SELECT s.sale_uid uid,p.method,p.payment_status status,p.amount_paise amount
        FROM fin_payments p JOIN pos_sales s ON p.sale_id=s.sale_id AND p.branch_id=s.branch_id
        WHERE s.branch_id=? AND s.deleted_at_ms IS NULL AND p.deleted_at_ms IS NULL
        ORDER BY p.method,p.payment_status,p.amount_paise""", bid):
        index[pay.pop("uid")]["payments"].append(pay)
    for cmd in commands:
        if (cmd["kind"] in EDITABLE and cmd.get("selectable") and cmd["state"]=="PENDING"
                and cmd["base_revision"]==0 and not cmd["uid"].startswith("host:")):
            cmd["create"]=True
    for uid, chain in sales.items():
        if uid in index:
            if len(chain)==1 and chain[0][0]["state"]=="PENDING" and chain[0][0]["base_revision"]==0:
                cmd, raw = chain[0]
                payload = json.loads(raw)
                if (payload.get("canonical_graph") and not payload.get("force_overwrite")
                        and payload.get("action") not in ("EDIT_POSTED_BILL","void_bill")
                        and hashlib.sha256(raw.encode()).hexdigest()==cmd["request_hash"]):
                    cmd["create"]=True
            from .resolution import approve_sale
            approve_sale(chain, index[uid])
            from .hosting_sale import review
            review(chain, index[uid])
            if reviewed is not None and uid == reviewed["uid"]:
                require(chain[0][0].get("chain") == reviewed["chain"], "Bill changed. Analyse again.")
                reviewed["raw"] = chain[-1][1]
                if reviewed.get("restore_hosting"):
                    require(chain[0][0].get("hostable") and not legacy)
                    reviewed["sale_id"] = rows("SELECT sale_id FROM pos_sales WHERE branch_id=? AND sale_uid=?",
                                               (*bid,uid))[0]["sale_id"]
                    reviewed["price_keys"] = rows("""SELECT party_uid,item_uid FROM mst_customer_item_prices
                        WHERE branch_id=? AND source_sale_uid=? AND deleted_at_ms IS NULL""", (*bid,uid))
    revisions = rows("""SELECT entity_kind kind,entity_uid uid,server_revision revision
        FROM syn_replica_identity WHERE branch_id=? AND entity_kind NOT LIKE 'row:%'
        AND entity_kind!='sales_document'""", bid)
    return dict(bills=bills, commands=commands, cursors=cursors, legacy=legacy,
                revisions=comparison_revisions(revisions, branch))


def load_backup(job, ctx, *, reviewed=None):
    from app.core.database import current_db_env
    result = json.loads(job["result_json"])["rows"][0]
    if result.get("ok") is False:
        # Never display arbitrary exception text, signed URLs or local paths.
        network = result.get("error") in {
            f"Snapshot failed ({kind})" for kind in (
                "_ClientSocketException", "SocketException", "ClientException",
                "HandshakeException", "TimeoutException", "BackendHttpError",
            )
        }
        message = ("Backup upload interrupted. Check connectivity and analyse again."
                   if network else "Device could not create or upload its backup. Analyse again.")
        raise ApiError(409, "SNAPSHOT_UNAVAILABLE", message)
    require(result.get("ok") is True and result.get("bucket") == bucket_name())
    # The hosting Python environment is shared. Keep optional native wheels
    # outside the document root in the selected environment's private path.
    private = Path.home() / ".kallah-private" / "admin-sync" / current_db_env()
    sys.path.insert(0, str(private))
    try:
        from sqlcipher3 import dbapi2 as cipher
    except ImportError:
        raise ApiError(503, "CIPHER_REQUIRED", "SQLCipher is unavailable on this API host. Live queue checks still work.") from None
    finally:
        sys.path.remove(str(private))
    tenant, branch, device = ctx["tenant_id"], ctx["branch_id"], job["device_id"]
    def code(field, default):
        return re.sub(r"[^A-Za-z0-9_-]+", "-", str(ctx[field] or default)).strip("-") or default
    prefix = mutable_object_key("tenants/" + code("tenant_code", f"T{tenant}") + "-"
                                + code("branch_code", f"B{branch}") + "/device-db-snapshots/")
    key = result["backup_r2_key"]
    short = re.sub(r"[^A-Za-z0-9]", "", job["request_uid"])[:8]
    require(key.startswith(prefix) and re.fullmatch(
        r"\d{4}-\d{2}/\d{8}_\d{6}_DEV-%s_%s/device_%s\.kallahbackup" % (device, short, device),
        key[len(prefix):]))
    obj = get_r2_client().get_object(Bucket=bucket_name(), Key=key)
    try:
        require(0 < obj["ContentLength"] <= LIMIT, "Backup exceeds the 64 MiB interactive limit")
        blob = obj["Body"].read(LIMIT + 1)
        require(hashlib.sha256(blob).hexdigest() == result["backup_sha256"])
        raw = unpack(blob, tenant, branch, device)
    finally:
        obj["Body"].close()
    with tempfile.TemporaryDirectory(prefix="kallah-review-") as folder:
        path = Path(folder) / "snapshot.db"
        path.write_bytes(raw)
        db = cipher.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            secret = hashlib.sha256(f"kallah-branch-backup-v1|{tenant}|{branch}".encode()).hexdigest()
            db.execute("PRAGMA key = \"x'" + secret + "'\"")
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            require(db.execute("PRAGMA cipher_version").fetchone())
            require(db.execute("PRAGMA quick_check").fetchone() == ("ok",))
            return project(db, tenant, branch, job["installation_uid"], reviewed=reviewed)
        finally:
            db.close()
