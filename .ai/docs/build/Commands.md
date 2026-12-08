# Local test and maintenance commands

Run from the API root. Local development Python lives inside `.ai/`:

```powershell
& .ai/environments/python/Scripts/python.exe .ai/scripts/test/run_tests.py -v
& .ai/environments/python/Scripts/python.exe .ai/scripts/test/run_tests.py -p test_staging_target.py -v
& .ai/environments/python/Scripts/python.exe .ai/scripts/maintenance/run_tool.py
```

The maintenance launcher without a tool name only lists commands. Selecting a
maintenance command retains its original safety restrictions and does not confer
permission to mutate SQL, licenses or devices. Hosting venv paths are unchanged.

Tests, fixtures and database CI runners are in `.ai/tests/`; staging/review SQL
is in `.ai/database/`. CI command bodies live in `.ai/ci/`. They retain the
existing isolated service/marker/engine checks; no production SQL was executed.

Private-policy security tests deliberately use the OS private temporary area
outside the application checkout. Making those paths part of the application
would violate the guard being tested. The fixtures clean up their own temporary
files. Local logs and preserved evidence are under `.ai/artifacts/`.

## Windows local HTTPS DEV with remote DEV resources

From the parent api.kallah.in checkout, use the existing Conda Python:

```powershell
& "C:\Users\mani1\.conda\envs\apienv\python.exe" -m pip install -r dev/requirements.txt
& "C:\Users\mani1\.conda\envs\apienv\python.exe" dev/.ai/scripts/windows/local_dev.py
```

The private parent .env must contain the LOCAL DEV database/security settings documented below and existing DEV R2 settings. Add KALLAH_LOCAL_TLS_CERT and KALLAH_LOCAL_TLS_KEY (local HTTPS certificate and private key), KALLAH_LOCAL_BIND (specific PC private IPv4 for physical phones, default 127.0.0.1), KALLAH_LOCAL_PORT (default 8443). Paths may be absolute or relative to the parent. Use a certificate with SAN matching the exact client address. Allow only the test device(s) through Windows firewall; retain HTTPS certificate verification. MariaDB uses a private LAN IPv4 or loopback; cPanel Remote MySQL access is unnecessary. No production credentials or data copy. Check API health on /dev/api/v1/health. Stop with Ctrl+C. Local launch is not a hosting deployment.

Run `dev/.ai/scripts/windows/setup_local_dev.py --lan-ip <PC-private-IPv4>` using apienv to prepare folder-level VS Code settings/launch and generate a private local HTTPS CA and certificate under ~/.kallah-private/local-dev-tls. Omit --lan-ip for emulator/loopback only. Existing valid certificate is reused; changed IP/expiry requires explicit renewal. The CA signing key is never persisted and the CA is not installed globally. Existing JSON settings/launch options are preserved except the API interpreter and the named KALLAH debug configuration. No .env is overwritten. Configure the printed TLS paths and bind address in the local .env manually.

## 2026-12-06 — LOCAL DEV separated from hosted DEV (approved)

Supersedes remote MySQL local launcher. Windows launcher accepts a pinned private LAN IPv4 or 127.0.0.1 / dnatechy_kallah, dedicated non-root DB user, separately scoped KALLAH_LOCAL_* secrets and the existing kallah-dev R2 bucket. Process-private configure_local_dev is invoked only by Windows launcher, not hosted config or HTTP. API still uses DEV header and LD format, but publishes distinct stable local activation identity https://local-dev.kallah.invalid/dev (identifier, not network address). Existing hosted identity and branches remain unchanged. Local TLS remains required for app traffic; remote DB TLS path is not weakened. Existing platform-admin enroll-phone command can be run via launcher with physically verified phone public key. No business records copied, no hosted SQL or deployment. Local seed catalog and actual devices require operator verification.

Local .env required keys: KALLAH_LOCAL_DB_HOST=192.168.1.13 (or 127.0.0.1 for same-PC MariaDB), KALLAH_LOCAL_DB_PORT=3306, KALLAH_LOCAL_DB_NAME=dnatechy_kallah, KALLAH_LOCAL_DB_USER, KALLAH_LOCAL_DB_PASSWORD, KALLAH_LOCAL_APP_SECRET_KEY, KALLAH_LOCAL_KALLAH_SQLITE_KEK_HEX, KALLAH_LOCAL_KALLAH_LEASE_PRIVATE_KEY_HEX, KALLAH_LOCAL_KALLAH_LICENSE_KEY_KEK_HEX, KALLAH_LOCAL_KALLAH_ADMIN_CODE_SECRET_HEX. Generate distinct local secrets; never copy hosted keys. Keep existing LAN certificate settings. Launch as before. For enrollment, append platform-admin enroll-phone --help to launcher command, then use the existing interactive enrollment procedure. Use fresh emulator app data, never reuse a hosted activation.

## 2026-12-06 — LOCAL DEV reuses existing DEV R2 (owner correction)

LOCAL DEV connects to a pinned private LAN or loopback MariaDB and reuses R2_BUCKET_DEV=kallah-dev, R2_ACCESS_KEY_ID_DEV, R2_SECRET_ACCESS_KEY_DEV and common R2_ENDPOINT_URL/region settings from the private root .env. No fourth bucket or LOCAL R2 variables are needed; stale LOCAL R2 values are ignored. TST/PRD R2 credential reuse is rejected. Existing local activation/lease/DB secrets remain separate. Shared catalog and DEV app-update objects keep existing read paths; server-generated mutable test media manifests, image uploads, voice models/samples and storage helper keys use local-dev/ within the SAME bucket to avoid local DB ID collisions with hosted DEV. Hosted object paths are unchanged. API source changes only; no hosting deployment, data or R2 mutation. Mocked regression tests cover configuration and object scope; actual PC/R2/device acceptance is separate.

## 2026-12-06 — LOCAL DEV MariaDB on owner's private LAN (approved)

The owner's actual MariaDB is at 192.168.1.13:3306, not on the Windows API machine (192.168.1.4). LOCAL DEV now pins KALLAH_LOCAL_DB_HOST to an explicit RFC1918 IPv4 host or 127.0.0.1. Hostnames, public addresses and wildcard addresses are rejected. Existing dnatechy_kallah DB name, dedicated non-root user, isolated activation secrets and shared kallah-dev R2 remain unchanged. Verified MariaDB TLS is required by default for LAN connections; optional KALLAH_LOCAL_DB_SSL_CA specifies its trusted CA (certificate must match IP SAN); the Windows trust store is used otherwise. Only on a trusted isolated development LAN with synthetic data, if the operator explicitly sets KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN=true and supplies no CA, unencrypted SQL is permitted with a startup warning. Do not forward port 3306 to the internet; restrict database grants/firewall to the API PC. API HTTPS stays mandatory. Read-only startup probes verify selected database and actual TLS cipher; each new TLS-required DB connection also checks its cipher. No hosting deployment or data mutations; mocked tests cover host acceptance, rejection, TLS policy and shared DEV R2. Real LAN authentication and TLS availability must be verified on the owner's PC.


## 2026-12-08 - DEV common regional names: owner cPanel handoff

Deploy from the existing gateway branch, then apply the additive common-name table to the configured, verified DEV database. This block does not edit the shared .env, change gateway branch, restart nested Passenger apps, rotate keys or delete existing records. If the existing DEV database name was intentionally overridden, this block stops for review instead of applying to an assumed database. Install POS schema11 only after this block passes. Existing old clients do not opt into regional-name domains.

```bash
set -euo pipefail
cd /home/dnatechy/api.kallah.in
[[ "$(git branch --show-current)" == Hosting_v01 ]]
[[ "$(git -C dev branch --show-current)" == Dev_v01 ]]
bash Scripts/hosting/deploy.sh --dev
cd dev
/home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python -B - <<'PY'
from pathlib import Path
from sqlalchemy import inspect, text
from passenger_wsgi import application
from app.core.config import required
from app.core.database import current_db_env, get_engine
from app.integrations.r2 import bucket_name
from app.modules.sync.service import V2_SCHEMA_MAX
with application.app_context():
    assert current_db_env() == 'dev' and bucket_name() == 'kallah-dev'
    assert required('DB_NAME') == 'dnatechy_kallah', 'DEV database override: stop and review SQL target'
    assert V2_SCHEMA_MAX == 11
    sql = Path('.ai/database/migrations/20261208_regional_names.sql').read_text()
    sql = '\n'.join(line for line in sql.splitlines() if not line.lstrip().startswith('--'))
    with get_engine().begin() as db:
        assert db.execute(text('SELECT DATABASE()')).scalar_one() == 'dnatechy_kallah'
        for statement in sql.split(';'):
            statement = statement.strip()
            if statement and not statement.upper().startswith('USE '):
                assert statement.startswith('CREATE TABLE IF NOT EXISTS `mst_regional_names`')
                db.execute(text(statement))
        columns = {c['name'] for c in inspect(db).get_columns('mst_regional_names')}
        assert {'tenant_id','branch_id','record_uid','entity_type','entity_uid','entity_host_key','name_field','name','regional_name','regional_language','source_name_hash','translation_origin','actor_uid','record_version','modified_at_ms','deleted_at_ms'} <= columns
    print('DEV_REGIONAL_SCHEMA_OK; schema_max=11; existing data retained')
PY
/home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python -B .ai/scripts/hosting/verify_api.py --environment DEV
git log -1 --oneline
```

After owner execution, verify actual devices in both directions. A successful local synthetic test is not evidence that existing hosted sessions or devices have synchronized this feature. No TST, PRD or Publish promotion is authorized.
