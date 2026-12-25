"""Dairy-only identity and entitlements. POS credentials never reach a Dairy client."""

import base64
import hmac
import inspect
import json
import os
import re
import secrets
import time
from datetime import timezone

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import request
from pymysql import IntegrityError

from .provision import enrol, issue
from .store import (
    CORE,
    Problem,
    demand_dev,
    identifier,
    insert,
    label,
    now,
    one,
    require,
    transaction,
    uid,
)

LANGS = {
    x + "-IN"
    for x in "en ta hi as bn brx doi gu kn ks kok mai ml mni mr ne or pa sa sat sd te ur".split()
}


def mac(domain, raw):
    demand_dev()
    return hmac.digest(
        os.environ["DAIRY_DEV_SECRET"].encode(),
        b"dairy-dev:" + domain.encode() + b"\0" + raw,
        "sha256",
    )


def seal(purpose, data):
    iv = secrets.token_bytes(12)
    enc = AESGCM(mac("envelope", b"v1")).encrypt(iv, data, purpose.encode())
    return base64.urlsafe_b64encode(iv + enc).decode()


def unseal(purpose, token):
    try:
        raw = base64.urlsafe_b64decode(token)
        return AESGCM(mac("envelope", b"v1")).decrypt(
            raw[:12], raw[12:], purpose.encode()
        )
    except Exception:
        raise Problem("INVALID_PROOF", 401) from None


def ticket(kind, **claims):
    return seal(kind, json.dumps(dict(claims, issued=int(time.time()))).encode())


def unpack(kind, value, age):
    require(isinstance(value, str) and len(value) < 8192, "INVALID_PROOF", 401)
    claims = json.loads(unseal(kind, value))
    require(0 <= time.time() - claims["issued"] < age, "CODE_UNAVAILABLE", 401)
    return claims


def phone(raw):
    require(isinstance(raw, str) and re.fullmatch("[6-9][0-9]{9}", raw), "MOBILE")
    return raw


def lookup(value):
    return mac("verified-phone", ("+91" + phone(value)).encode())


def admin_login(data, verify=False):
    # The parent has loaded its own pinned DEV settings. Use its issuer only.
    from app.core.errors import ApiError
    from app.modules.platform_admin import service as admin
    from app.modules.v05 import enabled, identity

    require(
        enabled() and os.getenv("KALLAH_PLATFORM_ADMIN_ENABLED", "").lower() == "true",
        "ADMIN_UNAVAILABLE",
        503,
    )
    require(os.getenv("KALLAH_V05_SMS") != "sns", "ADMIN_UNAVAILABLE", 503)
    from flask import current_app

    current_app.config["ADMIN_CODE_SECRET"] = os.environ.get(
        "KALLAH_ADMIN_CODE_SECRET_HEX", ""
    )
    try:
        admin.limit(
            "dairy-verify" if verify else "dairy-start", request.remote_addr or "-"
        )
        with admin.transaction() as db:
            if verify:
                result = identity.verify(db, data)
            elif "delivery" in inspect.signature(identity.begin).parameters:
                delivery = []
                result = identity.begin(db, data, delivery)
                require(
                    not delivery and result.get("delivery") == "admin",
                    "ADMIN_UNAVAILABLE",
                    503,
                )
            else:
                result = identity.begin(db, data)
        # Wrong codes must commit the issuer's attempt counter.
        if isinstance(result, ApiError):
            raise result
        if verify:
            require(result.get("token"), "DENIED", 403)
            return True
        return result
    except ApiError as e:
        raise Problem(e.code, e.status) from None


def body():
    data = request.get_json()
    require(isinstance(data, dict))
    return data


def find_phone(c, mobile):
    return one(
        c,
        f"""SELECT p.principal_uid,p.slot_no,a.display_name FROM {CORE}verified_phones p
        JOIN {CORE}principals a USING(principal_uid)
        WHERE p.phone_lookup=%s AND p.active_flag=1 FOR UPDATE""",
        (lookup(mobile),),
    )


def start():
    b = body()
    num, device = phone(b.get("mobile")), identifier(b.get("installation_id"))
    role = b.get("purpose", "owner")
    require(role in ("owner", "secondary"))
    if role == "secondary":
        primary = unpack("verified", b.get("owner_ticket"), 900)
        require(
            primary["purpose"] == "owner"
            and primary["device"] == device
            and primary["mobile"] != num
        )
    challenge = admin_login(dict(mobile=num, installation=device))
    return dict(
        challenge=ticket(
            "challenge",
            mobile=num,
            device=device,
            purpose=role,
            owner=primary["mobile"] if role == "secondary" else num,
            rid=challenge["request_id"],
            proof=challenge["proof"],
        ),
        digits=4,
    )


def verify():
    b = body()
    p = unpack("challenge", b.get("challenge"), 300)
    require(p["device"] == b.get("installation_id"), "DEVICE_MISMATCH", 403)
    code = b.get("code")
    require(isinstance(code, str) and re.fullmatch("[0-9]{4}", code), "INVALID_CODE")
    admin_login(
        dict(
            installation=p["device"], request_id=p["rid"], proof=p["proof"], code=code
        ),
        True,
    )
    proof = ticket(
        "verified", **{k: p[k] for k in ("device", "mobile", "purpose", "owner")}
    )
    with transaction() as c:
        row = find_phone(c, p["mobile"])
        if row:
            require(
                p["purpose"] == "owner" and row["slot_no"] == 1, "PHONE_IN_USE", 409
            )
            lic = find_licence(c, row["principal_uid"])
            if lic:
                meta = json.loads(lic["checkpoints_json"] or "{}")
                backup = meta.get("logout")
                if backup and (
                    lic["installation_uid"] is None
                    or meta.get("restoring") == p["device"] == lic["installation_uid"]
                ):
                    require(
                        lic["starts_at"] <= now() < lic["expires_at"], "PLAN_ENDED", 402
                    )
                    return dict(
                        restore=True,
                        business=lic["display_name"],
                        ticket=ticket(
                            "restore_login",
                            lic=lic["licence_uid"],
                            device=p["device"],
                            rid=backup["rid"],
                        ),
                    )
                if lic["installation_uid"] != p["device"]:
                    require(
                        lic["starts_at"] <= now() < lic["expires_at"], "PLAN_ENDED", 402
                    )
                    require(
                        not one(
                            c,
                            f"""SELECT 1 FROM {CORE}device_licences WHERE installation_uid=%s
                            AND app_code='dairy' AND active_flag=1 AND licence_uid<>%s FOR UPDATE""",
                            (p["device"], lic["licence_uid"]),
                        ),
                        "DEVICE_ALREADY_LINKED",
                        409,
                    )
                    return dict(
                        takeover_required=True,
                        business=lic["display_name"],
                        owner=row["display_name"],
                        ticket=ticket(
                            "takeover",
                            lic=lic["licence_uid"],
                            member=row["principal_uid"],
                            device=p["device"],
                            mobile=p["mobile"],
                            previous=lic["installation_uid"] or "",
                        ),
                    )
            require(
                lic and lic["installation_uid"] == p["device"], "TRANSFER_REQUIRED", 409
            )
            return dict(
                ticket=proof,
                owner=row["display_name"],
                business=lic["display_name"],
                location=json.loads(lic["address_json"] or "{}").get("location", ""),
            )
    return dict(ticket=proof)


def find_licence(c, member):
    return one(
        c,
        f"""SELECT d.*,b.display_name,b.address_json FROM {CORE}device_licences d
        JOIN {CORE}branches b USING(tenant_uid,branch_uid)
        JOIN {CORE}principals p USING(principal_uid) JOIN {CORE}tenants t USING(tenant_uid)
        JOIN {CORE}branch_memberships m USING(tenant_uid,branch_uid,principal_uid)
        WHERE d.principal_uid=%s AND d.app_code='dairy' AND d.active_flag=1
        AND b.archived_at IS NULL AND t.archived_at IS NULL AND p.disabled_at IS NULL
        AND m.revoked_at IS NULL AND m.role_code='owner' FOR UPDATE""",
        (member,),
    )


def open_request(meta):
    pending = meta.get("recovery_request") or {}
    if pending.get("until", 0) <= time.time():
        return ""
    return pending.get("id", "")


def response(c, lic):
    device = lic["installation_uid"]

    def epoch(dt):
        return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)

    from .storefront import ensure

    stamp = now()
    require(lic["starts_at"] <= stamp < lic["expires_at"], "PLAN_ENDED", 402)
    return dict(
        tenant_id=lic["tenant_uid"],
        member_id=lic["principal_uid"],
        installation_id=device,
        business=lic["display_name"],
        storefront_slug=ensure(c, (lic["tenant_uid"], lic["branch_uid"])),
        licence_id=lic["licence_uid"],
        access_token=issue(c, device),
        server_ms=epoch(stamp),
        expires_ms=epoch(lic["expires_at"]),
        plan=lic["plan_code"],
        recovery_request=open_request(json.loads(lic["checkpoints_json"] or "{}")),
    )


def activate():
    b = body()
    proof = unpack("verified", b.get("ticket"), 900)
    mobile, device = proof["mobile"], proof["device"]
    require(
        proof["purpose"] == "owner" and device == b.get("installation_id"),
        "DEVICE_MISMATCH",
        403,
    )
    other = b.get("additional") or ""
    if other:
        extra = unpack("verified", b.get("additional_ticket"), 900)
        require(
            extra["purpose"] == "secondary"
            and extra["device"] == device
            and extra["mobile"] == other
            and extra["owner"] == mobile
            and other != mobile,
            "SECONDARY_NOT_VERIFIED",
        )
    name, shop, location = (
        label(b.get("owner")),
        label(b.get("business")),
        label(b.get("location"), 240),
    )
    lang, mother = b.get("language"), b.get("mother")
    require(lang in LANGS and mother in LANGS, "LANGUAGE")
    try:
        raw = base64.b64decode(b.get("database_key"), validate=True)
        pub = base64.b64decode(b.get("public_key"), validate=True)
        require(len(raw) == 32 and len(pub) < 512)
    except (TypeError, ValueError):
        raise Problem("INVALID_KEY") from None
    try:
        with transaction() as c:
            found = find_phone(c, mobile)
            if found:
                require(found["slot_no"] == 1, "PHONE_IN_USE", 409)
                lic = find_licence(c, found["principal_uid"])
                require(
                    lic
                    and lic["installation_uid"] == device
                    and lic["device_public_key"] == pub,
                    "TRANSFER_REQUIRED",
                    409,
                )
                cfg = json.loads(lic["settings_json"] or "{}")
                require(
                    cfg.get("key")
                    and hmac.compare_digest(
                        raw, unseal("db:" + lic["tenant_uid"], cfg["key"])
                    ),
                    "RECOVERY_REQUIRED",
                    409,
                )
            else:
                require(not other or not find_phone(c, other), "PHONE_IN_USE", 409)
                require(
                    not one(
                        c,
                        f"SELECT 1 FROM {CORE}device_licences WHERE installation_uid=%s AND app_code='dairy' FOR UPDATE",
                        (device,),
                    ),
                    "DEVICE_ALREADY_LINKED",
                    409,
                )
                tenant, member = uid(), uid()
                products = b.get("products")
                require(isinstance(products, list) and 1 <= len(products) <= 50)
                for item in products:
                    require(
                        isinstance(item, dict)
                        and all(
                            k in item
                            for k in (
                                "id",
                                "code",
                                "name",
                                "unit",
                                "sale",
                                "purchase",
                                "scale",
                            )
                        )
                    )
                try:
                    enrol(
                        c,
                        dict(
                            installation_id=device,
                            tenant_id=tenant,
                            member_id=member,
                            public_key=b["public_key"],
                            business_name=shop,
                            products=products,
                        ),
                    )
                except (TypeError, ValueError):
                    raise Problem("INVALID_REGISTRATION") from None
                c.execute(
                    f"UPDATE {CORE}principals SET display_name=%s,community_opt_in=1 WHERE principal_uid=%s",
                    (name, member),
                )
                c.execute(
                    f"UPDATE {CORE}branches SET default_locale=%s,address_json=%s WHERE tenant_uid=%s",
                    (lang, json.dumps(dict(location=location)), tenant),
                )
                c.execute(
                    f"UPDATE {CORE}tenants SET default_locale=%s WHERE tenant_uid=%s",
                    (lang, tenant),
                )
                for slot, num in enumerate([mobile, other], 1):
                    if num:
                        insert(
                            c,
                            CORE + "verified_phones",
                            phone_uid=uid(),
                            principal_uid=member,
                            slot_no=slot,
                            phone_lookup=lookup(num),
                            phone_ciphertext=seal(
                                f"phone:{member}:{slot}", num.encode()
                            ).encode(),
                            verified_at=now(),
                        )
                lic = find_licence(c, member)
                cfg = dict(key=seal("db:" + tenant, raw), mother=mother)
            refresh = secrets.token_urlsafe(36)
            cfg["renew"] = mac("refresh", refresh.encode()).hex()
            c.execute(
                f"UPDATE {CORE}device_licences SET settings_json=%s WHERE licence_uid=%s AND active_flag=1 AND app_code='dairy'",
                (json.dumps(cfg), lic["licence_uid"]),
            )
            result = response(c, lic)
            result["refresh"] = refresh
            c.execute(
                f"""SELECT item_uid id,base_name name,unit_code unit,quantity_scale scale,sku code,
                sale_price_minor sale,purchase_price_minor purchase, b.is_available available FROM {CORE}catalog_items i
                JOIN {CORE}branch_catalog_items b USING(tenant_uid,item_uid) WHERE tenant_uid=%s AND branch_uid=%s
                AND i.archived_at IS NULL AND b.archived_at IS NULL
                ORDER BY b.is_available DESC, (sku='COW_MILK') DESC, item_uid LIMIT 500""",
                (lic["tenant_uid"], lic["branch_uid"]),
            )
            result["products"] = c.fetchall()
            return result
    except IntegrityError:
        raise Problem("REGISTRATION_CONFLICT", 409) from None


def renew():
    b = body()
    secret = label(b.get("refresh"), 128)
    with transaction() as c:
        lic = find_licence(c, identifier(b.get("member_id")))
        require(
            lic
            and lic["installation_uid"] == b.get("installation_id")
            and lic["tenant_uid"] == b.get("tenant_id"),
            "DEVICE_MISMATCH",
            403,
        )
        cfg = json.loads(lic["settings_json"] or "{}")
        require(
            hmac.compare_digest(
                cfg.get("renew", ""), mac("refresh", secret.encode()).hex()
            ),
            "SIGN_IN_REQUIRED",
            401,
        )
        meta = json.loads(lic["checkpoints_json"] or "{}")
        if meta.pop("restoring", None):
            c.execute(
                f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1",
                (json.dumps(meta), lic["licence_uid"]),
            )
        return response(c, lic)


def takeover():
    b = body()
    claims = unpack("takeover", b.get("ticket"), 300)
    device = identifier(b.get("installation_id"))
    require(claims["device"] == device, "DEVICE_MISMATCH", 403)
    lang, mother = b.get("language"), b.get("mother")
    require(lang in LANGS and mother in LANGS, "LANGUAGE")
    try:
        raw = base64.b64decode(b.get("database_key"), validate=True)
        pub = base64.b64decode(b.get("public_key"), validate=True)
        require(len(raw) == 32 and len(pub) < 512)
    except (TypeError, ValueError):
        raise Problem("INVALID_KEY") from None
    with transaction() as c:
        lic = find_licence(c, claims["member"])
        require(lic and lic["licence_uid"] == claims["lic"], "TRANSFER_REQUIRED", 409)
        require(lic["starts_at"] <= now() < lic["expires_at"], "PLAN_ENDED", 402)
        require(
            (lic["installation_uid"] or "") in (claims["previous"], device),
            "TRANSFER_REQUIRED",
            409,
        )
        require(
            not one(
                c,
                f"""SELECT 1 FROM {CORE}device_licences WHERE installation_uid=%s
                AND app_code='dairy' AND active_flag=1 AND licence_uid<>%s FOR UPDATE""",
                (device, lic["licence_uid"]),
            ),
            "DEVICE_ALREADY_LINKED",
            409,
        )
        cfg = json.loads(lic["settings_json"] or "{}")
        meta = json.loads(lic["checkpoints_json"] or "{}")
        refresh = secrets.token_urlsafe(36)
        cfg["key"] = seal("db:" + lic["tenant_uid"], raw)
        cfg["mother"] = mother
        cfg["session_epoch"] = uid()
        cfg["renew"] = mac("refresh", refresh.encode()).hex()
        for k in ["leaving", "claim", "restoring", "recovery_request"]:
            meta.pop(k, None)
        meta["switched_at"] = int(time.time())
        c.execute(
            f"""UPDATE {CORE}device_licences
            SET installation_uid=%s, device_public_key=%s, settings_json=%s, checkpoints_json=%s
            WHERE licence_uid=%s AND active_flag=1 AND app_code='dairy'""",
            (device, pub, json.dumps(cfg), json.dumps(meta), lic["licence_uid"]),
        )
        lic["installation_uid"] = device
        lic["checkpoints_json"] = json.dumps(meta)
        result = response(c, lic)
        result["refresh"] = refresh
        c.execute(
            f"""SELECT item_uid id,base_name name,unit_code unit,quantity_scale scale,sku code,
            sale_price_minor sale,purchase_price_minor purchase, b.is_available available FROM {CORE}catalog_items i
            JOIN {CORE}branch_catalog_items b USING(tenant_uid,item_uid) WHERE tenant_uid=%s AND branch_uid=%s
            AND i.archived_at IS NULL AND b.archived_at IS NULL
            ORDER BY b.is_available DESC, (sku='COW_MILK') DESC, item_uid LIMIT 500""",
            (lic["tenant_uid"], lic["branch_uid"]),
        )
        result["products"] = c.fetchall()
        return result


def register(app, prefix):
    for path, fn in [
        ("auth/otp/request", start),
        ("auth/otp/verify", verify),
        ("auth/takeover", takeover),
        ("devices/activate", activate),
        ("auth/refresh", renew),
    ]:
        app.add_url_rule(
            prefix + "/" + path,
            endpoint="dairy_" + fn.__name__,
            view_func=fn,
            methods=["POST"],
        )
