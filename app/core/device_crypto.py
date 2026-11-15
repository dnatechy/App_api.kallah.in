"""Backend-only per-device SQLCipher key wrapping and signed offline leases.

Never store raw SQLite/KEK private keys in MySQL, repo, logs or JSON except
the one-time TLS activation response returned to the authenticated new device.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from app.core.config import required

OFFLINE_HOURS = 24


def _hex_key(name: str) -> bytes:
    try:
        raw = bytes.fromhex(required(name))
    except ValueError as exc:
        raise RuntimeError(f"{name} must contain 64 hex characters") from exc
    if len(raw) != 32:
        raise RuntimeError(f"{name} must contain a random 32-byte key")
    return raw


def _aad(device_id: int, tenant_id: int, branch_id: int) -> bytes:
    return f"kallah-sqlite-v1:{device_id}:{tenant_id}:{branch_id}".encode()


def wrap_device_key(key: bytes, device_id: int, tenant_id: int, branch_id: int) -> bytes:
    if len(key) != 32:
        raise ValueError("SQLCipher key must contain 32 bytes")
    nonce = secrets.token_bytes(12)
    result = AESGCM(_hex_key("KALLAH_SQLITE_KEK_HEX")).encrypt(
        nonce, key, _aad(device_id, tenant_id, branch_id))
    return nonce + result


def unwrap_device_key(wrapped: bytes, device_id: int, tenant_id: int, branch_id: int) -> bytes:
    blob = bytes(wrapped)
    if len(blob) != 60:
        raise ValueError("Invalid wrapped key length")
    return AESGCM(_hex_key("KALLAH_SQLITE_KEK_HEX")).decrypt(
        blob[:12], blob[12:], _aad(device_id, tenant_id, branch_id))


def key_fingerprint(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def lease_public_key_hex() -> str:
    signer = Ed25519PrivateKey.from_private_bytes(
        _hex_key("KALLAH_LEASE_PRIVATE_KEY_HEX"))
    return signer.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()


def create_offline_lease(actor: dict) -> dict:
    now = datetime.now(timezone.utc)
    limit = actor["valid_until"]
    if limit is None:
        raise ValueError("A finite license expiry is required for offline lease")
    if limit.tzinfo is None:
        limit = limit.replace(tzinfo=timezone.utc)
    expires = min(now + timedelta(hours=OFFLINE_HOURS), limit)
    if expires <= now:
        raise ValueError("License expired")
    payload = {
        "v": 1,
        "device_id": actor["device_id"],
        "tenant_id": actor["tenant_id"],
        "branch_id": actor["branch_id"],
        "instance_id": actor["installation_instance_id"],
        "plan": actor["plan_code"],
        "issued_at": int(now.timestamp()),
        "expires_at": int(expires.timestamp()),
        "license_expires_at": int(limit.timestamp()),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    signature = Ed25519PrivateKey.from_private_bytes(
        _hex_key("KALLAH_LEASE_PRIVATE_KEY_HEX")).sign(raw)
    return {
        "offline_lease": "v1." + _b64(raw) + "." + _b64(signature),
        "offline_lease_expires_at": expires.isoformat(),
        "license_expires_at": limit.isoformat(),
    }


def sign_business_read_lease(payload: dict) -> str:
    version = payload.get('v')
    purpose = payload.get('purpose')
    prefixes = {
        (1, 'offline_business_read'): 'read1.',
        (1, 'offline_effective_policy'): 'policy1.',
        (2, 'offline_effective_policy_v2'): 'policy2.',
    }
    prefix = prefixes.get((version, purpose))
    if prefix is None:
        raise ValueError('Invalid read lease purpose or version')
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
    signature = Ed25519PrivateKey.from_private_bytes(
        _hex_key('KALLAH_LEASE_PRIVATE_KEY_HEX')).sign(raw)
    return prefix + _b64(raw) + '.' + _b64(signature)
