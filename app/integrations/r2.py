"""Lazy server-only Cloudflare R2 client and approved object-key policy."""
from __future__ import annotations

import os
from functools import lru_cache
from uuid import UUID

import boto3
from botocore.config import Config

from app.core.config import is_local_dev, required


@lru_cache(maxsize=1)
def get_r2_client():
    return boto3.client(
        "s3",
        endpoint_url=required("R2_ENDPOINT_URL"),
        aws_access_key_id=required("R2_ACCESS_KEY_ID"),
        aws_secret_access_key=required("R2_SECRET_ACCESS_KEY"),
        region_name=os.getenv("R2_REGION", "auto"),
        config=Config(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def bucket_name() -> str:
    return required("R2_BUCKET")


def check_r2() -> bool:
    """Read-only S3 ListObjects probe, not a proof that uploads work."""
    get_r2_client().list_objects_v2(Bucket=bucket_name(), MaxKeys=1)
    return True


def mutable_object_key(key: str) -> str:
    """Keep LOCAL DEV writes in the shared DEV bucket away from hosted IDs.

    Shared catalog/release reads intentionally keep their existing keys.
    Only server-generated mutable keys should pass through this helper.
    """
    return f"local-dev/{key}" if is_local_dev() else key


def _positive_id(value) -> str:
    if isinstance(value, bool):
        raise ValueError("Identifier must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Identifier must be a positive integer") from exc
    if number <= 0:
        raise ValueError("Identifier must be a positive integer")
    return str(number)


def _uuid(value) -> str:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Identifier must be a UUID") from exc


def product_key(product_id, image_uuid) -> str:
    return mutable_object_key(f"catalog/products/{_positive_id(product_id)}/{_uuid(image_uuid)}.webp")


def category_key(category_id, image_uuid) -> str:
    return mutable_object_key(f"catalog/categories/{_positive_id(category_id)}/{_uuid(image_uuid)}.webp")


def branding_key(tenant_id, branch_id, kind: str, image_uuid) -> str:
    if kind not in ("logo", "banners"):
        raise ValueError("Branding kind must be logo or banners")
    return mutable_object_key(
        f"tenants/{_positive_id(tenant_id)}/branches/{_positive_id(branch_id)}"
        f"/branding/{kind}/{_uuid(image_uuid)}.webp"
    )


def temporary_key(upload_id, image_uuid) -> str:
    return mutable_object_key(f"tmp/uploads/{_uuid(upload_id)}/{_uuid(image_uuid)}.webp")
