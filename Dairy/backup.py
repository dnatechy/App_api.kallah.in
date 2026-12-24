"""Signed uploads to private DEV R2. No object listing or key export over HTTP."""

import base64
import json
import os
import time
from flask import request
from .activation import body, ticket, unpack, open_request
from .store import CORE, Problem, authorize, number, require, transaction

BUCKET = "kallah-dev"
MAX_BYTES = 512 * 1024 * 1024


def client():
    from app.integrations.r2 import get_r2_client, bucket_name

    require(
        bucket_name() == BUCKET and os.getenv("KALLAH_DEPLOY_ENV") == "dev",
        "BACKUP_DISABLED",
        503,
    )
    return get_r2_client()


def object_name(user, generation):
    return (
        f"dairy/private/{user['tenant_uid']}/{user['installation_uid']}/{generation}.db"
    )


def auth(c):
    return authorize(c, request.headers.get("Authorization", ""), write=True)


def requested(c, licence, request_id):
    c.execute(
        f"SELECT checkpoints_json FROM {CORE}device_licences WHERE licence_uid=%s AND active_flag=1 FOR UPDATE",
        (licence,),
    )
    meta = json.loads(c.fetchone()["checkpoints_json"] or "{}")
    require(request_id and request_id == open_request(meta), "NO_RECOVERY_REQUEST", 409)
    return meta


def prepare():
    b = body()
    size = number(b.get("bytes"), 4096, MAX_BYTES)
    digest = b.get("md5")
    try:
        require(len(base64.b64decode(digest, validate=True)) == 16)
    except (TypeError, ValueError):
        raise Problem("INVALID_CHECKSUM") from None
    with transaction() as c:
        u = auth(c)
        lic = u["licence_uid"]
        request_id = b.get("request_id")
        requested(c, lic, request_id)
        key = object_name(u, request_id)
    args = dict(
        Bucket=BUCKET,
        Key=key,
        ContentType="application/octet-stream",
        ContentLength=size,
        ContentMD5=digest,
    )
    url = client().generate_presigned_url("put_object", Params=args, ExpiresIn=900)
    return dict(
        upload=url,
        receipt=ticket("backup", lic=lic, key=key, size=size, md5=digest, rid=request_id),
    )


def finish():
    receipt = unpack("backup", body().get("receipt"), 900)
    with transaction() as c:
        u = auth(c)
        require(receipt["lic"] == u["licence_uid"], "DEVICE_MISMATCH", 403)
        requested(c, receipt["lic"], receipt.get("rid"))
    stat = client().head_object(Bucket=BUCKET, Key=receipt["key"])
    expected = base64.b64decode(receipt["md5"]).hex()
    require(
        stat["ContentLength"] == receipt["size"]
        and stat["ETag"].strip('"') == expected,
        "INVALID_BACKUP",
        409,
    )
    with transaction() as c:
        u = auth(c)
        require(receipt["lic"] == u["licence_uid"], "DEVICE_MISMATCH", 403)
        meta = requested(c, receipt["lic"], receipt.get("rid"))
        meta.pop("recovery_request")
        meta.update(backup=receipt, completed=int(time.time()))
        c.execute(
            f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1",
            (json.dumps(meta), receipt["lic"]),
        )
    return dict(saved=True)


def register(app, prefix):
    app.add_url_rule(
        prefix + "/backup/upload", "backup_upload", prepare, methods=["POST"]
    )
    app.add_url_rule(
        prefix + "/backup/complete", "backup_complete", finish, methods=["POST"]
    )
