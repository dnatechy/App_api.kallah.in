"""V05-only branches reuse the existing ordered replication journal.
Events are immutable. A repeated operation must have the same body and installation.
"""
import json
from . import roles, documents
from sqlalchemy import text
from app.modules.platform_admin import crypto as c
from app.modules.sync.replica_contract import V2_MAX_COMMANDS, V2_MAX_CHANGES
from app.modules.sync.replica_store import _v2_now_ms

LINKS = {"loyalty":"customer","feedback": "customer", "followup": "customer", "vendorquote": "supplier",
         "leave": "staff", "payroll": "staff", "incentive": "staff",
         "assignment": "asset", "warranty": "asset", "lifecycle": "asset"}
KINDS=set(LINKS) | {"product","stock","sale","customer","supplier","expense","payment","purchase",
       "order","kot","ready","settle","return","quote","booking","cash","staff","asset","maintenance","attendance","branch","po"}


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
    def scale(item):
        value = item.get("scale", 1)
        if type(value) is not int or value not in (1, 1000):
            c.fail("UNIT",400,"Invalid quantity scale")
        return value
    scale(event)
    if "tender" in event or event.get("mode") == "Split":
        parts=event.get("tender")
        if (event["kind"] not in {"sale","purchase"} or event.get("mode") != "Split"
                or not isinstance(parts,dict) or len(parts)!=2
                or not set(parts) <= {"Cash","Card","Bank","UPI"}
                or not all(integer(v,1) for v in parts.values())
                or sum(parts.values()) != event.get("paid")):
            c.fail("SPLIT",400,"Payment modes must match the amount received")
    if event["kind"] in LINKS:
        c.uuid(event.get("linked"))
        if (event["kind"] in {"vendorquote", "payroll", "incentive"}) != (event["amount"] > 0):
            c.fail("VALUE",400,"Invalid amount for this activity")
        if event["kind"]=="loyalty":
            delta=event.get("points")
            if (not integer(event.get("before")) or not integer(delta,-999999,999999)
                    or delta==0 or not integer(event["before"]+delta)):
                c.fail("POINTS",400,"Invalid loyalty balance")
        if event["kind"] == "feedback" and not integer(event.get("stars"), 1, 5):
            c.fail("STARS",400,"Choose a rating from 1 to 5")
        if event["kind"] in {"warranty", "leave", "followup", "payroll"}:
            from datetime import date
            try:
                date.fromisoformat(event.get("date"))
            except (TypeError, ValueError):
                c.fail("DATE",400,"Select a valid activity date")
    if event["kind"] == "payment" and "invoice" in event:
        c.uuid(event["invoice"])
        if (not integer(event.get("before"),1) or not 0 < event["amount"] <= event["before"]
                or type(event.get("supplier")) is not bool):
            c.fail("PAYMENT",400,"Invalid balance payment")
    if event["kind"] == "stock":
        lines = event.get("lines")
        if (not isinstance(lines, list) or len(lines) != 1 or not isinstance(lines[0], dict)
                or not integer(lines[0].get("qty"), 1, 1000000)
                or type(event.get("direction")) is not int or event["direction"] not in (-1, 1)
                or lines[0].get("track") is not True or event["amount"] != 0):
            c.fail("STOCK",400,"Invalid stock adjustment")
        c.uuid(lines[0].get("id"))
        scale(lines[0])
    if event["kind"] in {"sale","order","quote","return","purchase","settle","kot","po"}:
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
            factor=scale(line)
            total+=(line["qty"]*line["price"]+factor//2)//factor
        discount = event.get("discount", 0)
        rate = event.get("taxBps", 0)
        if (not integer(discount, 0, total) or not integer(rate, 0, 10000)
                or total > 10**11 or (event["kind"] not in {"sale","quote","return"} and (rate or discount))):
            c.fail("PRICE",400,"Invalid tax or discount")
        total -= discount
        tax = (total * rate + 5000) // 10000
        if not integer(event.get("tax",tax)) or event.get("tax",tax) != tax:
            c.fail("PRICE",400,"Invalid tax amount")
        total += tax
        if not integer(event.get("paid", total), 0, total):
            c.fail("PAID",400,"Invalid payment")
        if event.get("paid", total) < total and event["kind"] not in {"sale","purchase"}:
            c.fail("PAID",400,"Use a sale or purchase for part payment")
        if total!=event["amount"]:
            c.fail("TOTAL",400,"Total mismatch")
    if event["kind"]=="product" and not integer(event.get("stock"),0,10**8):
        c.fail("STOCK",400,"Invalid opening stock")
    if event["kind"]=="ready" and not isinstance(event.get("lines"),list):
        c.fail("LINES",400,"Ticket lines required")
    if len(c.canonical(event).encode("utf-8"))>60000:
        c.fail("SIZE",413,"Split the bill into smaller bills")


def exchange(db,actor,branch,body,role):
    if role not in roles.WRITES:
        c.fail("ROLE",403,"Unknown role")
    if body.get("role", "owner") != role or (role != "owner" and body.get("protocol") not in (3,4)):
        c.fail("ROLE",403,"Permissions changed. Sign in again.")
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
        if kind not in roles.WRITES[role]:
            c.fail("ROLE",403,"Action not allowed for this role")
        if kind=="payment" and role!="owner" and "invoice" not in ev:
            c.fail("INVOICE",400,"Select the original invoice")
        if role == "employee" and (ev.get("discount") or ev.get("paid",ev["amount"]) != ev["amount"]):
            c.fail("ROLE",403,"Supervisor approval required")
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
        link_kind = LINKS.get(kind)
        link = ev.get("linked")
        if ev.get("partyId"):
            if kind not in {"sale","purchase","po","quote","order","kot","settle","return","ready"}:
                c.fail("PARTY",400,"This record cannot link to a party")
            link_kind = "supplier" if kind in {"purchase","po"} else "customer"
            link = ev["partyId"]
        if link_kind:
            key = c.uuid(link)
            parent = db.execute(text("SELECT record_uid"+base+
                " AND policy_revision='native-v05' AND record_uid=:key AND aggregate_kind=:kind"),
                dict(**scope,key=key,kind="v05_"+link_kind)).scalar()
            if not parent:
                c.fail("LINK",400,"Choose a record in the current shop")
        if kind in ("sale","quote","kot","order","purchase","po","stock"):
            counter = role in ("employee","senior_employee")
            for line in ev["lines"]:
                raw = db.execute(text("SELECT event_body"+base+
                    " AND policy_revision='native-v05' AND aggregate_kind='v05_product' AND record_uid=:item"),
                    dict(**scope,item=line["id"])).scalar()
                product = json.loads(raw) if raw else {}
                if product.get("scale",1) != line.get("scale",1):
                    c.fail("UNIT",400,"Use the item's original unit")
                if counter and (product.get("amount") != line["price"] or product.get("track",False) != line.get("track",True)
                        or product.get("expiry","") != line.get("expiry","")):
                    c.fail("PRODUCT",403,"Use the saved branch item and rate")
        if kind=="loyalty":
            aggregate=c.uuid(ev["linked"])
            changes=db.execute(text("SELECT event_body"+base+
                " AND policy_revision='native-v05' AND aggregate_kind='v05_loyalty' AND aggregate_uid=:ref"),
                dict(**scope,ref=aggregate))
            if sum(json.loads(raw)["points"] for raw, in changes)!=ev["before"]:
                review.append(uid)
                continue
        if kind=="purchase" and "ref" in ev:
            aggregate=documents.receive(db,scope,base,ev)
            if not aggregate:
                review.append(uid)
                continue
        if kind == "payment" and "invoice" in ev:
            # Group payments by invoice. Ticket resolution ignores payment entries.
            ref = c.uuid(ev["invoice"])
            aggregate = ref
            doc = db.execute(text("SELECT event_body"+base+
                " AND record_uid=:ref AND policy_revision='native-v05'"),dict(**scope,ref=ref)).scalar()
            bill = json.loads(doc) if doc else {}
            if (bill.get("kind") not in {"sale","purchase"} or
                    ev["supplier"] != (bill["kind"] == "purchase") or
                    (ev["supplier"] and role not in ("manager","owner"))):
                c.fail("INVOICE",400,"Choose a permitted invoice")
            balance = bill["amount"] - bill.get("paid",bill["amount"])
            related = db.execute(text("SELECT event_body"+base+
                " AND policy_revision='native-v05' AND aggregate_uid=:ref "
                "AND aggregate_kind IN ('v05_payment','v05_return')"),dict(**scope,ref=ref))
            for raw, in related:
                change = json.loads(raw)
                if change["kind"] == "return":
                    balance = 0
                    break
                if change.get("invoice") == ref:
                    balance -= change["amount"]
            if balance != ev["before"] or balance < ev["amount"]:
                review.append(uid)
                continue
        if kind in {"ready","settle","return"}:
            aggregate=c.uuid(ev.get("ref"))
            row=db.execute(text("SELECT event_body"+base+
                " AND policy_revision='native-v05' AND aggregate_kind!='v05_payment' AND (aggregate_uid=:ref OR record_uid=:ref) ORDER BY change_seq DESC LIMIT 1"),dict(**scope,ref=aggregate)).first()
            prev=json.loads(row[0]) if row else {}
            allowed={"ready":{"order","kot"},"settle":{"order","ready","kot"},"return":{"sale","settle"}}
            if (prev.get("kind") in allowed[kind] and
                    ev.get("partyId","") != prev.get("partyId","")):
                c.fail("PARTY",400,"The original party cannot be changed")
            if (kind == "return" and any(ev.get(key,0) != prev.get(key,0)
                    for key in ("taxBps", "discount"))):
                c.fail("REFUND",400,"Return must match the original bill")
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
    start=cursor
    for seq,raw in rows:
        size+=len(raw.encode("utf-8"))
        if cursor>start and size>700000:
            break
        record=json.loads(raw)
        if body.get("protocol") != 4 and (record.get("scale",1)!=1 or record.get("tender")
                or any(x.get("scale",1)!=1 for x in (record.get("lines") if isinstance(record.get("lines"),list) else []) if isinstance(x,dict))):
            c.fail("UPGRADE",409,"Upgrade all branch devices to DEV.4 for weights and split payments")
        event = roles.visible(role, record)
        if event is not None:
            events.append(event)
        cursor=seq
    return dict(ack=ack,review=review,events=events,cursor=cursor,more=cursor<head and cursor>start)
