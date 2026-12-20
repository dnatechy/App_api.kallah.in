"""Build the authenticated branch or page snapshot and sign its manifest."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy import text

from app.core.errors import ApiError
from app.modules.sync.business.branch import _v2_regional_aggregate
from app.modules.sync.business.finance.graph import _V2_FINANCIAL_DOMAINS
from app.modules.sync.business.finance.projection import _v2_financial_projection
from app.modules.sync.business.partners import (
    _v2_crm_group_snapshot_items,
    _v2_supplier_snapshot_items,
)
from app.modules.sync.replica_contract import (
    V2_FILTER_VERSION,
    V2_MAX_SNAPSHOT_ITEMS,
    V2_MODULE_DOMAINS,
    _REGIONAL_ENTITIES,
)
from app.modules.sync.replica_policy import (
    _v2_enabled_domains_for_policy,
    _v2_scope_envelope,
    _v2_stream_domains,
    _v2_verify_scope,
)
from app.modules.sync.replica_store import (
    _positive,
    _v2_decimal_to_milli,
    _v2_decimal_to_paise,
    _v2_ensure_epoch,
    _v2_has_schema,
    _v2_load_context,
    _v2_now_ms,
    _v2_table_cols,
)


def v2_snapshot(session: dict, args, *, get_engine) -> dict:
    from uuid import uuid4
    from app.core.device_crypto import lease_key_id, sign_snapshot_manifest
    from app.modules.business_counter import customer as cust
    stream = args.get("stream", "general")
    filter_ver = _positive(args.get("filter_version", V2_FILTER_VERSION), "filter_version")
    if filter_ver != V2_FILTER_VERSION:
        raise ApiError(400, "UNSUPPORTED_FILTER_VERSION", "Unsupported filter_version")
    engine = get_engine()
    with engine.begin() as db:
        if not _v2_has_schema(db):
            raise ApiError(503, "SYNC_V2_SCHEMA_REQUIRED", "v2 replication schema is not installed")
        scope, _, decisions, _, installation_uid, branch = _v2_load_context(
            db, session, lock_branch=True, engine=engine
        )
        epoch = _v2_ensure_epoch(db, scope, branch)
        _v2_verify_scope(dict(args), scope, installation_uid, epoch)
        enabled = _v2_enabled_domains_for_policy(decisions, db)
        domains = sorted(_v2_stream_domains(stream, enabled))
        head_seq = int(branch.get("replica_head_seq") or 0)
        items = []
        regional_types = [entity for entity in _REGIONAL_ENTITIES if "regional_name_" + entity.lower() in domains]
        if regional_types:
            type_params = {"rt" + str(i): entity for i, entity in enumerate(regional_types)}
            placeholders = ",".join(":" + key for key in type_params)
            rows = db.execute(text("SELECT * FROM mst_regional_names WHERE tenant_id=:tid AND branch_id=:bid "
                                   "AND entity_type IN (" + placeholders + ") ORDER BY record_uid LIMIT :lim"),
                              {**scope, **type_params, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Regional names exceed snapshot item limit")
            # Build canonical parent UID maps so orphaned or alias-UID regional
            # names never break client snapshots with missing_regional_name_parent.
            prod_canonical_by_id = {}
            prod_alias_to_canonical = {}
            if "PRODUCT" in regional_types:
                bp_ids = {
                    int(r[0])
                    for r in db.execute(
                        text("SELECT product_id FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid"),
                        scope,
                    ).all()
                }
                p_idents = db.execute(
                    text("SELECT entity_uid, host_key FROM syn_replica_identity WHERE branch_id=:bid AND entity_kind='inv_product'"),
                    {"bid": scope["bid"]},
                ).mappings().all()
                for pi in p_idents:
                    hk = str(pi["host_key"] or "")
                    if hk.isdigit() and int(hk) in bp_ids:
                        pid = int(hk)
                        if pid not in prod_canonical_by_id:
                            prod_canonical_by_id[pid] = str(pi["entity_uid"])
                for pid in bp_ids:
                    canon = prod_canonical_by_id.setdefault(pid, f"host:item:{pid}")
                    prod_alias_to_canonical[f"host:item:{pid}"] = canon
                    prod_alias_to_canonical[canon] = canon
                for pi in p_idents:
                    hk = str(pi["host_key"] or "")
                    if hk.isdigit() and int(hk) in prod_canonical_by_id:
                        prod_alias_to_canonical[str(pi["entity_uid"])] = prod_canonical_by_id[int(hk)]
            for row in rows:
                agg = _v2_regional_aggregate(row)
                if row["entity_type"] == "PRODUCT" and row.get("deleted_at_ms") is None:
                    raw_uid = str(row["entity_uid"])
                    canonical_uid = prod_alias_to_canonical.get(raw_uid)
                    if canonical_uid is None:
                        # Orphaned regional name whose product is no longer in this branch.
                        continue
                    agg["entity_uid"] = canonical_uid
                items.append({
                    "aggregate_kind": "regional_name_" + row["entity_type"].lower(),
                    "aggregate_uid": row["record_uid"],
                    "revision": int(row["record_version"]),
                    "aggregate": agg,
                })
        if "customer" in domains:
            rows = db.execute(text("""
                SELECT c.customer_id, c.client_record_id, c.customer_code, c.customer_name,
                       c.contact_name, c.phone_e164, c.email, c.address_line, c.gstin,
                       c.status, c.record_version,
                       i.entity_uid AS replica_uid,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM mst_customers c
                LEFT JOIN syn_replica_identity i
                  ON i.tenant_id=c.tenant_id AND i.branch_id=c.branch_id AND i.entity_kind='customer'
                 AND i.host_key=CAST(c.customer_id AS CHAR)
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.customer_id ASC
                LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(rows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "Snapshot exceeds bounded item limit")
            for r in rows:
                uid = r["replica_uid"] or r["client_record_id"] or cust.legacy_client(scope, r["customer_id"])
                items.append({
                    "aggregate_kind": "customer",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "customer_uid": uid,
                        "customer_code": r["customer_code"],
                        "customer_name": r["customer_name"],
                        "contact_name": r["contact_name"],
                        "phone_e164": r["phone_e164"],
                        "email": r["email"],
                        "address_line": r["address_line"],
                        "gstin": r["gstin"],
                        "status": r["status"],
                        "deleted": r["status"] == "deleted",
                    },
                })
        if "branch_settings" in domains:
            from app.modules.devices.system_sync import REPLICABLE_BRANCH_SETTING_KEYS
            brows = db.execute(text("""
                SELECT s.record_uid, s.setting_code, s.owner_scope,
                       s.config_version, s.value_json, s.deleted_at_ms,
                       i.entity_uid AS replica_uid,
                       COALESCE(i.server_revision, s.config_version) AS server_revision
                FROM ops_branch_settings s
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=s.branch_id AND i.entity_kind='branch_settings'
                 AND i.host_key=s.record_uid
                WHERE s.tenant_id=:tid AND s.branch_id=:bid
                  AND s.owner_scope='BRANCH' AND s.deleted_at_ms IS NULL
                ORDER BY s.setting_code ASC
                LIMIT :lim
            """), {**scope, "lim": 201}).mappings().all()
            if len(brows) > 200:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "branch_settings snapshot exceeds bounded item limit")
            for r in brows:
                if r["setting_code"] not in REPLICABLE_BRANCH_SETTING_KEYS:
                    continue
                try:
                    val = json.loads(r["value_json"])
                except Exception:
                    continue
                if not isinstance(val, dict):
                    continue
                canonical_bset_uid = f"bset:{scope['bid']}:{r['setting_code']}"[:128]
                rep_uid = str(r["replica_uid"]) if r.get("replica_uid") else ""
                snap_uid = (
                    rep_uid
                    if rep_uid and not rep_uid.startswith("setting:")
                    else canonical_bset_uid
                )
                items.append({
                    "aggregate_kind": "branch_settings",
                    "aggregate_uid": snap_uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "setting_code": r["setting_code"],
                        "owner_scope": r["owner_scope"],
                        "config_version": int(r["config_version"]),
                        "value": val,
                        "deleted": False,
                    },
                })
        if "work_items" in domains:
            wrows = db.execute(text("""
                SELECT w.record_uid, w.source_kind, w.source_uid, w.action_code,
                       w.state, w.requested_by, w.assignee_uid, w.decided_by,
                       w.reason, w.request_key, w.record_version, w.deleted_at_ms,
                       COALESCE(i.server_revision, w.record_version) AS server_revision
                FROM ops_work_items w
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=w.branch_id AND i.entity_kind='work_items'
                 AND i.entity_uid=w.record_uid
                WHERE w.tenant_id=:tid AND w.branch_id=:bid
                  AND w.deleted_at_ms IS NULL
                ORDER BY w.modified_at_ms DESC
                LIMIT :lim
            """), {**scope, "lim": 201}).mappings().all()
            if len(wrows) > 200:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "work_items snapshot exceeds bounded item limit")
            for r in wrows:
                items.append({
                    "aggregate_kind": "work_items",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "source_kind": r["source_kind"],
                        "source_uid": r["source_uid"],
                        "action_code": r["action_code"],
                        "state": r["state"],
                        "requested_by": r["requested_by"],
                        "assignee_uid": r["assignee_uid"],
                        "decided_by": r["decided_by"],
                        "reason": r["reason"],
                        "request_key": r["request_key"],
                        "deleted": False,
                    },
                })
        # Inventory domains emitted in strict topological parent order.
        unit_id_to_uid: dict[int, str] = {}
        cat_id_to_uid: dict[int, str] = {}
        prod_id_to_uid: dict[int, str] = {}
        if "inv_unit" in domains:
            urows = db.execute(text("""
                SELECT u.unit_id, u.unit_code, u.unit_name, u.unit_symbol, u.quantity_decimals, u.status,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_units u
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_unit'
                 AND i.host_key=CAST(u.unit_id AS CHAR)
                ORDER BY u.unit_id ASC LIMIT :lim
            """), {"bid": scope["bid"], "lim": 501}).mappings().all()
            if len(urows) > 500:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_unit snapshot exceeds bounded item limit")
            for r in urows:
                uid = r["entity_uid"] or f"host:unit:{r['unit_id']}"
                unit_id_to_uid[int(r["unit_id"])] = uid
                items.append({
                    "aggregate_kind": "inv_unit",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "unit_uid": uid,
                        "unit_code": r["unit_code"],
                        "unit_name": r["unit_name"],
                        "unit_symbol": r["unit_symbol"],
                        "decimal_precision": int(r["quantity_decimals"]),
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_category" in domains:
            crows = db.execute(text("""
                SELECT c.category_id, c.category_code, c.category_name, c.parent_category_id,
                       c.sort_order, c.status,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_categories c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_category'
                 AND i.host_key=CAST(c.category_id AS CHAR)
                ORDER BY COALESCE(c.parent_category_id, 0) ASC, c.category_id ASC LIMIT :lim
            """), {"bid": scope["bid"], "lim": 1001}).mappings().all()
            if len(crows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_category snapshot exceeds bounded item limit")
            for r in crows:
                uid = r["entity_uid"] or f"host:cat:{r['category_id']}"
                cat_id_to_uid[int(r["category_id"])] = uid
            code_by_cid = {int(r["category_id"]): r["category_code"] for r in crows}
            for r in crows:
                cid = int(r["category_id"])
                uid = cat_id_to_uid[cid]
                pid = r["parent_category_id"]
                items.append({
                    "aggregate_kind": "inv_category",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "category_uid": uid,
                        "category_code": r["category_code"],
                        "name": r["category_name"],
                        "parent_category_uid": cat_id_to_uid.get(int(pid)) if pid is not None else None,
                        "parent_category_code": code_by_cid.get(int(pid)) if pid is not None else None,
                        "sort_order": int(r["sort_order"] or 0),
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_product" in domains:
            prows = db.execute(text("""
                SELECT p.product_id, p.product_code, p.product_name, p.product_type, p.barcode,
                       p.description, p.category_id, p.unit_id, p.status,
                       u.unit_code, c.category_code,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM mst_products p
                JOIN mst_units u ON u.unit_id=p.unit_id
                LEFT JOIN mst_categories c ON c.category_id=p.category_id
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=:bid AND i.entity_kind='inv_product'
                 AND i.host_key=CAST(p.product_id AS CHAR)
                WHERE p.product_id IN (
                    SELECT product_id FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid
                ) OR i.entity_uid IS NOT NULL
                ORDER BY p.product_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            for r in prows:
                pid = int(r["product_id"])
                uid = r["entity_uid"] or f"host:item:{pid}"
                prod_id_to_uid[pid] = uid
                items.append({
                    "aggregate_kind": "inv_product",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "item_uid": uid,
                        "item_code": r["product_code"],
                        "item_name": r["product_name"],
                        "item_type": "SERVICE" if r["product_type"] == "service" else "PRODUCT",
                        "unit_uid": unit_id_to_uid.get(int(r["unit_id"])),
                        "unit_code": r["unit_code"],
                        "category_uid": cat_id_to_uid.get(int(r["category_id"])) if r["category_id"] else None,
                        "category_code": r["category_code"],
                        "barcode": r["barcode"],
                        "description": r["description"],
                        "is_active": 1 if r["status"] == "active" else 0,
                        "deleted": r["status"] != "active",
                    },
                })
        if "inv_branch_item" in domains:
            bp_cols = _v2_table_cols(db, "mst_branch_products")
            ext_select = (
                "COALESCE(bp.cost_price_paise, 0) AS cost_price_paise, "
                "COALESCE(bp.reorder_level_milli, 0) AS reorder_level_milli,"
                if "cost_price_paise" in bp_cols and "reorder_level_milli" in bp_cols
                else "0 AS cost_price_paise, 0 AS reorder_level_milli,"
            )
            bprows = db.execute(text(f"""
                SELECT bp.branch_id, bp.product_id, bp.selling_price, {ext_select}
                       bp.is_available, bp.record_version, p.product_code
                FROM mst_branch_products bp
                JOIN mst_products p ON p.product_id=bp.product_id
                WHERE bp.tenant_id=:tid AND bp.branch_id=:bid
                ORDER BY bp.product_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            bp_ident_rows = db.execute(text(
                "SELECT entity_uid, host_key, server_revision FROM syn_replica_identity "
                "WHERE branch_id=:bid AND entity_kind='inv_branch_item'"
            ), {"bid": scope["bid"]}).mappings().all()
            bp_ident_map = {str(r["host_key"]): r for r in bp_ident_rows if r["host_key"]}
            for r in bprows:
                pid = int(r["product_id"])
                hkey = f"{scope['bid']}:{pid}"
                ident = bp_ident_map.get(hkey)
                uid = (ident["entity_uid"] if ident else None) or f"host:bi:{scope['bid']}:{pid}"
                srev = int(ident["server_revision"]) if ident else int(r["record_version"] or 1)
                items.append({
                    "aggregate_kind": "inv_branch_item",
                    "aggregate_uid": uid,
                    "revision": srev,
                    "aggregate": {
                        "branch_item_uid": uid,
                        "item_uid": prod_id_to_uid.get(pid) or f"host:item:{pid}",
                        "item_code": r["product_code"],
                        "selling_price_paise": _v2_decimal_to_paise(r["selling_price"]),
                        "cost_price_paise": int(r["cost_price_paise"] or 0),
                        "reorder_level_milli": int(r["reorder_level_milli"] or 0),
                        "is_available": 1 if r["is_available"] else 0,
                        "deleted": False,
                    },
                })
        if "inv_stock_movement" in domains:
            mv_cols = _v2_table_cols(db, "inv_stock_movements")
            doc_cols = _v2_table_cols(db, "ops_documents")
            note_sel = "m.client_note" if "client_note" in mv_cols else "NULL AS client_note"
            ts_sel = "d.client_created_ms" if "client_created_ms" in doc_cols else "NULL AS client_created_ms"
            mrows = db.execute(text(f"""
                SELECT m.movement_id, m.product_id, m.movement_type, m.quantity_change,
                       {note_sel}, {ts_sel}, p.product_code,
                       i.entity_uid, COALESCE(i.server_revision, 1) AS server_revision
                FROM inv_stock_movements m
                JOIN mst_products p ON p.product_id=m.product_id
                LEFT JOIN ops_documents d ON d.document_id=m.document_id
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=m.branch_id AND i.entity_kind='inv_stock_movement'
                 AND i.host_key=CAST(m.movement_id AS CHAR)
                WHERE m.tenant_id=:tid AND m.branch_id=:bid
                ORDER BY m.movement_id ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS}).mappings().all()
            rev_reason = {
                "purchase_in": "PURCHASE",
                "sale_out": "SALE",
                "sale_return_in": "SALE_RETURN",
                "purchase_return_out": "PURCHASE_RETURN",
                "transfer_out": "TRANSFER_OUT",
                "transfer_in": "TRANSFER_IN",
                "adjust_in": "ADJUSTMENT",
                "adjust_out": "ADJUSTMENT",
            }
            for r in mrows:
                pid = int(r["product_id"])
                uid = r["entity_uid"] or f"host:mv:{r['movement_id']}"
                items.append({
                    "aggregate_kind": "inv_stock_movement",
                    "aggregate_uid": uid,
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "movement_uid": uid,
                        "item_uid": prod_id_to_uid.get(pid) or f"host:item:{pid}",
                        "item_code": r["product_code"],
                        "reason": rev_reason.get(r["movement_type"], "ADJUSTMENT"),
                        "qty_delta_milli": _v2_decimal_to_milli(r["quantity_change"]),
                        "movement_at_ms": int(r["client_created_ms"]) if r["client_created_ms"] is not None else _v2_now_ms(),
                        "notes": r["client_note"],
                        "deleted": False,
                    },
                })
        if "inv_unit_conversion" in domains:
            ucrows = db.execute(text("""
                SELECT c.record_uid, c.item_uid, c.from_unit_uid, c.to_unit_uid,
                       c.numerator, c.denominator, c.effective_ms, c.deleted_at_ms,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM mst_unit_conversions c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=c.branch_id AND i.entity_kind='inv_unit_conversion'
                 AND i.entity_uid=c.record_uid
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.modified_at_ms ASC LIMIT :lim
            """), {**scope, "lim": 1001}).mappings().all()
            if len(ucrows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_unit_conversion snapshot exceeds bounded item limit")
            for r in ucrows:
                items.append({
                    "aggregate_kind": "inv_unit_conversion",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "item_uid": r["item_uid"],
                        "from_unit_uid": r["from_unit_uid"],
                        "to_unit_uid": r["to_unit_uid"],
                        "numerator": int(r["numerator"]),
                        "denominator": int(r["denominator"]),
                        "effective_ms": int(r["effective_ms"]),
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        if "inv_stock_reservation" in domains:
            srrows = db.execute(text("""
                SELECT r.record_uid, r.item_uid, r.source_line_uid, r.bucket,
                       r.qty_milli, r.state, r.expires_ms, r.deleted_at_ms,
                       COALESCE(i.server_revision, r.record_version) AS server_revision
                FROM inv_stock_reservations r
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=r.branch_id AND i.entity_kind='inv_stock_reservation'
                 AND i.entity_uid=r.record_uid
                WHERE r.tenant_id=:tid AND r.branch_id=:bid
                ORDER BY r.modified_at_ms ASC LIMIT :lim
            """), {**scope, "lim": 1001}).mappings().all()
            if len(srrows) > 1000:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_stock_reservation snapshot exceeds bounded item limit")
            for r in srrows:
                items.append({
                    "aggregate_kind": "inv_stock_reservation",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "item_uid": r["item_uid"],
                        "source_line_uid": r["source_line_uid"],
                        "bucket": r["bucket"],
                        "qty_milli": int(r["qty_milli"]),
                        "state": r["state"],
                        "expires_ms": int(r["expires_ms"]) if r["expires_ms"] is not None else None,
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        if "inv_stock_cost" in domains:
            corows = db.execute(text("""
                SELECT c.record_uid, c.movement_uid, c.layer_ref, c.item_uid,
                       c.qty_delta_milli, c.value_delta_paise, c.event_ms, c.deleted_at_ms,
                       COALESCE(i.server_revision, c.record_version) AS server_revision
                FROM inv_stock_cost_entries c
                LEFT JOIN syn_replica_identity i
                  ON i.branch_id=c.branch_id AND i.entity_kind='inv_stock_cost'
                 AND i.entity_uid=c.record_uid
                WHERE c.tenant_id=:tid AND c.branch_id=:bid
                ORDER BY c.event_ms ASC LIMIT :lim
            """), {**scope, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
            if len(corows) > V2_MAX_SNAPSHOT_ITEMS:
                raise ApiError(413, "SNAPSHOT_TOO_LARGE", "inv_stock_cost snapshot exceeds bounded item limit")
            for r in corows:
                items.append({
                    "aggregate_kind": "inv_stock_cost",
                    "aggregate_uid": str(r["record_uid"]),
                    "revision": int(r["server_revision"]),
                    "aggregate": {
                        "record_uid": r["record_uid"],
                        "movement_uid": r["movement_uid"],
                        "layer_ref": r["layer_ref"],
                        "item_uid": r["item_uid"],
                        "qty_delta_milli": int(r["qty_delta_milli"]),
                        "value_delta_paise": int(r["value_delta_paise"]),
                        "event_ms": int(r["event_ms"]),
                        "deleted": r["deleted_at_ms"] is not None,
                    },
                })
        mod_domains = sorted((d for d in domains if d in V2_MODULE_DOMAINS),key=lambda d: {'cash_register':0,'sales_document':1,'credit_obligation':2}.get(d,3))
        if mod_domains:
            proj_cache = {}
            for mdom in mod_domains:
                canonical_uids = set()
                if mdom == "supplier":
                    supplier_items = _v2_supplier_snapshot_items(db, scope, _v2_now_ms())
                    items.extend(supplier_items)
                    canonical_uids = {item["aggregate_uid"] for item in supplier_items}
                elif mdom == "crm_group":
                    group_items = _v2_crm_group_snapshot_items(db, scope)
                    items.extend(group_items)
                    canonical_uids = {item["aggregate_uid"] for item in group_items}
                mrows = db.execute(text("""
                    SELECT i.entity_uid, i.server_revision, latest_log.event_body
                    FROM syn_replica_identity i
                    LEFT JOIN (
                        SELECT l1.aggregate_uid, l1.event_body
                        FROM ops_replica_log l1
                        INNER JOIN (
                            SELECT aggregate_uid, MAX(change_seq) AS max_seq
                            FROM ops_replica_log
                            WHERE tenant_id=:tid AND branch_id=:bid
                              AND aggregate_kind=:kind AND result_code='APPLIED'
                            GROUP BY aggregate_uid
                        ) lmax ON lmax.aggregate_uid=l1.aggregate_uid AND lmax.max_seq=l1.change_seq
                        WHERE l1.tenant_id=:tid AND l1.branch_id=:bid
                          AND l1.aggregate_kind=:kind AND l1.result_code='APPLIED'
                    ) latest_log ON latest_log.aggregate_uid=i.entity_uid
                    WHERE i.tenant_id=:tid AND i.branch_id=:bid AND i.entity_kind=:kind
                    ORDER BY i.modified_at_ms ASC LIMIT :lim
                """), {**scope, "kind": mdom, "lim": V2_MAX_SNAPSHOT_ITEMS + 1}).mappings().all()
                if len(mrows) > V2_MAX_SNAPSHOT_ITEMS:
                    raise ApiError(413, "SNAPSHOT_TOO_LARGE", f"{mdom} snapshot exceeds bounded item limit")
                sales_source_map = {}
                if mdom == "sales_document":
                    srows = db.execute(text("""
                        SELECT a.aggregate_uid, a.after_patch
                        FROM ops_revision_audit a
                        INNER JOIN (
                            SELECT aggregate_uid, MAX(rev_no) AS max_rev
                            FROM ops_revision_audit
                            WHERE tenant_id=:tid AND branch_id=:bid AND aggregate_kind='sales_source'
                            GROUP BY aggregate_uid
                        ) latest ON latest.aggregate_uid=a.aggregate_uid AND latest.max_rev=a.rev_no
                        WHERE a.tenant_id=:tid AND a.branch_id=:bid AND a.aggregate_kind='sales_source'
                    """), scope).mappings().all()
                    sales_source_map = {
                        str(sr["aggregate_uid"]): sr["after_patch"]
                        for sr in srows
                        if sr["after_patch"]
                    }
                for r in mrows:
                    if str(r["entity_uid"]) in canonical_uids:
                        continue
                    raw = r["event_body"]
                    if not raw:
                        if mdom in {"supplier", "crm_group"}:
                            items.append({
                                "aggregate_kind": mdom, "aggregate_uid": str(r["entity_uid"]),
                                "revision": int(r["server_revision"]),
                                "aggregate": {"unavailable": "canonical_" + mdom + "_source_missing"},
                            })
                        continue
                    try:
                        agg_obj = json.loads(raw)
                    except Exception:
                        continue
                    if mdom in {"supplier", "crm_group"} and not (isinstance(agg_obj, dict) and "canonical_graph" in agg_obj):
                        # Old echo-only receipts are historical evidence, not a
                        # canonical master. Keep the incomplete source visible.
                        items.append({
                            "aggregate_kind": mdom, "aggregate_uid": str(r["entity_uid"]),
                            "revision": int(r["server_revision"]),
                            "aggregate": {"unavailable": "canonical_" + mdom + "_source_missing"},
                        })
                        continue
                    if isinstance(agg_obj, dict):
                        if mdom == "sales_document":
                            sale_uid = next(
                                (e.get("uid_val") for e in agg_obj.get("canonical_graph", {}).get("rows", []) if e.get("table") == "pos_sales"),
                                None,
                            )
                            if sale_uid and sale_uid != str(r["entity_uid"]):
                                continue
                            source = sales_source_map.get(str(sale_uid)) if sale_uid else None
                            if source:
                                agg_obj = json.loads(source)
                        if mdom in _V2_FINANCIAL_DOMAINS:
                            try:
                                agg_obj = _v2_financial_projection(
                                    db, scope, agg_obj, proj_cache=proj_cache
                                )
                            except (ApiError, KeyError, ValueError):
                                agg_obj = {"unavailable": "canonical_financial_source_missing"}
                        items.append({
                            "aggregate_kind": mdom,
                            "aggregate_uid": str(r["entity_uid"]),
                            "revision": int(r["server_revision"]),
                            "aggregate": agg_obj,
                        })
    items.sort(key=lambda item: item["aggregate_kind"].startswith("regional_name_"))
    canonical_items = json.dumps(
        items, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    digest_sha256 = hashlib.sha256(canonical_items).hexdigest()
    snapshot_uid = str(uuid4())
    manifest_claims = {
        "v": 1,
        "key_id": lease_key_id(),
        "snapshot_uid": snapshot_uid,
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "stream": stream,
        "filter_version": filter_ver,
        "sequence": head_seq,
        "domains": domains,
        "item_count": len(items),
        "digest_sha256": digest_sha256,
        "issued_ms": _v2_now_ms(),
    }
    try:
        signed_manifest = sign_snapshot_manifest(manifest_claims)
    except RuntimeError as exc:
        raise ApiError(503, "SNAPSHOT_SIGNING_UNAVAILABLE", "Snapshot signing key unavailable") from exc
    return {
        **_v2_scope_envelope(scope, installation_uid, epoch),
        "snapshot_uid": snapshot_uid,
        "stream": stream,
        "filter_version": filter_ver,
        "sequence": head_seq,
        "domains": domains,
        "digest_sha256": digest_sha256,
        "signed_manifest": signed_manifest,
        "items": items,
    }
