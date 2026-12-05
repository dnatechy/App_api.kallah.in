"""Read private R2 release manifests and sign only scoped installer downloads.

R2 object policy:
  app-updates/{app}/{platform}/latest.json
  app-updates/{app}/{platform}/releases/{installer-filename}

The existing JSON template uses apk_key for Android. It may be either an
installer filename or its complete R2 key. Future platforms may instead use
artifact_key (or installer_key for Windows). No R2 credential reaches callers.
"""
from __future__ import annotations

import json
import re

from botocore.exceptions import ClientError

from app.core.errors import ApiError
from app.integrations.r2 import bucket_name, get_r2_client

MAX_MANIFEST_BYTES = 16 * 1024
DOWNLOAD_TTL_SECONDS = 600
_APP_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][A-Za-z0-9.-]+)?\Z")
_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,180}\Z")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
_EXTENSIONS = {"android": (".apk",), "windows": (".exe", ".msi", ".msix", ".zip")}


def _fail_manifest() -> ApiError:
    return ApiError(503, "UPDATE_MANIFEST_INVALID", "App update metadata is unavailable")


def _r2_missing(error: ClientError) -> bool:
    return str(error.response.get("Error", {}).get("Code", "")) in (
        "NoSuchKey", "NotFound", "404"
    )


def _read_manifest(client, bucket: str, key: str) -> dict:
    try:
        result = client.get_object(Bucket=bucket, Key=key)
        body = result["Body"]
        try:
            raw = body.read(MAX_MANIFEST_BYTES + 1)
        finally:
            body.close()
    except ClientError as error:
        if _r2_missing(error):
            raise ApiError(404, "UPDATE_MANIFEST_NOT_FOUND", "No release metadata for this app") from None
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable") from None
    except Exception:
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable") from None
    if not isinstance(raw, bytes) or len(raw) > MAX_MANIFEST_BYTES:
        raise _fail_manifest()
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise _fail_manifest() from None
    if not isinstance(manifest, dict):
        raise _fail_manifest()
    return manifest


def _safe_release_key(app: str, platform: str, value: str) -> tuple[str, str]:
    prefix = f"app-updates/{app}/{platform}/releases/"
    # Full paths cannot escape this app/platform; filenames are also accepted.
    filename = value[len(prefix):] if value.startswith(prefix) else value
    if (not _FILENAME.fullmatch(filename) or ".." in filename
            or not filename.lower().endswith(_EXTENSIONS[platform])):
        raise _fail_manifest()
    return prefix + filename, filename


def _manifest_installer(manifest: dict, platform: str):
    key = "apk_key" if platform == "android" else "installer_key"
    canonical = manifest.get("artifact_key")
    legacy = manifest.get(key)
    if canonical is not None and legacy is not None and canonical != legacy:
        raise _fail_manifest()
    return canonical if canonical is not None else legacy


def latest_release(app: str, platform: str, *, environment: str | None = None) -> dict:
    """Read release metadata from this server's configured R2 bucket."""
    if not isinstance(app, str) or len(app) > 64 or not _APP_NAME.fullmatch(app):
        raise ApiError(400, "INVALID_APP", "Invalid application identifier")
    if platform not in _EXTENSIONS:
        raise ApiError(400, "INVALID_PLATFORM", "Unsupported update platform")

    try:
        client, bucket = get_r2_client(), bucket_name()
    except Exception:
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable") from None

    expected_bucket = "kallah" if environment == "prd" else f"kallah-{environment}"
    if environment and bucket != expected_bucket:
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable")
    manifest = _read_manifest(client, bucket, f"app-updates/{app}/{platform}/latest.json")
    release_environment = manifest.get("environment", "prd")
    if environment and release_environment != environment:
        raise _fail_manifest()
    if not {"version", "version_code", "sha256", "force_update", "release_notes"}.issubset(manifest):
        raise _fail_manifest()
    installer = _manifest_installer(manifest, platform)
    if (manifest["version"] is None and manifest["version_code"] is None
            and manifest["sha256"] is None and installer is None):
        # Default latest.json templates are intentionally unpublished.
        if manifest["force_update"] is not False or manifest["release_notes"] != "":
            raise _fail_manifest()
        return {"app": app, "platform": platform, "release_available": False,
                "version": None, "version_code": None, "force_update": False,
                "release_notes": "", "sha256": None, "download_url": None}

    version = manifest["version"]
    version_code = manifest["version_code"]
    sha256 = manifest["sha256"]
    notes = manifest["release_notes"]
    forced = manifest["force_update"]
    if (not isinstance(version, str) or len(version) > 64 or not _VERSION.fullmatch(version)
            or type(version_code) is not int or not 0 < version_code <= 2_147_483_647
            or not isinstance(sha256, str) or not _SHA256.fullmatch(sha256)
            or type(forced) is not bool
            or not isinstance(notes, str) or len(notes) > 4000
            or not isinstance(installer, str)):
        raise _fail_manifest()
    key, filename = _safe_release_key(app, platform, installer)
    try:
        head = client.head_object(Bucket=bucket, Key=key)
        size = head.get("ContentLength")
        if type(size) is not int or size <= 0:
            raise _fail_manifest()
        download_url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key,
                    "ResponseContentDisposition": f'attachment; filename="{filename}"',
                    "ResponseContentType": (
                        "application/vnd.android.package-archive" if platform == "android"
                        else "application/octet-stream")},
            ExpiresIn=DOWNLOAD_TTL_SECONDS,
        )
        if not isinstance(download_url, str) or not download_url.startswith("https://"):
            raise _fail_manifest()
    except ApiError:
        raise
    except ClientError as error:
        if _r2_missing(error):
            raise ApiError(404, "UPDATE_FILE_NOT_FOUND", "The release installer is missing") from None
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable") from None
    except Exception:
        raise ApiError(503, "UPDATE_STORAGE_UNAVAILABLE", "App update storage is unavailable") from None

    return {"app": app, "platform": platform, "release_available": True,
            "version": version, "version_code": version_code,
            "force_update": forced, "release_notes": notes, "sha256": sha256.lower(),
            "file_size_bytes": size, "download_url": download_url,
            "url_expires_in_seconds": DOWNLOAD_TTL_SECONDS}
