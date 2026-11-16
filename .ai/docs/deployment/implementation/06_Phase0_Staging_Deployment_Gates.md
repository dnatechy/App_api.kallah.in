# Phase-0 Staging API: Deployment Preconditions and Verification

**Change status:** feature-branch code ready for CI; **no running server was configured by this commit**.

## A. Choose a separate staging instance
Use a dedicated staging subdomain + document root + isolated MariaDB/MySQL schema and test tenants. **Do not change the existing** `api.kallah.in` production configuration while verifying the probe transport. The existing `Publish` branch is the live base and remains untouched.

## B. Before any write
From `App_api.kallah.in/phase0-sync-api` on an isolated server, copy `.env.example` conventions into the private, untracked .env. Keep existing secret values OUT of Git/ChatGPT. Set `APP_ENV=staging`, `KALLAH_SYNC_PHASE0_ENABLED=false` initially, and enable existing device auth testing only for authorized staging devices. Run:

```bash
python -m compileall -q app tests
python -m unittest discover -s tests -p "test_phase0_sync.py" -v
python .ai/scripts/maintenance/run_tool.py check_phase0_readiness
```

The schema readiness checker reads `information_schema` and session time zone only. It never runs DDL. If tables/indexes are missing, **stop**. Do not execute draft migrations blindly. Take backups and verify restore before authorizing separate additive SQL.

## C. Deploy only to isolated staging
Review branch and environment. Install requirements in the staging virtual environment, use the repository's `.ai/scripts/hosting/deploy.sh` only after inspecting its paths and parameters and verifying it will NOT target `/home/dnatechy/api.kallah.in`. Use Passenger restart only for the staging application. No production run command is authorized.

1. With an authenticated staging OWNER bearer token (never paste it into chat), call `GET /api/v1/sync/capabilities`. Expect `feature_enabled=false` and `ready_for_production=false`.
2. After schema/authorization backup checks, set `KALLAH_SYNC_PHASE0_ENABLED=true` in staging only; restart staging. Expect `feature_enabled=true`, `sync_operations=["sync_probe"]`, `business_writes=false`.
3. Test `GET /sync/bootstrap`, local queue, POST push and GET pull. Same operation ID+payload returns same receipt, modified payload returns 409. Test cross-branch and staff rejection. Stop if MySQL FK/index/permission mismatch occurs.
4. Keep this flag off on the live production environment. `APP_ENV=production` is a second server-side fail-closed guard. Never enable a sales/stock/payment endpoint via the Phase-0 probe.
5. Record exact deployment SHA, DB schema version and sanitized test outputs in the Flutter master plan `09_Functional_Implementation_Master_Plan.md`.

**Staging not yet provisioned by assistant**: no hosting access, env/DB credentials, or isolated staging domain was available in this tool session. Therefore no claim of real network/API integration passing.
