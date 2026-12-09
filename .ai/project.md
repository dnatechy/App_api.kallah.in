# 2026-12-05 — Hosting gateway

Hosting_v01 contains the common Passenger entry point, deployment scripts and the three independent environment gitlinks. The frozen sibling API serves legacy root sessions. LD, LT and LP use /dev, /tst and /prd. The root deployment guide covers checkout preparation, distinct Passenger mounts, resource checks and rollback. Run each child's resource preflight before cutover.

Local synthetic checks used three isolated WSGI processes, fixture authentication and SQLite to exercise common activation identity, push, receipt replay and direct pull, and verified legacy request preservation. Production resources, cPanel mounts and devices require deployment acceptance.

## 2026-12-05 — Owner-approved single-application correction

Replaced nested Passenger/HTTPS proxy dependency with one root WSGI dispatcher and private per-request worker processes using the existing root venv. Scoped configuration already reads the parent .env and pins DB/R2 credentials in process-global state; the worker boundary preserves that guard without modifying child business logic or gitlinks. All four requirements files (three children and legacy) match the gateway requirements.

Local Python synthetic fixture tests: legacy compatibility, LD/LT/LP common activation routing, direct and explicit routes, body and auth header forwarding, duplicate response cookies, mismatch rejection, HTTP rejection, oversized request rejection, and worker failure isolation passed (3 test methods). These tests used fixture WSGI apps, not production DBs or real child apps. Gateway script now supports local preflight and root-only restart. Live cPanel subprocess capability, actual API scoped resource preflight, load/latency, response limits, real activation and end-to-end sync remain pending. No hosting switch, restart, database write or Publish change is part of this commit.

## 2026-12-05 — Legacy DEV binding

Owner confirmed original keys are DEV keys. DEV commit 1f311e3f allows only exact existing DEV overlap with matching legacy crypto. Gateway validates legacy effective DEV database, bucket and key identity; legacy TST/PRD header requests now dispatch to scoped workers, not the frozen DEV application. Old cross-environment sessions may need reauthentication; no existing key or data changed. Source review and remote ref verification only. Actual R2 legacy bucket mapping, TST encrypted license compatibility, client signing public keys and hosting preflight remain cutover gates.

## 2026-12-05 — Temporary shared DB account

Owner explicitly chose to keep the same current MySQL user/password for all three databases until separate accounts are needed. Removed only the cross-sector duplicate check for DB_USER and DB_PASSWORD on the three child branches and advanced their gitlinks. Fixed database and bucket mapping, unique R2 and crypto secrets, and DEV legacy binding remain unchanged. No new environment setting, live DB user, data mutation, or Publish change. Source review only; preflight pending. TST wrapped license and legacy R2 media mapping remain unresolved.

## 2026-12-05 — DEV R2 full copy and gateway binding

Owner terminal reported all three scoped API local preflights PASS, TST license re-encryption PASS with original digest preserved, and full R2 copy from kallah to kallah-dev: 71 objects, 263.72 MiB, 71 SHA-256 matches, identical object keys and metadata, zero source deletions. The legacy gateway now pins scoped DEV R2 credentials before loading the frozen Publish app while leaving unscoped settings unchanged for rollback. Verify actual local gateway process dispatch and legacy bucket binding before public cutover. The retained old source objects are DEV data, not authorized PRD releases; cleanup remains pending. POS and Admin client signing/configuration and device acceptance explicitly deferred. No Publish branch changes.

## 2026-12-05 — DEV/TST deployment and routine maintenance

Owner terminal confirmed DEV and TST app-update suites 18/18 each; all three local resource smoke checks, common/direct gateway routes and PRD hold passed after root Passenger restart. Initial static source path HTTP 200 caused successful rollback; owner applied a local cPanel .htaccess allowlist and re-deployed successfully, with 11 private paths blocked. First post-restart health probe failed; retry passed. Root Hosting_v01 0063dc0, DEV f94f221, TST d39014b, PRD 30f3b90. Publish a09799b preserved. Real activation/sync acceptance and retained PRD source R2 cleanup remain pending.

Owner approved routine deployment flags and safe root cleanup. Existing deploy script now supports independent candidate validation and fast-forward updates, explicit PRD approval, common root restart, and quarantine of redundant exact Publish blobs/bytecode. No change to gateway routing, child source, Publish, DB, R2 or secrets. Actual new commands require hosting verification; unknown files and active legacy sibling are deliberately retained.

## 2026-12-06 — Hosting DEV submodule pointer migration (`f94f221` -> `275c957`)

Advanced only the `dev` submodule pointer in `Hosting_v01` from `f94f221a565794164508c6e9364bed5b933014d7` to verified `Dev_v01` commit `275c957794a1da4c7b2bbf003b99b883eaf54667` (complete 26-domain v2 business sync, MariaDB compatibility, media/voice/RBAC hardening, and LOCAL DEV support). `tst` (`d39014b`), `prd` (`30f3b90`), `Publish`, gateway routing, `requirements.txt` (identical to `dev/requirements.txt`), and existing data/keys are untouched.

Read-only Hosted DEV preflight verified against `orient.herosite.pro:3306/dnatechy_kallah` and `kallah-dev`:
- Schema parity: all 86 tables, columns, and indexes match Local DEV (`192.168.1.13/dnatechy_kallah`) 100%, including all 12 migration tables (`syn_replica_identity`, `syn_replica_checkpoints`, `ops_replica_log`, `ops_revision_audit`, `ops_branch_settings`, `ops_work_items`, `mst_unit_conversions`, `inv_stock_reservations`, `inv_stock_cost_entries`, `mst_customer_item_prices`, `fin_standalone_settlements`) and master rows (`org_modules=16`, `org_features=564`, `org_plans=4`, `org_plan_entitlements=2256`, `org_role_default_features=2256`).
- Pending additive DEV-only SQL items from `20261205_business_replica_v2.sql` and `20261206_customer_item_prices.sql` (not executed automatically): `ops_document_items.deleted_at_ms` (mandatory for draft sale line soft-deletion), `mst_customers.deleted_at_ms`, and `mst_customers.uq_mst_customer_client_record` (0 duplicate rows confirmed).
- `.env` and R2: all required `*_DEV` keys present; `KALLAH_LEASE_PRIVATE_KEY_HEX_DEV` derives public key `ad7cc72aff5c543977612915f7d99b75944cf8a398439ec684dadd925fef8b59` matching POS `SignedEnvelopeVerifier.devDefaultPublicKeyHex`; R2 `kallah-dev` accessible with `tenants/` isolated from `local-dev/`.
- POS (`v1.0.1` `59b6a1e`) and Admin (`Dev_v01` `deac6c7`) work against `https://api.kallah.in/dev` without `KALLAH_LOCAL_DEV_*` dart-defines while preserving LOCAL DEV mode.

Pending hosting acceptance: execute `deploy.sh --dev` on cPanel, apply the additive DEV-only SQL statements on `dnatechy_kallah`, and complete manual multi-device and new-device activation sync testing on Hosting DEV.

## 2026-12-06 — Hosting DEV hotfix pointer (`275c957` -> `ce28700`)

Advanced only the `dev` submodule pointer in `Hosting_v01` to `ce287002b184a5f19e27c003b3d6b4a846548107`, fixing the HTTP 500 `chk_org_auth_max30` constraint violation in `POST /api/v1/auth/refresh` that stalled POS devices 15 minutes after activation. `tst` (`d39014b`), `prd` (`30f3b90`), and `Publish` are untouched. Pending cPanel `bash Scripts/hosting/deploy.sh --dev` deployment and live multi-device sync re-test.

## 2026-12-06 — Hosting TST submodule pointer promotion (`d39014b`/`93f7430` -> `dd8bd0e`)

Promoted all verified `Dev_v01` (`ce28700`) backend changes onto `Test_v01` (`dd8bd0e5db15ac614597474ae46b83f6f152592b`) and advanced only the `tst` submodule pointer in `Hosting_v01`. `dev` (`ce28700`), `prd` (`30f3b90`), and `Publish` remain untouched.

Verification run on `Test_v01` (`dd8bd0e`):
- `python -m compileall -q app .ai/tests .ai/scripts/maintenance`: passed.
- Unit suites (`PYTHONPATH=.;.ai/scripts`): `test_app_updates.py` (24/24), `test_pilot_schema_inspection.py` (6/6), `test_device_system_sync.py` (22/22), `test_operational_sync.py` (33/33), `test_dashboard_source_sync.py` (2/2), `test_phase0_sync.py` (12/12) — **99/99 passed**.
- Read-only Hosting TST preflight (`verify_api.py --environment TST` against `dnatechy_kallah_tst` & `kallah-tst`): `API_IMPORT_OK`, `API_HEALTH_OK`, `API_PROTECTED_DIAGNOSTICS_OK`, `API_ENVIRONMENT_HEADER_OK`, `DATABASE_OK`, `R2_OK`, `API_LOCAL_SMOKE_TEST_OK`.
- Optional additive TST SQL columns on `dnatechy_kallah_tst`: `ops_document_items.deleted_at_ms` and `mst_customers.deleted_at_ms` (handled dynamically by `_v2_table_cols` when absent; all 86 base + 11 v2 tables already exist).

Pending hosting deployment: run `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --tst` on cPanel, then test `LT-...` activation and sync on POS/Admin.

## 2026-12-07 — Hosting PRD submodule pointer promotion (`30f3b90` -> `b46029d`)

Promoted all verified `Test_v01` (`dd8bd0e`, promoted from `Dev_v01` `ce28700`) backend changes onto `prd_v01` (`b46029de8cc46d2752cd9a61488affde401ff46a`) and advanced only the `prd` submodule pointer in `Hosting_v01`. Prior production state remains preserved on `Publish`. `dev` (`ce28700`), `tst` (`dd8bd0e`), and `Publish` remain untouched.

Verification run on `prd_v01` (`b46029d`):
- `python -m compileall -q app .ai/tests .ai/scripts/maintenance`: passed.
- Isolated CI unit suites (`PYTHONPATH=.;.ai/scripts`): `test_app_updates.py` (24/24), `test_pilot_schema_inspection.py` (6/6), `test_device_system_sync.py` (22/22), `test_operational_sync.py` (33/33), `test_dashboard_source_sync.py` (2/2), `test_phase0_sync.py` (12/12) — **99/99 passed**.
- Extra `test_admin_management_regressions.py`: 32/33 passed (1 pre-existing `str` `'2'` vs `int` `2` `display_order` assertion mismatch in `test_module_catalog_metadata_requires_signed_approval`).
- Read-only Hosting PRD preflight (`verify_api.py --environment PRD` against `dnatechy_kallah_prd` & `kallah`): `API_IMPORT_OK`, `API_HEALTH_OK`, `API_PROTECTED_DIAGNOSTICS_OK`, `API_ENVIRONMENT_HEADER_OK`, `DATABASE_OK`, `R2_OK`, `API_LOCAL_SMOKE_TEST_OK`.
- Optional additive PRD SQL columns on `dnatechy_kallah_prd`: `ops_document_items.deleted_at_ms` and `mst_customers.deleted_at_ms` (handled dynamically by `_v2_table_cols` when absent; all 86 base + 11 v2 tables already exist).

Pending hosting deployment: run `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --prd --approve-prd` on cPanel (note: `Hosting_v01` gateway `PRD_RELEASE_PENDING` hold remains active until separately lifted by owner instruction).

## 2026-12-07 — PRD public POS update exception

Owner approved only direct HTTPS GET/HEAD `/prd/api/v1/app-updates/latest?app=kallah-pos&platform=android|windows`. The root gateway validates the exact app/platform query and forwards only to the pinned PRD worker; the existing PRD service enforces bucket `kallah`, reads the corresponding latest.json, rejects explicitly foreign manifest environments, verifies the release object and signs the scoped installer for 600 seconds. No cross-environment retry or fallback, common-route PRD update alias, additional public app or business route is enabled. Existing health/index and protected monitoring exceptions are unchanged. DEV/TST/PRD gitlinks and Publish are unchanged.

Targeted local source-excerpt fixture tests: 5 gateway test methods and 4 app-update service test methods passed (both platforms, GET/HEAD routing, blocked methods/business routes, invalid queries, environment conflicts, wrong bucket and foreign/missing manifests, and real SDK presigning using dummy credentials without R2 network access). These are not full checkout or live hosting tests. The root verifier now checks both public platform GET/HEAD responses, PRD identity and signed URL scope when available, and rejection paths. A missing manifest or intentionally unpublished manifest is permitted without a download; an invalid manifest/storage failure or missing referenced installer fails verification. Pending owner-controlled common gateway deployment and actual R2/public endpoint checks; no live hosting or R2 writes performed.

## 2026-12-07 — Lift `PRD_RELEASE_PENDING` gateway hold (`Hosting_v01`)

Removed the `503 PRD_RELEASE_PENDING` block in `passenger_wsgi.py` and updated `.ai/scripts/hosting/verify_api.py` (`405` method guard on `/prd/api/v1/app-updates/latest`, `401` auth gate on `/prd/api/v1/sync/pull`, `400`/`403` never-`503` check on common `LP-` `activation-check`) while keeping strict query validation (`app=kallah-pos&platform=android|windows`) on public `GET/HEAD /prd/api/v1/app-updates/latest` and full sector isolation. `dev`, `tst`, `prd`, and `Publish` were left untouched.

Verification run locally:
- `python -m py_compile passenger_wsgi.py .ai/scripts/hosting/verify_api.py`: passed.
- Local WSGI gateway + real isolated `prd` child app dispatch (`werkzeug.test.Client`, forwarding mocked in-process on Windows due to POSIX `pass_fds` absence): `verify_prd_updates` (`android` & `windows` GET/HEAD signed URLs OK, `400` invalid query, `409` mismatch, `405` methods), `/prd/api/v1/health` (`200 prd`), `/prd/api/v1/sync/pull` (`401 AUTH_REQUIRED`), common `LP-` `activation-check` (`400`), `/prd/api/v1/admin/mobile/login-challenge` (`405`, reaching `prd` worker rather than `503`), and `X-Kallah-Env` conflict (`409 ENVIRONMENT_MISMATCH`) — all passed.

Pending hosting deployment: run `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --common` on cPanel, and confirm `KALLAH_PLATFORM_ADMIN_ENABLED_PRD=true` and `KALLAH_ADMIN_CODE_SECRET_HEX_PRD` in `~/api.kallah.in/.env`.

## 2026-12-09 — Hosting TST submodule pointer promotion (`561ece8` -> `Test_v01`)

Promoted verified `Dev_v01` (`2fdf531`: receipt font media sync `bece9cb`, common regional-name v2 sync `1516da6`, `test_device_schema_compatibility` fixture fix `2fdf531`, plus `20261208_regional_names.sql`) onto `Test_v01` and advanced only the `tst` submodule pointer in `Hosting_v01`. `dev`, `prd`, and `Publish` remain untouched.

Verification run on `Test_v01`:
- `python -m compileall -q app .ai/tests .ai/scripts`: passed.
- Isolated unit suites (`PYTHONPATH=.;.ai/tests;.ai/scripts`): `test_app_updates` (34/34) and `test_device_system_sync` + `test_device_business_identity` + `test_secret_recovery` + `test_device_schema_compatibility` + `test_operational_sync` (77/77) — **111/111 passed**.

Pending hosting deployment: run `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --tst` on cPanel (and apply additive `20261208_regional_names.sql` on `dnatechy_kallah_tst` if regional names table is needed), then run manual TST POS acceptance.

## 2026-12-09 — Hosting PRD submodule pointer promotion (`b46029d` -> `prd_v01`)

Promoted owner-approved `Test_v01` (`5840671`: receipt font media sync, common regional-name v2 sync, `test_device_schema_compatibility` fixture fix, plus `20261208_regional_names.sql`) onto `prd_v01` and advanced only the `prd` submodule pointer in `Hosting_v01`. `dev`, `tst`, and `Publish` remain untouched.

Verification run on `prd_v01`:
- `python -m compileall -q app .ai/tests .ai/scripts`: passed.
- Isolated unit suites (`PYTHONPATH=.;.ai/tests;.ai/scripts`): `test_app_updates` (34/34) and `test_device_system_sync` + `test_device_business_identity` + `test_secret_recovery` + `test_device_schema_compatibility` + `test_operational_sync` (77/77) — **111/111 passed**.

Pending hosting deployment: run `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --prd --approve-prd` on cPanel (and apply `20261208_regional_names.sql` on `dnatechy_kallah_prd` if needed), then run PRD R2 BATs (`android-publish.bat` / `windows-publish.bat`) for `Prd_v01`.
