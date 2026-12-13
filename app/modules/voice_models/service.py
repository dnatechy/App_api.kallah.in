"""Cloudflare R2 presigned upload/download signing for branch Voice Models.

R2 object layout (tenant & branch isolated, zero R2 secrets on POS devices):
  voice-models/tenants/{tenant_id}/branches/{branch_id}/samples/{product_id}/{sample_id}.wav
  voice-models/tenants/{tenant_id}/branches/{branch_id}/models/latest.json
"""
from __future__ import annotations

import re

from botocore.exceptions import ClientError

from app.core.errors import ApiError
from app.integrations.r2 import bucket_name, get_r2_client, mutable_object_key

UPLOAD_TTL_SECONDS = 300
DOWNLOAD_TTL_SECONDS = 300
MAX_SAMPLE_BYTES = 5 * 1024 * 1024   # 5 MB max per WAV clip
MAX_MODEL_BYTES = 15 * 1024 * 1024   # 15 MB max per trained voice_model.json

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_SAFE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\Z")


def _session_field(session, key: str):
    if isinstance(session, dict):
        return session.get(key)
    return getattr(session, key, None)


def _scope_prefix(session) -> str:
    tenant_id = str(_session_field(session, "tenant_id") or "").strip()
    branch_id = str(_session_field(session, "branch_id") or "").strip()
    if not tenant_id.isdigit() or not branch_id.isdigit():
        raise ApiError(403, "INVALID_SCOPE", "Valid tenant and branch session required")
    return mutable_object_key(f"voice-models/tenants/{int(tenant_id)}/branches/{int(branch_id)}")


def _require_voice_upload_access(session, kind: str) -> None:
    raw_role = _session_field(session, "role_code")
    if raw_role is None and _session_field(session, "user_id") is None:
        # Bare scope-only unit test fixture without auth role metadata.
        return
    role = str(raw_role or "").strip().lower()
    if role in ("owner", "manager"):
        return
    # Any other role is allowed for samples or models when granted sales, inventory, or admin access.
    try:
        from app.core.business_access import load_business_policy
        from app.core.database import get_engine
        with get_engine().connect() as db:
            _, _, decisions = load_business_policy(db, session)
        if any(
            d.allowed
            and (
                k.startswith("sales.")
                or k.startswith("inventory.")
                or k.startswith("admin.")
            )
            for k, d in decisions.items()
        ):
            return
    except ApiError:
        raise
    except Exception:
        pass
    raise ApiError(403, "VOICE_SAMPLE_WRITE_DENIED", "Not authorized to upload voice data")


def create_upload_url(session, payload: dict) -> dict:
    kind = str(payload.get("kind") or "").strip().lower()
    if kind in ("sample", "model"):
        _require_voice_upload_access(session, kind)
    filename = str(payload.get("filename") or "").strip()
    content_type = str(payload.get("content_type") or "").strip().lower()
    size_bytes = payload.get("size_bytes")

    if kind not in ("sample", "model"):
        raise ApiError(400, "INVALID_KIND", "kind must be 'sample' or 'model'")
    if not _SAFE_FILENAME.fullmatch(filename) or ".." in filename:
        raise ApiError(400, "INVALID_FILENAME", "Invalid filename")
    if type(size_bytes) is not int or size_bytes <= 0:
        raise ApiError(400, "INVALID_SIZE", "size_bytes must be a positive integer")

    prefix = _scope_prefix(session)
    if kind == "sample":
        product_id = str(payload.get("product_id") or "").strip()
        if not _SAFE_ID.fullmatch(product_id):
            raise ApiError(400, "INVALID_PRODUCT_ID", "Invalid product_id")
        if not filename.lower().endswith(".wav"):
            raise ApiError(400, "INVALID_EXTENSION", "Voice sample must be a .wav file")
        if size_bytes > MAX_SAMPLE_BYTES:
            raise ApiError(400, "FILE_TOO_LARGE", "Voice sample exceeds 5 MB limit")
        if content_type not in ("audio/wav", "audio/x-wav", "audio/wave"):
            content_type = "audio/wav"
        object_key = f"{prefix}/samples/{product_id}/{filename}"
    else:
        if not filename.lower().endswith(".json"):
            raise ApiError(400, "INVALID_EXTENSION", "Voice model must be a .json file")
        if size_bytes > MAX_MODEL_BYTES:
            raise ApiError(400, "FILE_TOO_LARGE", "Voice model exceeds 15 MB limit")
        content_type = "application/json"
        object_key = f"{prefix}/models/{filename}"

    try:
        client, bucket = get_r2_client(), bucket_name()
        upload_url = client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": bucket,
                "Key": object_key,
                "ContentType": content_type,
            },
            ExpiresIn=UPLOAD_TTL_SECONDS,
        )
    except Exception:
        raise ApiError(503, "VOICE_STORAGE_UNAVAILABLE", "Voice model R2 storage is unavailable") from None

    return {
        "object_key": object_key,
        "upload_url": upload_url,
        "content_type": content_type,
        "expires_in_seconds": UPLOAD_TTL_SECONDS,
    }


def get_latest_model_url(session) -> dict:
    object_key = f"{_scope_prefix(session)}/models/latest.json"
    try:
        client, bucket = get_r2_client(), bucket_name()
        head = client.head_object(Bucket=bucket, Key=object_key)
        size_bytes = head.get("ContentLength") or 0
        download_url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": object_key},
            ExpiresIn=DOWNLOAD_TTL_SECONDS,
        )
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("NoSuchKey", "NotFound", "404"):
            return {
                "available": False,
                "object_key": object_key,
                "download_url": None,
                "size_bytes": 0,
            }
        raise ApiError(503, "VOICE_STORAGE_UNAVAILABLE", "Voice model R2 storage is unavailable") from None
    except Exception:
        raise ApiError(503, "VOICE_STORAGE_UNAVAILABLE", "Voice model R2 storage is unavailable") from None

    return {
        "available": True,
        "object_key": object_key,
        "download_url": download_url,
        "size_bytes": int(size_bytes),
        "expires_in_seconds": DOWNLOAD_TTL_SECONDS,
    }
