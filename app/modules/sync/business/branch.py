"""Branch settings, regional names, work items and direct changes."""
from __future__ import annotations

import hashlib
import json
import re

from sqlalchemy import text

from app.modules.sync.business.finance.graph import _v2_graph_host
from app.modules.sync.business.inventory import _v2_authorize_inventory_command
from app.modules.sync.replica_contract import (
    V2_IDENTIFIER_RE,
    _REGIONAL_ENTITIES,
    _REGIONAL_LANGUAGES,
    _v2_projection_required,
)
from app.modules.sync.replica_policy import _v2_authorize_module_command
from app.modules.sync.replica_store import (
    _lock_clause,
    _v2_ensure_epoch,
    _v2_get_identity,
    _v2_has_schema,
    _v2_upsert_identity,
)


def _v2_regional_authorized(decisions, session, domain, body, function):
    fields = body.get("fields")
    if not isinstance(fields, dict):
        return False
    entity = fields.get("entity_type")
    registered = _REGIONAL_ENTITIES.get(entity)
    if not registered or domain != "regional_name_" + entity.lower() or function != registered[4]:
        return False
    if entity in ("PRODUCT", "CATEGORY"):
        return _v2_authorize_inventory_command(decisions, session, registered[0], function)
    if entity == "SUPPLIER":
        return _v2_authorize_module_command(decisions, session, "supplier", function)
    decision = decisions.get(function)
    if decision is not None:
        return bool(decision.allowed)
    if any(k.startswith("customers.") and k.count(".") >= 2 for k in decisions):
        return False
    return bool(getattr(decisions.get("customer.manage"), "allowed", False))


def _v2_regional_source(db, scope, entity, uid):
    kind, table, idcol, namecol, _ = _REGIONAL_ENTITIES[entity]
    if entity == "SUPPLIER":
        from app.modules.suppliers.service import legacy_client
        identity = _v2_get_identity(db, scope["bid"], kind, uid)
        if identity and int(identity["tenant_id"]) != int(scope["tid"]):
            _v2_projection_required("Supplier regional name scope mismatch")
        host = str(identity["host_key"]) if identity else ""
        # Existing supplier masters are tenant owned; names remain branch owned.
        rows = db.execute(text("SELECT supplier_id,supplier_name,client_record_id FROM mst_suppliers "
                               "WHERE tenant_id=:tid ORDER BY supplier_id LIMIT 10001"), scope).mappings().all()
        if len(rows) > 10000:
            _v2_projection_required("Supplier identity index required")
        matches = [row for row in rows if str(row["supplier_id"]) == host or
                   (not host and (row["client_record_id"] or legacy_client(scope["tid"], row["supplier_id"])) == uid)]
        if len(matches) != 1:
            _v2_projection_required("Regional supplier parent is unavailable")
        return str(matches[0][idcol]), str(matches[0][namecol])
    if entity == "CATEGORY":
        identity = _v2_get_identity(db, scope["bid"], kind, uid)
        if identity and int(identity["tenant_id"]) != int(scope["tid"]):
            _v2_projection_required("Regional name identity scope mismatch")
        host = str(identity["host_key"]) if identity else ""
        if not host and uid.startswith("host:cat:") and uid[9:].isdigit():
            host = uid[9:]
        if not host.isdigit():
            _v2_projection_required("Regional category parent is not available yet")
        # Categories are existing shared canonical masters. The translation itself
        # is always tenant/branch owned; no category master is modified here.
        row = db.execute(text("SELECT category_id,category_name FROM mst_categories WHERE category_id=:id"),
                         {"id": int(host)}).mappings().first()
        if row is None:
            _v2_projection_required("Regional category parent is unavailable")
        return str(row[idcol]), str(row[namecol])
    row = _v2_graph_host(db, scope, kind, uid, table, idcol)
    return str(row[idcol]), str(row[namecol])


def _v2_regional_aggregate(row):
    fields = ("entity_type", "entity_uid", "name_field", "name", "regional_name",
              "regional_language", "source_name_hash", "translation_origin", "actor_uid",
              "record_version", "modified_at_ms", "deleted_at_ms")
    return {**{key: row[key] for key in fields}, "deleted": row["deleted_at_ms"] is not None}


def _v2_apply_regional_name(db, scope, aggregate_uid, body, base_revision, now_ms):
    fields = body.get("fields")
    if body.get("action") not in ("upsert", "archive") or not isinstance(fields, dict):
        return "REJECTED", None, None, None
    expected = {"entity_type", "entity_uid", "name_field", "name", "regional_name",
                "regional_language", "source_name_hash", "translation_origin"}
    if set(fields) != expected or any(not isinstance(v, str) for v in fields.values()):
        return "REJECTED", None, None, None
    entity = fields["entity_type"]
    if (entity not in _REGIONAL_ENTITIES or fields["name_field"] != "name"
            or fields["regional_language"] not in _REGIONAL_LANGUAGES
            or fields["translation_origin"] not in ("MANUAL", "AUTO")
            or not V2_IDENTIFIER_RE.fullmatch(fields["entity_uid"])
            or any(not 1 <= len(fields[k]) <= 180 or fields[k] != fields[k].strip()
                   or re.search(r"[\x00-\x1f\x7f]", fields[k]) for k in ("name", "regional_name"))
            or fields["source_name_hash"] != hashlib.sha256(fields["name"].encode("utf-8")).hexdigest()):
        return "REJECTED", None, None, None
    host, actual_name = _v2_regional_source(db, scope, entity, fields["entity_uid"])
    force_overwrite = body.get("force_overwrite") is True
    if body["action"] == "upsert" and actual_name.strip() != fields["name"]:
        if force_overwrite:
            fields = {
                **fields,
                "name": actual_name.strip(),
                "source_name_hash": hashlib.sha256(actual_name.strip().encode("utf-8")).hexdigest(),
            }
        else:
            return "CONFLICT", None, None, None
    existing = db.execute(text("""
        SELECT * FROM mst_regional_names
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    identity = _v2_get_identity(db, scope["bid"], "regional_name_" + entity.lower(), aggregate_uid)
    if identity and int(identity["tenant_id"]) != int(scope["tid"]):
        _v2_projection_required("Regional name scope mismatch")
    known = int(identity["server_revision"]) if identity else int(existing["record_version"]) if existing else 0
    if base_revision != known and not force_overwrite:
        return "CONFLICT", None, None, None
    if existing and any(existing[k] != fields[k] for k in ("entity_type", "entity_uid", "name_field", "regional_language")):
        return "REJECTED", None, None, None
    duplicate = db.execute(text("""
        SELECT record_uid, record_version FROM mst_regional_names WHERE tenant_id=:tid AND branch_id=:bid
          AND entity_type=:entity_type AND entity_host_key=:host AND name_field=:name_field
          AND regional_language=:regional_language AND record_uid<>:ruid
    """), {**scope, **fields, "host": host, "ruid": aggregate_uid}).mappings().first()
    target_uid = aggregate_uid
    if duplicate:
        if not force_overwrite:
            return "CONFLICT", None, None, None
        target_uid = str(duplicate["record_uid"])
        existing = db.execute(text("""
            SELECT * FROM mst_regional_names
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {**scope, "ruid": target_uid}).mappings().first()
        identity = _v2_get_identity(db, scope["bid"], "regional_name_" + entity.lower(), target_uid)
        known = max(
            known,
            int(identity["server_revision"]) if identity else int(existing["record_version"]) if existing else 0,
        )
    if body["action"] == "archive" and existing is None:
        return "CONFLICT", None, None, None
    values = {**fields, "tenant_id": scope["tid"], "branch_id": scope["bid"],
              "record_uid": target_uid, "entity_host_key": host, "actor_uid": str(scope["uid"]),
              "record_version": known + 1, "modified_at_ms": now_ms,
              "deleted_at_ms": now_ms if body["action"] == "archive" else None}
    if existing is None:
        columns = list(values)
        db.execute(text("INSERT INTO mst_regional_names (" + ",".join(columns) + ") VALUES (" +
                        ",".join(":" + k for k in columns) + ")"), values)
    else:
        update = ",".join(k + "=:" + k for k in values if k not in ("tenant_id", "branch_id", "record_uid"))
        db.execute(text("UPDATE mst_regional_names SET " + update +
                        " WHERE tenant_id=:tenant_id AND branch_id=:branch_id AND record_uid=:record_uid"), values)
    _v2_upsert_identity(db, scope, "regional_name_" + entity.lower(), target_uid,
                       target_uid, known + 1, now_ms, identity)
    agg_out = _v2_regional_aggregate(values)
    if target_uid != aggregate_uid:
        agg_out["_canonical_aggregate_uid"] = target_uid
    return "APPLIED", known + 1, agg_out, dict(existing) if existing else None


def _v2_apply_branch_settings(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
    if body_obj.get("action") != "upsert":
        return "REJECTED", None, None, None
    setting_code = str(body_obj.get("setting_code") or "").strip()
    value = body_obj.get("value")
    if setting_code not in REPLICABLE_BRANCH_SETTING_KEYS or not isinstance(value, dict):
        return "REJECTED", None, None, None
    canonical_uid = f"bset:{scope['bid']}:{setting_code}"[:128]
    identity = db.execute(text("""
        SELECT record_uid, entity_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    if identity is None and canonical_uid != aggregate_uid:
        identity = db.execute(text("""
            SELECT record_uid, entity_uid, host_key, server_revision
            FROM syn_replica_identity
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
        """), {"tid": scope["tid"], "bid": scope["bid"], "uid": canonical_uid}).mappings().first()

    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    existing = db.execute(text("""
        SELECT record_uid, config_version, value_json
        FROM ops_branch_settings
        WHERE tenant_id=:tid AND branch_id=:bid
          AND owner_scope='BRANCH' AND setting_code=:code
        LIMIT 1
    """), {**scope, "code": setting_code}).mappings().first()
    if identity is None and existing is not None:
        identity = db.execute(text("""
            SELECT record_uid, entity_uid, host_key, server_revision
            FROM syn_replica_identity
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='branch_settings' AND host_key=:hkey
            LIMIT 1
        """), {"tid": scope["tid"], "bid": scope["bid"], "hkey": str(existing["record_uid"])}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["config_version"]) if existing is not None else 0)
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None
    if existing is None:
        host_uid = canonical_uid if aggregate_uid.startswith("setting:") else aggregate_uid[:128]
        cfg_ver = 1
        db.execute(text("""
            INSERT INTO ops_branch_settings
            (tenant_id, branch_id, record_uid, setting_code, owner_scope,
             config_version, value_json, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :code, 'BRANCH', 1, :vjson, 1, :now, NULL)
        """), {**scope, "ruid": host_uid, "code": setting_code, "vjson": encoded, "now": now_ms})
    else:
        host_uid = str(existing["record_uid"])
        cfg_ver = int(existing["config_version"]) + 1
        db.execute(text("""
            UPDATE ops_branch_settings
            SET value_json=:vjson, config_version=:cver,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=NULL
            WHERE branch_id=:bid AND record_uid=:ruid
        """), {"vjson": encoded, "cver": cfg_ver, "now": now_ms,
               "bid": scope["bid"], "ruid": host_uid})

    new_rev = known_rev + 1
    stored_uid = canonical_uid if aggregate_uid.startswith(("setting:", "bset:")) else aggregate_uid[:128]
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": stored_uid,
               "hkey": host_uid, "srev": new_rev, "now": now_ms})
    else:
        next_entity_uid = str(identity["entity_uid"])
        if next_entity_uid.startswith("setting:"):
            # Normalize legacy setting:<bid>:<code> identity to canonical bset:<bid>:<code>
            # only if no separate canonical row exists.
            other = db.execute(text("""
                SELECT 1 FROM syn_replica_identity
                WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
                  AND record_uid<>:iruid
                LIMIT 1
            """), {"bid": scope["bid"], "uid": canonical_uid, "iruid": str(identity["record_uid"])}).first()
            if other is None:
                next_entity_uid = canonical_uid
        db.execute(text("""
            UPDATE syn_replica_identity
            SET entity_uid=:euid, host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND record_uid=:iruid
        """), {"bid": scope["bid"], "euid": next_entity_uid, "hkey": host_uid, "srev": new_rev,
               "now": now_ms, "iruid": str(identity["record_uid"])})
        stored_uid = next_entity_uid
    aggregate = {
        "setting_code": setting_code,
        "owner_scope": "BRANCH",
        "config_version": cfg_ver,
        "value": value,
        "deleted": False,
    }
    if stored_uid != aggregate_uid:
        aggregate["_canonical_aggregate_uid"] = stored_uid
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_work_items(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from uuid import uuid4
    action = body_obj.get("action")
    if action not in ("upsert", "cancel"):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='work_items' AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "uid": aggregate_uid}).mappings().first()

    existing = db.execute(text("""
        SELECT record_uid, source_kind, source_uid, action_code, state,
               requested_by, assignee_uid, reason, request_key, record_version
        FROM ops_work_items
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        LIMIT 1
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None

    if action == "cancel":
        if existing is None:
            return "REJECTED", None, None, None
        db.execute(text("""
            UPDATE ops_work_items
            SET state='CANCELLED', record_version=record_version+1, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {**scope, "ruid": aggregate_uid, "now": now_ms})
    else:
        fields = body_obj.get("fields")
        if not isinstance(fields, dict):
            return "REJECTED", None, None, None
        source_kind = str(fields.get("source_kind") or "").strip()[:64]
        source_uid = str(fields.get("source_uid") or "").strip()[:128]
        action_code = str(fields.get("action_code") or "").strip()[:64]
        state = str(fields.get("state") or "PENDING_REVIEW").strip()[:64]
        requested_by = str(fields.get("requested_by") or f"user:{scope['uid']}").strip()[:128]
        assignee_uid = fields.get("assignee_uid")
        if assignee_uid is not None:
            assignee_uid = str(assignee_uid).strip()[:128] or None
        decided_by = fields.get("decided_by")
        if decided_by is not None:
            decided_by = str(decided_by).strip()[:128] or None
        if decided_by is not None and decided_by == requested_by:
            return "REJECTED", None, None, None
        reason = fields.get("reason")
        if reason is not None:
            reason = str(reason).strip()[:250] or None
        request_key = str(fields.get("request_key") or f"wi:{aggregate_uid}")[:128]
        if not source_kind or not source_uid or not action_code:
            return "REJECTED", None, None, None
        if existing is None:
            db.execute(text("""
                INSERT INTO ops_work_items
                (tenant_id, branch_id, record_uid, source_kind, source_uid, action_code,
                 state, requested_by, assignee_uid, decided_by, reason, request_key,
                 record_version, modified_at_ms)
                VALUES (:tid, :bid, :ruid, :skind, :suid, :acode, :state, :reqby,
                        :assign, :decby, :reason, :rkey, 1, :now)
            """), {
                **scope, "ruid": aggregate_uid, "skind": source_kind,
                "suid": source_uid, "acode": action_code, "state": state,
                "reqby": requested_by, "assign": assignee_uid, "decby": decided_by,
                "reason": reason, "rkey": request_key, "now": now_ms,
            })
        else:
            db.execute(text("""
                UPDATE ops_work_items
                SET state=:state, assignee_uid=:assign, decided_by=:decby,
                    reason=:reason, record_version=record_version+1, modified_at_ms=:now
                WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
            """), {
                **scope, "ruid": aggregate_uid, "state": state,
                "assign": assignee_uid, "decby": decided_by,
                "reason": reason, "now": now_ms,
            })

    updated = db.execute(text("""
        SELECT record_uid, source_kind, source_uid, action_code, state,
               requested_by, assignee_uid, decided_by, reason, request_key, record_version
        FROM ops_work_items
        WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().one()
    new_rev = known_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'work_items', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": aggregate_uid,
               "hkey": aggregate_uid, "srev": new_rev, "now": now_ms})
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET server_revision=:srev, record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='work_items' AND entity_uid=:uid
        """), {"bid": scope["bid"], "srev": new_rev, "now": now_ms, "uid": aggregate_uid})
    aggregate = {
        "record_uid": updated["record_uid"],
        "source_kind": updated["source_kind"],
        "source_uid": updated["source_uid"],
        "action_code": updated["action_code"],
        "state": updated["state"],
        "requested_by": updated["requested_by"],
        "assignee_uid": updated["assignee_uid"],
        "decided_by": updated["decided_by"],
        "reason": updated["reason"],
        "request_key": updated["request_key"],
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, before_img


def record_direct_branch_setting_change(
    db, scope, setting_code: str, value: dict, cfg_ver: int, now_ms: int, *, engine=None
):
    """Mirror direct PUT /devices/branch-settings into Business Sync v2 log when installed."""
    from uuid import uuid4
    from sqlalchemy import inspect as sa_inspect
    if not _v2_has_schema(db):
        return
    branch_sql = (
        "SELECT replica_epoch, replica_floor_seq, replica_head_seq "
        "FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid"
    )
    if engine is not None:
        branch_sql += _lock_clause(engine)
    branch = db.execute(text(branch_sql), scope).mappings().first()
    if branch is None:
        return
    _v2_ensure_epoch(db, scope, dict(branch))
    agg_uid = f"bset:{scope['bid']}:{setting_code}"[:128]
    identity = db.execute(text("""
        SELECT server_revision FROM syn_replica_identity
        WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
    """), {"bid": scope["bid"], "uid": agg_uid}).mappings().first()
    prev_rev = int(identity["server_revision"]) if identity is not None else 0
    new_rev = prev_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id, branch_id, record_uid, entity_kind, entity_uid, host_key,
             server_revision, record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :uid, :hkey, :srev, 1, :now)
        """), {**scope, "ruid": str(uuid4()), "uid": agg_uid,
               "hkey": agg_uid, "srev": new_rev, "now": now_ms})
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET server_revision=:srev, record_version=record_version+1, modified_at_ms=:now
            WHERE branch_id=:bid AND entity_kind='branch_settings' AND entity_uid=:uid
        """), {"bid": scope["bid"], "srev": new_rev, "now": now_ms, "uid": agg_uid})

    head = int(branch.get("replica_head_seq") or 0)
    change_seq = head + 1
    db.execute(text("""
        UPDATE org_tenants SET replica_head_seq=:next
        WHERE tenant_id=:tid AND branch_id=:bid
    """), {**scope, "next": change_seq})
    aggregate = {
        "setting_code": setting_code,
        "owner_scope": "BRANCH",
        "config_version": cfg_ver,
        "value": value,
        "deleted": False,
    }
    event_body = json.dumps(aggregate, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    op_uid = f"direct-bset-{uuid4().hex}"
    req_hash = hashlib.sha256(event_body.encode("utf-8")).hexdigest()
    inst = f"direct:{scope['did']}"
    max_seq = db.execute(text("""
        SELECT COALESCE(MAX(local_seq), 0) FROM ops_replica_log
        WHERE branch_id=:bid AND installation_uid=:inst
    """), {"bid": scope["bid"], "inst": inst}).scalar_one()
    db.execute(text("""
        INSERT INTO ops_replica_log
        (tenant_id, branch_id, record_uid, installation_uid, local_seq,
         aggregate_kind, aggregate_uid, actor_uid, policy_revision,
         base_revision, result_revision, result_code, request_hash,
         change_seq, event_body, processed_ms, record_version, modified_at_ms)
        VALUES (:tid, :bid, :op, :inst, :lseq, 'branch_settings', :auid, :actor, 'direct',
                :base, :res_rev, 'APPLIED', :rhash, :cseq, :ebody, :now, 1, :now)
    """), {
        **scope, "op": op_uid, "inst": inst, "lseq": int(max_seq) + 1,
        "auid": agg_uid, "actor": str(scope["uid"]), "base": prev_rev,
        "res_rev": new_rev, "rhash": req_hash, "cseq": change_seq,
        "ebody": event_body, "now": now_ms,
    })
    if sa_inspect(db).has_table("ops_revision_audit"):
        db.execute(text("""
            INSERT INTO ops_revision_audit
            (tenant_id, branch_id, record_uid, aggregate_kind, aggregate_uid, rev_no,
             actor_uid, device_ref, operation_uid, event_ms, before_patch, after_patch,
             record_version, modified_at_ms)
            VALUES (:tid, :bid, :ruid, 'branch_settings', :auid, :rev,
                    :actor, :dev, :op, :now, NULL, :after, 1, :now)
        """), {
            **scope, "ruid": str(uuid4()), "auid": agg_uid, "rev": new_rev,
            "actor": str(scope["uid"]), "dev": str(scope["did"]),
            "op": op_uid, "now": now_ms, "after": event_body,
        })
