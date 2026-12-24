"""Host account only. No web route. Run from the DEV checkout's virtual environment."""

import argparse
import base64
import hashlib
import json
import os
import time
from pathlib import Path


from .activation import unseal, find_phone, open_request
from .store import CORE, load_hosted_config, one, transaction, require, uid, identifier


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument(
        "action", choices=["request", "fetch", "export-key", "paid", "status"]
    )
    cli.add_argument(
        "tenant",
        nargs="?",
        type=identifier,
        help="Omit to look up a verified mobile privately",
    )
    cli.add_argument("--receipt")
    cli.add_argument("--tax-paise", type=int)
    args = cli.parse_args()
    os.umask(0o077)
    load_hosted_config()
    with transaction() as c:
        if args.tenant is None:
            import getpass

            person = find_phone(c, getpass.getpass("Verified mobile (10 digits): "))
            require(person, "UNKNOWN_PHONE")
            from .activation import find_licence

            match = find_licence(c, person["principal_uid"])
            require(match, "UNKNOWN_TENANT")
            args.tenant = match["tenant_uid"]
        row = one(
            c,
            f"""SELECT * FROM {CORE}device_licences WHERE tenant_uid=%s AND app_code='dairy'
                  AND active_flag=1 FOR UPDATE""",
            (args.tenant,),
        )
        require(row, "UNKNOWN_TENANT")
        licence = row["licence_uid"]
        meta = json.loads(row["checkpoints_json"] or "{}")
        if args.action == "status":
            print(
                "Plan",
                row["plan_code"],
                "UTC expiry",
                row["expires_at"],
                "Latest backup epoch",
                meta.get("completed"),
            )
            return
        if args.action == "request":
            if open_request(meta):
                print("A recovery request is already pending")
                return
            meta.pop("requested", None)
            meta["recovery_request"] = {"id": uid(), "until": int(time.time()) + 86400}
            c.execute(
                f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1",
                (json.dumps(meta), licence),
            )
            print("One recovery copy requested. Expires in 24 hours.")
            return
        if args.action == "paid":
            require(
                args.receipt
                and 1 <= len(args.receipt.strip()) <= 120
                and args.tax_paise is not None
                and 0 <= args.tax_paise <= 15000
            )
            refs = meta.setdefault("receipts", [])
            require(args.receipt.strip() not in refs, "RECEIPT_ALREADY_APPLIED")
            refs.append(args.receipt.strip())
            c.execute(
                f"""UPDATE {CORE}device_licences SET plan_code='monthly',base_minor=15000,tax_minor=%s,
                      expires_at=DATE_ADD(GREATEST(UTC_TIMESTAMP(6),expires_at),INTERVAL 1 MONTH),
                      payment_ref=%s,checkpoints_json=%s WHERE licence_uid=%s AND active_flag=1""",
                (args.tax_paise, refs[-1], json.dumps(meta), licence),
            )
            print("Recorded confirmed payment")
            return
    backup = meta.get("backup")
    require(backup and backup["lic"] == licence, "NO_BACKUP")
    folder = Path.home() / "private/kallah-dairy-dev" / ("recovery-" + uid())
    folder.mkdir(mode=0o700)
    if args.action == "export-key":
        secret = unseal("db:" + args.tenant, json.loads(row["settings_json"])["key"])
        (folder / "key.bin").write_bytes(secret)
    else:
        from app.core.config import load_settings
        from .backup import client, BUCKET

        load_settings()
        require(os.environ.get("KALLAH_DEPLOY_ENV") == "dev", "DEV_ONLY")
        path = folder / "encrypted.db.part"
        client().download_file(BUCKET, backup["key"], str(path))
        digest = hashlib.md5()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1048576), b""):
                digest.update(block)
        require(
            path.stat().st_size == backup["size"]
            and digest.digest() == base64.b64decode(backup["md5"]),
            "INVALID_DOWNLOAD",
        )
        path.rename(folder / "encrypted.db")
    print("Private recovery directory", folder)


if __name__ == "__main__":
    main()
