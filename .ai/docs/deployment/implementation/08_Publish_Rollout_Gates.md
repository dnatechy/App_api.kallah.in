# KALLAH API — Safe Publish Rollout and Hosting Terminal Commands

**Scope:** Deploy code-only, preserving production activation/Admin/DB/R2. Experimental routes stay **OFF** in `APP_ENV=production`. **No database DDL or remote config change is performed by a GitHub commit.**

## 1. Release scope and safety
- API Publish contains guarded Phase-0 `sync/capabilities`, `sync/bootstrap`, `sync/push`, `sync/pull` and Phase-1 `inventory/products` routes.
- The only intended default-visible new route is **authenticated owner-only** `GET /api/v1/sync/capabilities`.
- `KALLAH_SYNC_PHASE0_ENABLED=false`, `KALLAH_PHASE1_INVENTORY_READ_ENABLED=false` by default. Independent server-side `APP_ENV=production` guard keeps both disabled if someone mistakenly sets a flag true.
- No writes to sales, cash, purchases, stock, customers, products or licensing; any allowed `sync_probe` write exists **only in authorized isolated staging**.
- Deploy scripts pull only `Publish`, install into the existing `api.kallah.in` cPanel Python 3.10+ virtual environment, and touch Passenger `tmp/restart.txt`. They **do not** alter `.env` or migrate schema.
- Do **not** run SQL draft migrations on hosted production merely to activate debug probes. Existing production data/credentials/KEK remain unchanged.

## 2. Hosting terminal — preflight (run exactly)

```bash
cd /home/dnatechy/api.kallah.in
pwd
git status --short
git branch --show-current
git remote -v
git fetch origin Publish
git log -1 --oneline origin/Publish
```

**Stop if** `git status --short` shows local tracked modifications, branch is not `Publish`, or `origin` points to the wrong repository. Never `git reset --hard` or `git clean -fd` as a shortcut.

**Verify effective environment without printing secrets:**

```bash
grep -E '^(APP_ENV|KALLAH_SYNC_PHASE0_ENABLED|KALLAH_PHASE1_INVENTORY_READ_ENABLED)=' .env || true
```

Expected `APP_ENV=production`. Missing new feature flags are okay (code defaults both OFF). **Do not paste the full .env into chat.**

## 3. Safe Publish deployment

```bash
cd /home/dnatechy/api.kallah.in
bash .ai/scripts/hosting/deploy.sh
git rev-parse --short HEAD
```

This invokes the existing guarded `pull.sh`, `install.sh` and `restart.sh`. Confirm `Publish` and clean worktree before running. Restart affects Passenger app only.

## 4. Verify new API routes (NO bearer token in shell history)

```bash
curl -i -sS https://api.kallah.in/api/v1/health
curl -i -sS https://api.kallah.in/api/v1/sync/capabilities
curl -i -sS https://api.kallah.in/api/v1/inventory/products
```

Expected:
- `/health` returns **200** with `data.status=ok`.
- `/sync/capabilities` without authorization returns **401 AUTH_REQUIRED**, **not 404**. A real owner bearer session via the mobile Debug `Check sync API` should return 200 with `feature_enabled=false` and `ready_for_production=false`.
- `/inventory/products` without authorization returns **401 AUTH_REQUIRED**, **not 404**.
- If `KALLAH_DEVICE_TEST_ENABLED=false`, even a bearer-authenticated owner probe may get **503 DEVICE_TEST_DISABLED**. Do not enable authentication testing without owner approval.

## 5. Read-only production-schema inventory (optional, safe query)

The checker requires an existing cPanel venv Python and working DB credentials, but it **never modifies MySQL**:

```bash
cd /home/dnatechy/api.kallah.in
ls -d /home/dnatechy/virtualenv/api.kallah.in/*/bin/python
```

Choose the single existing venv path shown and run (substitute actual Python path):

```bash
/home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python .ai/scripts/maintenance/run_tool.py check_phase0_readiness
```

The `3.10` segment is **an example** and must be replaced if cPanel uses a different folder. A failed schema report means experimental sync/Inventory are **NOT ready**; keep flags OFF. It does not imply the existing activation API is broken.

## 6. Rollback without deleting device data

If the new deployment unexpectedly breaks API health or activation, the operator may redeploy the previously recorded/approved Publish release commit **via a separate reviewed rollback commit/branch** and restart Passenger. Do **not** blindly reset the hosting checkout, wipe the database, rotate keys, or uninstall activated POS applications. For errors, inspect cPanel Passenger logs and give only a sanitized request ID/error code.

## 7. Next staging gate
Set up **separate** staging API instance and cloned MySQL schema; review backups, migrations, role/scope, catalog snapshot consistency, and two-device native SQLCipher tests. There set `APP_ENV=staging` plus explicit flags after successful preflight. Production has an intentional hard lock; enabling `sync_probe` or Inventory reads for real shops requires reviewed next-phase production policy and acceptance.


## Local catalog consistency fix (2026-11-04)

Catalog changes below are local and excluded from the approved diagnostic release
`bc8a4b4fd138778e589cd507b8e0bbc77063cbab` (readiness CLI/tests and Windows tzdata).
That diagnostic release was pushed with explicit user approval; hosting is waiting
for the operator. Catalog bootstrap and Inventory continuation now require
`expected_revision` plus `expected_catalog_snapshot` from page one. The snapshot
is a SHA256 of the complete ordered branch projection read under MySQL REPEATABLE
READ, including product/category/unit/mapping fields and identity metadata.
Changing global masters without a branch revision now rejects continuation.
The staging implementation is bounded to 10,000 branch products and rejects
larger snapshots; per-page hashing is not a production performance certification.
The Flutter client and server must be deployed together before staging catalog
acceptance. All existing production-disable gates remain intact. No SQL DDL,
production flags, Admin authorization rules or hosting environment changed.

Validation: current local API tree ran `python -m unittest discover -s tests -q`: 69 tests, 68 passed and one disposable-MySQL fixture class skipped. This is not hosted MariaDB or concurrency certification. No catalog push/deployment performed.
