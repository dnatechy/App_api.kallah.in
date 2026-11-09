"""Tenant-reference Supplier CRUD with immutable operation receipts and tombstones."""
import hashlib
import json
from uuid import uuid5,NAMESPACE_URL
from sqlalchemy import text
from app.core.errors import ApiError
from app.modules.sync import service as sync
from .access import require_feature, capability, write_transaction
from .repository import read_suppliers
from app.core.business_access import require_business_read

ACTION_FEATURES = {'create': 'supplier.create', 'update': 'supplier.update', 'delete': 'supplier.archive'}

FIELDS = {"supplier_code":50,"supplier_name":140,"contact_name":120,"phone_e164":20,
          "email":191,"address_line":255,"gstin":15,"status":16}


def read(session, **query):
    with sync.get_engine().connect() as db:
        with db.begin():
            caps = capability(db, session)
            # Suppliers are TENANT references, not branch-owned rows. Current
            # branch membership + tenant-owner module entitlement authorizes
            # this server-derived subset, never IDs supplied by the client.
            ids = db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid ORDER BY supplier_id LIMIT 1001"),
                             {"tid":caps["tenant_id"]}).scalars().all()
            if len(ids)>1000:
                raise ApiError(409,"SUPPLIER_LIMIT","Supplier snapshot requires a larger reviewed bound")
            result = read_suppliers(db, {**session,"permissions":["supplier.read"],
                "plan_permissions":["supplier.read"]}, authorized_supplier_ids=frozenset(ids), **query)
            for row in result["suppliers"]:
                row["client_record_id"] = row.get("client_record_id") or legacy_client(caps["tenant_id"],row["supplier_id"])
            return {**result,"authorization":caps}


def legacy_client(tenant,supplier):
    return str(uuid5(NAMESPACE_URL,f"kallah:supplier:{tenant}:{supplier}"))


def detail(session,supplier_id):
    sid=sync._positive(supplier_id,"supplier_id")
    with sync.get_engine().connect() as db:
        with db.begin():
            caps=capability(db,session)
            row=db.execute(text("SELECT supplier_id,tenant_id,client_record_id,record_version,"+",".join(FIELDS)+" FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid"),
                {"tid":caps["tenant_id"],"sid":sid}).mappings().first()
            if row is None:
                raise ApiError(404,"SUPPLIER_UNAVAILABLE","Supplier unavailable")
            item=dict(row)
            item["client_record_id"]=item["client_record_id"] or legacy_client(caps["tenant_id"],sid)
            return {"supplier":item,"authorization":caps}


def normalize_fields(fields):
    if not isinstance(fields,dict) or set(fields)!=set(FIELDS):
        raise ApiError(400,"INVALID_SUPPLIER","Complete supplier fields required")
    result = {}
    for name,maximum in FIELDS.items():
        value=fields[name]
        if value is None and name not in ("supplier_code","supplier_name","status"):
            result[name]=None
            continue
        if not isinstance(value,str) or len(value)>maximum or "\x00" in value:
            raise ApiError(400,"INVALID_SUPPLIER","Invalid supplier field")
        value=value.strip()
        if name in ("supplier_code","supplier_name") and not value:
            raise ApiError(400,"INVALID_SUPPLIER","Supplier name and code required")
        result[name]=value or None
    if result["status"] not in ("active","disabled"):
        raise ApiError(400,"INVALID_SUPPLIER","Use active or disabled status")
    return result


def post(session, operation, *, normal=False):
    required={"operation_id","local_sequence","actor_user_id","action","client_record_id",
              "supplier_id","expected_version","fields"}
    if not isinstance(operation,dict) or set(operation)!=required:
        raise ApiError(400,"INVALID_OPERATION","Invalid supplier operation")
    opid=sync._uuid(operation["operation_id"])
    client=sync._uuid(operation["client_record_id"])
    seq=sync._positive(operation["local_sequence"],"local_sequence")
    actor=sync._positive(operation["actor_user_id"],"actor_user_id")
    expected=sync._positive(operation["expected_version"],"expected_version",allow_zero=True)
    action=operation["action"]
    if action not in ("create","update","delete"):
        raise ApiError(400,"INVALID_OPERATION","Invalid supplier action")
    sid=operation["supplier_id"]
    if action=="create":
        if sid is not None or expected!=0:
            raise ApiError(400,"INVALID_OPERATION","Invalid new supplier identity")
    else:
        sid=sync._positive(sid,"supplier_id")
    fields=normalize_fields(operation["fields"])
    normalized={**operation,"operation_id":opid,"client_record_id":client,"fields":fields}
    digest=hashlib.sha256(json.dumps(normalized,sort_keys=True,separators=(",", ":")).encode()).digest()
    engine=sync.get_engine()
    def authorize(db):
        if normal:
            return require_business_read(db, session, ACTION_FEATURES[action])
        scope, authorization = require_feature(db,session,"supplier.manage")
        require_feature(db,session,"supplier.view")
        return scope, authorization
    with write_transaction(engine) as db:
        scope,_=authorize(db)
        if actor!=scope["uid"]:
            raise ApiError(403,"ORIGINAL_ACTOR_REQUIRED","Queued supplier work belongs to another owner")
        # Serialize tenant-shared reference changes across branches, then lock
        # this branch's sequence. Never hard-delete a historical supplier.
        db.execute(text("SELECT branch_id FROM org_tenants WHERE tenant_id=:tid ORDER BY branch_id LIMIT 1"+
                        sync._lock_clause(engine)),scope).first()
        branch=sync._branch(db,scope,lock=True,engine=engine)
        authorize(db)
        args={**scope,"opid":opid,"local_seq":seq}
        previous=sync._row(db,sync.OPERATION_SQL,args)
        if previous:
            if (previous["device_id"]!=scope["did"] or bytes(previous["request_sha256"])!=digest
                    or previous["result_code"]!="SUPPLIER_SAVED"):
                raise ApiError(409,"OPERATION_CONFLICT","Supplier operation identity changed")
            return {"operation_id":opid,"status":"applied","replayed":True,
                "supplier_id":int(previous["result_entity_key"]),"change_seq":int(previous["last_change_seq"])}
        if sync._row(db,sync.SEQUENCE_SQL,args):
            raise ApiError(409,"SEQUENCE_CONFLICT","Device sequence already used")
        values={**scope,**fields,"client":client}
        if action=="create":
            exists=db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND (client_record_id=:client OR supplier_code=:supplier_code)"),values).first()
            if exists:
                raise ApiError(409,"SUPPLIER_IDENTITY_CONFLICT","Supplier code or client identity already exists")
            columns=",".join(FIELDS)
            binds=",".join(":"+f for f in FIELDS)
            sid=db.execute(text("INSERT INTO mst_suppliers(tenant_id,client_record_id,record_version,"+columns+") VALUES(:tid,:client,1,"+binds+")"),values).lastrowid
        else:
            row=db.execute(text("SELECT client_record_id,record_version,status FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid"+
                sync._lock_clause(engine)),{**scope,"sid":sid}).mappings().first()
            if row is None or (row["client_record_id"] or legacy_client(scope["tid"],sid))!=client:
                raise ApiError(404,"SUPPLIER_UNAVAILABLE","Supplier is outside this tenant")
            if row["record_version"]!=expected or row["status"]=="deleted":
                raise ApiError(409,"SUPPLIER_VERSION_CONFLICT","Supplier changed; review before retry")
            values.update(sid=sid)
            if action=="delete":
                db.execute(text("UPDATE mst_suppliers SET status='deleted',client_record_id=:client,record_version=record_version+1 WHERE tenant_id=:tid AND supplier_id=:sid"),values)
            else:
                collision=db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND supplier_code=:supplier_code AND supplier_id<>:sid"),values).first()
                if collision:
                    raise ApiError(409,"SUPPLIER_IDENTITY_CONFLICT","Supplier code already exists")
                assignments=",".join(f+"=:"+f for f in FIELDS)
                db.execute(text("UPDATE mst_suppliers SET "+assignments+",client_record_id=:client,record_version=record_version+1 WHERE tenant_id=:tid AND supplier_id=:sid"),values)
        version=1 if action=="create" else expected+1
        branches = ([branch] if not normal else db.execute(text(
            "SELECT branch_id,sync_revision FROM org_tenants WHERE tenant_id=:tid "
            "AND tenant_status='active' AND branch_status='active' ORDER BY branch_id"+
            sync._lock_clause(engine)),scope).mappings().all())
        # Suppliers are shared only within this tenant. Every active branch gets
        # its own ordered change cursor, including tombstones, in this transaction.
        change = None
        for target in branches:
            sequence = int(target['sync_revision']) + 1
            target_scope = {**scope, 'bid': target['branch_id'], 'change': sequence}
            db.execute(text("UPDATE org_tenants SET sync_revision=:change WHERE tenant_id=:tid AND branch_id=:bid"), target_scope)
            db.execute(text("INSERT INTO ops_sync_changes(tenant_id,branch_id,change_seq,entity_type,entity_key,record_version,change_kind,origin_operation_id) VALUES(:tid,:bid,:change,'supplier',:entity,:version,:change_kind,:opid)"),
                {**args, **target_scope, "entity":str(sid), "version":version,
                 "change_kind":"tombstone" if action=="delete" else "upsert"})
            if target['branch_id'] == scope['bid']:
                change = sequence
        authorize(db)
        if change is None:
            raise ApiError(409,'SUPPLIER_SCOPE_CHANGED','Current branch changed during supplier delivery')
        db.execute(text("INSERT INTO ops_sync_operations(tenant_id,branch_id,device_id,user_id,operation_id,local_sequence,request_sha256,entity_type,entity_key,operation_kind,process_status,result_code,result_entity_key,last_change_seq) VALUES(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,'supplier',:entity,:action,'applied','SUPPLIER_SAVED',:entity,:change)"),{**args,"digest":digest,"entity":str(sid),"action":action,"change":change})
    return {"operation_id":opid,"supplier_id":int(sid),"status":"applied","change_seq":change,"replayed":False}


def lookup_receipt(session,operation_id, *, normal=False):
    opid=sync._uuid(operation_id);engine=sync.get_engine()
    with write_transaction(engine) as db:
        scope,_=(require_business_read(db,session,"supplier.view") if normal
                 else require_feature(db,session,"supplier.manage"))
        sync._branch(db,scope,lock=True,engine=engine)
        row=db.execute(text("SELECT user_id,device_id,operation_kind,request_sha256,result_code,result_entity_key,last_change_seq FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid"),{**scope,"opid":opid}).mappings().first()
        if row is None:raise ApiError(404,"SUPPLIER_RECEIPT_NOT_FOUND","No committed supplier receipt exists")
        if row["user_id"]!=scope["uid"] or row["device_id"]!=scope["did"] or row["result_code"]!="SUPPLIER_SAVED":
            raise ApiError(403,"RECEIPT_NOT_ALLOWED","Receipt belongs to a different actor or device")
        if normal:
            feature = ACTION_FEATURES.get(row['operation_kind'])
            if feature is None:
                raise ApiError(403,'RECEIPT_NOT_ALLOWED','Unknown supplier action')
            require_business_read(db,session,feature)
        receipt = {"operation_id":opid,"supplier_id":int(row["result_entity_key"]),"change_seq":int(row["last_change_seq"]),"status":"applied","replayed":True}
        if normal:
            receipt['request_sha256'] = bytes(row['request_sha256']).hex()
            # The original actor/device may reconcile a tombstone after archive;
            # the public directory continues to hide deleted suppliers.
            supplier = db.execute(text("SELECT supplier_id,tenant_id,client_record_id,record_version,"+
                ",".join(FIELDS)+" FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid"),
                {**scope, 'sid': receipt['supplier_id']}).mappings().first()
            if supplier is None:
                raise ApiError(409, 'SUPPLIER_PROJECTION_MISSING', 'Committed supplier projection is unavailable')
            _, authorization = require_business_read(db, session, 'supplier.view')
            receipt['projection'] = {'authorization': authorization, 'supplier': dict(supplier)}
        return receipt
