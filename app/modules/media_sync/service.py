"""Cloudflare R2 presigned original-image sync and curated catalog search.

R2 object layout (original files ONLY — devices crop & cache thumbnails locally):
  tenants/{tenant_code}-{branch_code}/media/{entity_kind}/DEV-{device_id}/{clean_name}_{short8}.{ext}
  tenants/{tenant_code}-{branch_code}/media/manifest.json
  catalog/products/{...}.{ext}
  catalog/categories/{...}.{ext}
"""
from __future__ import annotations

import json
import re
import time

from botocore.exceptions import ClientError

from app.core.errors import ApiError
from app.integrations.r2 import bucket_name, get_r2_client, mutable_object_key

UPLOAD_TTL_SECONDS = 300
DOWNLOAD_TTL_SECONDS = 300
CATALOG_TTL_SECONDS = 600
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB original limit

ALLOWED_ENTITY_KINDS = frozenset({
    "product",
    "category",
    "customer",
    "supplier",
    "staff",
    "employee",
    "branch",
    "asset",
    "expense",
})

ALLOWED_EXTENSIONS = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "bmp": "image/bmp",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CODE_CLEAN_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _session_field(session, key: str):
    if isinstance(session, dict):
        return session.get(key)
    return getattr(session, key, None)


def _safe_code(value, fallback: str) -> str:
    raw = str(value or "").strip()
    cleaned = _CODE_CLEAN_RE.sub("-", raw).strip("-_")
    return cleaned[:40] if cleaned else fallback


def _safe_name_slug(entity_name: str, fallback: str) -> str:
    raw = str(entity_name or "").strip().lower()
    tokens = _TOKEN_RE.findall(raw)
    slug = "_".join(tokens)[:48].strip("_")
    return slug if slug else fallback


def _legacy_scope_prefix(session) -> str:
    tenant_id = str(_session_field(session, "tenant_id") or "").strip()
    branch_id = str(_session_field(session, "branch_id") or "").strip()
    if not tenant_id.isdigit() or not branch_id.isdigit():
        raise ApiError(403, "INVALID_SCOPE", "Valid tenant and branch session required")
    return mutable_object_key(f"tenants/{int(tenant_id)}/branches/{int(branch_id)}/media")


def _scope_prefix(session) -> str:
    tenant_id = str(_session_field(session, "tenant_id") or "").strip()
    branch_id = str(_session_field(session, "branch_id") or "").strip()
    if not tenant_id.isdigit() or not branch_id.isdigit():
        raise ApiError(403, "INVALID_SCOPE", "Valid tenant and branch session required")
    tenant_code = _safe_code(_session_field(session, "tenant_code"), str(int(tenant_id)))
    branch_code = _safe_code(_session_field(session, "branch_code"), str(int(branch_id)))
    return mutable_object_key(f"tenants/{tenant_code}-{branch_code}/media")


def _device_folder(session) -> str:
    raw = _session_field(session, "device_id") or _session_field(session, "device_uid") or ""
    clean = _safe_code(raw, "0")
    if clean.upper().startswith("DEV-"):
        return clean.upper()
    return f"DEV-{clean}"


def _allowed_scope_prefixes(session) -> tuple[str, str]:
    return (_scope_prefix(session), _legacy_scope_prefix(session))


def _uid_hex(entity_uid: str) -> str:
    clean = entity_uid.strip()
    raw = clean.encode("utf-8")
    if not clean or len(raw) > 512:
        raise ApiError(400, "INVALID_ENTITY_UID", "entity_uid must be 1..512 UTF-8 bytes")
    return raw.hex()


def _validate_kind(kind: str) -> str:
    clean = str(kind or "").strip().lower()
    if clean not in ALLOWED_ENTITY_KINDS:
        raise ApiError(400, "INVALID_ENTITY_KIND", "Unsupported entity_kind")
    return clean


def _validate_extension(ext: str) -> tuple[str, str]:
    clean = str(ext or "").strip().lower().lstrip(".")
    if clean not in ALLOWED_EXTENSIONS:
        raise ApiError(400, "INVALID_EXTENSION", "Unsupported image extension")
    return clean, ALLOWED_EXTENSIONS[clean]


def _manifest_key(session) -> str:
    return f"{_scope_prefix(session)}/manifest.json"


def _legacy_manifest_key(session) -> str:
    return f"{_legacy_scope_prefix(session)}/manifest.json"


def _read_manifest(client, bucket: str, key: str) -> dict:
    try:
        resp = client.get_object(Bucket=bucket, Key=key)
        raw = resp["Body"].read()
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
        return {"schema": 1, "entries": {}}
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("NoSuchKey", "NotFound", "404"):
            return {"schema": 1, "entries": {}}
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Media R2 storage is unavailable") from None
    except Exception:
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Media R2 storage is unavailable") from None


def _require_media_write_access(session, entity_kind: str) -> None:
    """Ensure the caller has active branch write authority for media mutations."""
    raw_role = _session_field(session, "role_code")
    if raw_role is None and _session_field(session, "user_id") is None:
        return
    role = str(raw_role or "").strip().lower()
    if role in ("owner", "manager"):
        return
    # Non-supervisors may upload only for operational modules they are granted.
    kind_prefixes = {
        "product": ("inventory.",),
        "category": ("inventory.",),
        "customer": ("customers.", "customer."),
        "supplier": ("suppliers.", "supplier."),
        "expense": ("expenses.", "expense."),
        "asset": ("assets.", "asset."),
        "staff": ("employees.", "employee."),
        "employee": ("employees.", "employee."),
        "branch": ("admin.", "branches."),
    }
    prefixes = kind_prefixes.get(entity_kind, ("admin.",))
    try:
        from app.core.business_access import load_business_policy
        from app.core.database import get_engine
        with get_engine().connect() as db:
            _, _, decisions = load_business_policy(db, session)
        if any(d.allowed and any(k.startswith(p) for p in prefixes) for k, d in decisions.items()):
            return
    except ApiError:
        raise
    except Exception:
        pass
    raise ApiError(403, "MEDIA_WRITE_DENIED", f"Not authorized to modify {entity_kind} media")


def _read_manifest_with_etag(client, bucket: str, key: str) -> tuple[dict, str | None]:
    try:
        resp = client.get_object(Bucket=bucket, Key=key)
        raw = resp["Body"].read()
        data = json.loads(raw.decode("utf-8"))
        etag = resp.get("ETag")
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data, etag
        return {"schema": 1, "entries": {}}, etag
    except ClientError as err:
        code = str(err.response.get("Error", {}).get("Code", ""))
        if code in ("NoSuchKey", "NotFound", "404"):
            return {"schema": 1, "entries": {}}, None
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Unable to read media manifest") from None
    except Exception:
        return {"schema": 1, "entries": {}}, None


def create_upload_url(session, payload: dict) -> dict:
    entity_kind = _validate_kind(payload.get("entity_kind", ""))
    _require_media_write_access(session, entity_kind)
    entity_uid = str(payload.get("entity_uid") or "").strip()
    _uid_hex(entity_uid)
    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not _SHA256_RE.fullmatch(sha256):
        raise ApiError(400, "INVALID_SHA256", "sha256 must be 64 lowercase hex characters")

    ext, content_type = _validate_extension(payload.get("extension", ""))
    size_bytes = payload.get("size_bytes")
    if type(size_bytes) is not int or size_bytes <= 0 or size_bytes > MAX_IMAGE_BYTES:
        raise ApiError(400, "INVALID_SIZE", "size_bytes must be between 1 byte and 20 MB")

    entity_name = str(payload.get("entity_name") or "").strip()
    name_slug = _safe_name_slug(entity_name, entity_kind)
    short_hash = sha256[:8]

    prefix = _scope_prefix(session)
    device_seg = _device_folder(session)
    object_key = f"{prefix}/{entity_kind}/{device_seg}/{name_slug}_{short_hash}.{ext}"

    try:
        client, bucket = get_r2_client(), bucket_name()
        already_exists = False
        try:
            head = client.head_object(Bucket=bucket, Key=object_key)
            if int(head.get("ContentLength") or 0) == size_bytes:
                already_exists = True
        except ClientError as err:
            code = str(err.response.get("Error", {}).get("Code", ""))
            if code not in ("NoSuchKey", "NotFound", "404"):
                raise

        upload_url = None
        if not already_exists:
            upload_url = client.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": bucket,
                    "Key": object_key,
                    "ContentType": content_type,
                },
                ExpiresIn=UPLOAD_TTL_SECONDS,
            )
    except ApiError:
        raise
    except Exception:
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Media R2 storage is unavailable") from None

    return {
        "already_exists": already_exists,
        "object_key": object_key,
        "upload_url": upload_url,
        "content_type": content_type,
        "expires_in_seconds": UPLOAD_TTL_SECONDS,
    }


def upsert_manifest(session, payload: dict) -> dict:
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list) or len(raw_entries) > 200:
        raise ApiError(400, "INVALID_ENTRIES", "entries must be a list of up to 200 items")

    primary_prefix, legacy_prefix = _allowed_scope_prefixes(session)
    m_key = _manifest_key(session)
    client, bucket = get_r2_client(), bucket_name()
    now_ms = int(time.time() * 1000)

    # Validate & authorize entries once before the optimistic concurrency retry loop.
    validated = []
    checked_kinds = set()
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        entity_kind = _validate_kind(item.get("entity_kind", ""))
        if entity_kind not in checked_kinds:
            _require_media_write_access(session, entity_kind)
            checked_kinds.add(entity_kind)
        entity_uid = str(item.get("entity_uid") or "").strip()
        _uid_hex(entity_uid)
        entity_name = str(item.get("entity_name") or "").strip()[:120]
        updated_at_ms = item.get("updated_at_ms")
        if type(updated_at_ms) is not int or updated_at_ms <= 0:
            updated_at_ms = now_ms

        active_sha256 = str(item.get("active_sha256") or "").strip().lower()
        object_key = str(item.get("object_key") or "").strip()
        extension = str(item.get("extension") or "").strip().lower().lstrip(".")
        device_uid = str(
            item.get("device_uid")
            or _session_field(session, "device_uid")
            or _session_field(session, "device_id")
            or ""
        ).strip()[:80]

        if active_sha256:
            if not _SHA256_RE.fullmatch(active_sha256):
                raise ApiError(400, "INVALID_SHA256", "active_sha256 must be 64 hex characters")
            extension, _ = _validate_extension(extension)
            in_scope = (
                object_key.startswith(f"{primary_prefix}/")
                or object_key.startswith(f"{legacy_prefix}/")
            )
            if not in_scope or ".." in object_key:
                raise ApiError(403, "INVALID_OBJECT_KEY", "object_key outside tenant branch media scope")
        else:
            object_key = ""
            extension = ""
        validated.append({
            "composite_key": f"{entity_kind}::{entity_uid}",
            "entry": {
                "entity_kind": entity_kind,
                "entity_uid": entity_uid,
                "entity_name": entity_name,
                "active_sha256": active_sha256,
                "extension": extension,
                "object_key": object_key,
                "updated_at_ms": updated_at_ms,
                "device_uid": device_uid,
                "server_updated_at_ms": now_ms,
            },
        })

    # Optimistic concurrency retry loop with R2 ETag (IfMatch / IfNoneMatch) so
    # concurrent uploads from two devices merge cleanly without clobbering each other.
    accepted = 0
    total_entries = 0
    for attempt in range(3):
        manifest, etag = _read_manifest_with_etag(client, bucket, m_key)
        entries = manifest.setdefault("entries", {})
        accepted = 0
        for v in validated:
            ck = v["composite_key"]
            rec = v["entry"]
            existing = entries.get(ck)
            existing_ts = int(existing.get("updated_at_ms") or 0) if isinstance(existing, dict) else 0
            if rec["updated_at_ms"] >= existing_ts:
                entries[ck] = rec
                accepted += 1
        manifest["schema"] = 1
        manifest["updated_at_ms"] = now_ms
        total_entries = len(entries)
        put_kwargs = {
            "Bucket": bucket,
            "Key": m_key,
            "Body": json.dumps(manifest, separators=(",", ":")).encode("utf-8"),
            "ContentType": "application/json",
        }
        if etag:
            put_kwargs["IfMatch"] = etag
        try:
            client.put_object(**put_kwargs)
            break
        except ClientError as err:
            code = str(err.response.get("Error", {}).get("Code", ""))
            if code in ("PreconditionFailed", "412") and attempt < 2:
                continue
            # Some mock/legacy S3 clients reject IfMatch parameter; fallback once on NotImplemented
            if code in ("NotImplemented", "InvalidArgument") and "IfMatch" in put_kwargs:
                put_kwargs.pop("IfMatch", None)
                client.put_object(**put_kwargs)
                break
            raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Unable to write media manifest") from None
        except TypeError:
            # Mock clients in unit tests without IfMatch kwarg
            put_kwargs.pop("IfMatch", None)
            client.put_object(**put_kwargs)
            break
        except Exception:
            raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Unable to write media manifest") from None

    return {
        "accepted": accepted,
        "total_entries": total_entries,
        "server_time_ms": now_ms,
    }


def get_manifest(session, since_ms: int = 0) -> dict:
    m_key = _manifest_key(session)
    legacy_key = _legacy_manifest_key(session)
    client, bucket = get_r2_client(), bucket_name()
    merged = {}
    if legacy_key != m_key:
        legacy_entries = (_read_manifest(client, bucket, legacy_key).get("entries") or {})
        for k, v in legacy_entries.items():
            if isinstance(v, dict):
                merged[k] = v
    primary_entries = (_read_manifest(client, bucket, m_key).get("entries") or {})
    for k, v in primary_entries.items():
        if not isinstance(v, dict):
            continue
        prev = merged.get(k)
        prev_ts = int(prev.get("updated_at_ms") or 0) if isinstance(prev, dict) else 0
        if int(v.get("updated_at_ms") or 0) >= prev_ts:
            merged[k] = v

    out = []
    for entry in merged.values():
        ts = int(entry.get("updated_at_ms") or 0)
        srv_ts = int(entry.get("server_updated_at_ms") or ts)
        if since_ms > 0 and max(ts, srv_ts) <= since_ms:
            continue
        out.append(entry)
    return {
        "entries": out,
        "server_time_ms": int(time.time() * 1000),
    }


def create_download_url(session, payload: dict) -> dict:
    object_key = str(payload.get("object_key") or "").strip()
    primary_prefix, legacy_prefix = _allowed_scope_prefixes(session)
    allowed = (
        object_key.startswith(f"{primary_prefix}/")
        or object_key.startswith(f"{legacy_prefix}/")
        or object_key.startswith("catalog/products/")
        or object_key.startswith("catalog/categories/")
    )
    if not allowed or ".." in object_key or object_key.endswith("/"):
        raise ApiError(403, "INVALID_OBJECT_KEY", "object_key is not permitted for this session")

    try:
        client, bucket = get_r2_client(), bucket_name()
        head = client.head_object(Bucket=bucket, Key=object_key)
        size_bytes = int(head.get("ContentLength") or 0)
        download_url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": object_key},
            ExpiresIn=DOWNLOAD_TTL_SECONDS,
        )
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("NoSuchKey", "NotFound", "404"):
            # Missing on server is non-fatal: local devices retain their own copies.
            return {
                "available": False,
                "object_key": object_key,
                "download_url": None,
                "size_bytes": 0,
            }
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Media R2 storage is unavailable") from None
    except Exception:
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Media R2 storage is unavailable") from None

    return {
        "available": True,
        "object_key": object_key,
        "download_url": download_url,
        "size_bytes": size_bytes,
        "expires_in_seconds": DOWNLOAD_TTL_SECONDS,
    }


def _human_title(object_key: str) -> str:
    base = object_key.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0]
    cleaned = re.sub(r"[_\-\s]+", " ", stem).strip()
    return cleaned.title() if cleaned else base


def search_catalog(kind: str, query: str, limit: int = 24) -> dict:
    clean_kind = str(kind or "product").strip().lower()
    if clean_kind in ("category", "categories"):
        prefixes = ["catalog/categories/"]
    elif clean_kind == "all":
        prefixes = ["catalog/products/", "catalog/categories/"]
    else:
        prefixes = ["catalog/products/"]

    limit = max(1, min(int(limit), 60))
    q_clean = str(query or "").strip().lower()
    q_tokens = _TOKEN_RE.findall(q_clean)

    try:
        client, bucket = get_r2_client(), bucket_name()
        candidates = []
        for pref in prefixes:
            continuation = None
            scanned = 0
            while scanned < 2000:
                kwargs = {"Bucket": bucket, "Prefix": pref, "MaxKeys": 500}
                if continuation:
                    kwargs["ContinuationToken"] = continuation
                resp = client.list_objects_v2(**kwargs)
                for obj in resp.get("Contents") or []:
                    key = str(obj.get("Key") or "")
                    if not key or key.endswith("/"):
                        continue
                    ext = key.rsplit(".", 1)[-1].lower() if "." in key else ""
                    if ext not in ALLOWED_EXTENSIONS:
                        continue
                    rel = key[len(pref):].lower()
                    rel_stem = rel.rsplit(".", 1)[0]
                    rel_tokens = set(_TOKEN_RE.findall(rel_stem))

                    if not q_tokens:
                        score = 10
                    else:
                        matched = sum(1 for t in q_tokens if any(t in rt for rt in rel_tokens))
                        if matched == 0:
                            continue
                        exact_phrase = 100 if q_clean.replace(" ", "") in rel_stem.replace("_", "").replace("-", "").replace(" ", "") else 0
                        all_match = 50 if matched == len(q_tokens) else 0
                        score = exact_phrase + all_match + matched * 15 - len(rel_tokens)

                    candidates.append({
                        "object_key": key,
                        "title": _human_title(key),
                        "extension": ext,
                        "size_bytes": int(obj.get("Size") or 0),
                        "score": score,
                    })
                    scanned += 1
                if not resp.get("IsTruncated"):
                    break
                continuation = resp.get("NextContinuationToken")

        candidates.sort(key=lambda c: (-c["score"], c["title"]))
        selected = candidates[:limit]
        items = []
        for entry in selected:
            url = client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": entry["object_key"]},
                ExpiresIn=CATALOG_TTL_SECONDS,
            )
            items.append({
                "object_key": entry["object_key"],
                "title": entry["title"],
                "extension": entry["extension"],
                "size_bytes": entry["size_bytes"],
                "download_url": url,
            })
    except Exception:
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Catalog R2 storage is unavailable") from None

    return {
        "kind": clean_kind,
        "query": q_clean,
        "items": items,
        "expires_in_seconds": CATALOG_TTL_SECONDS,
    }
