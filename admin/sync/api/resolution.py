"""Construct bounded device requests. Never accept SQL or replacement values from a browser."""
from uuid import uuid4
import hashlib
import json
from .analysis import require

EDITABLE = {"customer", "supplier", "inv_product", "inv_category", "inv_unit", "inv_branch_item"}
DISPLAY = {"name", "customer_name", "supplier_name", "category_name", "product_name",
           "item_name", "unit_name", "unit_code", "category_code", "product_code",
           "status", "is_active", "deleted", "sort_order", "barcode", "item_code", "selling_price_paise", "is_available"}


def fields(data):
    if not isinstance(data, dict):
        return {}
    values = data.get("fields", data)
    if not isinstance(values, dict):
        return {}
    return {k: str(v)[:180] for k, v in values.items() if k in DISPLAY and v is not None}


def approve_sale(chain, bill):
    """Sign only complete posted edits matching the displayed tablet projection."""
    if not chain or len(chain) > 8 or bill["status"] != "POSTED" or chain[0][0]["state"] != "CONFLICT":
        return
    first = chain[0][0]
    reviewed = []
    try:
        for offset, (cmd, raw) in enumerate(chain):
            body = json.loads(raw)
            if (cmd["state"] != ("PENDING" if offset else "CONFLICT")
                    or cmd["base_revision"] != first["base_revision"] + offset
                    or hashlib.sha256(raw.encode()).hexdigest() != cmd["request_hash"]
                    or body.get("force_overwrite") or body["action"] != "EDIT_POSTED_BILL"
                    or body["canonical_graph"]["version"] != 1):
                return
            reviewed.append([cmd["op"],cmd["request_hash"],cmd["base_revision"],cmd["state"]])
        rows = body["canonical_graph"]["rows"]
        def active(table):
            return [e["row"] for e in rows if e["table"] == table and e["row"].get("deleted_at_ms") is None]
        sale, = active("pos_sales")
        if (sale["sale_uid"] != bill["uid"] or sale["status"] != "POSTED"
                or sale["total_paise"] != bill["amount"] or sale["sale_no"] != bill["label"]):
            return
        lines = sorted((r["line_no"],r["item_name_snapshot"],r["qty_milli"],r["unit_price_paise"],
                        r["line_total_paise"]) for r in active("pos_sale_lines"))
        payments = sorted((r["method"],r["payment_status"],r["amount_paise"]) for r in active("fin_payments"))
        if not lines or lines != sorted((r["number"],r["name"],r["qty"],r["price"],r["amount"]) for r in bill["lines"]):
            return
        if not payments or payments != sorted((r["method"],r["status"],r["amount"]) for r in bill["payments"]):
            return
    except (KeyError, TypeError, ValueError, AttributeError):
        return
    first.update(selectable=True, chain=reviewed, amount=bill["amount"])


def prepare_edit(proof, saved, stamp):
    """Carry forward peer history without editing posted prices in place."""
    body = json.loads(proof["raw"])
    require(hashlib.sha256(proof["raw"].encode()).hexdigest() == proof["chain"][-1][1])
    rows = body["canonical_graph"]["rows"]
    history = saved["canonical_graph"]["rows"]

    def lines(graph):
        headers = [e["row"] for e in graph if e["table"] == "pos_sales"]
        require(len(headers) == 1 and headers[0]["sale_uid"] == proof["uid"]
                and headers[0]["status"] == "POSTED")
        result = {e["uid_val"]:e for e in graph if e["table"] == "pos_sale_lines"}
        require(result and all(e["row"]["sale_uid"] == proof["uid"] for e in result.values()))
        return result

    prior, local = lines(history), lines(rows)
    for key in prior.keys() & local.keys():
        old, new = prior[key]["row"], local[key]["row"]
        require(all(old.get(k) == new.get(k) for k in (
            "line_no","item_uid","qty_milli","unit_price_paise","discount_paise","tax_paise","line_total_paise"))
            and (old.get("deleted_at_ms") is None or new.get("deleted_at_ms") is not None),
            "Posted line changed in place. Review this bill.")
    missing = prior.keys() - local.keys()

    def movements(graph):
        return {e["uid_val"] for e in graph if e["table"] == "inv_stock_movements"}
    require(movements(history) <= movements(rows), "Stock history differs. Review stock before retrying.")
    if not missing:
        return
    occupied = {e["row"]["line_no"] for e in prior.values()}
    next_no = max(occupied | {e["row"]["line_no"] for e in local.values()})
    moves = []
    for key, entry in local.items():
        line = entry["row"]
        if key not in prior and line["line_no"] in occupied:
            next_no += 1
            moves.append((key, line["line_no"], next_no))
            line["line_no"] = next_no
    for key in sorted(missing):
        entry = prior[key]
        entry["deleted"] = True
        entry["row"]["deleted_at_ms"] = entry["row"].get("deleted_at_ms") or stamp
        rows.append(entry)
    encoded = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    require(len(rows) <= 512 and len(encoded.encode()) <= 512*1024 and len(moves) <= 20,
            "Bill exceeds recovery limits")
    proof.update(replacement=encoded, moves=moves)


def align_lines(proof, operation):
    moves = proof.get("moves", [])
    if not moves:
        return []
    # These line numbers belong to the requeued v2 edit. Use the same
    # transaction-local PULL marker as POS so v1 triggers cannot echo it.
    marker = "review-lines-" + str(uuid4())
    branch = str(proof["b"])
    start = dict(sql="""INSERT INTO syn_queue
        (event_uid,direction,table_name,record_uid,changes_json,device_uid,branch_uid,created_at,status)
        SELECT ?,'PULL','pos_sale_lines',?,'{}',?,?,0,'APPLYING' WHERE changes()=1""",
        args=[marker,operation,str(proof["d"]),branch])
    cases = " ".join("WHEN ? THEN ?" for _ in moves)
    update = dict(sql=f"""UPDATE pos_sale_lines SET line_no=CASE sale_line_uid {cases} END
        WHERE changes()=1 AND sale_line_uid IN ({",".join("?" for _ in moves)}) AND sale_id IN (
          SELECT s.sale_id FROM pos_sales s JOIN org_branches b ON b.branch_id=s.branch_id
          JOIN syn_replica_commands c ON c.branch_id=s.branch_id AND c.aggregate_uid=s.sale_uid
          WHERE b.tenant_uid=? AND b.branch_uid=? AND s.sale_uid=? AND c.installation_uid=?
          AND c.record_uid=? AND c.aggregate_kind='sales_document' AND c.state='PENDING'
          AND c.deleted_at_ms IS NULL)""",
        args=[*[v for key,_,new in moves for v in (key,new)],*[key for key,_,_ in moves],
              str(proof["t"]),branch,proof["uid"],proof["inst"],operation])
    # Roll back the entire repair if even one expected move failed.
    check = dict(sql="""UPDATE syn_queue SET status=CASE WHEN changes()=? THEN 'SYNCED' ELSE NULL END
        WHERE event_uid=? AND direction='PULL' AND status='APPLYING'""",args=[len(moves),marker])
    finish = dict(sql="""DELETE FROM syn_queue WHERE event_uid=? AND direction='PULL'
        AND record_uid=? AND status='SYNCED'""",args=[marker,operation])
    return [start,update,check,finish]


def reconcile_renumbered_lines(tenant, branch, device, installation):
    """Repair only legacy echoes of already acknowledged Admin line moves."""
    return dict(sql="""UPDATE syn_queue SET status='SYNCED'
        WHERE branch_uid=? AND device_uid=? AND table_name='pos_sale_lines'
        AND direction='PUSH' AND status='PENDING'
        AND CASE WHEN json_valid(changes_json) THEN
          json_extract(changes_json,'$.op')='UPDATE'
          AND json_extract(changes_json,'$.old.line_no')<json_extract(changes_json,'$.new.line_no')
          AND json_remove(json_extract(changes_json,'$.old'),'$.line_no')=
              json_remove(json_extract(changes_json,'$.new'),'$.line_no')
          AND json_extract(changes_json,'$.new.sale_line_uid')=record_uid
          AND EXISTS (
            SELECT 1 FROM pos_sale_lines l JOIN pos_sales s ON s.sale_id=l.sale_id
            JOIN org_branches b ON b.branch_id=s.branch_id
            JOIN syn_replica_commands c ON c.branch_id=s.branch_id AND c.aggregate_uid=s.sale_uid
            JOIN syn_replica_identity i ON i.branch_id=s.branch_id AND i.entity_uid=s.sale_uid
                AND i.entity_kind=c.aggregate_kind AND i.server_revision=c.base_revision+1
            JOIN syn_replica_commands old ON old.branch_id=c.branch_id AND old.installation_uid=c.installation_uid
                AND old.aggregate_kind=c.aggregate_kind AND old.aggregate_uid=c.aggregate_uid
                AND old.state='CONFLICT' AND old.deleted_at_ms=c.modified_at_ms AND old.base_revision<c.base_revision
            JOIN json_each(CASE WHEN json_valid(c.command_body) THEN c.command_body END,'$.canonical_graph.rows') g
            WHERE b.tenant_uid=? AND b.branch_uid=? AND c.installation_uid=?
              AND c.aggregate_kind='sales_document' AND c.state='APPLIED' AND c.deleted_at_ms IS NULL
              AND l.sale_line_uid=syn_queue.record_uid AND l.line_no=json_extract(changes_json,'$.new.line_no')
              AND json_extract(g.value,'$.table')='pos_sale_lines'
              AND json_extract(g.value,'$.uid_val')=l.sale_line_uid
              AND json_extract(g.value,'$.row.sale_uid')=s.sale_uid
              AND json_extract(g.value,'$.row.line_no')=l.line_no
              AND NOT EXISTS (SELECT 1 FROM syn_replica_commands x WHERE x.branch_id=c.branch_id
                AND x.aggregate_kind=c.aggregate_kind AND x.aggregate_uid=c.aggregate_uid
                AND x.deleted_at_ms IS NULL AND (x.state!='APPLIED' OR x.local_seq>c.local_seq))
          ) END""",args=[str(branch),str(device),str(tenant),str(branch),installation])


def statements(proof, mode, revision, stamp):
    if proof["kind"] == "sales_document":
        require(mode == "device" and proof.get("chain") and proof.get("selectable")
                and revision > proof["base"], "Review this bill again")
        chain = proof["chain"]
        # Freeze the reviewed set before updating any row. Never replay earlier edits.
        terms = " OR ".join(["(record_uid=? AND request_hash=? AND base_revision=? AND state=?)"]*len(chain))
        sql = """UPDATE syn_replica_commands SET deleted_at_ms=?,modified_at_ms=?
            WHERE rowid IN (SELECT candidate FROM (SELECT c.rowid candidate,COUNT(*) OVER () n FROM syn_replica_commands c
            JOIN org_branches b ON b.branch_id=c.branch_id
            WHERE b.tenant_uid=? AND b.branch_uid=? AND c.installation_uid=?
            AND c.aggregate_kind='sales_document' AND c.aggregate_uid=? AND c.deleted_at_ms IS NULL
            AND (""" + terms + """) AND (SELECT COUNT(*) FROM syn_replica_commands x
              WHERE x.branch_id=c.branch_id AND x.aggregate_kind=c.aggregate_kind
              AND x.aggregate_uid=c.aggregate_uid AND x.deleted_at_ms IS NULL AND x.state!='APPLIED')=?
            AND NOT EXISTS (SELECT 1 FROM syn_replica_commands x WHERE x.branch_id=c.branch_id
              AND x.aggregate_kind=c.aggregate_kind AND x.aggregate_uid=c.aggregate_uid
              AND x.state='APPLIED' AND x.local_seq>c.local_seq)
            AND EXISTS (SELECT 1 FROM pos_sales s WHERE s.branch_id=c.branch_id AND s.sale_uid=c.aggregate_uid
              AND s.total_paise=? AND s.status='POSTED' AND s.deleted_at_ms IS NULL)) WHERE n=?)"""
        args = [str(proof["t"]),str(proof["b"]),proof["inst"],proof["uid"]]
        moves = proof.get("moves", [])
        # Check original line numbers before archiving. Stale snapshots are no-ops.
        if moves:
            sql = sql.replace("AND s.total_paise=?", """AND (SELECT COUNT(*) FROM pos_sale_lines l
                JOIN json_each(?) m ON l.sale_line_uid=json_extract(m.value,'$[0]')
                AND l.line_no=json_extract(m.value,'$[1]') WHERE l.sale_id=s.sale_id)=?
                AND s.total_paise=?""")
        guard = [json.dumps(moves),len(moves)] if moves else []
        ops = [dict(sql=sql,args=[stamp,stamp,*args,*sum(chain,[]),len(chain),*guard,proof["amount"],len(chain)])]
        proof = dict(proof,op=chain[-1][0],hash=chain[-1][1])
        return ops + [requeue(proof,revision,stamp,len(chain))]
    return master_statements(proof,mode,revision,stamp)


def master_statements(proof, mode, revision, stamp):
    require(proof["state"] == "CONFLICT" and proof["kind"] in EDITABLE
            and revision > proof["base"] and mode in ("device","hosting"),
            "This conflict needs manual review")
    # Do nothing if a newer local operation or another unresolved edit exists.
    guard = """branch_id IN (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)
        AND installation_uid=? AND record_uid=? AND request_hash=? AND aggregate_kind=?
        AND aggregate_uid=? AND base_revision=? AND state='CONFLICT' AND deleted_at_ms IS NULL
        AND NOT EXISTS (SELECT 1 FROM syn_replica_commands x WHERE x.branch_id=syn_replica_commands.branch_id
          AND x.aggregate_kind=syn_replica_commands.aggregate_kind AND x.aggregate_uid=syn_replica_commands.aggregate_uid
          AND x.record_uid<>syn_replica_commands.record_uid AND x.deleted_at_ms IS NULL
          AND (x.state!='APPLIED' OR x.local_seq>syn_replica_commands.local_seq))"""
    args = [str(proof["t"]),str(proof["b"]),proof["inst"],proof["op"],proof["hash"],
            proof["kind"],proof["uid"],proof["base"]]
    ops = [dict(sql="UPDATE syn_replica_commands SET deleted_at_ms=?,modified_at_ms=? WHERE "+guard,
                args=[stamp,stamp,*args])]
    if mode == "device":
        # Archive and requeue the exact reviewed payload in one SQLite transaction.
        # Do not set force_overwrite. A racing server edit must conflict again.
        ops.append(requeue(proof,revision,stamp,1))
    else:
        ops.append(dict(sql="""UPDATE syn_replica_checkpoints SET snapshot_uid=NULL
            WHERE changes()=1 AND installation_uid=? AND stream_key='general' AND branch_id IN
            (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)""",
            args=[proof["inst"],*args[:2]]))
    return ops


def requeue(proof,revision,stamp,count):
    raw = proof.get("replacement")
    source = "?,?" if raw else "command_body,request_hash"
    values = [raw, hashlib.sha256(raw.encode()).hexdigest()] if raw else []
    return dict(sql=f"""INSERT INTO syn_replica_commands
            (branch_id,record_uid,installation_uid,local_seq,aggregate_kind,aggregate_uid,base_revision,
            actor_uid,policy_revision,function_key,command_body,request_hash,state,record_version,modified_at_ms)
            SELECT branch_id,?,installation_uid,(SELECT MAX(x.local_seq)+1 FROM syn_replica_commands x
             WHERE x.branch_id=c.branch_id AND x.installation_uid=c.installation_uid),
            aggregate_kind,aggregate_uid,?,actor_uid,policy_revision,function_key,{source},
            'PENDING',1,? FROM syn_replica_commands c WHERE changes()=? AND record_uid=?
            AND installation_uid=? AND deleted_at_ms=? AND request_hash=? AND branch_id IN
            (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)""",
            args=[str(uuid4()),revision,*values,stamp,count,proof["op"],proof["inst"],stamp,proof["hash"],str(proof["t"]),str(proof["b"])])
