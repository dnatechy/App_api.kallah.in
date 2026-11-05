"""Prepare private, review-only INSERTs for a NEW isolated Phase 0/1 QA DB.

No database connection, SQL execution, device claim, session or grant issuance.
The operator must review/import using a staging-only database account.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from werkzeug.security import generate_password_hash

FEATURES = (
    'inventory.view', 'inventory.manage', 'inventory.adjust',
    'supplier.view', 'supplier.manage', 'purchase.view', 'purchase.create',
    'purchase.approve', 'sales.view', 'sales.create', 'cash.view', 'cash.manage',
)
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _code():
    return '-'.join(''.join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4))


def build_fixture(database, expires_at, *, now=None, second_platform='android'):
    if (not isinstance(database, str) or len(database) > 64 or
            not re.fullmatch(r'[A-Za-z0-9_]+', database) or
            not (database.endswith('_kallah_qa') or database == 'kallah_phase0_ci')):
        raise ValueError('A distinct *_kallah_qa database is required')
    now = now or datetime.now(timezone.utc)
    if (expires_at.tzinfo is None or now.tzinfo is None or expires_at <= now or
            second_platform not in ('android', 'windows')):
        raise ValueError('Future timezone-aware expiry and native platform required')
    start = now.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    end = expires_at.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    password = secrets.token_urlsafe(32)
    license_key = _code()
    devices = [{'device_id': i, 'platform': platform, 'installation_key': _code()}
               for i, platform in ((101, 'android'), (102, second_platform))]
    private = {'scope': 'ISOLATED_QA_ONLY', 'database': database,
               'email': 'qa-owner@example.invalid', 'password': password,
               'activation_key': license_key, 'devices': devices,
               'license_expires_at': end + 'Z'}
    def digest(code):
        return hashlib.sha256(code.encode('ascii')).hexdigest()
    # Every interpolated string is a generated ASCII hash/code, validated SQL
    # identifier, fixed fixture literal or formatted UTC timestamp. No free SQL.
    statements = [
        '-- PRIVATE REVIEW ONLY. Fresh isolated schema, staging-only user. Never production.',
        '-- No sessions/keys are pre-issued; both devices MUST use /devices/activate.',
        f'USE `{database}`;', "SET time_zone = '+00:00';", 'START TRANSACTION;',
        "INSERT INTO org_tenants(branch_id,tenant_id,tenant_code,tenant_name,tenant_status,branch_code,branch_name) VALUES(11,7,'QA7','Synthetic QA','active','QA11','QA branch');",
        "INSERT INTO org_plans(plan_id,plan_code,plan_name,device_limit) VALUES(2,'diamond','Isolated QA Diamond',2);",
        "INSERT INTO org_users(user_id,tenant_id,email,password_hash) VALUES(31,7,'qa-owner@example.invalid','" + generate_password_hash(password) + "');",
        f"INSERT INTO org_user_branches(user_id,tenant_id,branch_id,role_code,access_from,access_until) VALUES(31,7,11,'owner','{start}','{end}');",
        f"INSERT INTO org_licenses(license_id,tenant_id,branch_id,plan_id,activation_key_digest,status,valid_from,valid_until) VALUES(1,7,11,2,UNHEX('{digest(license_key)}'),'active','{start}','{end}');",
    ]
    for device in devices:
        statements.append("INSERT INTO org_devices(device_id,tenant_id,branch_id,license_id,install_key_digest,platform) "
                          f"VALUES({device['device_id']},7,11,1,UNHEX('{digest(device['installation_key'])}'),'{device['platform']}');")
    for i, feature in enumerate(FEATURES, 1):
        statements.extend([
            f"INSERT INTO org_features(feature_id,feature_code,feature_name,feature_group) VALUES({i},'{feature}','{feature}','isolated_qa');",
            f'INSERT INTO org_plan_entitlements(plan_id,feature_id,is_enabled) VALUES(2,{i},1);',
        ])
    statements.extend([
        "INSERT INTO mst_categories(category_id,category_code,category_name) VALUES(1,'QA','Synthetic QA');",
        "INSERT INTO mst_units(unit_id,unit_code,unit_name,unit_symbol,quantity_decimals) VALUES(1,'QA_KG','QA kilogram','kg',3);",
        "INSERT INTO mst_products(product_id,product_code,product_name,product_type,category_id,unit_id,track_stock) VALUES(10,'QA10','Synthetic QA product','goods',1,1,1);",
        "INSERT INTO mst_branch_products(tenant_id,branch_id,product_id,selling_price,is_available) VALUES(7,11,10,'12.00',1);",
        'INSERT INTO inv_stock_balances(tenant_id,branch_id,product_id) VALUES(7,11,10);',
        'COMMIT;',
    ])
    return '\n'.join(statements) + '\n', private


def write_fixture(directory, sql, private):
    # Exclusive creation prevents accidental regeneration over keys already
    # issued to QA operators. Keep both files OUTSIDE Git and web roots.
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, content in [('seed-review.sql', sql),
                          ('activation-private.json', json.dumps(private, indent=2) + '\n')]:
        descriptor = os.open(directory / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output:
            output.write(content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--license-expires-at', required=True, help='Operator-selected ISO8601 UTC expiry')
    parser.add_argument('--second-platform', choices=['android', 'windows'], default='android')
    parser.add_argument('--output-directory', required=True)
    args = parser.parse_args(argv)
    try:
        output = Path(args.output_directory).resolve()
        private_root = Path.home() / '.kallah-staging-private'
        if (output.parent != private_root or private_root.is_symlink() or
                args.database == 'kallah_phase0_ci'):
            raise ValueError('Use a new direct child of ~/.kallah-staging-private')
        sql, private = build_fixture(args.database,
            datetime.fromisoformat(args.license_expires_at.replace('Z', '+00:00')),
            second_platform=args.second_platform)
        private_root.mkdir(mode=0o700, exist_ok=True)
        os.chmod(private_root, 0o700)
        write_fixture(output, sql, private)
    except Exception:
        print('PREPARATION_BLOCKED: verify database, future UTC expiry and new private directory; no SQL executed.')
        return 2
    print('REVIEW_FILES_PREPARED: seed-review.sql + activation-private.json (private; do not share).')
    print('No database connection, SQL execution, activation, production grant or deployment performed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
