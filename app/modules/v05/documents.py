"""Idempotent one-to-one goods receipt for a purchase order."""
import json
from sqlalchemy import text
from app.modules.platform_admin import crypto as c


def receive(db, scope, base, event):
    ref=c.uuid(event.get("ref"))
    args=dict(**scope,ref=ref)
    raw=db.execute(text("SELECT event_body"+base+
        " AND policy_revision='native-v05' AND record_uid=:ref AND aggregate_kind='v05_po'"),args).scalar()
    if not raw:
        c.fail("PO",400,"Unknown purchase order")
    order=json.loads(raw)
    if (any(event.get(k)!=order.get(k) for k in ("name","amount","partyId","lines"))
            or event.get("paid")!=0 or event.get("mode")!="Credit"):
        c.fail("PO",400,"The receipt must match the whole purchase order")
    prior=db.execute(text("SELECT record_uid"+base+
        " AND policy_revision='native-v05' AND aggregate_uid=:ref AND aggregate_kind='v05_purchase' LIMIT 1"),args).first()
    return None if prior else ref
