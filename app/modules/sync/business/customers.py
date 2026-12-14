"""Customer field normalization and transactional writes for business sync v2."""
import json
import re
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import text

from app.core.errors import ApiError


def _client_record_id(scope: dict, uid: str) -> str:
    clean = str(uid or "").strip()
    if len(clean) <= 36:
        return clean
    return str(uuid5(NAMESPACE_URL, f"kallah:v2:customer:{scope['tid']}:{clean}"))


def normalize_customer_fields(raw_fields, aggregate_uid: str):
    """Accept both canonical 8-field customer payloads and ModuleFoundation party envelopes."""
    if not isinstance(raw_fields, dict):
        return raw_fields
    if "row" not in raw_fields and "table" not in raw_fields and "customer_code" in raw_fields:
        return raw_fields
    row = raw_fields.get("row") if isinstance(raw_fields.get("row"), dict) else {}
    raw_code = raw_fields.get("customer_code")
    if not isinstance(raw_code, str) or not raw_code.strip():
        clean_uid = re.sub(r"[^A-Za-z0-9]", "", str(aggregate_uid or ""))
        raw_code = f"CUST-{clean_uid[:12].upper()}" if clean_uid else "CUST-LOCAL"
    raw_name = raw_fields.get("customer_name") or row.get("party_name")
    raw_phone = raw_fields.get("phone_e164") or row.get("phone")
    phone_val = None
    if isinstance(raw_phone, str) and raw_phone.strip():
        compact = re.sub(r"[\s\-()]+", "", raw_phone.strip())
        if re.fullmatch(r"[0-9]{10}", compact):
            phone_val = f"+91{compact}"
        elif re.fullmatch(r"[1-9][0-9]{6,14}", compact):
            phone_val = f"+{compact}"
        else:
            phone_val = compact
    raw_addr = raw_fields.get("address_line")
    if raw_addr is None:
        raw_addr = row.get("address_json")
    addr_val = None
    if isinstance(raw_addr, str) and raw_addr.strip():
        addr_str = raw_addr.strip()
        if addr_str.startswith("{"):
            try:
                parsed = json.loads(addr_str)
                if isinstance(parsed, dict):
                    addr_str = str(
                        parsed.get("address_line")
                        or parsed.get("text")
                        or parsed.get("line1")
                        or parsed.get("address")
                        or ""
                    ).strip()
            except Exception:
                pass
        addr_str = re.sub(r"[\x00-\x1f]+", " ", addr_str).strip()
        addr_val = addr_str[:255] if addr_str else None
    raw_gst = raw_fields.get("gstin")
    if raw_gst is None:
        raw_gst = row.get("tax_number")
    gst_val = None
    if isinstance(raw_gst, str) and raw_gst.strip():
        gst_val = raw_gst.strip().upper()
    raw_status = str(raw_fields.get("status") or "active").strip().lower()
    status_val = "disabled" if raw_status in ("inactive", "disabled") else "active"
    return {
        "customer_code": str(raw_code).strip()[:50],
        "customer_name": str(raw_name).strip()[:140] if isinstance(raw_name, str) else raw_name,
        "contact_name": raw_fields.get("contact_name") if isinstance(raw_fields.get("contact_name"), str) else None,
        "phone_e164": phone_val,
        "email": raw_fields.get("email") if isinstance(raw_fields.get("email"), str) else None,
        "address_line": addr_val,
        "gstin": gst_val,
        "status": status_val,
    }


def apply_customer(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    from app.modules.business_counter import customer as cust
    client_id = _client_record_id(scope, aggregate_uid)
    if "canonical_graph" in body_obj:
        from app.modules.sync.business.module_graphs import (
            NATIVE_TABLES, _upsert_native_row, _upsert_identity, _get_identity,
        )
        graph = body_obj.get("canonical_graph")
        if (not isinstance(graph, dict) or graph.get("version") != 1
                or not isinstance(graph.get("rows"), list) or not graph["rows"]):
            raise ApiError(400, "INVALID_CANONICAL_GRAPH", "Invalid customer canonical_graph")
        identity = _get_identity(db, scope, "customer", aggregate_uid)
        known_rev = int(identity["server_revision"]) if identity is not None else 0
        if identity is None:
            existing_c = db.execute(text("""
                SELECT customer_id, record_version FROM mst_customers
                WHERE tenant_id=:tid AND branch_id=:bid AND client_record_id=:cid_ref LIMIT 1
            """), {**scope, "cid_ref": client_id}).mappings().first()
            if existing_c is not None:
                known_rev = int(existing_c["record_version"] or 0)
        if base_revision != known_rev:
            return "CONFLICT", None, None, None
        for entry in graph["rows"]:
            if not isinstance(entry, dict):
                continue
            table = str(entry.get("table") or "")
            uid_val = str(entry.get("uid_val") or "")
            row = entry.get("row") if isinstance(entry.get("row"), dict) else {}
            if table in NATIVE_TABLES and uid_val:
                _upsert_native_row(db, scope, table, uid_val, row, now_ms)
            elif table == "mst_parties" and uid_val:
                is_del = bool(entry.get("deleted")) or row.get("deleted_at_ms") is not None or int(row.get("is_active", 1)) == 0
                cident = _get_identity(db, scope, "customer", uid_val)
                cid = int(cident["host_key"]) if (cident and str(cident["host_key"]).isdigit()) else None
                if cid is None:
                    found = db.execute(text(
                        "SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND client_record_id=:cid_ref LIMIT 1"
                    ), {**scope, "cid_ref": _client_record_id(scope, uid_val)}).first()
                    if found:
                        cid = int(found[0])
                if cid is not None and is_del:
                    db.execute(text("""
                        UPDATE mst_customers SET status='deleted', record_version=record_version+1
                        WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
                    """), {**scope, "cid": cid})
                    _upsert_identity(db, scope, "customer", uid_val, str(cid), (int(cident["server_revision"]) if cident else 0) + 1, now_ms, cident)
        new_rev = known_rev + 1
        resolved_host = identity["host_key"] if identity else None
        if not resolved_host:
            existing_host = db.execute(text(
                "SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND client_record_id=:cid_ref LIMIT 1"
            ), {**scope, "cid_ref": client_id}).first()
            resolved_host = str(existing_host[0]) if existing_host else aggregate_uid
        _upsert_identity(db, scope, "customer", aggregate_uid, str(resolved_host), new_rev, now_ms, identity)
        return "APPLIED", new_rev, {"canonical_graph": {"version": 1, "rows": graph["rows"]}}, None

    action = body_obj.get("action")
    if action not in ("upsert", "archive", "save_preferences", "merge_profiles"):
        return "REJECTED", None, None, None
    identity = db.execute(text("""
        SELECT record_uid, host_key, server_revision
        FROM syn_replica_identity
        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
    """), {"tid": scope["tid"], "bid": scope["bid"], "uid": aggregate_uid}).mappings().first()
    known_rev = int(identity["server_revision"]) if identity is not None else 0
    raw_host_key = str(identity["host_key"]).strip() if (identity and identity["host_key"] is not None) else ""
    cid = int(raw_host_key) if raw_host_key.isdigit() else None
    if cid is None:
        existing_by_uid = db.execute(text("""
            SELECT customer_id, record_version FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid AND client_record_id=:cid_ref
            LIMIT 1
        """), {**scope, "cid_ref": client_id}).mappings().first()
        if existing_by_uid is not None:
            cid = int(existing_by_uid["customer_id"])
            if identity is None:
                known_rev = int(existing_by_uid["record_version"] or 0)
    if base_revision != known_rev:
        return "CONFLICT", None, None, None

    before_img = None
    if cid is not None:
        existing = db.execute(text("""
            SELECT customer_id,client_record_id,customer_code,customer_name,contact_name,
                   phone_e164,email,address_line,gstin,status,record_version
            FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
        """), {**scope, "cid": cid}).mappings().first()
        if existing is not None:
            before_img = dict(existing)

    if action == "archive":
        if cid is None or before_img is None:
            return "REJECTED", None, None, None
        db.execute(text("""
            UPDATE mst_customers
            SET status='deleted', record_version=record_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
        """), {**scope, "cid": cid})
    elif action in ("save_preferences", "merge_profiles"):
        if cid is None or before_img is None:
            return "REJECTED", None, None, None
        if action == "merge_profiles":
            raw_fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
            dup_uid = raw_fields.get("duplicate_party_uid")
            if isinstance(dup_uid, str) and dup_uid.strip():
                dup_id = db.execute(text("""
                    SELECT host_key, server_revision FROM syn_replica_identity
                    WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
                """), {"tid": scope["tid"], "bid": scope["bid"], "uid": dup_uid.strip()}).mappings().first()
                if dup_id and dup_id["host_key"] and str(dup_id["host_key"]).strip().isdigit():
                    db.execute(text("""
                        UPDATE mst_customers
                        SET status='deleted', record_version=record_version+1
                        WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
                    """), {**scope, "cid": int(str(dup_id["host_key"]).strip())})
                    dup_rev = int(dup_id["server_revision"] or 0) + 1
                    db.execute(text("""
                        UPDATE syn_replica_identity
                        SET server_revision=:rev, record_version=record_version+1, modified_at_ms=:now
                        WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
                    """), {**scope, "rev": dup_rev, "now": now_ms, "uid": dup_uid.strip()})
        db.execute(text("""
            UPDATE mst_customers
            SET record_version=record_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
        """), {**scope, "cid": cid})
    else:
        fields = body_obj.get("fields")
        raw_fields = normalize_customer_fields(fields, aggregate_uid)
        if before_img is not None and isinstance(fields, dict):
            raw_fields = {**raw_fields}
            for key in ("customer_code", "contact_name", "email"):
                if key not in fields:
                    raw_fields[key] = before_img[key]
        try:
            normalized = cust.fields(raw_fields)
        except ApiError:
            return "REJECTED", None, None, None
        dup = db.execute(text("""
            SELECT customer_id FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid
              AND customer_id<>:cid
              AND (customer_code=:code OR client_record_id=:client)
        """), {
            **scope, "cid": cid or 0,
            "code": normalized["customer_code"], "client": client_id,
        }).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        args = {**scope, **normalized, "client": client_id}
        if cid is None:
            cid = db.execute(text(
                "INSERT INTO mst_customers(tenant_id,branch_id,client_record_id,"
                + ",".join(cust.FIELDS)
                + ",record_version,marketing_opt_in) VALUES(:tid,:bid,:client,"
                + ",".join(":" + f for f in cust.FIELDS)
                + ",1,0)"
            ), args).lastrowid
        else:
            db.execute(text(
                "UPDATE mst_customers SET client_record_id=:client,"
                + ",".join(f + "=:" + f for f in cust.FIELDS)
                + ",record_version=record_version+1 "
                "WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid"
            ), {**args, "cid": cid})

    updated = db.execute(text("""
        SELECT customer_id,client_record_id,customer_code,customer_name,contact_name,
               phone_e164,email,address_line,gstin,status,record_version
        FROM mst_customers
        WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
    """), {**scope, "cid": cid}).mappings().one()
    new_rev = known_rev + 1
    if identity is None:
        db.execute(text("""
            INSERT INTO syn_replica_identity
            (tenant_id,branch_id,record_uid,entity_kind,entity_uid,host_key,
             server_revision,record_version,modified_at_ms)
            VALUES (:tid,:bid,:ruid,'customer',:uid,:hkey,:srev,1,:now)
        """), {
            **scope, "ruid": str(uuid4()), "uid": aggregate_uid,
            "hkey": str(cid), "srev": new_rev, "now": now_ms,
        })
    else:
        db.execute(text("""
            UPDATE syn_replica_identity
            SET host_key=:hkey, server_revision=:srev,
                record_version=record_version+1, modified_at_ms=:now
            WHERE tenant_id=:tid AND branch_id=:bid AND entity_kind='customer' AND entity_uid=:uid
        """), {
            "tid": scope["tid"], "bid": scope["bid"], "hkey": str(cid), "srev": new_rev,
            "now": now_ms, "uid": aggregate_uid,
        })
    aggregate = {
        "customer_uid": aggregate_uid,
        "customer_code": updated["customer_code"],
        "customer_name": updated["customer_name"],
        "contact_name": updated["contact_name"],
        "phone_e164": updated["phone_e164"],
        "email": updated["email"],
        "address_line": updated["address_line"],
        "gstin": updated["gstin"],
        "status": updated["status"],
        "deleted": updated["status"] == "deleted",
    }
    return "APPLIED", new_rev, aggregate, before_img
