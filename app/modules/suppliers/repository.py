"""Read-only repository over existing mst_suppliers; no route is registered.

A future authenticated adapter must resolve current supplier.read action/plan
permissions and branch-relevant supplier IDs. Request fields are not grants.
"""
import hashlib
import json
from flask import current_app
from sqlalchemy import bindparam, text
from app.core.errors import ApiError
from app.core import pilot
from app.modules.sync import service as sync

MAX_AUTHORIZED_SUPPLIERS = 1000
FIELDS = ("supplier_id", "tenant_id", "supplier_code", "supplier_name", "contact_name",
          "phone_e164", "email", "address_line", "gstin", "status", "record_version", "client_record_id")


def read_suppliers(db, session, *, authorized_supplier_ids, search="", status=None,
                   after_supplier_id=0, limit=40, expected_snapshot=None):
    if not (current_app.config.get("APP_ENV") in ("development", "staging") or
            pilot.enabled("KALLAH_PHASE1_SUPPLIER_ENABLED", session, "supplier.view", db)):
        raise ApiError(503, "SUPPLIER_READ_DISABLED", "Supplier prototype is isolated")
    scope = sync._actor(session, require_enabled=False)
    for field in ("permissions", "plan_permissions"):
        grants = session.get(field)
        if not isinstance(grants, (set, frozenset, list, tuple)) or "supplier.read" not in grants:
            raise ApiError(403, "NOT_ALLOWED", "Explicit supplier read authorization required")
    # None never means all tenant suppliers, even for an owner.
    if (not isinstance(authorized_supplier_ids, (set, frozenset)) or
            len(authorized_supplier_ids) > MAX_AUTHORIZED_SUPPLIERS or
            any(type(i) is not int or i <= 0 for i in authorized_supplier_ids)):
        raise ApiError(403, "SUPPLIER_SCOPE_REQUIRED", "Authorized supplier subset required")
    after = sync._positive(after_supplier_id, "after_supplier_id", allow_zero=True)
    size = sync._positive(limit, "limit", maximum=100)
    if (not isinstance(search, str) or len(search) > 140 or
            status not in (None, "active", "disabled", "deleted")):
        raise ApiError(400, "INVALID_INPUT", "Invalid supplier query")
    if expected_snapshot is not None and (not isinstance(expected_snapshot, str) or
            len(expected_snapshot) != 64 or any(c not in "0123456789abcdef" for c in expected_snapshot)):
        raise ApiError(400, "INVALID_INPUT", "Invalid supplier snapshot")
    if after and expected_snapshot is None:
        raise ApiError(400, "SUPPLIER_SNAPSHOT_REQUIRED", "Restart supplier read")
    if sync._row(db, sync.SCOPE_SQL, scope) is None:
        raise ApiError(403, "BRANCH_REVOKED", "Device branch/license unavailable")
    rows = []
    if authorized_supplier_ids:
        escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        query = text("SELECT " + ",".join(FIELDS) + """ FROM mst_suppliers
            WHERE tenant_id=:tid AND supplier_id IN :allowed_ids
              AND (:status IS NULL OR status=:status)
              AND (supplier_name LIKE :search ESCAPE '!' OR supplier_code LIKE :search ESCAPE '!')
            ORDER BY supplier_id LIMIT 1001""").bindparams(bindparam("allowed_ids", expanding=True))
        rows = [dict(row) for row in db.execute(query, {**scope,
            "allowed_ids": sorted(authorized_supplier_ids), "status": status,
            "search": "%" + escaped + "%"}).mappings()]
    envelope = {"tenant_id": scope["tid"], "branch_id": scope["bid"],
                "device_id": scope["did"], "user_id": scope["uid"]}
    digest = hashlib.sha256(json.dumps({**envelope, "search": search, "status": status,
        "authorized_supplier_ids": sorted(authorized_supplier_ids), "suppliers": rows},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if expected_snapshot is not None and expected_snapshot != digest:
        raise ApiError(409, "SUPPLIER_SNAPSHOT_CHANGED", "Restart supplier read")
    remaining = [row for row in rows if row["supplier_id"] > after]
    page, more = remaining[:size], len(remaining) > size
    return {**envelope, "suppliers": page, "supplier_snapshot": digest,
            "has_more": more, "next_after_supplier_id": page[-1]["supplier_id"] if more else None}
