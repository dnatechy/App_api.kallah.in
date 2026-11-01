"""Signed P-256 challenges and purpose-bound code verifiers; no secret logging."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from uuid import UUID, uuid4
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from app.core.errors import ApiError


def fail(code='ADMIN_DENIED', status=403, message='Admin authorization denied', *, details=None):
    raise ApiError(status, code, message, details=details)


def now():
    return int(time.time())


def uid():
    return str(uuid4())


def uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        fail('INVALID_INPUT', 400, 'A valid UUID is required')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def token():
    return secrets.token_urlsafe(32)


def mac(secret, purpose, binding, code):
    return hmac.new(secret, (purpose + ':' + binding + ':' + code).encode(), hashlib.sha256).hexdigest()


def code_verifier(secret, purpose, binding, digits):
    code = str(secrets.randbelow(10 ** digits)).zfill(digits)
    return code, mac(secret, purpose, binding, code)


def code_matches(secret, purpose, binding, code, expected, digits):
    return (isinstance(code, str) and re.fullmatch(r'[0-9]{%d}' % digits, code) is not None
            and hmac.compare_digest(mac(secret, purpose, binding, code), expected or ''))


def public_key(raw):
    try:
        key = serialization.load_der_public_key(raw)
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError()
        return key
    except (ValueError, TypeError):
        fail('INVALID_PUBLIC_KEY', 400, 'P-256 SubjectPublicKeyInfo DER is required')


def verify(raw_key, payload, signature):
    try:
        sig = base64.b64decode(signature, validate=True)
        if len(sig) > 80:
            raise ValueError()
        public_key(raw_key).verify(sig, payload.encode('utf-8'), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError):
        fail('INVALID_SIGNATURE', 401, 'Registered device signature required')
