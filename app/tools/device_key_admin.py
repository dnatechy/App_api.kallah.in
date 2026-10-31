"""Private operator: generate keys, derive lease public key, recover fixed SQLite key."""
import argparse
import hashlib
import secrets
from sqlalchemy import text
from app.core.config import load_settings
from app.core.database import get_engine
from app.core.device_crypto import (
    lease_public_key_hex, unwrap_device_key, key_fingerprint,
)

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate-codes", action="store_true")
    mode.add_argument("--lease-public-key", action="store_true")
    mode.add_argument("--recover-device-key", type=int, metavar="ID")
    parser.add_argument("--show-secret", action="store_true")
    args = parser.parse_args(argv)
    load_settings()

    if args.generate_codes:
        for label in ("LICENSE_ACTIVATION", "DEVICE_INSTALLATION"):
            key = "-".join("".join(secrets.choice(ALPHABET) for _ in range(4))
                           for _ in range(4))
            print(label + "_KEY=" + key)
            print(label + "_SHA256_HEX=" + hashlib.sha256(key.encode()).hexdigest())
        print("Keep the original two keys private; hash is all MySQL needs.")
        return 0

    if args.lease_public_key:
        print("KALLAH_LEASE_PUBLIC_KEY_HEX=" + lease_public_key_hex())
        return 0

    if not args.show_secret or args.recover_device_key < 1:
        parser.error("Recovery requires --recover-device-key ID --show-secret")
    with get_engine().connect() as connection:
        record = connection.execute(text("""
            SELECT device_id,tenant_id,branch_id,wrapped_key,key_fingerprint
            FROM org_device_sqlite_keys WHERE device_id=:id
        """), {"id":args.recover_device_key}).mappings().first()
    if not record:
        print("Device key not found")
        return 1

    key = unwrap_device_key(record["wrapped_key"], record["device_id"],
                            record["tenant_id"], record["branch_id"])
    if key_fingerprint(key) != record["key_fingerprint"]:
        raise RuntimeError("Recovered key fingerprint mismatch")
    print("SQLCIPHER_KEY_HEX=" + key.hex())
    print("SECRET — never paste this terminal output into chat or Git.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
