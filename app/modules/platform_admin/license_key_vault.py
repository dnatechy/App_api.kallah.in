"""Server-side recovery of approved license activation keys, never raw database text.

Each key is encrypted with an independent, externally managed AES-256-GCM key.
The original activation digest remains authoritative for POS activation.
"""
import hashlib
import secrets
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.core.config import required


def _kek():
    try:
        key = bytes.fromhex(required('KALLAH_LICENSE_KEY_KEK_HEX'))
    except (TypeError, ValueError) as exc:
        raise RuntimeError('License key vault configuration invalid') from exc
    if len(key) != 32:
        raise RuntimeError('License key vault configuration invalid')
    return key


def _aad(license_id, tenant_id, branch_id):
    return f'kallah-license-key-v1:{license_id}:{tenant_id}:{branch_id}'.encode('ascii')


def wrap_license_key(key, license_id, tenant_id, branch_id):
    # Accept new 12-char LC-XXXX-XXXX format and legacy 19-char XXXX-XXXX-XXXX-XXXX format.
    if not isinstance(key, str) or len(key) not in (12, 19):
        raise ValueError('Invalid activation key format')
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_kek()).encrypt(
        nonce, key.encode('ascii'), _aad(license_id, tenant_id, branch_id))


def unwrap_license_key(wrapped, digest, license_id, tenant_id, branch_id):
    blob = bytes(wrapped)
    # 40 bytes = 12 nonce + 12 plaintext (LC-XXXX-XXXX) + 16 GCM tag
    # 47 bytes = 12 nonce + 19 plaintext (legacy key)   + 16 GCM tag
    if len(blob) not in (40, 47):
        raise RuntimeError('Invalid encrypted license key length')
    raw = AESGCM(_kek()).decrypt(
        blob[:12], blob[12:], _aad(license_id, tenant_id, branch_id))
    if hashlib.sha256(raw).digest() != bytes(digest):
        raise RuntimeError('License activation digest mismatch')
    return raw.decode('ascii')
