"""Consent between two Dairy owners using existing, tenant-local party rows."""

import json
import re

from .activation import lookup, mac, unseal
from .store import CORE, SCOPE, encode, identifier, now, one, require


def owner(c, field, value):
    # Only these two server-selected, indexed lookup modes are supported.
    where = {"phone": "v.phone_lookup=%s", "member": "p.principal_uid=%s AND v.slot_no=1"}[field]
    c.execute(
        f"""SELECT d.tenant_uid,d.branch_uid,d.principal_uid,b.display_name
        FROM {CORE}verified_phones v JOIN {CORE}principals p USING(principal_uid)
        JOIN {CORE}device_licences d USING(principal_uid)
        JOIN {CORE}branch_memberships m USING(tenant_uid,branch_uid,principal_uid)
        JOIN {CORE}branches b USING(tenant_uid,branch_uid)
        JOIN {CORE}tenants t USING(tenant_uid)
        WHERE {where} AND v.active_flag=1 AND p.community_opt_in=1 AND p.disabled_at IS NULL
        AND d.app_code='dairy' AND d.active_flag=1 AND d.starts_at<=UTC_TIMESTAMP(6)
        AND d.expires_at>UTC_TIMESTAMP(6) AND m.role_code='owner' AND m.revoked_at IS NULL
        AND b.archived_at IS NULL AND t.archived_at IS NULL LIMIT 2 FOR UPDATE""",
        (value,),
    )
    rows = c.fetchall()
    require(len(rows) == 1, "CHECK_BOTH_CONTACTS")
    return rows[0]


def scope(row):
    return row["tenant_uid"], row["branch_uid"]


def party(c, s, key):
    row = one(c, f"""SELECT bp.*,p.contacts_ciphertext FROM {CORE}branch_parties bp
        JOIN {CORE}parties p USING(tenant_uid,party_uid) WHERE {SCOPE} AND party_uid=%s
        AND bp.revoked_at IS NULL AND p.archived_at IS NULL FOR UPDATE""", (*s, key))
    require(row, "SYNC_PARTIES_FIRST")
    row["terms"] = json.loads(row["terms_json"] or "{}")
    return row


def contact(c, row):
    token = row["contacts_ciphertext"]
    require(token, "CHECK_BOTH_CONTACTS")
    purpose = "party:" + row["tenant_uid"] + ":" + row["party_uid"]
    phone = json.loads(unseal(purpose, token))["primary"]
    require(re.fullmatch(r"\+91[6-9][0-9]{9}", phone), "CHECK_BOTH_CONTACTS")
    return owner(c, "phone", lookup(phone[3:]))


def reciprocal(c, target, sender):
    c.execute(f"""SELECT slot_no,phone_ciphertext FROM {CORE}verified_phones
        WHERE principal_uid=%s AND active_flag=1 FOR UPDATE""", (sender,))
    keys = []
    for phone in c.fetchall():
        raw = unseal(f"phone:{sender}:{phone['slot_no']}", phone["phone_ciphertext"])
        keys.append(mac("party-phone:" + target[0], b"+91" + raw))
    require(keys, "CHECK_BOTH_CONTACTS")
    c.execute(f"""SELECT p.party_uid FROM {CORE}parties p JOIN {CORE}branch_parties bp
        USING(tenant_uid,party_uid) WHERE {SCOPE} AND primary_phone_lookup IN %s
        AND p.archived_at IS NULL AND bp.revoked_at IS NULL LIMIT 2 FOR UPDATE""",
        (*target, tuple(keys)))
    matches = c.fetchall()
    require(len(matches) == 1, "CHECK_BOTH_CONTACTS")
    return party(c, target, matches[0]["party_uid"])


def available(c, row, peer):
    require(row["link_state"] == "none", "LINK_ALREADY_EXISTS")
    require(not one(c, f"""SELECT 1 FROM {CORE}branch_parties WHERE {SCOPE}
        AND linked_tenant_uid=%s AND link_state IN ('active','pending')
        AND revoked_at IS NULL LIMIT 1 FOR UPDATE""", (*scope(row), peer[0])),
        "LINK_ALREADY_EXISTS")


def apply(c, user, op):
    action = op["action"]
    require(action in ("request", "accept", "decline", "withdraw"))
    local = party(c, user["scope"], op["entity_id"])
    actor = user["principal_uid"]
    start = action == "request"
    active = action == "accept"
    if start or active:
        me = owner(c, "member", actor)
        require(scope(me) == user["scope"] and local["revision"] == op["base_version"],
                "SYNC_PARTIES_FIRST")
        other = contact(c, local)
        peer = scope(other)
        require(peer[0] != user["scope"][0] and other["principal_uid"] != actor,
                "CHECK_BOTH_CONTACTS")
        remote = reciprocal(c, peer, actor)
        require(reciprocal(c, user["scope"], other["principal_uid"])["party_uid"] ==
                local["party_uid"], "CHECK_BOTH_CONTACTS")
    if start:
        available(c, local, peer)
        available(c, remote, user["scope"])
        request_id = op["op_id"]
    else:
        request_id = identifier(op["payload"].get("request_id"))
        saved = local["terms"].get("dairy_request", {})
        direction = "sent" if action == "withdraw" else "incoming"
        require(local["link_state"] == "pending" and saved.get("id") == request_id
                and saved.get("state") == direction, "STALE_LINK")
        if active:
            require(peer == (local["linked_tenant_uid"], local["linked_branch_uid"])
                    and local["linked_principal_uid"] == other["principal_uid"]
                    and saved["party"] == remote["party_uid"], "CHECK_BOTH_CONTACTS")
        else:
            # Either owner can clear a pending request even after an edit or expiry.
            peer = local["linked_tenant_uid"], local["linked_branch_uid"]
            remote = party(c, peer, saved["party"])
            me = other = None
        reverse = remote["terms"].get("dairy_request", {})
        require(remote["link_state"] == "pending" and reverse.get("id") == request_id
                and reverse.get("party") == local["party_uid"]
                and reverse.get("state") == ("incoming" if direction == "sent" else "sent")
                and remote["linked_principal_uid"] == actor
                and (remote["linked_tenant_uid"], remote["linked_branch_uid"]) == user["scope"],
                "STALE_LINK")

    changes = []
    for row, opposite, partner, direction in (
        (local, remote, other, "sent"), (remote, local, me, "incoming")
    ):
        terms = row["terms"]
        terms["dairy_link_revision"] = terms.get("dairy_link_revision", 0) + 1
        if start:
            terms["dairy_request"] = dict(id=request_id, state=direction, party=opposite["party_uid"])
        else:
            terms.pop("dairy_request", None)
        c.execute(f"""UPDATE {CORE}branch_parties SET link_state=%s, is_partner=%s,
            linked_principal_uid=%s, linked_tenant_uid=%s, linked_branch_uid=%s,
            linked_at=%s, terms_json=%s WHERE {SCOPE} AND party_uid=%s""",
            ("pending" if start else "active" if active else "none", int(active),
             partner["principal_uid"] if partner else None,
             partner["tenant_uid"] if partner else None, partner["branch_uid"] if partner else None,
             now() if active else None, encode(terms), *scope(row), row["party_uid"]))
        data = dict(request_id=request_id, state=direction if start else
                    {"accept": "active", "withdraw": "withdrawn", "decline": "declined"}[action])
        if partner:
            data["business_name"] = partner["display_name"]
        if active:
            data["tenant_id"] = partner["tenant_uid"]
        changes.append((scope(row), row["party_uid"], data, terms["dairy_link_revision"]))
    return changes
