"""V05-only branches reuse the existing ordered replication journal.
Events are immutable. A repeated operation must have the same body and installation.
"""
import json
from sqlalchemy import text
from app.modules.platform_admin import crypto as c
from app.modules.sync.replica_contract import V2_MAX_COMMANDS, V2_MAX_CHANGES
from app.modules.sync.replica_store import _v2_now_ms

KINDS={"product","stock","sale","customer","supplier","expense","payment","purchase",
       "order","kot","ready","settle","return","quote","booking","cash","staff","asset"}


def validate(event):
    def integer(value,minimum=0,maximum=10**11):
        return type(value)==int and minimum<=value<=maximum
    if not isinstance(event,dict) or not isinstance(event.get("kind"),str) or event["kind"] not in KINDS:
        c.fail("KIND",400,"Unsupported event")
    if c.uuid(event.get("id"))!=event["id"] or not integer(event.get("time"),1,10**14):
        c.fail("EVENT",400,"Invalid identity")
    if not isinstance(event.get("name"),str) or not 1<=len(event["name"].strip())<=150:
        c.fail("NAME",400,"Invalid description")
    if not integer(event.get("amount")):
        c.fail("AMOUNT",400,"Amount must be in paise")
    if event["kind"] in {"sale","order","quote","return","purchase","settle","kot"}:
        lines=event.get("lines")
        if not isinstance(lines,list) or not 1<=len(lines)<=100:
            c.fail("LINES",400,"Invalid lines")
        total=0
        for line in lines:
            if (not isinstance(line,dict) or not integer(line.get("qty"),1,1000000)
                or type(line.get("track",True)) is not bool
                or not integer(line.get("price")) or not isinstance(line.get("name"),str)):
                c.fail("LINE",400,"Invalid item")
            c.uuid(line.get("id"))
            total+=line["qty"]*line["price"]
        if total!=event["amount"]:
            c.fail("TOTAL",400,"Total mismatch")
    if event["kind"]=="product" and not integer(event.get("stock"),0,10**8):
        c.fail("STOCK",400,"Invalid opening stock")
    if event["kind"]=="ready" and not isinstance(event.get("lines"),list):
        c.fail("LINES",400,"Ticket lines required")
    if len(c.canonical(event).encode("utf-8"))>60000:
        c.fail("SIZE",413,"Split the bill into smaller bills")


def exchange(db,actor,branch,body):
    cursor,items=body.get("cursor"),body.get("items")
    if type(cursor)!=int or not 0<=cursor<2**63 or not isinstance(items,list) or len(items)>V2_MAX_COMMANDS:
        c.fail("FORMAT",400,"Invalid sync page")
    scope=dict(t=branch.tenant_id,b=branch.branch_id)
    lock=" FOR UPDATE" if items and db.dialect.name=="mysql" else ""
    head=db.execute(text("SELECT COALESCE(replica_head_seq,0) FROM org_tenants "
        "WHERE tenant_id=:t AND branch_id=:b"+lock),scope).scalar_one()
    if cursor>head:
        c.fail("AHEAD",409,"Checkpoint ahead of server. Keep local data for review.")
    base=""" FROM ops_replica_log WHERE tenant_id=:t AND branch_id=:b """
    ack=[]
    review=[]
    for item in items:
        if not isinstance(item,dict) or type(item.get("seq"))!=int or not 0<item["seq"]<2**63:
            c.fail("SEQUENCE",400,"Invalid operation sequence")
        ev=item.get("event")
        validate(ev)
        uid,kind=ev["id"],ev["kind"]
        encoded=c.canonical(ev)
        import hashlib
        digest=hashlib.sha256(encoded.encode()).hexdigest()
        params=dict(**scope,id=uid,inst=actor.install,seq=item["seq"])
        old=db.execute(text("SELECT record_uid,request_hash,installation_uid,local_seq"+base+
            " AND (record_uid=:id OR (installation_uid=:inst AND local_seq=:seq))"),params).first()
        if old:
            if tuple(old)!=(uid,digest,actor.install,item["seq"]):
                c.fail("CONFLICT",409,"Conflicting operation. Local changes kept.")
            ack.append(uid)
            continue
        aggregate=uid
        if kind in {"ready","settle","return"}:
            aggregate=c.uuid(ev.get("ref"))
            row=db.execute(text("SELECT event_body"+base+
                " AND (aggregate_uid=:ref OR record_uid=:ref) ORDER BY change_seq DESC LIMIT 1"),dict(**scope,ref=aggregate)).first()
            prev=json.loads(row[0]) if row else {}
            allowed={"ready":{"order","kot"},"settle":{"order","ready","kot"},"return":{"sale","settle"}}
            if prev.get("kind") not in allowed[kind] or ev.get("lines")!=prev.get("lines") or ev["amount"]!=prev.get("amount"):
                # Keep a losing offline transition locally for reconciliation.
                # Unrelated changes in the same upload can continue.
                review.append(uid)
                continue
        head+=1
        db.execute(text("""INSERT INTO ops_replica_log
          (tenant_id,branch_id,record_uid,installation_uid,local_seq,aggregate_kind,
           aggregate_uid,actor_uid,policy_revision,base_revision,result_revision,
           result_code,request_hash,change_seq,event_body,processed_ms,record_version,modified_at_ms)
          VALUES (:t,:b,:id,:inst,:seq,:kind,:aggregate,:actor,'native-v05',0,:head,
          'APPLIED',:digest,:head,:body,:ms,1,:ms)"""),
          dict(**params,kind="v05_"+kind,aggregate=aggregate,actor=str(actor.user_id),
               head=head,digest=digest,body=encoded,ms=_v2_now_ms()))
        ack.append(uid)
    if items:
        db.execute(text("UPDATE org_tenants SET replica_head_seq=:head WHERE tenant_id=:t AND branch_id=:b"),
                   dict(**scope,head=head))
    rows=db.execute(text("SELECT change_seq,event_body"+base+
        " AND policy_revision='native-v05' AND change_seq>:cursor AND change_seq<=:head "
        "ORDER BY change_seq LIMIT :count"),dict(**scope,cursor=cursor,head=head,count=V2_MAX_CHANGES))
    events=[]
    size=0
    for seq,raw in rows:
        size+=len(raw.encode("utf-8"))
        if events and size>700000:
            break
        events.append(json.loads(raw))
        cursor=seq
    return dict(ack=ack,review=review,events=events,cursor=cursor,more=cursor<head and bool(events))
