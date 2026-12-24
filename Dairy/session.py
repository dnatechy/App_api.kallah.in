"""A verified logout snapshot has its own lifecycle independent of sync and support."""

import base64
import hmac
import json
import time
import secrets
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from flask import request
from pymysql import IntegrityError
from . import activation as a, backup
from .store import CORE, authorize, require, Problem, transaction, one, number, uid, now


def load(c, licence):
    row = one(
        c,
        f"""SELECT * FROM {CORE}device_licences WHERE licence_uid=%s
        AND app_code='dairy' AND active_flag=1 FOR UPDATE""",
        (licence,),
    )
    require(row, "SIGN_IN_REQUIRED", 401)
    return (
        row,
        json.loads(row["settings_json"] or "{}"),
        json.loads(row["checkpoints_json"] or "{}"),
    )


def begin_logout():
    b = a.body()
    size = number(b.get("bytes"), 4096, backup.MAX_BYTES)
    digest = b.get("md5")
    try:
        require(len(base64.b64decode(digest, validate=True)) == 16)
    except (TypeError, ValueError):
        raise Problem("INVALID_CHECKSUM") from None
    rid = uid()
    with transaction() as c:
        user = authorize(c, request.headers.get("Authorization", ""), write=True)
        lic = user["licence_uid"]
        row, cfg, meta = load(c, lic)
        proof = b.get("refresh")
        require(
            isinstance(proof, str)
            and hmac.compare_digest(
                a.mac("refresh", proof.encode()).hex(), cfg.get("renew", "")
            ),
            "SIGN_IN_REQUIRED",
            401,
        )
        # Only two dedicated rotating keys per business. Never overwrite the latest snapshot.
        slot = 1 - int(meta.get("logout", {}).get("slot", 1))
        key = f"dairy/private/{row['tenant_uid']}/logout/{slot}.db"
        meta["leaving"] = rid
        c.execute(
            f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1",
            (json.dumps(meta), lic),
        )
    upload = backup.client().generate_presigned_url(
        "put_object",
        Params=dict(
            Bucket=backup.BUCKET,
            Key=key,
            ContentType="application/octet-stream",
            ContentLength=size,
            ContentMD5=digest,
        ),
        ExpiresIn=900,
    )
    return dict(
        upload=upload,
        receipt=a.ticket(
            "logout",
            rid=rid,
            lic=lic,
            device=row["installation_uid"],
            slot=slot,
            key=key,
            md5=digest,
            size=size,
        ),
    )


def finish_logout():
    info = a.unpack("logout", a.body().get("receipt"), 365 * 86400)
    with transaction() as c:
        row, cfg, meta = load(c, info["lic"])
        if meta.get("logout", {}).get("rid") == info["rid"]:
            return dict(saved=True)
        require(time.time() - info["issued"] < 1800, "CODE_UNAVAILABLE", 401)
        require(
            meta.get("leaving") == info["rid"]
            and row["installation_uid"] == info["device"],
            "STALE_BACKUP",
            409,
        )
        owner = authorize(c, request.headers.get("Authorization", ""), write=True)
        require(owner["licence_uid"] == info["lic"], "DEVICE_MISMATCH", 403)
        stat = backup.client().head_object(Bucket=backup.BUCKET, Key=info["key"])
        require(
            stat["ContentLength"] == info["size"]
            and stat["ETag"].strip('"') == base64.b64decode(info["md5"]).hex(),
            "INVALID_BACKUP",
            409,
        )
        meta["logout"] = info
        for k in ["leaving", "claim", "restoring", "recovery_request"]:
            meta.pop(k, None)
        cfg.pop("renew", None)
        cfg["session_epoch"] = uid()
        c.execute(
            f"""UPDATE {CORE}device_licences SET installation_uid=NULL,device_public_key=NULL,
            settings_json=%s,checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1""",
            (json.dumps(cfg), json.dumps(meta), info["lic"]),
        )
    return dict(saved=True)


def restore_state(c, claims):
    row, cfg, meta = load(c, claims["lic"])
    require(row["starts_at"] <= now() < row["expires_at"], "PLAN_ENDED", 402)
    snap = meta.get("logout", {})
    require(
        snap.get("rid") == claims["rid"]
        and (
            row["installation_uid"] is None
            or (
                row["installation_uid"] == claims["device"]
                and meta.get("restoring") == claims["device"]
            )
        ),
        "TRANSFER_REQUIRED",
        409,
    )
    require(
        not one(
            c,
            f"""SELECT 1 FROM {CORE}device_licences WHERE installation_uid=%s
        AND app_code='dairy' AND active_flag=1 AND licence_uid<>%s FOR UPDATE""",
            (claims["device"], claims["lic"]),
        ),
        "DEVICE_ALREADY_LINKED",
        409,
    )
    return row, cfg, meta, snap


def read_key(b, name, kind):
    try:
        raw = base64.b64decode(b.get(name), validate=True)
        key = serialization.load_der_public_key(raw)
        require(isinstance(key, kind) and len(raw) <= 512, "INVALID_KEY")
        return raw, key
    except (ValueError, TypeError):
        raise Problem("INVALID_KEY") from None


def prepare_restore():
    b = a.body()
    proof = a.unpack("restore_login", b.get("ticket"), 900)
    require(proof["device"] == b.get("installation_id"), "DEVICE_MISMATCH", 403)
    _, wrapping = read_key(b, "wrapping_key", rsa.RSAPublicKey)
    require(wrapping.key_size == 2048, "INVALID_KEY")
    public, key = read_key(b, "public_key", ec.EllipticCurvePublicKey)
    require(key.key_size == 256, "INVALID_KEY")
    proof.pop("issued")
    with transaction() as c:
        row, cfg, meta, snap = restore_state(c, proof)
        hold = meta.get("claim", {})
        require(
            hold.get("until", 0) <= time.time()
            or hold.get("device") == proof["device"],
            "RESTORE_IN_PROGRESS",
            409,
        )
        challenge = secrets.token_bytes(32)
        meta["claim"] = dict(
            device=proof["device"], until=int(time.time()) + 900, id=uid()
        )
        raw = a.unseal("db:" + row["tenant_uid"], cfg["key"])
        wrapped = wrapping.encrypt(
            raw + challenge,
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
            ),
        )
        c.execute(
            f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1",
            (json.dumps(meta), proof["lic"]),
        )
        url = backup.client().generate_presigned_url(
            "get_object",
            Params=dict(Bucket=backup.BUCKET, Key=snap["key"]),
            ExpiresIn=900,
        )
        return dict(
            download=url,
            wrapped=base64.b64encode(wrapped).decode(),
            md5=snap["md5"],
            size=snap["size"],
            tenant_id=row["tenant_uid"],
            member_id=row["principal_uid"],
            receipt=a.ticket(
                "restore_finish",
                **proof,
                claim=meta["claim"]["id"],
                pub=base64.b64encode(public).decode(),
                challenge=base64.b64encode(challenge).decode(),
            ),
        )


def finish_restore():
    b = a.body()
    proof = a.unpack("restore_finish", b.get("receipt"), 900)
    require(
        b.get("challenge") == proof["challenge"]
        and proof["device"] == b.get("installation_id"),
        "DEVICE_MISMATCH",
        403,
    )
    try:
        with transaction() as c:
            row, cfg, meta, _ = restore_state(c, proof)
            require(
                meta.get("claim", {}).get("id") == proof["claim"],
                "CODE_UNAVAILABLE",
                401,
            )
            meta.pop("claim")
            meta["restoring"] = proof["device"]
            refresh = secrets.token_urlsafe(36)
            cfg["renew"] = a.mac("refresh", refresh.encode()).hex()
            cfg["session_epoch"] = uid()
            c.execute(
                f"""UPDATE {CORE}device_licences SET installation_uid=%s,device_public_key=%s,
                settings_json=%s,checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1""",
                (
                    proof["device"],
                    base64.b64decode(proof["pub"]),
                    json.dumps(cfg),
                    json.dumps(meta),
                    proof["lic"],
                ),
            )
            lic = a.find_licence(c, row["principal_uid"])
            result = a.response(c, lic)
            result["refresh"] = refresh
            return result
    except IntegrityError:
        raise Problem("DEVICE_ALREADY_LINKED", 409) from None


def register(app, prefix):
    for path, fn in [
        ("auth/logout/upload", begin_logout),
        ("auth/logout/complete", finish_logout),
        ("auth/restore/open", prepare_restore),
        ("auth/restore/complete", finish_restore),
    ]:
        app.add_url_rule(
            prefix + "/" + path,
            endpoint="dairy_" + fn.__name__,
            view_func=fn,
            methods=["POST"],
        )
