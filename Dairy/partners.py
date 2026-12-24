"""Dairy invitations. Only approval creates a missing counterparty."""

import json
import re


from .activation import lookup, mac, unseal, seal
from .store import CORE, SCOPE, Problem, uid, encode, identifier, now, one, require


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


def reciprocal(c, target, sender, *, optional=False):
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
    if not matches and optional:
        return None
    require(len(matches) == 1, "CHECK_BOTH_CONTACTS")
    return party(c, target, matches[0]["party_uid"])


def sender_phone(c, principal):
    row = one(c, f"""SELECT phone_ciphertext FROM {CORE}verified_phones
        WHERE principal_uid=%s AND slot_no=1 AND active_flag=1 FOR UPDATE""", (principal,))
    require(row, "CHECK_BOTH_CONTACTS")
    raw = unseal(f"phone:{principal}:1", row["phone_ciphertext"]).decode()
    require(re.fullmatch(r"[6-9][0-9]{9}", raw), "CHECK_BOTH_CONTACTS")
    return "+91" + raw


def invitation(c, user, op):
    # A pending invitation exists only in the sender's terms. Bind every decision
    # to the recipient principal, branch, invitation UUID and original command UUID.
    c.execute(f"""SELECT tenant_uid,branch_uid,party_uid FROM {CORE}branch_parties
        WHERE linked_tenant_uid=%s AND linked_branch_uid=%s AND linked_principal_uid=%s
        AND link_state='pending' AND revoked_at IS NULL
        AND JSON_UNQUOTE(JSON_EXTRACT(terms_json,'$.dairy_request.party'))=%s
        AND JSON_UNQUOTE(JSON_EXTRACT(terms_json,'$.dairy_request.id'))=%s
        LIMIT 2 FOR UPDATE""", (*user["scope"], user["principal_uid"],
                                op["entity_id"], identifier(op["payload"].get("request_id"))))
    rows = c.fetchall()
    require(len(rows) == 1, "STALE_LINK")
    row = rows[0]
    sender = party(c, scope(row), row["party_uid"])
    saved = sender["terms"]["dairy_request"]
    require(saved.get("virtual") and saved["state"] == "sent", "STALE_LINK")
    return virtual(user["scope"], op["entity_id"], saved["sender"], sender, saved["id"])


def virtual(target, key, principal, sender, request_id):
    return dict(tenant_uid=target[0], branch_uid=target[1], party_uid=key,
                linked_tenant_uid=sender["tenant_uid"], linked_branch_uid=sender["branch_uid"],
                linked_principal_uid=principal, link_state="pending", virtual=True,
                terms=dict(dairy_link_revision=1, dairy_request=dict(
                    id=request_id, state="incoming", party=sender["party_uid"])))


def resolve(c, user, phone, profile=False):
    require(isinstance(phone, str) and re.fullmatch(r"\+91[6-9][0-9]{9}", phone))
    # authorize(write=True) locks the active licence across DEV workers.
    args = (*user["scope"], user["licence_uid"], user["principal_uid"])
    where = f"{SCOPE} AND licence_uid=%s AND principal_uid=%s AND active_flag=1 AND app_code='dairy'"
    row = one(c, f"""SELECT settings_json, UNIX_TIMESTAMP() AS ts FROM {CORE}device_licences
        WHERE {where} FOR UPDATE""", args)
    require(row, "DEVICE_OR_LICENCE_INACTIVE", 403)
    window = json.loads(row["settings_json"] or "{}").get("dairy_discovery", [])
    recent = [stamp for stamp in window if stamp > row["ts"] - 300]
    require(len(recent) < 24, "RATE_LIMITED", 429)
    recent.append(row["ts"])
    c.execute(f"""UPDATE {CORE}device_licences SET settings_json=JSON_SET(
        COALESCE(settings_json, JSON_OBJECT()), '$.dairy_discovery', JSON_EXTRACT(%s, '$'))
        WHERE {where}""", (encode(recent), *args))
    owner(c, "member", user["principal_uid"])
    try:
        member = owner(c, "phone", lookup(phone[3:]))
    except Problem as exc:
        if exc.code != "CHECK_BOTH_CONTACTS":
            raise
        return {"matched": False}
    matched = (member["principal_uid"] != user["principal_uid"]
               and member["tenant_uid"] != user["scope"][0])
    result = {"matched": matched}
    if not matched or not profile:
        return result
    # Never infer sharing consent from registration or the member discovery flag.
    visible = one(c, f"""SELECT b.public_profile,p.display_name,
        JSON_EXTRACT(d.settings_json,'$.share_owner_name') AS share_owner
        FROM {CORE}branches b JOIN {CORE}device_licences d USING(tenant_uid,branch_uid)
        JOIN {CORE}principals p ON p.principal_uid=d.principal_uid
        WHERE b.tenant_uid=%s AND b.branch_uid=%s AND d.principal_uid=%s
        AND b.published_at<=UTC_TIMESTAMP(6) AND b.business_type='dairy'
        AND d.app_code='dairy' AND d.active_flag=1 AND d.starts_at<=UTC_TIMESTAMP(6)
        AND d.expires_at>UTC_TIMESTAMP(6) AND d.plan_code IN ('monthly','dev_trial')""",
        (member["tenant_uid"], member["branch_uid"], member["principal_uid"]))
    if visible:
        shop = json.loads(visible["public_profile"] or "{}")
        if shop.get("name"):
            result.update(business_name=shop["name"], area=shop.get("area", ""))
            if str(visible["share_owner"]) == "1":
                result["owner_name"] = visible["display_name"]
    return result


def available(c, row, peer):
    require(row["link_state"] == "none", "LINK_ALREADY_EXISTS")
    require(not one(c, f"""SELECT 1 FROM {CORE}branch_parties WHERE {SCOPE}
        AND linked_tenant_uid=%s AND link_state IN ('active','pending')
        AND revoked_at IS NULL LIMIT 1 FOR UPDATE""", (*scope(row), peer[0])),
        "LINK_ALREADY_EXISTS")


def apply(c, user, op):
    action = op["action"]
    require(action in ("request", "accept", "decline", "withdraw"))
    try:
        local = party(c, user["scope"], op["entity_id"])
    except Problem as exc:
        if exc.code != "SYNC_PARTIES_FIRST" or action not in ("accept", "decline"):
            raise
        local = invitation(c, user, op)
    actor = user["principal_uid"]
    start = action == "request"
    active = action == "accept"
    if start or active:
        me = owner(c, "member", actor)
        if local.get("virtual"):
            sender = owner(c, "member", local["linked_principal_uid"])
            require(scope(sender) == (local["linked_tenant_uid"], local["linked_branch_uid"]),
                    "STALE_LINK")
            require(not reciprocal(c, user["scope"], sender["principal_uid"], optional=True),
                    "CONTACT_ADDED_RETRY")
            available(c, dict(local, link_state="none"), scope(sender))
            from .ledger import save_party
            save_party(c, user["scope"], actor, uid(), op["entity_id"], dict(
                display_name=sender["display_name"], role="BOTH", route_name="Community Trades",
                phone_e164=sender_phone(c, sender["principal_uid"])))
            created = party(c, user["scope"], op["entity_id"])
            created["terms"].update(local["terms"])
            local.update(terms=created["terms"], contacts_ciphertext=created["contacts_ciphertext"],
                         revision=created["revision"])
        require(scope(me) == user["scope"] and local["revision"] == op["base_version"],
                "SYNC_PARTIES_FIRST")
        other = contact(c, local)
        peer = scope(other)
        require(peer[0] != user["scope"][0] and other["principal_uid"] != actor,
                "CHECK_BOTH_CONTACTS")
        remote = reciprocal(c, peer, actor, optional=start)
        if remote is None:
            remote = virtual(peer, uid(), actor, local, op["op_id"])
            remote["link_state"] = "none"
            remote["terms"] = {}
        require(reciprocal(c, user["scope"], other["principal_uid"])["party_uid"] ==
                local["party_uid"], "CHECK_BOTH_CONTACTS")
    if start:
        # A later manual contact must not allow a second, opposite pending request.
        require(not one(c, f"""SELECT 1 FROM {CORE}branch_parties WHERE {SCOPE}
            AND linked_tenant_uid=%s AND linked_branch_uid=%s AND link_state='pending'
            AND revoked_at IS NULL LIMIT 1 FOR UPDATE""", (*peer, *user["scope"])),
            "LINK_ALREADY_EXISTS")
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
            if saved.get("virtual"):
                remote = virtual(peer, saved["party"], actor, local, request_id)
            else:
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
            if opposite.get("virtual"):
                terms["dairy_request"].update(virtual=True, sender=actor)
        else:
            terms.pop("dairy_request", None)
        if not row.get("virtual") or active:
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
        if start and direction == "incoming":
            data["sealed_sender"] = seal("invite:" + request_id + ":" + row["party_uid"],
                                         sender_phone(c, actor).encode())
        if active:
            data["tenant_id"] = partner["tenant_uid"]
        changes.append((scope(row), row["party_uid"], data, terms["dairy_link_revision"]))
    return changes
