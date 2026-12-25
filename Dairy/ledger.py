"""Caller holds the branch lock. One SQL transaction includes the receipt and change feed."""

import json
import re

from .store import (
    BOOK,
    COM,
    CORE,
    MILK,
    SCOPE,
    day,
    encode,
    identifier,
    insert,
    label,
    now,
    number,
    one,
    require,
    uid,
)

ACCOUNTS = {
    "RECEIVABLE": ("asset", "ar"),
    "PAYABLE": ("liability", "ap"),
    "CASH": ("asset", "cash"),
    "UPI": ("asset", "other"),
    "SALES": ("income", "other"),
    "PURCHASES": ("expense", "other"),
    "OPENING_EQUITY": ("equity", "other"),
}


def product(c, s, item, *, milk_only=True, definition=None):
    """Only an explicit Dairy catalog definition may create a missing item."""
    item = identifier(item)
    row = one(c, f"""SELECT b.sku,i.base_name,i.unit_code,i.quantity_scale
        FROM {CORE}branch_catalog_items b JOIN {CORE}catalog_items i USING(tenant_uid,item_uid)
        WHERE {SCOPE} AND item_uid=%s AND b.is_available=1 AND b.archived_at IS NULL
        AND i.archived_at IS NULL""", (*s, item))
    if definition is not None:
        require(isinstance(definition, dict))
        name = label(definition.get("name"))
        unit = label(definition.get("unit"), 24)
        scale = number(definition.get("scale"), 1, 1000)
        require(scale in (1, 1000) and (unit != "L" or scale == 1000), "INVALID_SCALE")
        if not row:
            require(not one(c, f"SELECT 1 FROM {CORE}catalog_items WHERE tenant_uid=%s AND item_uid=%s",
                            (s[0], item)), "INACTIVE_PRODUCT", 409)
            sku = "DAIRY_" + item
            insert(c, CORE + "catalog_items", tenant_uid=s[0], item_uid=item,
                   base_name=name, unit_code=unit, quantity_scale=scale)
            insert(c, CORE + "branch_catalog_items", s, item_uid=item, sku=sku,
                   sale_price_minor=number(definition.get("sale")),
                   purchase_price_minor=number(definition.get("purchase")))
            row = dict(sku=sku, base_name=name, unit_code=unit, quantity_scale=scale)
        require((row["unit_code"], row["quantity_scale"]) == (unit, scale), "UNIT_MISMATCH", 409)
    require(row, "UNKNOWN_MILK_PRODUCT", 409)
    if milk_only:
        require(row["unit_code"] == "L" and row["quantity_scale"] == 1000, "UNKNOWN_MILK_PRODUCT", 409)
    return row


def create_product(c, s, actor, event, key, p):
    product(c, s, key, milk_only=False, definition=p)


def update_product(c, s, actor, event, key, p):
    """Update only this branch's Dairy item, keeping quantities and posted lines immutable."""
    name = label(p.get("name"))
    sale, buy = number(p.get("sale"), 1), number(p.get("purchase"))
    available = p.get("available")
    require(type(available) is bool)
    row = one(c, f"""SELECT i.unit_code, i.quantity_scale, i.base_name, b.is_available, b.revision,
        b.sale_price_minor, b.purchase_price_minor FROM {CORE}branch_catalog_items b
        JOIN {CORE}catalog_items i USING(tenant_uid,item_uid)
        WHERE {SCOPE} AND item_uid=%s AND i.archived_at IS NULL AND b.archived_at IS NULL FOR UPDATE""",
        (*s, key))
    require(row, "UNKNOWN_PRODUCT", 424)
    require((row["unit_code"], row["quantity_scale"]) == (p.get("unit"), number(p.get("scale"), 1, 1000)),
            "UNIT_MISMATCH", 409)
    old = p.get("previous")
    require(isinstance(old, dict) and type(old.get("available")) is bool)
    require((row["base_name"], row["sale_price_minor"], row["purchase_price_minor"], bool(row["is_available"])) ==
            (old.get("name"), old.get("sale"), old.get("purchase"), old["available"]), "CATALOG_CHANGED", 409)
    if not available:
        require(not one(c, f"""SELECT 1 FROM {MILK}delivery_plans WHERE {SCOPE}
            AND item_uid=%s AND archived_at IS NULL AND (end_on IS NULL OR
            end_on>=DATE(UTC_TIMESTAMP()+INTERVAL 330 MINUTE)) LIMIT 1""", (*s, key)), "PLAN_ACTIVE", 409)
        balance = one(c, f"""SELECT COALESCE(SUM(quantity_delta),0) qty FROM {COM}stock_movements
            WHERE {SCOPE} AND item_uid=%s""", (*s, key))
        require(balance["qty"] == 0, "STOCK_REMAINS", 409)
        if row["unit_code"] == "L":
            require(one(c, f"""SELECT 1 FROM {CORE}branch_catalog_items b JOIN {CORE}catalog_items i
                USING(tenant_uid,item_uid) WHERE {SCOPE} AND item_uid<>%s AND BINARY i.unit_code='L'
                AND b.is_available=1 AND b.archived_at IS NULL AND i.archived_at IS NULL LIMIT 1""",
                (*s, key)), "LAST_MILK", 409)
    if name != row["base_name"]:
        require(not one(c, f"""SELECT 1 FROM {CORE}branch_catalog_items
            WHERE tenant_uid=%s AND branch_uid<>%s AND item_uid=%s LIMIT 1""", (*s, key)), "SHARED_ITEM", 409)
        c.execute(f"""UPDATE {CORE}catalog_items SET base_name=%s, revision=revision+1
            WHERE tenant_uid=%s AND item_uid=%s""", (name, s[0], key))
    c.execute(f"""UPDATE {CORE}branch_catalog_items SET sale_price_minor=%s, purchase_price_minor=%s,
        is_available=%s, revision=revision+1 WHERE {SCOPE} AND item_uid=%s""",
        (sale, buy, int(available), *s, key))
    return row["revision"] + 1


def party(c, s, party_id, supplier=False, *, accepted_trade=False):
    r = one(
        c,
        f"""SELECT is_customer,is_supplier,is_partner,link_state FROM {CORE}branch_parties
        JOIN {CORE}parties USING(tenant_uid,party_uid) WHERE {SCOPE} AND party_uid=%s
        AND revoked_at IS NULL AND archived_at IS NULL""",
        (*s, identifier(party_id)),
    )
    require(r, "PARTY_NOT_SYNCED", 424)
    # Only the internal two-sided acceptance path passes this flag.
    if accepted_trade:
        require(r["is_partner"] and r["link_state"] == "active", "ACTIVE_PARTNER_REQUIRED")
    else:
        require(r["is_supplier" if supplier else "is_customer"], "PARTY_ROLE_MISMATCH")


def journal(
    c, s, actor, event, doc, customer, date, amount, debit, credit, reversal=None
):
    jid = uid()
    insert(
        c,
        BOOK + "book_journals",
        s,
        journal_uid=jid,
        source_stream="dairy",
        source_event_uid=event,
        document_uid=doc,
        business_date=date,
        posted_at=now(),
        actor_uid=actor,
        reverses_journal_uid=reversal,
    )
    for n, (side, code) in enumerate((("debit", debit), ("credit", credit)), 1):
        account = one(
            c,
            f"SELECT account_uid,archived_at FROM {BOOK}book_accounts WHERE {SCOPE} "
            "AND account_code=%s",
            (*s, code),
        )
        if account:
            require(account["archived_at"] is None, "ACCOUNT_ARCHIVED", 409)
            aid = account["account_uid"]
        else:
            aid = uid()
            kind, control = ACCOUNTS[code]
            insert(
                c,
                BOOK + "book_accounts",
                s,
                account_uid=aid,
                account_code=code,
                display_name=code.title(),
                account_kind=kind,
                control_kind=control,
            )
        insert(
            c,
            BOOK + "book_journal_lines",
            s,
            journal_uid=jid,
            line_no=n,
            account_uid=aid,
            party_uid=customer,
            side=side,
            amount_minor=amount,
        )


def save_party(c, s, actor, event, key, p, *, base_revision=None):
    # Keep phone data out of the generic change feed. A contact is not a verified identity.
    from .activation import mac, seal

    primary = p.pop("phone_e164", None)
    secondary = p.pop("secondary_phone_e164", None)
    for value in (primary, secondary):
        if value is not None:
            require(isinstance(value, str) and re.fullmatch(r"\+[0-9]{10,15}", value), "INVALID_PHONE")
    require(not secondary or (primary and primary != secondary), "INVALID_PHONE")
    contacts = lookup = None
    if primary:
        purpose = f"party:{s[0]}:{key}"
        contacts = seal(purpose, encode(dict(primary=primary, secondary=secondary)).encode())
        lookup = mac("party-phone:" + s[0], primary.encode())
    role = p.get("role")
    require(role in ("CUSTOMER", "SUPPLIER", "BOTH"))
    name = label(p.get("display_name"))
    business = label(p["business_name"]) if p.get("business_name") else None
    address = p.pop("address_text", None)
    address = encode({"text": label(address, 1000)}) if address else None
    order = number(p.get("route_order", 0))
    aliases = p.pop("aliases", [])
    require(isinstance(aliases, list) and len(aliases) <= 50)
    terms = {"dairy_route": label(p.get("route_name", "Morning Route")),
             "dairy_aliases": [label(alias) for alias in aliases]}
    customer, supplier = role != "SUPPLIER", role != "CUSTOMER"
    editing = base_revision is not None
    if editing:
        row = one(c, f"""SELECT bp.revision, bp.is_customer, bp.is_supplier, bp.terms_json
            FROM {CORE}branch_parties bp JOIN {CORE}parties cp USING(tenant_uid,party_uid)
            WHERE {SCOPE} AND party_uid=%s AND bp.revoked_at IS NULL AND cp.archived_at IS NULL
            FOR UPDATE""", (*s, key))
        require(row, "PARTY_NOT_SYNCED", 424)
        require(row["revision"] >= base_revision, "PRIOR_UPDATE_PENDING", 424)
        require(row["revision"] == base_revision, "STALE_VERSION", 409)
        require(not p.get("opening_receivable_paise") and not p.get("opening_payable_paise"),
                "OPENING_ALREADY_POSTED")
        c.execute(f"""UPDATE {CORE}parties SET display_name=%s, business_name=%s, address_json=%s,
            contacts_ciphertext=%s, primary_phone_lookup=%s, revision=revision+1, updated_at=UTC_TIMESTAMP(6)
            WHERE tenant_uid=%s AND party_uid=%s""",
            (name, business, address, contacts, lookup, s[0], key))
        merged = json.loads(row["terms_json"] or "{}")
        merged.update(terms)
        c.execute(f"""UPDATE {CORE}branch_parties SET is_customer=%s, is_supplier=%s, stop_no=%s,
            terms_json=%s, revision=revision+1 WHERE {SCOPE} AND party_uid=%s""",
            (customer, supplier, order, encode(merged), *s, key))
    else:
        insert(c, CORE + "parties", tenant_uid=s[0], party_uid=key, display_name=name,
               contacts_ciphertext=contacts, primary_phone_lookup=lookup,
               business_name=business, address_json=address)
        insert(c, CORE + "branch_parties", s, party_uid=key, is_customer=customer,
               is_supplier=supplier, stop_no=order, terms_json=encode(terms))
    if not customer:
        p["am_plan_ml"] = p["pm_plan_ml"] = 0
        p.pop("sale_rate_paise", None)
    if not supplier:
        p.pop("purchase_rate_paise", None)
    date = day(p["effective_date"]) if p.get("effective_date") else now().date()
    if p.get("product_id"):
        item = p["product_id"]
        product(c, s, item, definition=p.pop("catalog", None))
        replace_plans = not editing or p.get("plans_changed", True) or not customer or not row["is_customer"]
        if editing and replace_plans:
            # Keep previous dates and all references from existing delivery documents.
            c.execute(f"""UPDATE {MILK}delivery_plans SET
                end_on=IF(start_on<%s, DATE_SUB(%s, INTERVAL 1 DAY), end_on),
                archived_at=IF(start_on=%s, UTC_TIMESTAMP(6), archived_at), revision=revision+1
                WHERE {SCOPE} AND party_uid=%s AND item_uid=%s AND direction='sale'
                AND rule_kind='weekly' AND start_on<=%s AND (end_on IS NULL OR end_on>=%s)
                AND archived_at IS NULL""", (date, date, date, *s, key, item, date, date))
        for session in (("AM", "PM") if replace_plans else ()):
            qty = number(p.get(session.lower() + "_plan_ml", 0))
            if qty:
                insert(
                    c,
                    MILK + "delivery_plans",
                    s,
                    plan_uid=uid(),
                    party_uid=key,
                    item_uid=item,
                    direction="sale",
                    session_code=session,
                    rule_kind="weekly",
                    start_on=date,
                    expected_ml=qty,
                )
        for direction in ("sale", "purchase"):
            rate = p.get(direction + "_rate_paise")
            if rate is not None and number(rate):
                if editing:
                    old = one(c, f"""SELECT rate_uid, unit_price_minor, DATE(effective_at) AS started
                        FROM {MILK}milk_rate_cards WHERE {SCOPE} AND party_uid=%s AND item_uid=%s
                        AND direction=%s AND effective_at<=%s AND (ends_at IS NULL OR ends_at>%s)
                        ORDER BY effective_at DESC LIMIT 1 FOR UPDATE""", (*s, key, item, direction, date, date))
                    if old:
                        if old["unit_price_minor"] == rate:
                            continue
                        if old["started"] == date:
                            c.execute(f"""UPDATE {MILK}milk_rate_cards SET unit_price_minor=%s, revision=revision+1
                                WHERE {SCOPE} AND rate_uid=%s""", (rate, *s, old["rate_uid"]))
                            continue
                        c.execute(f"""UPDATE {MILK}milk_rate_cards SET ends_at=%s, revision=revision+1
                            WHERE {SCOPE} AND rate_uid=%s""", (date, *s, old["rate_uid"]))
                insert(
                    c,
                    MILK + "milk_rate_cards",
                    s,
                    rate_uid=uid(),
                    party_uid=key,
                    item_uid=item,
                    direction=direction,
                    effective_at=date,
                    unit_price_minor=rate,
                )
    for field, dr, cr in (
        ("opening_receivable_paise", "RECEIVABLE", "OPENING_EQUITY"),
        ("opening_payable_paise", "OPENING_EQUITY", "PAYABLE"),
    ):
        amount = number(p.get(field, 0), hi=10**12)
        if amount:
            journal(c, s, actor, uid(), None, key, date, amount, dr, cr)


def document(c, s, actor, key, kind, party_id, date, total, mode, snapshot, **opts):
    insert(
        c,
        COM + "documents",
        s,
        document_uid=key,
        document_kind=kind,
        number_series="DAIRY",
        document_number=key,
        party_uid=party_id,
        business_date=date,
        posted_at=now(),
        subtotal_minor=total,
        total_minor=total,
        payment_method=mode,
        source_kind="dairy",
        source_uid=key,
        actor_uid=actor,
        receipt_snapshot=encode(snapshot),
        **opts,
    )


def slot(c, s, actor, key, p, kind, qty=0, rate=None, total=None):
    item, customer = p["product_id"], p["party_id"]
    date, session = day(p.get("service_date")), p.get("session")
    require(session in ("AM", "PM"))
    args = (*s, customer, item, date, session, kind)
    current = one(
        c,
        f"""SELECT COALESCE(MAX(entry_no),0) AS n,
        SUM(state IN ('posted','skipped')) AS live FROM {MILK}milk_entries
        WHERE {SCOPE} AND party_uid=%s AND item_uid=%s AND service_date=%s
        AND session_code=%s AND direction=%s""",
        args,
    )
    require(qty or not current["live"], "SESSION_ALREADY_RECORDED", 409)
    if qty:
        # A later sale supersedes a skip, as it does on the Android route.
        c.execute(
            f"""UPDATE {MILK}milk_entries SET state='pending',actual_ml=NULL,revision=revision+1
            WHERE {SCOPE} AND party_uid=%s AND item_uid=%s AND service_date=%s AND session_code=%s
            AND direction=%s AND state='skipped'""",
            args,
        )
    plan = one(
        c,
        f"""SELECT plan_uid,expected_ml FROM {MILK}delivery_plans WHERE {SCOPE}
        AND party_uid=%s AND item_uid=%s AND session_code=%s AND direction=%s
        AND start_on<=%s AND (end_on IS NULL OR end_on>=%s) AND weekday_mask & %s
        AND archived_at IS NULL ORDER BY (rule_kind='weekly'),start_on DESC,plan_uid LIMIT 1""",
        (*s, customer, item, session, kind, date, date, 1 << date.weekday()),
    )
    insert(
        c,
        MILK + "milk_entries",
        s,
        entry_uid=key,
        party_uid=customer,
        item_uid=item,
        direction=kind,
        service_date=date,
        session_code=session,
        entry_no=current["n"] + 1,
        plan_uid=plan["plan_uid"] if plan else None,
        expected_ml=plan["expected_ml"] if plan and not current["n"] else 0,
        actual_ml=qty,
        state="posted" if qty else "skipped",
        recorded_at=now(),
        actor_uid=actor,
        unit_price_minor=rate,
        amount_minor=total,
        document_uid=key if qty else None,
        line_no=1 if qty else None,
        reason=None if qty else label(p.get("skip_reason"), 255),
    )


def post(c, s, actor, event, key, p, **trade):
    kind = p.get("doc_type")
    require(kind in ("SALE", "PURCHASE", "SKIP"))
    customer, item = p.get("party_id"), p.get("product_id")
    sale = kind != "PURCHASE"
    walk = p.get("walk_in") is True
    if walk:
        require(customer is None and not trade and kind == "SALE" and
                p.get("payment_mode") in ("CASH", "UPI"), "INVALID_WALK_IN")
    else:
        party(c, s, customer, not sale, accepted_trade=bool(trade.get("trade_uid")))
    if kind == "SKIP" and not item:
        r = one(
            c,
            f"SELECT item_uid FROM {CORE}branch_catalog_items WHERE {SCOPE} "
            "AND sku='COW_MILK'",
            s,
        )
        require(r, "PRODUCT_REQUIRED")
        item = p["product_id"] = r["item_uid"]
    prod = product(c, s, item, milk_only=kind == "SKIP" or bool(trade),
                   definition=None if trade else p.pop("catalog", None))
    scale, unit = prod["quantity_scale"], prod["unit_code"]
    require(p.get("session") in ("AM", "PM"))
    if kind == "SKIP":
        slot(c, s, actor, key, p, "sale")
        return
    kind = kind.lower()
    if not trade:
        require(p.get("posting_key") == f"{kind}:{s[0]}:{key}", "POSTING_KEY_MISMATCH")
    qty, rate = number(p.get("quantity_ml"), 1), number(p.get("rate_paise_per_unit"), 1)
    total = number(p.get("total_paise"), 1, 10**12)
    require(total == (qty * rate + scale // 2) // scale, "INVALID_TOTAL")
    if unit.lower() in {"pc","pcs","piece","pieces","packet","packets","pack","packs","pkt",
                        "cup","cups","bottle","bottles","box","boxes","tin","tins","unit","units"}:
        require(qty % scale == 0, "WHOLE_UNITS_REQUIRED")
    mode, date = p.get("payment_mode"), day(p.get("service_date"))
    require(mode in ("CREDIT", "CASH", "UPI"))
    if not walk and unit == "L":
        slot(c, s, actor, key, p, kind, qty, rate, total)
    document(
        c,
        s,
        actor,
        key,
        kind,
        customer,
        date,
        total,
        mode,
        p,
        session_code=p["session"],
        **trade,
    )
    insert(
        c,
        COM + "document_lines",
        s,
        document_uid=key,
        line_no=1,
        line_uid=uid(),
        item_uid=item,
        quantity_value=qty,
        quantity_scale=scale,
        unit_code=unit,
        unit_price_minor=rate,
        total_minor=total,
        line_snapshot=encode(prod),
    )
    insert(
        c,
        COM + "stock_movements",
        s,
        movement_uid=uid(),
        item_uid=item,
        document_uid=key,
        line_no=1,
        movement_kind="out" if sale else "in",
        quantity_delta=-qty if sale else qty,
        unit_code=unit,
        quantity_scale=scale,
        occurred_at=now(),
        business_date=date,
    )
    offset = ("RECEIVABLE" if sale else "PAYABLE") if mode == "CREDIT" else mode
    journal(
        c,
        s,
        actor,
        event,
        key,
        customer,
        date,
        total,
        offset if sale else "PURCHASES",
        "SALES" if sale else offset,
    )


def payment(c, s, actor, event, key, p):
    direction, mode = p.get("direction"), p.get("payment_mode")
    require(
        direction in ("RECEIPT_FROM_CUSTOMER", "PAYMENT_TO_SUPPLIER")
        and mode in ("CASH", "UPI")
    )
    incoming = direction == "RECEIPT_FROM_CUSTOMER"
    customer = p.get("party_id")
    party(c, s, customer, not incoming)
    total, date = number(p.get("amount_paise"), 1, 10**12), day(p.get("service_date"))
    document(
        c,
        s,
        actor,
        key,
        "receipt" if incoming else "payout",
        customer,
        date,
        total,
        mode,
        p,
    )
    journal(
        c,
        s,
        actor,
        event,
        key,
        customer,
        date,
        total,
        mode if incoming else "PAYABLE",
        "RECEIVABLE" if incoming else mode,
    )


def movement(c, s, actor, event, key, p):
    prod = product(c, s, p.get("product_id"), milk_only=False, definition=p.pop("catalog", None))
    delta = number(p.get("delta_ml"), -(10**9))
    kind = p.get("movement_type")
    require(delta and (kind == "ADJUSTMENT" or (kind == "WASTAGE" and delta < 0)))
    insert(
        c,
        COM + "stock_movements",
        s,
        movement_uid=key,
        item_uid=p["product_id"],
        movement_kind="waste" if kind == "WASTAGE" else "adjustment",
        quantity_delta=delta,
        unit_code=prod["unit_code"],
        quantity_scale=prod["quantity_scale"],
        occurred_at=now(),
        business_date=day(p["service_date"]),
        reason=label(p.get("reason"), 255),
    )


def reverse(c, s, actor, event, key, p):
    require(p.get("document_id") == key)
    reason = label(p.get("reason"), 255)
    orig = one(
        c,
        f"""SELECT * FROM {MILK}milk_entries WHERE {SCOPE}
               AND entry_uid=%s FOR UPDATE""",
        (*s, key),
    )
    if orig:
        require(not orig["settlement_uid"] and orig["revision"] == 1, "ALREADY_FINAL", 409)
    if orig and orig["state"] == "skipped":
        # Preserve entry #1 and its expected quantity. No monetary or stock posting.
        c.execute(
            f"UPDATE {MILK}milk_entries SET state='pending',actual_ml=NULL,reason=%s,"
            f"revision=2 WHERE {SCOPE} AND entry_uid=%s",
            (reason, *s, key),
        )
        return
    doc = one(
        c,
        f"""SELECT d.*,m.movement_uid,m.quantity_delta,m.item_uid,m.unit_code,m.quantity_scale,j.journal_uid
        FROM {COM}documents d JOIN {COM}stock_movements m USING(tenant_uid,branch_uid,document_uid)
        JOIN {BOOK}book_journals j USING(tenant_uid,branch_uid,document_uid)
        WHERE {SCOPE} AND document_uid=%s AND d.origin_app='dairy' AND d.trade_uid IS NULL""",
        (*s, key),
    )
    require(doc or orig, "DOCUMENT_NOT_SYNCED", 424)
    require(doc and doc["document_kind"] in ("sale", "purchase"), "CANNOT_REVERSE", 409)
    if orig:
        require(orig["state"] == "posted", "CANNOT_REVERSE", 409)
    else:
        require(doc["unit_code"] != "L" or doc["party_uid"] is None, "CANNOT_REVERSE", 409)
        require(not one(c, f"SELECT 1 FROM {COM}documents WHERE {SCOPE} AND reverses_uid=%s",
                        (*s, key)), "ALREADY_FINAL", 409)
    void = uid()
    document(
        c,
        s,
        actor,
        void,
        "void",
        doc["party_uid"],
        doc["business_date"],
        doc["total_minor"],
        doc["payment_method"],
        p,
        reverses_uid=key,
    )
    insert(
        c,
        COM + "stock_movements",
        s,
        movement_uid=uid(),
        item_uid=doc["item_uid"],
        movement_kind="reversal",
        quantity_delta=-doc["quantity_delta"],
        unit_code=doc["unit_code"],
        quantity_scale=doc["quantity_scale"],
        reason=reason,
        occurred_at=now(),
        business_date=doc["business_date"],
        reverses_uid=doc["movement_uid"],
    )
    c.execute(
        f"""SELECT account_code FROM {BOOK}book_journal_lines JOIN {BOOK}book_accounts
              USING(tenant_uid,branch_uid,account_uid) WHERE {SCOPE} AND journal_uid=%s
              ORDER BY line_no DESC""",
        (*s, doc["journal_uid"]),
    )
    codes = [r["account_code"] for r in c.fetchall()]
    require(
        len(codes) == 2 and all(x in ACCOUNTS for x in codes), "REVIEW_REQUIRED", 409
    )
    journal(
        c,
        s,
        actor,
        event,
        void,
        doc["party_uid"],
        doc["business_date"],
        doc["total_minor"],
        *codes,
        reversal=doc["journal_uid"],
    )
    c.execute(
        f"UPDATE {MILK}milk_entries SET state='reversed',reason=%s,revision=2 "
        f"WHERE {SCOPE} AND entry_uid=%s",
        (reason, *s, key),
    )


def update_request(c, s, actor, event, key, p):
    status = p.get("status")
    require(status in ("acknowledged", "resolved"))
    row = one(c, f"""SELECT status, revision FROM {MILK}customer_messages WHERE {SCOPE}
        AND message_uid=%s AND message_kind='request' AND source_kind='assisted' FOR UPDATE""",
        (*s, key))
    require(row, "REQUEST_NOT_SYNCED", 424)
    require(row["status"] == "open" or (row["status"] == "acknowledged" and status == "resolved"),
            "REQUEST_ALREADY_UPDATED", 409)
    c.execute(f"""UPDATE {MILK}customer_messages SET status=%s, updated_at=UTC_TIMESTAMP(6),
        revision=revision+1 WHERE {SCOPE} AND message_uid=%s""", (status, *s, key))
    return row["revision"] + 1


def customer_request(c, s, actor, event, key, p):
    party(c, s, p.get("party_id"))
    insert(
        c,
        MILK + "customer_messages",
        s,
        message_uid=key,
        party_uid=p["party_id"],
        message_kind="request",
        source_kind="assisted",
        locale=label(p.get("locale"), 35),
        message_text=label(p.get("message_text"), 4000),
        status="open",
        created_at=now(),
        updated_at=now(),
    )
