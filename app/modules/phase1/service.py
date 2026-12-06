"""Owner/Diamond QA only: full receiving, cash sales, pending UPI and cash shifts.

Zero tax/discount. Supplier settlements, profit, returns/refunds and partial
receipts have no handler. Production requires an exact, expiring pilot policy and live authorization.
"""
import hashlib
import json
from decimal import Decimal
from sqlalchemy import text
from app.core.errors import ApiError
from app.modules.sync import service as sync
from app.modules.inventory import stock
from app.modules.suppliers.access import require_feature, write_transaction

MAX_PAISE=99999999999999
KINDS={"purchase_receipt":"purchase.approve","sale_cash":"sales.create","sale_upi_pending":"sales.create",
       "cash_open":"cash.manage","cash_close":"cash.manage","cash_manual_in":"cash.manage","cash_manual_out":"cash.manage","branch_product_update":"inventory.manage"}


def integer(value,name,zero=True):
    if type(value) is not int or value<(0 if zero else 1) or value>MAX_PAISE:
        raise ApiError(400,"INVALID_AMOUNT",name+" must be exact integer paise")
    return value


def money(value):
    return f"{value//100}.{value%100:02d}"


def paise(value):
    amount=Decimal(str(value))*100
    if not amount.is_finite() or amount!=amount.to_integral_value() or abs(amount)>MAX_PAISE:
        raise ApiError(409,"MONEY_RECONCILIATION_REQUIRED","Invalid stored amount")
    return int(amount)


def active_cash(db,scope,expected=None,required=True):
    rows=db.execute(text("SELECT * FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid AND drawer_code='MAIN' AND session_status='open' ORDER BY session_id"),scope).mappings().all()
    if len(rows)>1:
        raise ApiError(409,"CASH_RECONCILIATION_REQUIRED","Overlapping cash sessions")
    row=rows[0] if rows else None
    if (required and row is None) or (expected is not None and (row is None or row["session_id"]!=expected)):
        raise ApiError(409,"CASH_SESSION_CONFLICT","Refresh current cash session")
    return row


def expected_cash(db,row):
    result=paise(row["opening_amount"])
    for entry in db.execute(text("SELECT direction,amount FROM fin_cash_entries WHERE session_id=:sid AND tenant_id=:tid AND branch_id=:bid"),
        {"sid":row["session_id"],"tid":row["tenant_id"],"bid":row["branch_id"]}).mappings():
        result+=(1 if entry["direction"]=="in" else -1)*paise(entry["amount"])
    return result


def read_state(session):
    with sync.get_engine().connect() as db:
        with db.begin():
            scope,actor=require_feature(db,session,"sales.view",qa=True)
            require_feature(db,session,"purchase.view",qa=True)
            require_feature(db,session,"cash.view",qa=True)
            cash=[]
            for row in db.execute(text("SELECT * FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid ORDER BY session_id DESC LIMIT 20"),scope).mappings():
                expected=expected_cash(db,row)
                counted=None if row["counted_close_amount"] is None else paise(row["counted_close_amount"])
                cash.append({"session_id":int(row["session_id"]),"status":row["session_status"],
                    "opening_paise":paise(row["opening_amount"]),"expected_paise":expected,
                    "counted_paise":counted,"variance_paise":None if counted is None else counted-expected})
            docs=[]
            for row in db.execute(text("SELECT document_id,doc_type,doc_status,doc_number,document_note,grand_total_amount,supplier_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type IN ('sale','purchase') ORDER BY document_id DESC LIMIT 100"),scope).mappings():
                payments=[{"method":p["payment_method"],"status":p["payment_status"],"amount_paise":paise(p["amount"])} for p in db.execute(text("SELECT payment_method,payment_status,amount FROM fin_payments WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid"),{**scope,"doc":row["document_id"]}).mappings()]
                docs.append({"document_id":int(row["document_id"]),"kind":row["doc_type"],"status":row["doc_status"],"number":row["doc_number"],"note":row["document_note"],"total_paise":paise(row["grand_total_amount"]),"supplier_id":row["supplier_id"],"payments":payments,"lines":document_lines(db,scope,row["document_id"])})
            return {"tenant_id":scope["tid"],"branch_id":scope["bid"],"device_id":scope["did"],"user_id":scope["uid"],"plan":actor["plan_code"],"qa_contract":"owner_diamond_zero_tax_v1","cash_sessions":cash,"documents":docs}


def document_lines(db,scope,doc):
    active=" AND deleted_at_ms IS NULL" if "deleted_at_ms" in sync._v2_table_cols(db,"ops_document_items") else ""
    return [{"product_id":int(r["product_id"]),"name":r["product_name_snapshot"],"unit":r["unit_symbol_snapshot"],
        "quantity":stock.decimal_text(stock.quantity(str(r["quantity"]))),"unit_price_paise":paise(r["unit_price"]),"total_paise":paise(r["line_total"])}
        for r in db.execute(text("SELECT product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_total FROM ops_document_items WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid"+active+" ORDER BY line_number"),{**scope,"doc":doc}).mappings()]


def detail(session,document_id):
    # Recheck the current scope and return the immutable posted line snapshots,
    # including receipts that no longer appear in the latest100 summary.
    with sync.get_engine().connect() as db:
        scope,_=require_feature(db,session,"sales.view",qa=True)
        require_feature(db,session,"purchase.view",qa=True)
        row=db.execute(text("SELECT document_id,doc_type,doc_status,doc_number,grand_total_amount FROM ops_documents WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid AND doc_type IN ('sale','purchase')"),{**scope,"doc":sync._positive(document_id,"document_id")}).mappings().first()
        if row is None: raise ApiError(404,"DOCUMENT_UNAVAILABLE","Document outside this branch")
        return {"document_id":int(row["document_id"]),"kind":row["doc_type"],"status":row["doc_status"],"number":row["doc_number"],"total_paise":paise(row["grand_total_amount"]),"lines":document_lines(db,scope,row["document_id"])}


def post(session,operation):
    if not isinstance(operation,dict) or set(operation)!={"operation_id","local_sequence","actor_user_id","kind","payload"}:
        raise ApiError(400,"INVALID_OPERATION","Invalid Phase-1 operation")
    opid=sync._uuid(operation["operation_id"])
    seq=sync._positive(operation["local_sequence"],"local_sequence")
    uid=sync._positive(operation["actor_user_id"],"actor_user_id")
    kind=operation["kind"]
    if not isinstance(kind,str) or kind not in KINDS or not isinstance(operation["payload"],dict):
        raise ApiError(400,"QA_POLICY_BLOCKED","Unsupported QA action")
    payload=operation["payload"]
    digest=hashlib.sha256(json.dumps(operation,sort_keys=True,separators=(",", ":")).encode()).digest()
    engine=sync.get_engine()
    with write_transaction(engine) as db:
        scope,actor=require_feature(db,session,KINDS[kind],qa=True)
        if scope["uid"]!=uid: raise ApiError(403,"ORIGINAL_ACTOR_REQUIRED","Original owner must submit this work")
        branch=sync._branch(db,scope,lock=True,engine=engine)
        require_feature(db,session,KINDS[kind],qa=True)
        args={**scope,"opid":opid,"local_seq":seq}
        prior=sync._row(db,sync.OPERATION_SQL,args)
        if prior:
            if prior["device_id"]!=scope["did"] or bytes(prior["request_sha256"])!=digest or prior["result_code"] not in ("QA_POSTED","QA_UPI_PENDING"):
                raise ApiError(409,"OPERATION_CONFLICT","Operation identity changed")
            return receipt(opid,prior["result_entity_key"],prior["last_change_seq"],prior["result_code"]=="QA_UPI_PENDING",True)
        if sync._row(db,sync.SEQUENCE_SQL,args): raise ApiError(409,"SEQUENCE_CONFLICT","Device sequence already used")
        events=[]
        pending=kind=="sale_upi_pending"
        if kind=="branch_product_update":
            if set(payload)!={"product_id","selling_price_paise","is_available","expected_record_version"} or type(payload["is_available"]) is not bool:
                raise ApiError(400,"INVALID_OPERATION","Exact branch price and availability required")
            entity=sync._positive(payload["product_id"],"product_id")
            stock._product(db,scope,entity,require_stock=False)
            row=db.execute(text("SELECT record_version FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"),{**scope,"pid":entity}).mappings().first()
            expected=sync._positive(payload["expected_record_version"],"expected_record_version")
            if row is None or int(row["record_version"])!=expected:
                raise ApiError(409,"BRANCH_PRODUCT_VERSION_CONFLICT","Branch price changed; review current values")
            price=integer(payload["selling_price_paise"],"selling_price_paise")
            db.execute(text("UPDATE mst_branch_products SET selling_price=:price,is_available=:available,record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"),{**scope,"pid":entity,"price":money(price),"available":payload["is_available"]})
            events.append(("branch_product",str(entity),expected+1))
        elif kind.startswith("cash_"):
            entity=cash_action(db,scope,opid,kind,payload)
            events.append(("cash_session",str(entity),1))
        else:
            if kind=="purchase_receipt":
                require_feature(db,session,"purchase.create",qa=True)
                if set(payload)!={"supplier_id","invoice","lines"}:
                    raise ApiError(400,"INVALID_DOCUMENT","Full purchase receipt fields required")
                supplier=sync._positive(payload["supplier_id"],"supplier_id")
                found=db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE supplier_id=:sid AND tenant_id=:tid AND status='active'"),{**scope,"sid":supplier}).first()
                if not found: raise ApiError(404,"SUPPLIER_UNAVAILABLE","Active tenant supplier required")
                invoice=payload["invoice"]
                if not isinstance(invoice,str) or not invoice.strip(): raise ApiError(400,"INVALID_INVOICE","Supplier invoice required")
                number=f"P-{supplier}-{invoice.strip()}"
                if len(number)>50: raise ApiError(400,"INVALID_INVOICE","Invoice number too long")
                if db.execute(text("SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_number=:number"),{**scope,"number":number}).first():
                    raise ApiError(409,"DUPLICATE_INVOICE","Supplier invoice already received")
                doc_type="purchase"; cash=None
            else:
                if set(payload)!={"lines","cash_session_id","customer_id"}:
                    raise ApiError(400,"INVALID_DOCUMENT","Exact QA sale fields required")
                supplier=None;number="S-"+opid;doc_type="sale"
                cash=None if pending else active_cash(db,scope,sync._positive(payload["cash_session_id"],"cash_session_id"))
                if payload["customer_id"] is not None:
                    require_feature(db,session,"customer.view",qa=True)
                    customer=sync._positive(payload["customer_id"],"customer_id")
                    if not db.execute(text("SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid AND status='active'"),{**scope,"cid":customer}).first():
                        raise ApiError(404,"CUSTOMER_UNAVAILABLE","Customer is outside this branch")
            raw_lines=payload["lines"]
            if not isinstance(raw_lines,list) or not 1<=len(raw_lines)<=100: raise ApiError(400,"INVALID_DOCUMENT","Use 1 to 100 lines")
            lines=[];seen=set();total=0
            for raw in raw_lines:
                if not isinstance(raw,dict) or set(raw)!={"product_id","quantity","unit_price_paise","expected_balance_version"}:
                    raise ApiError(400,"INVALID_DOCUMENT","Invalid item fields")
                pid=sync._positive(raw["product_id"],"product_id")
                if pid in seen: raise ApiError(400,"INVALID_DOCUMENT","Combine duplicate products")
                seen.add(pid)
                product=stock._product(db,scope,pid,require_stock=False)
                qty=stock.quantity(raw["quantity"],product["quantity_decimals"])
                if qty<=0: raise ApiError(400,"INVALID_QUANTITY","Quantity must be positive")
                price=integer(raw["unit_price_paise"],"unit_price_paise")
                if doc_type=="sale":
                    mapped=db.execute(text("SELECT selling_price,is_available FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"),{**scope,"pid":pid}).mappings().first()
                    if not mapped or not mapped["is_available"] or mapped["selling_price"] is None or paise(mapped["selling_price"])!=price:
                        raise ApiError(409,"PRICE_CHANGED","Use current authorized branch price")
                if qty*price%1000: raise ApiError(400,"FRACTIONAL_PAISE","Quantity and price produce fractional paise; no rounding policy approved")
                amount=integer(qty*price//1000,"line total")
                total=integer(total+amount,"document total")
                before,version=stock._balance(db,scope,pid,engine,lock=True) if product["track_stock"] else (0,0)
                expected=sync._positive(raw["expected_balance_version"],"expected_balance_version",allow_zero=True)
                if expected!=version: raise ApiError(409,"STOCK_VERSION_CONFLICT","Stock changed; review")
                after=before+(qty if doc_type=="purchase" else -qty)
                if not pending and product["track_stock"] and (after<0 or after>stock.MAX_MILLI): raise ApiError(409,"NEGATIVE_STOCK_BLOCKED","Stock balance outside reviewed policy")
                lines.append((pid,qty,price,amount,product,version,after))
            if doc_type=="sale" and total<=0: raise ApiError(400,"INVALID_AMOUNT","QA payment amount must be positive")
            doc=db.execute(text("INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,doc_status,supplier_id,customer_id,created_by_user_id,document_note,subtotal_amount,grand_total_amount,posted_at) VALUES(:tid,:bid,:type,:number,:opid,:status,:supplier,:customer,:uid,:note,:total,:total,:posted)"),
                {**args,"type":doc_type,"number":number,"status":"draft" if pending else "posted","supplier":supplier,"customer":payload.get("customer_id"),"note":"QA zero tax/discount; supplier settlements disabled" if doc_type=="purchase" else "QA UPI awaiting trusted verification" if pending else "QA cash confirmed", "total":money(total),"posted":None if pending else __import__('datetime').datetime.now(__import__('datetime').timezone.utc).replace(tzinfo=None)}).lastrowid
            for index,(pid,qty,price,amount,product,version,after) in enumerate(lines,1):
                line=db.execute(text("INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,line_total) VALUES(:doc,:tid,:bid,:line,:pid,:name,:unit,:qty,:price,:amount,:amount)"),
                    {**scope,"doc":doc,"line":index,"pid":pid,"name":product["product_name"],"unit":product["unit_symbol"],"qty":stock.decimal_text(qty),"price":money(price),"amount":money(amount)}).lastrowid
                if not pending and product["track_stock"]:
                    delta=qty if doc_type=="purchase" else -qty
                    db.execute(text("INSERT INTO inv_stock_movements(document_id,document_line_id,tenant_id,branch_id,product_id,movement_type,quantity_change) VALUES(:doc,:line,:tid,:bid,:pid,:kind,:qty)"),{**scope,"doc":doc,"line":line,"pid":pid,"kind":"purchase_in" if doc_type=="purchase" else "sale_out","qty":stock.decimal_text(delta)})
                    db.execute(text("UPDATE inv_stock_balances SET on_hand_qty=:qty,balance_version=balance_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"),{**scope,"pid":pid,"qty":stock.decimal_text(after)})
                    events.append(("stock_balance",str(pid),version+1))
            if doc_type=="sale":
                payment=db.execute(text("INSERT INTO fin_payments(document_id,tenant_id,branch_id,payment_request_key,direction,payment_method,payment_status,amount,confirmed_at) VALUES(:doc,:tid,:bid,:opid,'in',:method,:status,:amount,:confirmed)"),{**args,"doc":doc,"method":"upi" if pending else "cash","status":"pending" if pending else "confirmed","amount":money(total),"confirmed":None if pending else __import__('datetime').datetime.now(__import__('datetime').timezone.utc).replace(tzinfo=None)}).lastrowid
                if not pending:
                    db.execute(text("INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,direction,amount,source_payment_id,entered_by_user_id) VALUES(:cash,:tid,:bid,:opid,'payment','in',:amount,:payment,:uid)"),{**args,"cash":cash["session_id"],"amount":money(total),"payment":payment})
                    events.append(("cash_session",str(cash["session_id"]),1))
            entity=doc
            events.append(("phase1_document",str(doc),1))
        change=int(branch["sync_revision"])
        for event_type,event_id,version in events:
            change+=1
            db.execute(text("INSERT INTO ops_sync_changes(tenant_id,branch_id,change_seq,entity_type,entity_key,record_version,change_kind,origin_operation_id) VALUES(:tid,:bid,:change,:type,:entity,:version,'upsert',:opid)"),{**args,"change":change,"type":event_type,"entity":event_id,"version":version})
        db.execute(text("UPDATE org_tenants SET sync_revision=:change WHERE tenant_id=:tid AND branch_id=:bid"),{**scope,"change":change})
        code="QA_UPI_PENDING" if pending else "QA_POSTED"
        db.execute(text("INSERT INTO ops_sync_operations(tenant_id,branch_id,device_id,user_id,operation_id,local_sequence,request_sha256,entity_type,entity_key,operation_kind,process_status,result_code,result_entity_key,last_change_seq) VALUES(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,:entity_type,:entity,:kind,'applied',:code,:entity,:change)"),{**args,"digest":digest,"entity":str(entity),"entity_type":"branch_product" if kind=="branch_product_update" else "phase1_document","kind":"update" if kind=="branch_product_update" else "post","code":code,"change":change})
    return receipt(opid,entity,change,pending,False)


def receipt(opid,entity,change,pending,replayed):
    return {"operation_id":opid,"entity_id":int(entity),"change_seq":int(change),"status":"upi_pending" if pending else "posted","replayed":replayed}


def cash_action(db,scope,opid,kind,payload):
    if kind=="cash_open":
        if set(payload)!={"opening_paise"}: raise ApiError(400,"INVALID_OPERATION","Opening cash required")
        if active_cash(db,scope,required=False): raise ApiError(409,"CASH_ALREADY_OPEN","Close current cash session first")
        return db.execute(text("INSERT INTO fin_cash_sessions(tenant_id,branch_id,drawer_code,opened_by_user_id,opening_amount) VALUES(:tid,:bid,'MAIN',:uid,:amount)"),{**scope,"amount":money(integer(payload["opening_paise"],"opening_paise"))}).lastrowid
    row=active_cash(db,scope,sync._positive(payload.get("session_id"),"session_id"))
    if kind=="cash_close":
        if set(payload)!={"session_id","counted_paise"}: raise ApiError(400,"INVALID_OPERATION","Counted cash required")
        db.execute(text("UPDATE fin_cash_sessions SET session_status='closed',counted_close_amount=:amount,closed_by_user_id=:uid,closed_at=CURRENT_TIMESTAMP WHERE session_id=:sid AND tenant_id=:tid AND branch_id=:bid"),{**scope,"sid":row["session_id"],"amount":money(integer(payload["counted_paise"],"counted_paise"))})
    else:
        if set(payload)!={"session_id","amount_paise","reason"} or not isinstance(payload["reason"],str) or not payload["reason"].strip() or len(payload["reason"])>255:
            raise ApiError(400,"INVALID_OPERATION","Cash amount and reason required")
        db.execute(text("INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,direction,amount,entered_by_user_id,note) VALUES(:sid,:tid,:bid,:opid,:kind,:direction,:amount,:uid,:note)"),{**scope,"sid":row["session_id"],"opid":opid,"kind":"manual_in" if kind=="cash_manual_in" else "manual_out","direction":"in" if kind=="cash_manual_in" else "out","amount":money(integer(payload["amount_paise"],"amount_paise",zero=False)),"note":payload["reason"]})
    return row["session_id"]


def lookup_receipt(session,operation_id):
    opid=sync._uuid(operation_id)
    engine=sync.get_engine()
    with write_transaction(engine) as db:
        scope,_=require_feature(db,session,"sales.view",qa=True)
        require_feature(db,session,"purchase.view",qa=True)
        require_feature(db,session,"cash.view",qa=True)
        sync._branch(db,scope,lock=True,engine=engine)
        row=db.execute(text("SELECT user_id,device_id,result_code,result_entity_key,last_change_seq FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid"),{**scope,"opid":opid}).mappings().first()
        if row is None:raise ApiError(404,"QA_RECEIPT_NOT_FOUND","No committed receipt exists for this operation")
        if row["user_id"]!=scope["uid"] or row["device_id"]!=scope["did"] or row["result_code"] not in ("QA_POSTED","QA_UPI_PENDING"):
            raise ApiError(403,"RECEIPT_NOT_ALLOWED","Receipt belongs to a different actor or device")
        return receipt(opid,row["result_entity_key"],row["last_change_seq"],row["result_code"]=="QA_UPI_PENDING",True)


def cash_ledger(session, session_id, *, after_entry_id=0, limit=100, snapshot=None):
    """Read-only, branch-scoped immutable cash audit; no expense/settlement rights."""
    sid = sync._positive(session_id, "session_id")
    after = sync._positive(after_entry_id, "after_entry_id", allow_zero=True)
    size = sync._positive(limit, "limit", maximum=100)
    if snapshot is not None and (not isinstance(snapshot, str) or
            len(snapshot) != 64 or any(c not in "0123456789abcdef" for c in snapshot)):
        raise ApiError(400, "INVALID_INPUT", "Invalid cash snapshot")
    if after and snapshot is None:
        raise ApiError(409, "CASH_SNAPSHOT_REQUIRED", "Restart from the first cash page")
    engine = sync.get_engine()
    # Coordinate with the same branch lock used by cash writers. No row changes.
    with write_transaction(engine) as db:
        scope, actor = require_feature(db, session, "cash.view", qa=True)
        sync._branch(db, scope, lock=True, engine=engine)
        require_feature(db, session, "cash.view", qa=True)
        row = db.execute(text("SELECT * FROM fin_cash_sessions WHERE session_id=:sid AND tenant_id=:tid AND branch_id=:bid"), {**scope, "sid":sid}).mappings().first()
        if row is None:
            raise ApiError(404, "CASH_SESSION_UNAVAILABLE", "Cash session outside this branch")
        expected = expected_cash(db, row)
        counted = None if row["counted_close_amount"] is None else paise(row["counted_close_amount"])
        summary = {"session_id":sid, "status":row["session_status"],
            "opening_paise":paise(row["opening_amount"]), "expected_paise":expected,
            "counted_paise":counted, "variance_paise":None if counted is None else counted-expected}
        last = int(db.execute(text("SELECT COALESCE(MAX(cash_entry_id),0) FROM fin_cash_entries WHERE session_id=:sid AND tenant_id=:tid AND branch_id=:bid"), {**scope, "sid":sid}).scalar())
        current = hashlib.sha256(json.dumps({**summary, "last_entry_id":last}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if snapshot is not None and snapshot != current:
            raise ApiError(409, "CASH_SNAPSHOT_CHANGED", "Cash changed; refresh from the first page")
        if after > last:
            raise ApiError(400, "INVALID_INPUT", "Cash cursor exceeds this session")
        rows = db.execute(text("""SELECT e.cash_entry_id,e.entry_kind,e.direction,e.amount,e.note,
            e.source_payment_id,p.document_id,d.doc_number FROM fin_cash_entries e
            LEFT JOIN fin_payments p ON p.payment_id=e.source_payment_id AND p.tenant_id=e.tenant_id AND p.branch_id=e.branch_id
            LEFT JOIN ops_documents d ON d.document_id=p.document_id AND d.tenant_id=e.tenant_id AND d.branch_id=e.branch_id
            WHERE e.session_id=:sid AND e.tenant_id=:tid AND e.branch_id=:bid AND e.cash_entry_id>:after
            ORDER BY e.cash_entry_id LIMIT :size"""), {**scope, "sid":sid, "after":after, "size":size+1}).mappings().all()
        entries = [{"cash_entry_id":int(r["cash_entry_id"]), "kind":r["entry_kind"], "direction":r["direction"],
            "amount_paise":paise(r["amount"]), "note":r["note"], "payment_id":r["source_payment_id"],
            "document_id":r["document_id"], "document_number":r["doc_number"]} for r in rows[:size]]
        return {"tenant_id":scope["tid"], "branch_id":scope["bid"], "device_id":scope["did"],
            "user_id":scope["uid"], "plan":actor["plan_code"], "qa_contract":"owner_diamond_zero_tax_v1",
            "session":summary, "entries":entries, "snapshot":current, "after_entry_id":after,
            "next_after_entry_id":entries[-1]["cash_entry_id"] if entries else after, "has_more":len(rows)>size}


def document_history(session, kind, *, before_document_id=0, limit=50, supplier_id=None, expected_revision=None):
    """Separate histories prevent high-volume sales from hiding all purchases."""
    if kind not in ("sale", "purchase"):
        raise ApiError(400, "INVALID_INPUT", "Sale or purchase history required")
    before=sync._positive(before_document_id,"before_document_id",allow_zero=True)
    size=sync._positive(limit,"limit",maximum=50)
    supplier=None if supplier_id is None else sync._positive(supplier_id,"supplier_id")
    revision=None if expected_revision is None else sync._positive(expected_revision,"expected_revision",allow_zero=True)
    if supplier is not None and kind != "purchase":
        raise ApiError(400,"INVALID_INPUT","Supplier filter applies to purchases only")
    if before and revision is None:
        raise ApiError(409,"HISTORY_SNAPSHOT_REQUIRED","Restart history from its first page")
    engine=sync.get_engine()
    with write_transaction(engine) as db:
        scope,actor=require_feature(db,session,"sales.view" if kind=="sale" else "purchase.view",qa=True)
        branch=sync._branch(db,scope,lock=True,engine=engine)
        require_feature(db,session,"sales.view" if kind=="sale" else "purchase.view",qa=True)
        current=int(branch["sync_revision"])
        if revision is not None and revision != current:
            raise ApiError(409,"HISTORY_SNAPSHOT_CHANGED","Records changed; refresh history")
        rows=db.execute(text("""SELECT document_id,doc_type,doc_status,doc_number,document_note,grand_total_amount,supplier_id
            FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type=:kind
            AND (:before=0 OR document_id<:before)"""+
            (" AND supplier_id=:supplier" if supplier is not None else "")+
            " ORDER BY document_id DESC LIMIT :size"),{**scope,"kind":kind,"before":before,"supplier":supplier,"size":size+1}).mappings().all()
        documents=[]
        for row in rows[:size]:
            payments=[{"method":p["payment_method"],"status":p["payment_status"],"amount_paise":paise(p["amount"])} for p in db.execute(text("SELECT payment_method,payment_status,amount FROM fin_payments WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid ORDER BY payment_id"),{**scope,"doc":row["document_id"]}).mappings()]
            documents.append({"document_id":int(row["document_id"]),"kind":row["doc_type"],"status":row["doc_status"],"number":row["doc_number"],"note":row["document_note"],"total_paise":paise(row["grand_total_amount"]),"supplier_id":row["supplier_id"],"payments":payments,"lines":document_lines(db,scope,row["document_id"])})
        return {"tenant_id":scope["tid"],"branch_id":scope["bid"],"device_id":scope["did"],"user_id":scope["uid"],
            "plan":actor["plan_code"],"qa_contract":"owner_diamond_zero_tax_v1","kind":kind,"supplier_id":supplier,
            "documents":documents,"revision":current,"before_document_id":before,
            "next_before_document_id":documents[-1]["document_id"] if documents else before,"has_more":len(rows)>size}


def branch_product_detail(session, product_id):
    pid=sync._positive(product_id,"product_id")
    with sync.get_engine().connect() as db:
        scope,actor=require_feature(db,session,"inventory.view",qa=True)
        stock._product(db,scope,pid,require_stock=False)
        row=db.execute(text("SELECT selling_price,is_available,record_version FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"),{**scope,"pid":pid}).mappings().first()
        if row is None:raise ApiError(404,"PRODUCT_UNAVAILABLE","Product outside this branch")
        return {"tenant_id":scope["tid"],"branch_id":scope["bid"],"device_id":scope["did"],"user_id":scope["uid"],
            "product_id":pid,"selling_price_paise":None if row["selling_price"] is None else paise(row["selling_price"]),
            "is_available":bool(row["is_available"]),"record_version":int(row["record_version"])}


def stock_movements(session, product_id, *, before_movement_id=0, limit=50, expected_revision=None):
    """Confirmed branch-wide ledger, including purchases/sales from other devices."""
    stock.policy_actor(session)
    pid=sync._positive(product_id,"product_id")
    before=sync._positive(before_movement_id,"before_movement_id",allow_zero=True)
    size=sync._positive(limit,"limit",maximum=50)
    revision=None if expected_revision is None else sync._positive(expected_revision,"expected_revision",allow_zero=True)
    if before and revision is None:raise ApiError(409,"STOCK_SNAPSHOT_REQUIRED","Restart stock history from its first page")
    engine=sync.get_engine()
    with write_transaction(engine) as db:
        scope,actor=require_feature(db,session,"inventory.view",qa=True)
        branch=sync._branch(db,scope,lock=True,engine=engine)
        require_feature(db,session,"inventory.view",qa=True)
        product=stock._product(db,scope,pid)
        current=int(branch["sync_revision"])
        if revision is not None and revision != current:raise ApiError(409,"STOCK_SNAPSHOT_CHANGED","Stock history changed; refresh")
        quantity,version=stock._balance(db,scope,pid,engine)
        rows=db.execute(text("""SELECT m.movement_id,m.movement_type,m.quantity_change,m.document_id,
            d.doc_type,d.doc_number,d.doc_status,d.document_note,i.unit_symbol_snapshot
            FROM inv_stock_movements m
            LEFT JOIN ops_documents d ON d.document_id=m.document_id AND d.tenant_id=m.tenant_id AND d.branch_id=m.branch_id
            LEFT JOIN ops_document_items i ON i.line_id=m.document_line_id AND i.document_id=m.document_id AND i.tenant_id=m.tenant_id AND i.branch_id=m.branch_id
            WHERE m.product_id=:pid AND m.tenant_id=:tid AND m.branch_id=:bid AND (:before=0 OR m.movement_id<:before)
            ORDER BY m.movement_id DESC LIMIT :size"""),{**scope,"pid":pid,"before":before,"size":size+1}).mappings().all()
        if any(r["doc_status"]!="posted" or r["unit_symbol_snapshot"] is None for r in rows):
            raise ApiError(409,"STOCK_RECONCILIATION_REQUIRED","Stock movement source requires review")
        movements=[{"movement_id":int(r["movement_id"]),"kind":r["movement_type"],"quantity_change":stock.decimal_text(stock.quantity(str(r["quantity_change"]))),
            "document_id":int(r["document_id"]),"document_kind":r["doc_type"],"document_number":r["doc_number"],"note":r["document_note"],"unit":r["unit_symbol_snapshot"]} for r in rows[:size]]
        return {"tenant_id":scope["tid"],"branch_id":scope["bid"],"device_id":scope["did"],"user_id":scope["uid"],
            "plan":actor["plan_code"],"qa_contract":"owner_diamond_zero_tax_v1",
            "product_id":pid,"on_hand_qty":stock.decimal_text(quantity),"balance_version":version,"unit":product["unit_symbol"],
            "movements":movements,"revision":current,"before_movement_id":before,
            "next_before_movement_id":movements[-1]["movement_id"] if movements else before,"has_more":len(rows)>size}
