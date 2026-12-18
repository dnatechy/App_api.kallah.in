"""Construct bounded device requests. Never accept SQL or replacement values from a browser."""
from uuid import uuid4
from .analysis import require

EDITABLE = {"customer", "supplier", "inv_product", "inv_category", "inv_unit"}
DISPLAY = {"name", "customer_name", "supplier_name", "category_name", "product_name",
           "item_name", "unit_name", "unit_code", "category_code", "product_code",
           "status", "is_active", "deleted", "sort_order", "barcode"}


def fields(data):
    if not isinstance(data, dict):
        return {}
    values = data.get("fields", data)
    if not isinstance(values, dict):
        return {}
    return {k: str(v)[:180] for k, v in values.items() if k in DISPLAY and v is not None}


def statements(proof, mode, revision, stamp):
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
        ops.append(dict(sql="""INSERT INTO syn_replica_commands
            (branch_id,record_uid,installation_uid,local_seq,aggregate_kind,aggregate_uid,base_revision,
            actor_uid,policy_revision,function_key,command_body,request_hash,state,record_version,modified_at_ms)
            SELECT branch_id,?,installation_uid,(SELECT MAX(x.local_seq)+1 FROM syn_replica_commands x
             WHERE x.branch_id=c.branch_id AND x.installation_uid=c.installation_uid),
            aggregate_kind,aggregate_uid,?,actor_uid,policy_revision,function_key,command_body,request_hash,
            'PENDING',1,? FROM syn_replica_commands c WHERE changes()=1 AND record_uid=?
            AND installation_uid=? AND deleted_at_ms=? AND request_hash=? AND branch_id IN
            (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)""",
            args=[str(uuid4()),revision,stamp,proof["op"],proof["inst"],stamp,proof["hash"],*args[:2]]))
    else:
        ops.append(dict(sql="""UPDATE syn_replica_checkpoints SET snapshot_uid=NULL
            WHERE changes()=1 AND installation_uid=? AND stream_key='general' AND branch_id IN
            (SELECT branch_id FROM org_branches WHERE tenant_uid=? AND branch_uid=?)""",
            args=[proof["inst"],*args[:2]]))
    return ops
