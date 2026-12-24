"""Both branches, documents, stock, journals and notifications commit together."""

import json

from .ledger import post, product
from .store import (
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


def partner(c, scope, other):
    c.execute(
        f"""SELECT linked_branch_uid,party_uid FROM {CORE}branch_parties
        WHERE {SCOPE} AND linked_tenant_uid=%s AND link_state='active' AND is_partner=1
        AND revoked_at IS NULL LIMIT 2 FOR UPDATE""",
        (*scope, other),
    )
    rows = c.fetchall()
    require(len(rows) == 1, "ACTIVE_PARTNER_REQUIRED", 403)
    return rows[0]


def apply(c, user, op, event):
    key, action, data = op["entity_id"], op["action"], op["payload"]
    s, actor = user["scope"], user["principal_uid"]
    first = action == "propose"
    if first:
        seller, buyer = (
            identifier(data.get(k + "_tenant_id")) for k in ("seller", "buyer")
        )
        require(op["base_version"] == 1)
    else:
        require(action in ("update", "accept", "decline", "withdraw"))
        current = one(
            c,
            f"""SELECT * FROM {MILK}trade_versions WHERE trade_uid=%s
            AND ((seller_tenant_uid=%s AND seller_branch_uid=%s)
            OR (buyer_tenant_uid=%s AND buyer_branch_uid=%s))
            ORDER BY version_no DESC LIMIT 1 FOR UPDATE""",
            (key, *s, *s),
        )
        require(
            current
            and (
                current["state"] == "pending"
                or (current["state"] == "declined" and action == "update")
            )
            and current["operation_kind"] == "trade"
            and current["version_no"] == op["base_version"],
            "STALE_TRADE",
            409,
        )
        seller, buyer = current["seller_tenant_uid"], current["buyer_tenant_uid"]
    require(seller != buyer and s[0] in (seller, buyer), "INVALID_PARTNER", 403)
    side = "seller" if s[0] == seller else "buyer"
    other = buyer if side == "seller" else seller
    remote = partner(c, s, other)
    peer = other, remote["linked_branch_uid"]
    peer_info = one(
        c,
        f"""SELECT display_name FROM {CORE}branches
        WHERE {SCOPE} AND archived_at IS NULL FOR UPDATE""",
        peer,
    )
    local = partner(c, peer, s[0])
    require(peer_info and local["linked_branch_uid"] == s[1], "PARTNER_REVOKED", 403)
    branches = {s[0]: s[1], other: peer[1]}
    if first:
        item = product(c, s, data.get("product_id"))
        mapped = one(
            c,
            f"SELECT item_uid FROM {CORE}branch_catalog_items WHERE {SCOPE} AND sku=%s",
            (*peer, item["sku"]),
        )
        require(mapped, "MISSING_PEER_SKU", 409)
        product(c, peer, mapped["item_uid"])
        products = {
            s[0]: data["product_id"],
            other: mapped["item_uid"],
            "name": item["base_name"],
        }
        date, session = day(data.get("service_date")), data.get("session")
        require(session in ("AM", "PM"))
        ref = (
            label(data["agreed_reference"], 100)
            if data.get("agreed_reference")
            else None
        )
        initiator, proposer = side, actor
        version = 1
    else:
        require(
            current["seller_branch_uid"] == branches[seller]
            and current["buyer_branch_uid"] == branches[buyer],
            "PARTNER_CHANGED",
            403,
        )
        initiator, proposer = current["initiator_side"], current["initiator_uid"]
        require(
            (side == initiator) == (action in ("withdraw", "update")),
            "WRONG_TRADE_SIDE",
            403,
        )
        products = json.loads(current["product_snapshot"])
        date, session, ref = (
            current["service_date"],
            current["session_code"],
            current["shared_ref"],
        )
        version = current["version_no"] + 1
        if current["state"] == "pending":
            c.execute(
                f"UPDATE {MILK}trade_versions SET state='superseded' "
                "WHERE trade_uid=%s AND version_no=%s AND state='pending'",
                (key, version - 1),
            )
            require(c.rowcount == 1, "STALE_TRADE", 409)

    if first or action == "update":
        qty = number(data.get("quantity_ml"), 1)
        price = number(data.get("rate_paise_per_litre"), 1)
    else:
        qty, price = current["quantity_value"], current["unit_price_minor"]
    total = number((qty * price + 500) // 1000, 1, 10**12)
    state = {"accept": "accepted", "decline": "declined", "withdraw": "withdrawn"}.get(
        action, "pending"
    )
    decision = {}
    if state != "pending":
        decision.update(decision_side=side, decided_by=actor, decided_at=now())
    if state == "declined":
        decision["decision_reason"] = label(
            data.get("decline_reason") or "Declined", 255
        )
    peer_event = uid()
    common = {
        "trade_id": key,
        "seller_tenant_id": seller,
        "buyer_tenant_id": buyer,
        "initiator_tenant_id": seller if initiator == "seller" else buyer,
        "product_name_snapshot": products["name"],
        "quantity_ml": qty,
        "rate_paise_per_litre": price,
        "total_paise": total,
        "service_date": date.isoformat(),
        "session": session,
        "agreed_reference": ref,
        "status": state,
        "decline_reason": decision.get("decision_reason"),
    }
    changes = []
    for scope, party_id, name, eid in (
        (s, remote["party_uid"], peer_info["display_name"], event),
        (peer, local["party_uid"], user["display_name"], peer_event),
    ):
        item = products[scope[0]]
        changes.append(
            (
                scope,
                eid,
                dict(
                    common, product_id=item, counterparty_name=name, party_id=party_id
                ),
            )
        )
        if state == "accepted":
            role = "seller" if scope[0] == seller else "buyer"
            doc = uid()
            post(
                c,
                scope,
                actor,
                eid,
                doc,
                {
                    "doc_type": "SALE" if role == "seller" else "PURCHASE",
                    "party_id": party_id,
                    "product_id": item,
                    "quantity_ml": qty,
                    "rate_paise_per_unit": price,
                    "total_paise": total,
                    "payment_mode": "CREDIT",
                    "service_date": date.isoformat(),
                    "session": session,
                },
                trade_uid=key,
                trade_version=version,
                trade_side=role,
            )
            decision[role + "_document_uid"] = doc

    insert(
        c,
        MILK + "trade_versions",
        trade_uid=key,
        version_no=version,
        seller_tenant_uid=seller,
        seller_branch_uid=branches[seller],
        buyer_tenant_uid=buyer,
        buyer_branch_uid=branches[buyer],
        initiator_side=initiator,
        initiator_uid=proposer,
        proposed_at=now() if first or action == "update" else current["proposed_at"],
        shared_ref=ref,
        service_date=date,
        session_code=session,
        product_snapshot=encode(products),
        quantity_value=qty,
        quantity_scale=1000,
        unit_code="L",
        unit_price_minor=price,
        total_minor=total,
        state=state,
        **decision,
    )
    return version, changes
