"""Inventory units, categories, stock and product writes."""
from __future__ import annotations

import json

from sqlalchemy import text

from app.modules.sync.replica_store import (
    _lock_clause,
    _v2_decimal_to_milli,
    _v2_get_identity,
    _v2_inventory_revision,
    _v2_milli_to_decimal_str,
    _v2_paise_to_decimal_str,
    _v2_table_cols,
    _v2_upsert_identity,
)


def _v2_authorize_inventory_command(decisions, session: dict, agg_kind: str, fn_key: str) -> bool:
    """Fail-closed authorization for Inventory v2 commands."""
    role = str(session.get("role_code") or "").strip().lower()
    if role not in ("owner", "manager", "senior_employee", "employee"):
        return False
    exact = decisions.get(fn_key)
    if exact is not None:
        return bool(exact.allowed)
    # Only enforce strict 3-part-only mode when canonical Inventory write keys
    # are seeded in org_features; legacy/outdated feature catalogs fall back cleanly.
    canonical_write_seeded = any(
        k in decisions
        for k in (
            "inventory.products.create_product",
            "inventory.count_adjust.post_adjustment",
            "inventory.stock_ledger.idempotent_posting",
        )
    )
    if canonical_write_seeded:
        return False
    parts = fn_key.split(".")
    if len(parts) >= 2 and parts[0] == "inventory":
        sub = decisions.get(f"inventory.{parts[1]}")
        if sub is not None:
            return bool(sub.allowed and (role in ("owner", "manager") or sub.reason_code == "ROLE_GRANTED"))
    legacy_key = (
        "inventory.adjust"
        if agg_kind in ("inv_stock_movement", "inv_stock_cost", "inv_stock_reservation")
        else "inventory.manage"
    )
    legacy = decisions.get(legacy_key)
    if legacy is not None:
        return bool(legacy.allowed)
    any_inv_allowed = any(
        k.lower().startswith("inventory.") and bool(d.allowed)
        for k, d in decisions.items()
    )
    return bool(role in ("owner", "manager") and any_inv_allowed)


def _v2_apply_inv_unit(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_unit", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    code = str(fields.get("unit_code") or "").strip()[:20]
    name = str(fields.get("unit_name") or "").strip()[:60]
    symbol = str(fields.get("unit_symbol") or code).strip()[:16]
    prec = fields.get("decimal_precision", 3)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not code or not name or not symbol or type(prec) is not int or not 0 <= prec <= 3:
        return "REJECTED", None, None, None

    uid_int = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if uid_int is not None:
        ex = db.execute(text(
            "SELECT unit_id, unit_code, unit_name, unit_symbol, quantity_decimals, status "
            "FROM mst_units WHERE unit_id=:id"
        ), {"id": uid_int}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if uid_int is None:
        by_code = db.execute(text(
            "SELECT unit_id, unit_code, unit_name, unit_symbol, quantity_decimals, status "
            "FROM mst_units WHERE unit_code=:code"
        ), {"code": code}).mappings().first()
        if by_code is not None:
            uid_int = int(by_code["unit_id"])
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_unit", aggregate_uid, identity, uid_int,
        f"host:unit:{uid_int}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    status_str = "active" if is_active == 1 else "inactive"
    if uid_int is None:
        uid_int = db.execute(text("""
            INSERT INTO mst_units (unit_code, unit_name, unit_symbol, quantity_decimals, status)
            VALUES (:code, :name, :sym, :prec, :st)
        """), {"code": code, "name": name, "sym": symbol, "prec": prec, "st": status_str}).lastrowid
    else:
        # Multi-tenant guard: never let one tenant archive or mutate a global unit
        # actively mapped to another tenant.
        other_tenant = db.execute(text("""
            SELECT 1 FROM syn_replica_identity
            WHERE entity_kind='inv_unit' AND host_key=:hkey AND tenant_id<>:tid
            LIMIT 1
        """), {"hkey": str(uid_int), "tid": scope["tid"]}).first()
        if other_tenant is not None and (
            deleted or is_active == 0 or before_img is None
            or before_img.get("unit_name") != name or int(before_img.get("quantity_decimals", prec)) != prec
        ):
            return "CONFLICT", None, None, None
        dup = db.execute(text(
            "SELECT unit_id FROM mst_units WHERE unit_code=:code AND unit_id<>:id"
        ), {"code": code, "id": uid_int}).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_units
            SET unit_name=:name, unit_symbol=:sym, quantity_decimals=:prec, status=:st
            WHERE unit_id=:id
        """), {"name": name, "sym": symbol, "prec": prec, "st": status_str, "id": uid_int})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_unit", aggregate_uid, str(uid_int), new_rev, now_ms, identity)
    aggregate = {
        "unit_uid": aggregate_uid,
        "unit_code": code,
        "unit_name": name,
        "unit_symbol": symbol,
        "decimal_precision": prec,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_resolve_category_id(db, branch_id: int, cat_uid: str | None, cat_code: str | None) -> int | None:
    if cat_uid:
        ident = _v2_get_identity(db, branch_id, "inv_category", cat_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if cat_code:
        row = db.execute(text(
            "SELECT category_id FROM mst_categories WHERE category_code=:code LIMIT 1"
        ), {"code": cat_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_apply_inv_category(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_category", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    code = str(fields.get("category_code") or "").strip()[:40]
    name = str(fields.get("name") or "").strip()[:120]
    parent_uid = str(fields.get("parent_category_uid") or "").strip() or None
    parent_code = str(fields.get("parent_category_code") or "").strip() or None
    sort_order = fields.get("sort_order", 0)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not code or not name or type(sort_order) is not int or sort_order < 0:
        return "REJECTED", None, None, None
    if parent_uid is not None and parent_uid == aggregate_uid:
        return "REJECTED", None, None, None

    cid = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if cid is not None:
        ex = db.execute(text(
            "SELECT category_id, category_code, category_name, parent_category_id, sort_order, status "
            "FROM mst_categories WHERE category_id=:id"
        ), {"id": cid}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if cid is None:
        by_code = db.execute(text(
            "SELECT category_id, category_code, category_name, parent_category_id, sort_order, status "
            "FROM mst_categories WHERE category_code=:code"
        ), {"code": code}).mappings().first()
        if by_code is not None:
            cid = int(by_code["category_id"])
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_category", aggregate_uid, identity, cid,
        f"host:cat:{cid}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    parent_id = None
    if parent_uid or parent_code:
        parent_id = _v2_resolve_category_id(db, scope["bid"], parent_uid, parent_code)
        if parent_id is None:
            return "REJECTED", None, None, None
        if cid is not None:
            if parent_id == cid:
                return "REJECTED", None, None, None
            walk = parent_id
            for _ in range(32):
                prow = db.execute(text(
                    "SELECT parent_category_id FROM mst_categories WHERE category_id=:id"
                ), {"id": walk}).first()
                if prow is None or prow[0] is None:
                    break
                walk = int(prow[0])
                if walk == cid:
                    return "REJECTED", None, None, None

    status_str = "active" if is_active == 1 else "inactive"
    if cid is None:
        cid = db.execute(text("""
            INSERT INTO mst_categories (category_code, category_name, parent_category_id, sort_order, status)
            VALUES (:code, :name, :pid, :ord, :st)
        """), {"code": code, "name": name, "pid": parent_id, "ord": sort_order, "st": status_str}).lastrowid
    else:
        dup = db.execute(text(
            "SELECT category_id FROM mst_categories WHERE category_code=:code AND category_id<>:id"
        ), {"code": code, "id": cid}).first()
        if dup is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_categories
            SET category_name=:name, parent_category_id=:pid, sort_order=:ord, status=:st
            WHERE category_id=:id
        """), {"name": name, "pid": parent_id, "ord": sort_order, "st": status_str, "id": cid})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_category", aggregate_uid, str(cid), new_rev, now_ms, identity)
    aggregate = {
        "category_uid": aggregate_uid,
        "category_code": code,
        "name": name,
        "parent_category_uid": parent_uid,
        "parent_category_code": parent_code,
        "sort_order": sort_order,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_ensure_uncategorized_id(db) -> int:
    row = db.execute(text(
        "SELECT category_id FROM mst_categories WHERE category_code='UNCATEGORIZED' LIMIT 1"
    )).first()
    if row is not None:
        return int(row[0])
    return int(db.execute(text("""
        INSERT INTO mst_categories (category_code, category_name, parent_category_id, sort_order, status)
        VALUES ('UNCATEGORIZED', 'Uncategorized', NULL, 0, 'active')
    """)).lastrowid)


def _v2_resolve_unit_id(db, branch_id: int, unit_uid: str | None, unit_code: str | None) -> int | None:
    if unit_uid:
        ident = _v2_get_identity(db, branch_id, "inv_unit", unit_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if unit_code:
        row = db.execute(text(
            "SELECT unit_id FROM mst_units WHERE unit_code=:code LIMIT 1"
        ), {"code": unit_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_resolve_product_id(db, scope: dict, item_uid: str | None, item_code: str | None) -> int | None:
    if item_uid:
        ident = _v2_get_identity(db, scope["bid"], "inv_product", item_uid)
        if ident and str(ident["host_key"] or "").isdigit():
            return int(ident["host_key"])
    if item_code:
        row = db.execute(text("""
            SELECT p.product_id FROM mst_products p
            JOIN mst_branch_products bp ON bp.product_id=p.product_id
            WHERE bp.tenant_id=:tid AND bp.branch_id=:bid AND p.product_code=:code
        """), {**scope, "code": item_code}).first()
        if row is not None:
            return int(row[0])
    return None


def _v2_apply_inv_product(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_product", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_code = str(fields.get("item_code") or "").strip()[:50]
    item_name = str(fields.get("item_name") or "").strip()[:180]
    item_type = str(fields.get("item_type") or "PRODUCT").strip().upper()
    unit_uid = str(fields.get("unit_uid") or "").strip() or None
    unit_code = str(fields.get("unit_code") or "").strip() or None
    cat_uid = str(fields.get("category_uid") or "").strip() or None
    cat_code = str(fields.get("category_code") or "").strip() or None
    barcode = str(fields.get("barcode") or "").strip()[:64] or None
    description = str(fields.get("description") or "").strip()[:500] or None
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_active = 0 if deleted else (0 if fields.get("is_active") in (0, False) else 1)
    if not item_code or not item_name or item_type not in ("PRODUCT", "SERVICE"):
        return "REJECTED", None, None, None

    unit_id = _v2_resolve_unit_id(db, scope["bid"], unit_uid, unit_code)
    if unit_id is None:
        return "REJECTED", None, None, None
    if cat_uid or cat_code:
        cat_id = _v2_resolve_category_id(db, scope["bid"], cat_uid, cat_code)
        if cat_id is None:
            return "REJECTED", None, None, None
    else:
        cat_id = _v2_ensure_uncategorized_id(db)

    pid = int(identity["host_key"]) if (identity and str(identity["host_key"] or "").isdigit()) else None
    before_img = None
    if pid is not None:
        ex = db.execute(text(
            "SELECT product_id, product_code, product_name, product_type, barcode, description, "
            "category_id, unit_id, track_stock, status FROM mst_products WHERE product_id=:id"
        ), {"id": pid}).mappings().first()
        if ex is not None:
            before_img = dict(ex)
    if pid is None:
        by_code = db.execute(text(
            "SELECT product_id, product_code, product_name, product_type, barcode, description, "
            "category_id, unit_id, track_stock, status FROM mst_products WHERE product_code=:code"
        ), {"code": item_code}).mappings().first()
        if by_code is not None:
            candidate = int(by_code["product_id"])
            branch_link = db.execute(text("""
                SELECT 1 FROM mst_branch_products
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {**scope, "pid": candidate}).first()
            if branch_link is None:
                return "CONFLICT", None, None, None
            pid = candidate
            before_img = dict(by_code)

    known_rev = _v2_inventory_revision(
        db, scope, "inv_product", aggregate_uid, identity, pid,
        f"host:item:{pid}", 1,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None

    if barcode is not None:
        bc_dup = db.execute(text(
            "SELECT product_id FROM mst_products WHERE barcode=:bc AND product_id<>:pid"
        ), {"bc": barcode, "pid": pid or 0}).first()
        if bc_dup is not None:
            return "CONFLICT", None, None, None

    host_type = "goods" if item_type == "PRODUCT" else "service"
    track_stock = 1 if item_type == "PRODUCT" else 0
    status_str = "active" if is_active == 1 else "inactive"
    if pid is None:
        pid = db.execute(text("""
            INSERT INTO mst_products
            (product_code, barcode, product_name, description, category_id, unit_id,
             product_type, track_stock, status)
            VALUES (:code, :bc, :name, :desc, :cid, :uid, :ptype, :track, :st)
        """), {
            "code": item_code, "bc": barcode, "name": item_name, "desc": description,
            "cid": cat_id, "uid": unit_id, "ptype": host_type, "track": track_stock, "st": status_str,
        }).lastrowid
    else:
        dup_code = db.execute(text(
            "SELECT product_id FROM mst_products WHERE product_code=:code AND product_id<>:pid"
        ), {"code": item_code, "pid": pid}).first()
        if dup_code is not None:
            return "CONFLICT", None, None, None
        db.execute(text("""
            UPDATE mst_products
            SET product_name=:name, barcode=:bc, description=:desc, category_id=:cid,
                unit_id=:uid, product_type=:ptype, track_stock=:track, status=:st
            WHERE product_id=:pid
        """), {
            "name": item_name, "bc": barcode, "desc": description, "cid": cat_id,
            "uid": unit_id, "ptype": host_type, "track": track_stock, "st": status_str, "pid": pid,
        })

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_product", aggregate_uid, str(pid), new_rev, now_ms, identity)
    aggregate = {
        "item_uid": aggregate_uid,
        "item_code": item_code,
        "item_name": item_name,
        "item_type": item_type,
        "unit_uid": unit_uid,
        "unit_code": unit_code,
        "category_uid": cat_uid,
        "category_code": cat_code,
        "barcode": barcode,
        "description": description,
        "is_active": is_active,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_branch_item(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_branch_item", aggregate_uid)
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip() or None
    item_code = str(fields.get("item_code") or "").strip() or None
    sell_paise = fields.get("selling_price_paise")
    cost_paise = fields.get("cost_price_paise", 0)
    reorder_milli = fields.get("reorder_level_milli", 0)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    is_avail = 0 if deleted else (0 if fields.get("is_available") in (0, False) else 1)
    if (type(sell_paise) is not int or sell_paise < 0
            or type(cost_paise) is not int or cost_paise < 0
            or type(reorder_milli) is not int or reorder_milli < 0):
        return "REJECTED", None, None, None

    pid = _v2_resolve_product_id(db, scope, item_uid, item_code)
    if pid is None:
        return "REJECTED", None, None, None

    bp_cols = _v2_table_cols(db, "mst_branch_products")
    has_ext_cols = "cost_price_paise" in bp_cols and "reorder_level_milli" in bp_cols
    existing = db.execute(text(
        "SELECT branch_id, product_id, selling_price, is_available, record_version "
        "FROM mst_branch_products WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
    ), {**scope, "pid": pid}).mappings().first()
    host_key = f"{scope['bid']}:{pid}"
    if identity is not None and identity["host_key"] != host_key:
        return "CONFLICT", None, None, None
    known_rev = _v2_inventory_revision(
        db, scope, "inv_branch_item", aggregate_uid, identity,
        host_key if existing is not None else None, f"host:bi:{host_key}",
        int(existing["record_version"] or 1) if existing is not None else 0,
    )
    force_overwrite = body_obj.get("force_overwrite") is True
    if base_revision != known_rev and not force_overwrite:
        return "CONFLICT", None, None, None
    before_img = dict(existing) if existing is not None else None
    sell_str = _v2_paise_to_decimal_str(sell_paise)

    if existing is None:
        if has_ext_cols:
            db.execute(text("""
                INSERT INTO mst_branch_products
                (branch_id, tenant_id, product_id, selling_price, cost_price_paise,
                 reorder_level_milli, is_available, is_visible_online, record_version)
                VALUES (:bid, :tid, :pid, :sell, :cost, :reorder, :avail, 0, 1)
            """), {
                **scope, "pid": pid, "sell": sell_str, "cost": cost_paise,
                "reorder": reorder_milli, "avail": is_avail,
            })
        else:
            db.execute(text("""
                INSERT INTO mst_branch_products
                (branch_id, tenant_id, product_id, selling_price, is_available,
                 is_visible_online, record_version)
                VALUES (:bid, :tid, :pid, :sell, :avail, 0, 1)
            """), {**scope, "pid": pid, "sell": sell_str, "avail": is_avail})
    else:
        if has_ext_cols:
            db.execute(text("""
                UPDATE mst_branch_products
                SET selling_price=:sell, cost_price_paise=:cost, reorder_level_milli=:reorder,
                    is_available=:avail, record_version=record_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {
                **scope, "pid": pid, "sell": sell_str, "cost": cost_paise,
                "reorder": reorder_milli, "avail": is_avail,
            })
        else:
            db.execute(text("""
                UPDATE mst_branch_products
                SET selling_price=:sell, is_available=:avail, record_version=record_version+1
                WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
            """), {**scope, "pid": pid, "sell": sell_str, "avail": is_avail})

    from sqlalchemy import inspect as sa_inspect
    if sa_inspect(db).has_table("inv_stock_balances"):
        bal = db.execute(text(
            "SELECT product_id FROM inv_stock_balances WHERE branch_id=:bid AND product_id=:pid"
        ), {"bid": scope["bid"], "pid": pid}).first()
        if bal is None:
            db.execute(text("""
                INSERT INTO inv_stock_balances (branch_id, tenant_id, product_id, on_hand_qty, balance_version)
                VALUES (:bid, :tid, :pid, '0.000', 0)
            """), {**scope, "pid": pid})

    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_branch_item", aggregate_uid, host_key, new_rev, now_ms, identity)
    aggregate = {
        "branch_item_uid": aggregate_uid,
        "item_uid": item_uid,
        "item_code": item_code,
        "selling_price_paise": sell_paise,
        "cost_price_paise": cost_paise,
        "reorder_level_milli": reorder_milli,
        "is_available": is_avail,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_movement(db, scope, aggregate_uid, body_obj, base_revision, now_ms, *, engine=None):
    from sqlalchemy import inspect as sa_inspect
    if body_obj.get("action") != "post":
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_movement", aggregate_uid)
    if identity is not None or base_revision != 0:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip() or None
    item_code = str(fields.get("item_code") or "").strip() or None
    reason = str(fields.get("reason") or "").strip().upper()
    delta = fields.get("qty_delta_milli")
    movement_at_ms = fields.get("movement_at_ms", now_ms)
    notes = str(fields.get("notes") or "").strip()[:500] or None
    expected_balance = fields.get("expected_balance_milli")
    source_line_uid = str(fields.get("source_line_uid") or "").strip()[:128] or None
    source_doc_uid = str(fields.get("source_doc_uid") or "").strip()[:128] or None
    if (reason not in ("OPENING", "ADJUSTMENT", "SALE", "PURCHASE", "SALE_RETURN",
                       "PURCHASE_RETURN", "TRANSFER_OUT", "TRANSFER_IN")
            or type(delta) is not int or delta == 0
            or type(movement_at_ms) is not int):
        return "REJECTED", None, None, None
    if reason in ("OPENING", "PURCHASE", "SALE_RETURN", "TRANSFER_IN") and delta <= 0:
        return "REJECTED", None, None, None
    if reason in ("SALE", "PURCHASE_RETURN", "TRANSFER_OUT") and delta >= 0:
        return "REJECTED", None, None, None

    pid = _v2_resolve_product_id(db, scope, item_uid, item_code)
    if pid is None:
        return "REJECTED", None, None, None
    prod = db.execute(text("""
        SELECT p.product_id, p.product_name, u.unit_symbol, u.quantity_decimals
        FROM mst_branch_products bp
        JOIN mst_products p ON p.product_id=bp.product_id
        JOIN mst_units u ON u.unit_id=p.unit_id
        WHERE bp.tenant_id=:tid AND bp.branch_id=:bid AND bp.product_id=:pid
    """), {**scope, "pid": pid}).mappings().first()
    if prod is None:
        return "REJECTED", None, None, None
    decimals = int(prod["quantity_decimals"])
    if not 0 <= decimals <= 3 or abs(delta) % (10 ** (3 - decimals)) != 0:
        return "REJECTED", None, None, None

    if reason == "OPENING":
        prior = db.execute(text(
            "SELECT movement_id FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid LIMIT 1"
        ), {**scope, "pid": pid}).first()
        if prior is not None:
            return "CONFLICT", None, None, None

    has_balances = sa_inspect(db).has_table("inv_stock_balances")
    current_milli = 0
    if has_balances:
        bal_sql = (
            "SELECT on_hand_qty, balance_version FROM inv_stock_balances "
            "WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
            + (_lock_clause(engine) if engine is not None else "")
        )
        bal = db.execute(text(bal_sql), {**scope, "pid": pid}).mappings().first()
        if bal is None:
            db.execute(text("""
                INSERT INTO inv_stock_balances (branch_id, tenant_id, product_id, on_hand_qty, balance_version)
                VALUES (:bid, :tid, :pid, '0.000', 0)
            """), {**scope, "pid": pid})
            current_milli = 0
        else:
            current_milli = _v2_decimal_to_milli(bal["on_hand_qty"])
    else:
        rows = db.execute(text(
            "SELECT quantity_change FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid"
        ), {**scope, "pid": pid}).scalars().all()
        current_milli = sum(_v2_decimal_to_milli(v) for v in rows)

    if expected_balance is not None:
        if type(expected_balance) is not int or expected_balance != current_milli:
            return "CONFLICT", None, None, None

    if current_milli + delta < 0:
        allow_neg = False
        if sa_inspect(db).has_table("ops_branch_settings"):
            sp = db.execute(text("""
                SELECT value_json FROM ops_branch_settings
                WHERE tenant_id=:tid AND branch_id=:bid
                  AND owner_scope='BRANCH' AND setting_code='inventory.stock_policy'
                  AND deleted_at_ms IS NULL LIMIT 1
            """), scope).scalar()
            if sp:
                try:
                    allow_neg = bool(json.loads(sp).get("allow_negative_stock"))
                except Exception:
                    allow_neg = False
        if not allow_neg:
            return "CONFLICT", None, None, None

    doc_type_map = {
        "OPENING": "stock_adjustment",
        "ADJUSTMENT": "stock_adjustment",
        "PURCHASE": "purchase",
        "SALE": "sale",
        "SALE_RETURN": "sale_return",
        "PURCHASE_RETURN": "purchase_return",
        "TRANSFER_OUT": "stock_transfer",
        "TRANSFER_IN": "stock_transfer",
    }
    move_type_map = {
        "OPENING": "adjust_in",
        "ADJUSTMENT": "adjust_in" if delta > 0 else "adjust_out",
        "PURCHASE": "purchase_in",
        "SALE": "sale_out",
        "SALE_RETURN": "sale_return_in",
        "PURCHASE_RETURN": "purchase_return_out",
        "TRANSFER_OUT": "transfer_out",
        "TRANSFER_IN": "transfer_in",
    }
    doc_type = doc_type_map[reason]
    move_type = move_type_map[reason]
    req_key = f"inv:{aggregate_uid}"[:80]
    doc_no = f"INV-{aggregate_uid[:36]}"[:50]
    doc_cols = _v2_table_cols(db, "ops_documents")
    if "client_created_ms" in doc_cols:
        doc_id = db.execute(text("""
            INSERT INTO ops_documents
            (tenant_id, branch_id, doc_type, doc_number, request_key, doc_status,
             created_by_user_id, document_note, posted_at, client_created_ms)
            VALUES (:tid, :bid, :dtype, :dno, :rkey, 'posted', :uid, :note, CURRENT_TIMESTAMP, :cms)
        """), {
            **scope, "dtype": doc_type, "dno": doc_no, "rkey": req_key,
            "note": (notes or reason)[:255], "cms": movement_at_ms,
        }).lastrowid
    else:
        doc_id = db.execute(text("""
            INSERT INTO ops_documents
            (tenant_id, branch_id, doc_type, doc_number, request_key, doc_status,
             created_by_user_id, document_note, posted_at)
            VALUES (:tid, :bid, :dtype, :dno, :rkey, 'posted', :uid, :note, CURRENT_TIMESTAMP)
        """), {
            **scope, "dtype": doc_type, "dno": doc_no, "rkey": req_key,
            "note": (notes or reason)[:255],
        }).lastrowid
    line_id = db.execute(text("""
        INSERT INTO ops_document_items
        (document_id, tenant_id, branch_id, line_number, product_id,
         product_name_snapshot, unit_symbol_snapshot, quantity)
        VALUES (:doc, :tid, :bid, 1, :pid, :pname, :usym, :qty)
    """), {
        **scope, "doc": doc_id, "pid": pid, "pname": prod["product_name"],
        "usym": prod["unit_symbol"], "qty": _v2_milli_to_decimal_str(abs(delta)),
    }).lastrowid

    mv_cols = _v2_table_cols(db, "inv_stock_movements")
    if "client_note" in mv_cols:
        mv_id = db.execute(text("""
            INSERT INTO inv_stock_movements
            (document_id, document_line_id, tenant_id, branch_id, product_id,
             movement_type, quantity_change, client_note)
            VALUES (:doc, :line, :tid, :bid, :pid, :mtype, :qchg, :cnote)
        """), {
            **scope, "doc": doc_id, "line": line_id, "pid": pid,
            "mtype": move_type, "qchg": _v2_milli_to_decimal_str(delta), "cnote": notes,
        }).lastrowid
    else:
        mv_id = db.execute(text("""
            INSERT INTO inv_stock_movements
            (document_id, document_line_id, tenant_id, branch_id, product_id,
             movement_type, quantity_change)
            VALUES (:doc, :line, :tid, :bid, :pid, :mtype, :qchg)
        """), {
            **scope, "doc": doc_id, "line": line_id, "pid": pid,
            "mtype": move_type, "qchg": _v2_milli_to_decimal_str(delta),
        }).lastrowid

    after_milli = current_milli + delta
    if has_balances:
        db.execute(text("""
            UPDATE inv_stock_balances
            SET on_hand_qty=:qty, balance_version=balance_version+1
            WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid
        """), {**scope, "pid": pid, "qty": _v2_milli_to_decimal_str(after_milli)})

    new_rev = 1
    _v2_upsert_identity(db, scope, "inv_stock_movement", aggregate_uid, str(mv_id), new_rev, now_ms, identity)
    aggregate = {
        "movement_uid": aggregate_uid,
        "item_uid": item_uid,
        "item_code": item_code,
        "reason": reason,
        "qty_delta_milli": delta,
        "movement_at_ms": movement_at_ms,
        "notes": notes,
        "source_line_uid": source_line_uid,
        "source_doc_uid": source_doc_uid,
        "balance_after_milli": after_milli,
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, {"on_hand_milli": current_milli}


def _v2_apply_inv_unit_conversion(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "archive"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_unit_conversion", aggregate_uid)
    existing = db.execute(text("""
        SELECT record_uid, item_uid, from_unit_uid, to_unit_uid, numerator, denominator, effective_ms, record_version
        FROM mst_unit_conversions WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    from_uid = str(fields.get("from_unit_uid") or "").strip()[:128]
    to_uid = str(fields.get("to_unit_uid") or "").strip()[:128]
    num = fields.get("numerator")
    den = fields.get("denominator")
    eff_ms = fields.get("effective_ms", now_ms)
    deleted = body_obj.get("action") == "archive" or bool(fields.get("deleted"))
    if (not item_uid or not from_uid or not to_uid or from_uid == to_uid
            or type(num) is not int or num <= 0
            or type(den) is not int or den <= 0
            or type(eff_ms) is not int):
        return "REJECTED", None, None, None

    before_img = dict(existing) if existing is not None else None
    del_ms = now_ms if deleted else None
    if existing is None:
        db.execute(text("""
            INSERT INTO mst_unit_conversions
            (tenant_id, branch_id, record_uid, item_uid, from_unit_uid, to_unit_uid,
             numerator, denominator, effective_ms, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :iuid, :fuid, :tuid, :num, :den, :eff, 1, :now, :del)
        """), {
            **scope, "ruid": aggregate_uid, "iuid": item_uid, "fuid": from_uid,
            "tuid": to_uid, "num": num, "den": den, "eff": eff_ms, "now": now_ms, "del": del_ms,
        })
    else:
        db.execute(text("""
            UPDATE mst_unit_conversions
            SET numerator=:num, denominator=:den, effective_ms=:eff,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=:del
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {
            **scope, "ruid": aggregate_uid, "num": num, "den": den,
            "eff": eff_ms, "now": now_ms, "del": del_ms,
        })
    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_unit_conversion", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "item_uid": item_uid,
        "from_unit_uid": from_uid,
        "to_unit_uid": to_uid,
        "numerator": num,
        "denominator": den,
        "effective_ms": eff_ms,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_reservation(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") not in ("upsert", "release", "consume"):
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_reservation", aggregate_uid)
    existing = db.execute(text("""
        SELECT record_uid, item_uid, source_line_uid, bucket, qty_milli, state, expires_ms, record_version
        FROM inv_stock_reservations WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
    """), {**scope, "ruid": aggregate_uid}).mappings().first()
    known_rev = (
        int(identity["server_revision"])
        if identity is not None
        else (int(existing["record_version"]) if existing is not None else 0)
    )
    if base_revision != known_rev:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    src_line = str(fields.get("source_line_uid") or "").strip()[:128]
    bucket = str(fields.get("bucket") or "ORDER_HOLD").strip().upper()[:64]
    qty = fields.get("qty_milli")
    state = str(fields.get("state") or (
        "RELEASED" if body_obj["action"] == "release"
        else "CONSUMED" if body_obj["action"] == "consume"
        else "ACTIVE"
    )).strip().upper()[:64]
    expires_ms = fields.get("expires_ms")
    deleted = bool(fields.get("deleted"))
    if (not item_uid or not src_line or not bucket
            or type(qty) is not int or qty <= 0
            or state not in ("ACTIVE", "CONSUMED", "RELEASED", "EXPIRED")
            or (expires_ms is not None and type(expires_ms) is not int)):
        return "REJECTED", None, None, None

    before_img = dict(existing) if existing is not None else None
    del_ms = now_ms if deleted else None
    if existing is None:
        db.execute(text("""
            INSERT INTO inv_stock_reservations
            (tenant_id, branch_id, record_uid, item_uid, source_line_uid, bucket,
             qty_milli, state, expires_ms, record_version, modified_at_ms, deleted_at_ms)
            VALUES (:tid, :bid, :ruid, :iuid, :sluid, :bkt, :qty, :st, :exp, 1, :now, :del)
        """), {
            **scope, "ruid": aggregate_uid, "iuid": item_uid, "sluid": src_line,
            "bkt": bucket, "qty": qty, "st": state, "exp": expires_ms, "now": now_ms, "del": del_ms,
        })
    else:
        db.execute(text("""
            UPDATE inv_stock_reservations
            SET qty_milli=:qty, state=:st, expires_ms=:exp,
                record_version=record_version+1, modified_at_ms=:now, deleted_at_ms=:del
            WHERE tenant_id=:tid AND branch_id=:bid AND record_uid=:ruid
        """), {
            **scope, "ruid": aggregate_uid, "qty": qty, "st": state,
            "exp": expires_ms, "now": now_ms, "del": del_ms,
        })
    new_rev = known_rev + 1
    _v2_upsert_identity(db, scope, "inv_stock_reservation", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "item_uid": item_uid,
        "source_line_uid": src_line,
        "bucket": bucket,
        "qty_milli": qty,
        "state": state,
        "expires_ms": expires_ms,
        "deleted": deleted,
    }
    return "APPLIED", new_rev, aggregate, before_img


def _v2_apply_inv_stock_cost(db, scope, aggregate_uid, body_obj, base_revision, now_ms):
    if body_obj.get("action") != "post":
        return "REJECTED", None, None, None
    identity = _v2_get_identity(db, scope["bid"], "inv_stock_cost", aggregate_uid)
    if identity is not None or base_revision != 0:
        return "CONFLICT", None, None, None
    fields = body_obj.get("fields") if isinstance(body_obj.get("fields"), dict) else {}
    mv_uid = str(fields.get("movement_uid") or "").strip()[:128]
    layer_ref = str(fields.get("layer_ref") or "").strip()[:128]
    item_uid = str(fields.get("item_uid") or "").strip()[:128]
    qty = fields.get("qty_delta_milli")
    val_paise = fields.get("value_delta_paise")
    event_ms = fields.get("event_ms", now_ms)
    if (not mv_uid or not layer_ref or not item_uid
            or type(qty) is not int or qty == 0
            or type(val_paise) is not int
            or type(event_ms) is not int):
        return "REJECTED", None, None, None
    db.execute(text("""
        INSERT INTO inv_stock_cost_entries
        (tenant_id, branch_id, record_uid, movement_uid, layer_ref, item_uid,
         qty_delta_milli, value_delta_paise, event_ms, record_version, modified_at_ms)
        VALUES (:tid, :bid, :ruid, :muid, :lref, :iuid, :qty, :val, :ems, 1, :now)
    """), {
        **scope, "ruid": aggregate_uid, "muid": mv_uid, "lref": layer_ref,
        "iuid": item_uid, "qty": qty, "val": val_paise, "ems": event_ms, "now": now_ms,
    })
    new_rev = 1
    _v2_upsert_identity(db, scope, "inv_stock_cost", aggregate_uid, aggregate_uid, new_rev, now_ms, identity)
    aggregate = {
        "record_uid": aggregate_uid,
        "movement_uid": mv_uid,
        "layer_ref": layer_ref,
        "item_uid": item_uid,
        "qty_delta_milli": qty,
        "value_delta_paise": val_paise,
        "event_ms": event_ms,
        "deleted": False,
    }
    return "APPLIED", new_rev, aggregate, None
