"""Local operator only. No public self-enrolment or fallback to POS credentials."""

import base64
import json
import sys
from datetime import timedelta

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key

from .store import (
    CORE,
    SCOPE,
    identifier,
    insert,
    label,
    load_hosted_config,
    now,
    number,
    one,
    require,
    serializer,
    transaction,
    uid,
)


def enrol(c, data):
    tenant = identifier(data["tenant_id"])
    owner = identifier(data["member_id"])
    device = identifier(data["installation_id"])
    name = label(data["business_name"])
    key = base64.b64decode(data["public_key"], validate=True)
    public = load_der_public_key(key)
    require(isinstance(public, ec.EllipticCurvePublicKey) and public.key_size == 256)
    scope = tenant, uid()
    insert(c, CORE + "tenants", tenant_uid=tenant, legal_name=name)
    insert(c, CORE + "branches", scope, branch_code="MAIN", display_name=name)
    insert(c, CORE + "principals", principal_uid=owner, display_name=name)
    insert(
        c, CORE + "branch_memberships", scope, principal_uid=owner, role_code="owner"
    )
    insert(
        c,
        CORE + "device_licences",
        scope,
        licence_uid=uid(),
        term_no=1,
        principal_uid=owner,
        installation_uid=device,
        device_public_key=key,
        plan_code="dev_trial",
        base_minor=0,
        tax_minor=0,
        starts_at=now(),
        expires_at=now() + timedelta(days=3),
    )
    require(0 < len(data["products"]) <= 500)
    for p in data["products"]:
        item = identifier(p["id"])
        insert(
            c,
            CORE + "catalog_items",
            tenant_uid=tenant,
            item_uid=item,
            base_name=label(p["name"]),
            unit_code=label(p["unit"], 24),
            quantity_scale=number(p["scale"], 1),
        )
        insert(
            c,
            CORE + "branch_catalog_items",
            scope,
            item_uid=item,
            sku=label(p["code"], 80),
            sale_price_minor=number(p["sale"]),
            purchase_price_minor=number(p["purchase"]),
        )
    return device


def issue(c, device):
    r = one(
        c,
        f"""SELECT licence_uid,term_no,installation_uid,principal_uid,tenant_uid,branch_uid,settings_json
        FROM {CORE}device_licences WHERE installation_uid=%s AND active_flag=1
        AND app_code='dairy' AND plan_code IN ('dev_trial','monthly') AND starts_at<=UTC_TIMESTAMP(6)
        AND expires_at>UTC_TIMESTAMP(6)""",
        (identifier(device),),
    )
    require(r, "UNKNOWN_DEVICE")
    epoch = json.loads(r.pop("settings_json") or "{}").get("session_epoch")
    return serializer("access").dumps([*r.values(), epoch])


def link(c, a, b):
    """Operator confirms reciprocal business consent first. No phone or name matching."""
    require(a != b)
    rows = []
    for device in sorted([identifier(a), identifier(b)]):
        row = one(
            c,
            f"""SELECT tenant_uid,branch_uid,principal_uid,display_name
            FROM {CORE}device_licences JOIN {CORE}branches USING (tenant_uid,branch_uid)
            WHERE installation_uid=%s AND app_code='dairy' AND active_flag=1
            AND plan_code IN ('dev_trial','monthly') AND expires_at>UTC_TIMESTAMP(6) FOR UPDATE""",
            (device,),
        )
        require(row)
        rows.append(row)
    for local, remote in (rows, reversed(rows)):
        s = local["tenant_uid"], local["branch_uid"]
        require(
            not one(
                c,
                f"SELECT 1 FROM {CORE}branch_parties WHERE {SCOPE} "
                "AND linked_tenant_uid=%s AND link_state='active'",
                (*s, remote["tenant_uid"]),
            ),
            "ALREADY_LINKED",
        )
        party = uid()
        insert(
            c,
            CORE + "parties",
            tenant_uid=s[0],
            party_uid=party,
            display_name=remote["display_name"],
            kind="organization",
        )
        insert(
            c,
            CORE + "branch_parties",
            s,
            party_uid=party,
            is_customer=1,
            is_supplier=1,
            is_partner=1,
            linked_principal_uid=remote["principal_uid"],
            linked_tenant_uid=remote["tenant_uid"],
            linked_branch_uid=remote["branch_uid"],
            link_state="active",
            linked_at=now(),
        )
        # Enrol the partner in the same ordered feed as subsequent proposals.
        from hashlib import sha256

        from .store import encode
        from .sync import persist

        op = {
            "entity_type": "partner_link",
            "action": "create",
            "op_id": uid(),
            "entity_id": party,
            "base_version": 1,
        }
        data = {
            "tenant_id": remote["tenant_uid"],
            "business_name": remote["display_name"],
        }
        source = {
            "scope": s,
            "principal_uid": local["principal_uid"],
            "installation_uid": "00000000-0000-0000-0000-000000000000",
        }
        persist(
            c,
            source,
            op,
            sha256(encode(data).encode()).digest(),
            {
                "op_id": op["op_id"],
                "server_id": party,
                "status": "applied",
                "version": 1,
            },
            (s, uid(), data),
        )


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--hosted"]:
        load_hosted_config()
        args = args[1:]
    token = None
    with transaction() as db:
        if args == ["enrol"]:
            token = issue(db, enrol(db, json.load(sys.stdin)))
        elif len(args) == 2 and args[0] == "token":
            token = issue(db, args[1])
        elif len(args) == 3 and args[0] == "link":
            link(db, *args[1:])
        else:
            sys.exit(
                "Use enrol < device.json, token INSTALLATION_ID or link DEVICE_A DEVICE_B"
            )
    if token:
        print(token)
