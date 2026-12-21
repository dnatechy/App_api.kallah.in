"""Restore a reviewed cash sale from hosting on exactly one installation."""
import hashlib
import json
import uuid

from .analysis import require

TABLES = {"pos_sales", "pos_sale_lines", "fin_payments", "mst_customer_item_prices"}


def review(chain, bill):
    if not 1 <= len(chain) <= 8 or bill["status"] != "POSTED":
        return
    for cmd, raw in chain:
        body = json.loads(raw)
        rows = body.get("canonical_graph", {}).get("rows", [])
        if (cmd["state"] not in ("PENDING", "CONFLICT") or cmd["base_revision"] < 1
                or body.get("action") not in ("post", "EDIT_POSTED_BILL")
                or hashlib.sha256(raw.encode()).hexdigest() != cmd["request_hash"]
                or not rows or any(e["table"] not in TABLES for e in rows)
                or [e["row"]["sale_uid"] for e in rows if e["table"] == "pos_sales"] != [bill["uid"]]):
            return
    first = chain[0][0]
    first.update(hostable=True, amount=bill["amount"], local_revision=bill["revision"],
                 chain=[[c["op"], c["request_hash"], c["base_revision"], c["state"]] for c, _ in chain])


def restore(proof, saved, host, prices, stamp):
    uid, rev, chain = proof["uid"], host["revision"], proof["chain"]
    require(proof.get("hostable") and chain and host["uid"] == uid
            and rev >= max(proof["base"], proof["local_revision"]) and rev > 0,
            "Hosting changed. Analyse again.")
    graph = saved["canonical_graph"]["rows"]
    require(all(e["table"] in TABLES for e in graph), "Linked ledger needs manual review")
    def active(table):
        return [e["row"] for e in graph if e["table"] == table
                and not e.get("deleted") and e["row"].get("deleted_at_ms") is None]
    h, = active("pos_sales")
    lines = active("pos_sale_lines")
    pays = active("fin_payments")
    draft = h["status"] == "DRAFT"
    require(h["sale_uid"] == uid and not h.get("resource_uid")
            and h["status"] in ("POSTED", "DRAFT") and host["status"] == h["status"]
            and host["amount"] == h["total_paise"] and lines
            and all(l["sale_uid"] == uid for l in lines)
            and len({l["sale_line_uid"] for l in lines}) == len(lines)
            and len({l["line_no"] for l in lines}) == len(lines)
            and sorted((l["item_name_snapshot"],l["qty_milli"],l["unit_price_paise"],l["line_total_paise"]) for l in lines)
            == sorted((l["name"],l["qty"],l["price"],l["amount"]) for l in host["lines"]),
            "Bill and hosting history differ. No changes sent.")
    require((draft and not pays and not host["payments"]) or
            (not draft and len(pays)==1 and pays[0]["sale_uid"]==uid
             and not pays[0].get("cash_session_uid") and pays[0]["method"]=="CASH"
             and pays[0]["payment_status"]=="CONFIRMED" and pays[0]["amount_paise"]==host["amount"]
             and host["payments"]==[dict(method="CASH",status="CONFIRMED",amount=host["amount"])]),
            "Payment needs manual review")
    lines = [e["row"] for e in graph if e["table"]=="pos_sale_lines"]
    require(len(lines)<=150 and len({l["line_no"] for l in lines})==len(lines)
            and all(l["sale_uid"]==uid and l["line_no"]>0 for l in lines), "Invalid line history")
    t,b = str(proof["t"]), str(proof["b"])
    ops = []
    def add(sql,*args):
        ops.append(dict(sql=sql,args=list(args)))
    def check(expr,*args):
        # A failed precondition must throw inside the POS transaction, even
        # on clients that continue after an UPDATE affects zero rows.
        add("SELECT CASE WHEN ("+expr+") THEN 1 ELSE json('stale') END AS matched",*args)
    scope = "(SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)"
    sid = f"(SELECT sale_id FROM pos_sales WHERE branch_id={scope} AND sale_uid=? AND deleted_at_ms IS NULL)"
    key = [t,b,uid]
    n = len(chain)
    terms = " OR ".join(["(record_uid=? AND request_hash=? AND base_revision=? AND state=?)"]*n)
    add(f"""UPDATE syn_replica_commands SET deleted_at_ms=?,modified_at_ms=?
        WHERE branch_id={scope} AND installation_uid=? AND aggregate_kind='sales_document'
        AND aggregate_uid=? AND deleted_at_ms IS NULL AND ({terms})""",
        stamp,stamp,t,b,proof["inst"],uid,*sum(chain,[]))
    check(f"""changes()=? AND NOT EXISTS (SELECT 1 FROM syn_replica_commands WHERE branch_id={scope}
        AND aggregate_kind='sales_document' AND aggregate_uid=? AND deleted_at_ms IS NULL AND state!='APPLIED')
        AND NOT EXISTS (SELECT 1 FROM syn_queue WHERE branch_uid=? AND direction='PUSH' AND status!='SYNCED')
        AND EXISTS (SELECT 1 FROM pos_sales s WHERE sale_id={sid} AND status='POSTED'
        AND s.sale_id=? AND total_paise=? AND resource_id IS NULL AND NOT EXISTS (SELECT 1 FROM pos_returns WHERE sale_id=s.sale_id)
        AND NOT EXISTS (SELECT 1 FROM pos_sale_lines l JOIN inv_stock_movements m ON m.sale_line_id=l.sale_line_id WHERE l.sale_id=s.sale_id)
        AND (SELECT count(*) FROM fin_payments WHERE sale_id=s.sale_id AND deleted_at_ms IS NULL)=1
        AND EXISTS (SELECT 1 FROM fin_payments WHERE sale_id=s.sale_id AND branch_id=s.branch_id
          AND direction='IN' AND cash_session_id IS NULL AND method='CASH' AND payment_status='CONFIRMED'
          AND deleted_at_ms IS NULL AND amount_paise=s.total_paise AND (? OR payment_uid=?)))""",
        n,*key,b,*key,proof["sale_id"],proof["amount"],int(draft),None if draft else pays[0]["payment_uid"])
    # The transaction has locked and matched the scoped sale's primary key.
    sid, key = "?", [proof["sale_id"]]
    marker = uuid.uuid4().hex
    add("""INSERT INTO syn_queue(event_uid,direction,table_name,record_uid,changes_json,device_uid,branch_uid,created_at,status)
        VALUES(?,'PULL','syn_replica_identity',?,'{}',?,?,?,'APPLYING')""",marker,uid,str(proof["d"]),b,stamp)
    # Preserve retired local lines and their primary keys outside the winning range.
    fields = "sale_line_uid line_no item_name_snapshot unit_code_snapshot qty_milli unit_price_paise discount_paise tax_paise line_total_paise customer_price_override customer_price_version tax_rate_milli_pct deleted_at_ms".split()
    values = json.dumps([[l["item_uid"]]+[l.get(k) if k in ("deleted_at_ms","tax_rate_milli_pct") else l.get(k,0) for k in fields] for l in lines],separators=(",",":"))
    add(f"""UPDATE pos_sale_lines SET line_no=line_no+(SELECT max(line_no) FROM pos_sale_lines WHERE sale_id={sid})+?,
        deleted_at_ms=coalesce(deleted_at_ms,?),sync_status='SYNCED',last_updated=?
        WHERE sale_id={sid} AND line_no>0 AND line_no<=? AND sale_line_uid NOT IN (SELECT json_extract(value,'$[1]') FROM json_each(?))""",
        *key,max(l["line_no"] for l in lines),stamp,stamp,*key,max(l["line_no"] for l in lines),values)
    add(f"UPDATE pos_sale_lines SET deleted_at_ms=coalesce(deleted_at_ms,?),sync_status='SYNCED',last_updated=? WHERE sale_id={sid}",stamp,stamp,*key)
    extract = ",".join(f"json_extract(j.value,'$[{i+1}]')" for i in range(len(fields)))
    updates = ",".join(f"{k}=excluded.{k}" for k in fields[1:])
    add(f"""INSERT INTO pos_sale_lines(sale_id,item_id,{','.join(fields)},sync_status,last_updated)
        SELECT {sid},i.item_id,{extract},'SYNCED',? FROM json_each(?) j JOIN mst_items i
        ON i.item_uid=json_extract(j.value,'$[0]') WHERE i.tenant_uid=?
        ON CONFLICT(sale_line_uid) DO UPDATE SET {updates},sync_status='SYNCED',
        last_updated=excluded.last_updated WHERE sale_id=excluded.sale_id AND item_id=excluded.item_id""",
        *key,stamp,values,t)
    check("changes()=?",len(lines))
    party=h.get("customer_uid")
    check(f"? IS NULL OR EXISTS(SELECT 1 FROM mst_parties WHERE party_uid=? AND tenant_uid=? AND (branch_id IS NULL OR branch_id={scope}))",party,party,t,t,b)
    add(f"""UPDATE pos_sales SET customer_id=(SELECT party_id FROM mst_parties WHERE party_uid=? AND tenant_uid=? AND (branch_id IS NULL OR branch_id={scope})),
        status=?,sub_total_paise=?,discount_paise=?,tax_paise=?,total_paise=?,posted_at_ms=?,
        sync_status='SYNCED',last_updated=? WHERE sale_id={sid}""",
        party,t,t,b,h["status"],h["sub_total_paise"],h["discount_paise"],h["tax_paise"],h["total_paise"],h.get("posted_at_ms"),stamp,*key)
    if draft:
        add(f"UPDATE fin_payments SET payment_status='CANCELLED',deleted_at_ms=?,last_updated=?,sync_status='SYNCED' WHERE sale_id={sid} AND deleted_at_ms IS NULL",stamp,stamp,*key)
    else:
        add(f"UPDATE fin_payments SET amount_paise=?,reference_code=?,occurred_at_ms=?,last_updated=?,sync_status='SYNCED' WHERE sale_id={sid} AND deleted_at_ms IS NULL",host["amount"],pays[0].get("reference_code"),pays[0]["occurred_at_ms"],stamp,*key)
    check("changes()=1")
    add(f"""UPDATE mst_customer_item_prices SET deleted_at_ms=? WHERE branch_id={scope}
        AND source_sale_uid=? AND deleted_at_ms IS NULL""",stamp,t,b,uid)
    cols="record_uid party_uid item_uid unit_price_paise source_sale_uid actor_uid record_version modified_at_ms deleted_at_ms".split()
    if prices:
        data=json.dumps([[r[c] for c in cols] for r in prices],separators=(",",":"))
        select=",".join(f"json_extract(value,'$[{i}]')" for i in range(len(cols)))
        assign=",".join(f"{k}=excluded.{k}" for k in cols[3:])
        add(f"""INSERT INTO mst_customer_item_prices(branch_id,{','.join(cols)}) SELECT {scope},{select}
            FROM json_each(?) WHERE 1 ON CONFLICT(branch_id,party_uid,item_uid) DO UPDATE SET {assign}
            WHERE source_sale_uid=? OR (source_sale_uid=excluded.source_sale_uid AND record_version<=excluded.record_version)""",t,b,data,uid)
    add(f"""UPDATE syn_replica_identity SET server_revision=?,modified_at_ms=? WHERE branch_id={scope}
        AND entity_kind='sales_document' AND entity_uid=? AND server_revision=?""",rev,stamp,t,b,uid,proof["local_revision"])
    check("changes()=1")
    add("DELETE FROM syn_queue WHERE event_uid=? AND direction='PULL' AND status='APPLYING'",marker)
    return ops


def packetize(ops, proof, stamp):
    """Older clients accept at most 16 KiB including the signed envelope.

    Only non-executable data goes into inert, branch-bound PULL rows. All
    business changes still execute together in the final signed transaction.
    """
    branch, device = str(proof["b"]), str(proof["d"])
    tag = "admin_bill_restore"
    packets, keys, sources = [], [], {}
    for op in ops:
        op["sql"] = " ".join(op["sql"].split())
        if "json_each(?)" not in op["sql"]:
            continue
        index = op["sql"].split("json_each(?)")[0].count("?")
        value = op["args"].pop(index)
        if value not in sources:
            pieces = []
            remaining = value
            while remaining:
                length = min(7600,len(remaining))
                while len(json.dumps(remaining[:length]).encode()) > 8400:
                    length //= 2
                part,remaining = remaining[:length],remaining[length:]
                key = uuid.uuid4().hex
                keys.append(key)
                packets.append([
                    dict(sql="""DELETE FROM syn_queue WHERE direction='PULL' AND status='SYNCED'
                        AND table_name=? AND branch_uid=? AND device_uid=? AND created_at<?""",
                         args=[tag,branch,device,stamp-86400000]),
                    dict(sql="""INSERT INTO syn_queue(event_uid,direction,table_name,record_uid,
                        changes_json,device_uid,branch_uid,created_at,status)
                        VALUES(?,'PULL',?,?,json_array(?),?,?,?,'SYNCED')""",
                         args=[key,tag,proof["uid"],part,device,branch,stamp])])
                pieces.append("(SELECT json_extract(changes_json,'$[0]') FROM syn_queue WHERE event_uid='"+key+"')")
            sources[value] = "||".join(pieces)
        op["sql"] = op["sql"].replace("json_each(?)","json_each("+sources[value]+")")
    require(0 < len(keys) <= 3, "Bill too large for this app version")
    where = ("direction='PULL' AND status='SYNCED' AND table_name=? AND branch_uid=? AND device_uid=? "
             "AND record_uid=? AND event_uid IN (" + ",".join("?" for _ in keys) + ")")
    args = [tag,branch,device,proof["uid"],*keys]
    ops.insert(1,dict(sql="SELECT CASE WHEN (SELECT count(*) FROM syn_queue WHERE "+where+
        ")=? THEN 1 ELSE json('missing') END AS ready",args=[*args,len(keys)]))
    ops.insert(-1,dict(sql="DELETE FROM syn_queue WHERE "+where,args=args))
    return packets
