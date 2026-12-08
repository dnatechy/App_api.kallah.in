"""Cloudflare R2 presigned original-image sync and curated catalog search.

R2 object layout (original media files ONLY — devices crop & cache thumbnails locally):
  tenants/{tenant_code}-{branch_code}/media/{entity_kind}/DEV-{device_id}/{clean_name}_{short8}.{ext}
  tenants/{tenant_code}-{branch_code}/media/manifest.json
  catalog/products/{...}.{ext}
  catalog/categories/{...}.{ext}
"""
from __future__ import annotations

import hashlib
import json
import struct
import re
import time

from botocore.exceptions import ClientError

from app.core.errors import ApiError
from app.integrations.r2 import bucket_name, get_r2_client, mutable_object_key

UPLOAD_TTL_SECONDS = 300
DOWNLOAD_TTL_SECONDS = 300
CATALOG_TTL_SECONDS = 600
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB original limit
MAX_FONT_BYTES = 5 * 1024 * 1024
FONT_EXTENSIONS = {"ttf": "font/ttf", "otf": "font/otf"}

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
    "receipt_font",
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


def _validate_extension(ext: str, entity_kind: str = "") -> tuple[str, str]:
    clean = str(ext or "").strip().lower().lstrip(".")
    allowed = FONT_EXTENSIONS if entity_kind == "receipt_font" else ALLOWED_EXTENSIONS
    if clean not in allowed:
        raise ApiError(400, "INVALID_EXTENSION", "Unsupported font extension" if entity_kind == "receipt_font" else "Unsupported image extension")
    return clean, allowed[clean]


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
    if entity_kind == "receipt_font":
        if str(raw_role or "").strip().lower() not in ("owner", "manager"):
            raise ApiError(403, "MEDIA_WRITE_DENIED", "Only an owner or manager may upload receipt fonts")
        return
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


def _validate_font_bytes(data: bytes, extension: str) -> None:
    """Check bounded Unicode SFNT tables before publishing a branch font."""
    def invalid():
        raise ApiError(400, "INVALID_FONT", "A valid Unicode regional TTF/OTF font is required")

    if len(data) < 12 or len(data) > MAX_FONT_BYTES:
        invalid()
    expected = b"OTTO" if extension == "otf" else b"\x00\x01\x00\x00"
    if data[:4] != expected:
        invalid()
    count = struct.unpack_from(">H", data, 4)[0]
    if not 1 <= count <= 128 or 12 + count * 16 > len(data):
        invalid()
    tables = {}
    for index in range(count):
        tag, _, offset, length = struct.unpack_from(">4sIII", data, 12 + index * 16)
        if offset + length > len(data) or tag in tables:
            invalid()
        tables[tag] = (offset, length)
    if not {b"head", b"name", b"maxp", b"cmap"}.issubset(tables) or not {b"glyf", b"CFF ", b"CFF2"}.intersection(tables):
        invalid()
    cmap, size = tables[b"cmap"]
    if size < 4:
        invalid()
    records = struct.unpack_from(">H", data, cmap + 2)[0]
    if 4 + records * 8 > size:
        invalid()
    subtables = []
    for index in range(records):
        platform, encoding, offset = struct.unpack_from(">HHI", data, cmap + 4 + index * 8)
        if platform != 0 and not (platform == 3 and encoding in (1, 10)):
            continue
        if offset + 2 > size:
            invalid()
        subtables.append(cmap + offset)

    def has_glyph(code):
        for base in subtables:
            fmt = struct.unpack_from(">H", data, base)[0]
            if fmt == 4:
                if base + 16 > cmap + size:
                    invalid()
                end = base + struct.unpack_from(">H", data, base + 2)[0]
                segments = struct.unpack_from(">H", data, base + 6)[0] // 2
                if segments == 0 or end > cmap + size or base + 16 + segments * 8 > end:
                    invalid()
                starts = base + 16 + segments * 2
                deltas, ranges = starts + segments * 2, starts + segments * 4
                for index in range(segments):
                    first = struct.unpack_from(">H", data, starts + index * 2)[0]
                    last = struct.unpack_from(">H", data, base + 14 + index * 2)[0]
                    if not first <= code <= last:
                        continue
                    delta = struct.unpack_from(">h", data, deltas + index * 2)[0]
                    distance = struct.unpack_from(">H", data, ranges + index * 2)[0]
                    if distance == 0:
                        if (code + delta) & 0xffff:
                            return True
                    else:
                        address = ranges + index * 2 + distance + (code - first) * 2
                        if address + 2 > end:
                            invalid()
                        glyph = struct.unpack_from(">H", data, address)[0]
                        if glyph and (glyph + delta) & 0xffff:
                            return True
            elif fmt == 12:
                if base + 16 > cmap + size:
                    invalid()
                end = base + struct.unpack_from(">I", data, base + 4)[0]
                groups = struct.unpack_from(">I", data, base + 12)[0]
                if end > cmap + size or base + 16 + groups * 12 > end:
                    invalid()
                for index in range(groups):
                    first, last, glyph = struct.unpack_from(">III", data, base + 16 + index * 12)
                    if first <= code <= last and glyph + code - first:
                        return True
        return False

    if not any(all(has_glyph(code) for code in script) for script in (
            (0x0b85, 0x0ba4, 0x0bbf, 0x0bcd), (0x0924, 0x093f, 0x094d),
            (0x0d24, 0x0d3f, 0x0d4d), (0x0c24, 0x0c3f, 0x0c4d),
            (0x0ca4, 0x0cbf, 0x0ccd), (0x09a4, 0x09bf, 0x09cd))):
        invalid()


def _validate_receipt_font_object(client, bucket, key, extension, expected_sha):
    try:
        head = client.head_object(Bucket=bucket, Key=key)
        length = int(head.get("ContentLength") or 0)
        if not 12 <= length <= MAX_FONT_BYTES:
            raise ApiError(400, "INVALID_FONT", "Receipt font exceeds the permitted size")
        data = client.get_object(Bucket=bucket, Key=key)["Body"].read(MAX_FONT_BYTES + 1)
        if len(data) != length or hashlib.sha256(data).hexdigest() != expected_sha:
            raise ApiError(400, "INVALID_FONT", "Receipt font hash or size mismatch")
        _validate_font_bytes(data, extension)
    except ApiError:
        raise
    except Exception:
        raise ApiError(503, "MEDIA_STORAGE_UNAVAILABLE", "Uploaded receipt font is not available yet") from None


def create_upload_url(session, payload: dict) -> dict:
    entity_kind = _validate_kind(payload.get("entity_kind", ""))
    _require_media_write_access(session, entity_kind)
    entity_uid = str(payload.get("entity_uid") or "").strip()
    _uid_hex(entity_uid)
    sha256 = str(payload.get("sha256") or "").strip().lower()
    if not _SHA256_RE.fullmatch(sha256):
        raise ApiError(400, "INVALID_SHA256", "sha256 must be 64 lowercase hex characters")

    ext, content_type = _validate_extension(payload.get("extension", ""), entity_kind)
    size_bytes = payload.get("size_bytes")
    limit = MAX_FONT_BYTES if entity_kind == "receipt_font" else MAX_IMAGE_BYTES
    if type(size_bytes) is not int or size_bytes <= 0 or size_bytes > limit:
        raise ApiError(400, "INVALID_SIZE", "Font must be between 1 byte and 5 MB" if entity_kind == "receipt_font" else "size_bytes must be between 1 byte and 20 MB")

    entity_name = str(payload.get("entity_name") or "").strip()
    name_slug = _safe_name_slug(entity_name, entity_kind)
    short_hash = sha256 if entity_kind == "receipt_font" else sha256[:8]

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
            extension, _ = _validate_extension(extension, entity_kind)
            in_scope = (
                object_key.startswith(f"{primary_prefix}/")
                or object_key.startswith(f"{legacy_prefix}/")
            )
            if not in_scope or ".." in object_key:
                raise ApiError(403, "INVALID_OBJECT_KEY", "object_key outside tenant branch media scope")
            if entity_kind == "receipt_font":
                if not object_key.startswith(f"{primary_prefix}/receipt_font/") or not object_key.endswith(f".{extension}"):
                    raise ApiError(403, "INVALID_OBJECT_KEY", "Receipt font outside branch font scope")
                _validate_receipt_font_object(client, bucket, object_key, extension, active_sha256)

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


def get_manifest(session, since_ms: int = 0, include_receipt_fonts: bool = False) -> dict:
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
        if entry.get("entity_kind") == "receipt_font" and not include_receipt_fonts:
            continue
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
