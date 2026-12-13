"""Cloudflare R2 presigned upload & metadata archival for POS feedback recordings.

R2 key structure (isolated per environment bucket kallah-dev / kallah-tst / kallah):
  tenants/{tenant_code}-{branch_code}/support-feedback/{YYYY-MM}/{YYYYMMDD_HHmmss}_DEV-{device_id}_U-{user_id}_{short8}.{ext}
  tenants/{tenant_code}-{branch_code}/support-feedback/{YYYY-MM}/{YYYYMMDD_HHmmss}_DEV-{device_id}_U-{user_id}_{short8}.json
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from uuid import uuid4

from botocore.exceptions import ClientError
from sqlalchemy import inspect as sa_inspect, text

from app.core.database import get_engine
from app.core.errors import ApiError
from app.integrations.r2 import bucket_name, get_r2_client, mutable_object_key

MAX_FEEDBACK_BYTES = 25 * 1024 * 1024  # 25 MB (1 min @ 15fps H.264 + AAC is ~1-4 MB)
MAX_DURATION_MS = 65_000
ALLOWED_EXTENSIONS = {
    "mp4": "video/mp4",
    "webm": "video/webm",
    "m4a": "audio/mp4",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _slug(value: str, fallback: str) -> str:
    cleaned = SAFE_SLUG_RE.sub("-", (value or "").strip()).strip("-")
    return (cleaned or fallback)[:32]


def _resolve_scope(session: dict) -> dict:
    tenant_id = session.get("tenant_id")
    branch_id = session.get("branch_id")
    device_id = session.get("device_id")
    user_id = session.get("user_id")
    if not all(isinstance(v, int) and v > 0 for v in (tenant_id, branch_id, device_id, user_id)):
        raise ApiError(401, "INVALID_SESSION", "Active authenticated POS session required")
    tenant_code = _slug(str(session.get("tenant_code") or f"T{tenant_id}"), f"T{tenant_id}")
    branch_code = _slug(str(session.get("branch_code") or f"B{branch_id}"), f"B{branch_id}")
    return {
        "tid": int(tenant_id),
        "bid": int(branch_id),
        "did": int(device_id),
        "uid": int(user_id),
        "tenant_code": tenant_code,
        "branch_code": branch_code,
        "role_code": str(session.get("role_code") or "unknown")[:32],
    }


def create_upload_url(session: dict, payload: dict) -> dict:
    scope = _resolve_scope(session)
    ext = str(payload.get("extension") or "mp4").strip().lower().lstrip(".")
    if ext not in ALLOWED_EXTENSIONS:
        raise ApiError(400, "UNSUPPORTED_MEDIA", "Supported feedback formats: mp4, webm, m4a")
    content_type = ALLOWED_EXTENSIONS[ext]

    raw_size = payload.get("size_bytes")
    if type(raw_size) is not int or raw_size <= 0 or raw_size > MAX_FEEDBACK_BYTES:
        raise ApiError(400, "INVALID_SIZE", f"Feedback file must be between 1 byte and {MAX_FEEDBACK_BYTES} bytes")

    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not SHA256_RE.match(sha256):
        raise ApiError(400, "INVALID_SHA256", "A 64-char hex sha256 digest is required")

    duration_ms = payload.get("duration_ms")
    if duration_ms is not None and (type(duration_ms) is not int or duration_ms < 0 or duration_ms > MAX_DURATION_MS):
        raise ApiError(400, "INVALID_DURATION", "Feedback recording duration cannot exceed 60 seconds")

    now = datetime.now(timezone.utc)
    month_part = now.strftime("%Y-%m")
    ts_part = now.strftime("%Y%m%d_%H%M%S")
    report_id = f"fb-{uuid4().hex[:12]}"
    short8 = report_id[-8:]
    base_key = (
        f"tenants/{scope['tenant_code']}-{scope['branch_code']}/support-feedback/"
        f"{month_part}/{ts_part}_DEV-{scope['did']}_U-{scope['uid']}_{short8}"
    )
    object_key = mutable_object_key(f"{base_key}.{ext}")
    metadata_key = mutable_object_key(f"{base_key}.json")

    try:
        r2 = get_r2_client()
        bucket = bucket_name()
        upload_url = r2.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": bucket,
                "Key": object_key,
                "ContentType": content_type,
            },
            ExpiresIn=600,
        )
    except Exception:
        raise ApiError(503, "FEEDBACK_STORAGE_UNAVAILABLE", "R2 feedback storage is unavailable") from None

    return {
        "report_id": report_id,
        "bucket": bucket,
        "object_key": object_key,
        "metadata_key": metadata_key,
        "upload_url": upload_url,
        "content_type": content_type,
        "expires_in": 600,
    }


def complete_upload(session: dict, payload: dict) -> dict:
    scope = _resolve_scope(session)
    report_id = str(payload.get("report_id") or "").strip()[:48]
    object_key = str(payload.get("object_key") or "").strip()
    metadata_key = str(payload.get("metadata_key") or "").strip()
    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not report_id or not object_key or not metadata_key or not SHA256_RE.match(sha256):
        raise ApiError(400, "INVALID_COMPLETE_PAYLOAD", "report_id, object_key, metadata_key, and sha256 are required")

    expected_prefix = mutable_object_key(
        f"tenants/{scope['tenant_code']}-{scope['branch_code']}/support-feedback/"
    )
    if not object_key.startswith(expected_prefix) or not metadata_key.startswith(expected_prefix):
        raise ApiError(403, "FEEDBACK_SCOPE_MISMATCH", "Feedback object key is outside your branch scope")

    try:
        r2 = get_r2_client()
        bucket = bucket_name()
        head = r2.head_object(Bucket=bucket, Key=object_key)
        actual_size = int(head.get("ContentLength") or 0)
    except ClientError:
        raise ApiError(404, "FEEDBACK_OBJECT_MISSING", "Uploaded feedback file was not found in R2") from None
    except Exception:
        raise ApiError(503, "FEEDBACK_STORAGE_UNAVAILABLE", "R2 feedback storage is unavailable") from None

    if actual_size <= 0 or actual_size > MAX_FEEDBACK_BYTES:
        raise ApiError(400, "INVALID_SIZE", "Uploaded feedback file size is out of bounds")

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    record = {
        "report_id": report_id,
        "tenant_id": scope["tid"],
        "tenant_code": scope["tenant_code"],
        "branch_id": scope["bid"],
        "branch_code": scope["branch_code"],
        "device_id": scope["did"],
        "user_id": scope["uid"],
        "role_code": scope["role_code"],
        "object_key": object_key,
        "metadata_key": metadata_key,
        "size_bytes": actual_size,
        "sha256": sha256,
        "duration_ms": int(payload.get("duration_ms") or 0),
        "fps": int(payload.get("fps") or 15),
        "screen": str(payload.get("screen") or "")[:64],
        "app_version": str(payload.get("app_version") or "")[:32],
        "platform": str(payload.get("platform") or "")[:32],
        "note": str(payload.get("note") or "")[:500],
        "created_at_ms": now_ms,
    }

    try:
        r2.put_object(
            Bucket=bucket,
            Key=metadata_key,
            Body=json.dumps(record, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
        )
    except Exception:
        raise ApiError(503, "FEEDBACK_STORAGE_UNAVAILABLE", "Could not write feedback metadata to R2") from None

    # Best-effort audit index in existing ops_revision_audit (zero schema migration).
    try:
        engine = get_engine()
        with engine.begin() as db:
            if sa_inspect(db).has_table("ops_revision_audit"):
                db.execute(
                    text(
                        "INSERT INTO ops_revision_audit "
                        "(tenant_id,branch_id,record_uid,aggregate_kind,aggregate_uid,rev_no,"
                        "actor_uid,device_ref,operation_uid,event_ms,before_patch,after_patch,"
                        "record_version,modified_at_ms) "
                        "VALUES(:tid,:bid,:rec,'feedback_report',:agg,1,:actor,:device,:op,:now,NULL,:body,1,:now)"
                    ),
                    {
                        "tid": scope["tid"],
                        "bid": scope["bid"],
                        "rec": report_id,
                        "agg": report_id,
                        "actor": str(scope["uid"]),
                        "device": str(scope["did"]),
                        "op": uuid4().hex,
                        "now": now_ms,
                        "body": json.dumps(record, separators=(",", ":")),
                    },
                )
    except Exception:
        pass

    return {
        "reported": True,
        "report_id": report_id,
        "object_key": object_key,
        "metadata_key": metadata_key,
        "size_bytes": actual_size,
    }
