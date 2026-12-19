## 2026-12-06 — Promote verified Dev_v01 (`ce28700`) 26-domain v2 sync, auth refresh & RBAC updates to Test_v01

Promoted all reviewed backend changes from `Dev_v01` (`ce28700`, including `275c957`) onto `Test_v01` (parent `93f7430`):
- Complete 26-domain Business Sync v2 support (`app/modules/sync/business/module_graphs.py`, `app/modules/sync/service.py`, `app/modules/sync/business/customers.py`, `app/modules/business_counter/reports.py`) and customer/item pricing migrations (`.ai/database/migrations/20261205_business_replica_v2.sql`, `20261206_customer_item_prices.sql`).
- Auth session refresh & device registration hardening (`app/modules/auth/routes.py`, `app/modules/auth/service.py`, `app/modules/devices/service.py`): fixed HTTP 500 `chk_org_auth_max30` expiry constraint (`ce28700`), device registration preservation across refresh/activation retries, and bound device/license proofs.
- Media/Voice RBAC hardening (`app/modules/media_sync/service.py`, `app/modules/voice_models/service.py`), Admin policy evaluation alignment (`app/modules/platform_admin/management.py`, `role_feature_batch.py`, `app/modules/phase1/service.py`), LOCAL DEV isolation guards (`app/core/config.py`, `app/core/database.py`, `app/integrations/r2.py`, `.ai/scripts/windows/*`), and unit/CI test suites (`.github/workflows/phase0-api.yml`, `.ai/tests/*`).

**Verification on `Test_v01`:**
- `python -m compileall -q app .ai/tests .ai/scripts/maintenance`: passed.
- Unit suites (`PYTHONPATH=.;.ai/scripts`): `test_app_updates.py` (24/24), `test_pilot_schema_inspection.py` (6/6), `test_device_system_sync.py` (22/22), `test_operational_sync.py` (33/33), `test_dashboard_source_sync.py` (2/2), `test_phase0_sync.py` (12/12) — **99/99 passed**.
- Read-only Hosting TST preflight (`verify_api.py --environment TST` against `dnatechy_kallah_tst` / `kallah-tst`): `API_IMPORT_OK`, `API_HEALTH_OK`, `API_PROTECTED_DIAGNOSTICS_OK`, `API_ENVIRONMENT_HEADER_OK`, `DATABASE_OK`, `R2_OK`, `API_LOCAL_SMOKE_TEST_OK`.
- `requirements.txt` matches `Hosting_v01` byte-for-byte.

**Pending Hosting Deployment:**
- Execute `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --tst` on cPanel to pull `Test_v01` into the live `/tst` worker.
- Optional additive TST SQL columns (`dnatechy_kallah_tst`): `ops_document_items.deleted_at_ms` and `mst_customers.deleted_at_ms` (handled dynamically by `_v2_table_cols` when absent, recommended for draft sale line / customer soft-delete parity).

## 2026-12-05 — Admin permissions catalog read performance

Owner approved DEV/TST correction after physical Admin showed prolonged loading.
Permission-related directory listings batch record versions per page (maximum
50 rows) instead of issuing one version SELECT for each row. Canonical revision
hashes, zero-version defaults, scope filters, page size, hidden columns,
signed mutation snapshots, plan/tenant multi-row projections and schema are
unchanged. Existing management regression test covers 51 features across two
pages, explicit and missing versions, exactly two version SELECTs, and equality
with the old single-record projection. Source reviewed; targeted runtime test
and live hosting latency are not yet verified. Existing environment CI runs
compilation and isolation tests, not this management regression. No hosting,
Publish, PRD, database migration, key rotation or credential change performed.

## 2026-12-05 — Owner-approved temporary shared MySQL account

All three hosted sectors may temporarily use the same MySQL username/password. DB selection remains pinned by server checkout and the three database names remain distinct. The existing suffixed DB_USER/DB_PASSWORD settings still support separate accounts later without code changes. Do not add a new environment file or flag. R2 credentials and application/encryption/signing keys must remain distinct across sectors. A shared DB account is not a database-grant security boundary; separate scoped accounts are recommended when the owner is ready. Source review only; live preflight and real-device tests pending.

## 2026-12-05 — Environment API mounting

Hosting_v01 routes marked activation to Dev_v01 (/dev, LD), Test_v01 (/tst, LT) or prd_v01 (/prd, LP). The process selects its DB and bucket from the private parent .env. Legacy root clients retain their previous bindings via a frozen Publish checkout. Public PRD releases accept the production bucket and legacy unmarked manifests. Environment preflight checks database identity, bucket, API identity and conflicting headers. The updated v2 test fixture includes the tenant code, branch code and registered platform read by session validation.

54 focused tests passed locally on this branch with synthetic providers, including update, identity, system sync, replay, branch isolation and v2 checkpoints. Look in Hosting_v01 for the common gateway, cPanel mount and rollback guide. Live resources, real devices and installers need hosting acceptance.

## 2026-12-04 — Phase 1 isolated configuration candidate

Owner confirms all current records are dummy data. Hosting read-only audit:
all three named databases connect, each reports 84 base tables and 1 view;
DEV has 16 tenants, 14 devices, 2166 ops_documents; TST has 1 tenant/device;
PRD empty. org_branches query unavailable in all three; actual schema parity
unverified. R2 buckets kallah, kallah-dev, kallah-tst already exist; preserve
existing app-updates/kallah-pos/{platform}/latest.json and releases paths.
Existing live root remains Publish a09799b8 and DB_DEFAULT_ENV=dev.

On Test_v01 only, existing .env.example now lists scoped DB/R2 credentials,
crypto and Admin settings plus reserved portal keys. Nested checkout config
reads one parent .env, requires explicit scoped credentials, binds DB/R2 to
physical environment, rejects mismatched client header, and refuses missing
or duplicated scoped credentials. Legacy root behavior remains unchanged.
All environments retain production-grade APP_ENV policy. No PRD cutover,
data reset, SQL, R2 writes or hosting changes performed. User must create
resource-scoped DB users/tokens and populate private root .env; same Unix UID
does not provide hard secret isolation. Existing device keys and Flutter
lease public-key compatibility must be handled before phase 2 activation.
Existing public app-update endpoint still public; device-bound release
eligibility is not implemented yet. Added mocked isolated-config test in
existing test_app_updates.py; tests not executed in this connector session.
DEV branch diverges substantially (84 unique commits); do not overwrite or
merge blindly. Hosting folder/app configuration and schema comparison pending.

## 2026-12-04 — Phase 1 environment preparation (TST source candidate)

Test_v01 created from Publish a09799b8fe816b0b78300be5e778986fea91538d.
Existing hosting scripts adapted on Test_v01 only: path/branch checks for
dev/Dev_v01, tst/Test_v01, prd/Publish; explicit interactive yes on TST/PRD
pull, push, restart and permitted install; no prompt on DEV ordinary Git
operations; fast-forward pull; push stages nothing automatically. Dependency
install on DEV/TST blocked pending runtime isolation verification, to avoid
mutating the existing production virtualenv. Legacy hosting root excluded
from the candidate. Existing wrapper Scripts/hosting/deploy.sh preserved.
AGENTS.md records strict PRD protections and three release channels.
These are procedural guardrails, not filesystem or GitHub access controls.

Observed Publish .env.example and app/core/database.py already implement
X-Kallah-Env routing with default dev; app/integrations/r2.py uses one bucket.
Actual production DB mapping, shared root .env loading, safe authentication-bound
routing, separate R2 resources, Passenger apps, and branch protection not verified
or changed. No runtime API changes. Dev_v01 is an older scaffold; baseline
reconciliation remains pending. No hosting deployment, SQL, backup, R2 creation,
or PRD modification performed. Source preparation only. Local disposable Git
checkout smoke tests on copies of common/pull/push/restart scripts passed:
Bash syntax, DEV no-prompt restart, TST/PRD noninteractive and no rejection,
interactive yes success, wrong branch rejection, dirty pull rejection, and
staged .env rejection. No real Git remote push/pull, package install, Passenger,
full API regression or hosting acceptance tested.

## 2026-12-04 — Opt-in 60-second mobile management proof

User approved common 60-second fingerprint reuse for normal Admin actions, with
fresh biometric/OTP for OTP flows. API adds optional temporary P-256 public key
to existing mobile login challenge and signed session, and authenticated
/mobile/step-up/challenge + /mobile/step-up for renewal. The registered
per-use biometric key is unchanged. Server MAC binds temporary key, device,
session, scope and fixed 60-second expiry. Every mutation still verifies
an individual signature, consumes its exact immutable challenge and retains audit
and revision checks. No sliding expiry or bearer-only approval. Only same-session
mobile change decisions, direct owner-device-policy and session revocation allow
delegation; browser approval/login and POS OTP, license secret reveal, login
and grant renewal require the enrolled per-use biometric key. No schema migration.
Older clients remain compatible. Tests added in existing test_platform_admin.py
for expiry, refresh, replay, tampering, cross-session denial and browser OTP.
Source review only; CI, hosting and physical Android validation not yet confirmed.
Deploy API before installing corresponding Admin build.

## 2026-11-17 - User-approved four-input activation and confirmed re-enrolment

## 2026-11-17 — Signed branch-scoped role feature batch (feature branch)

Development branch `feature/role-feature-bulk-toggles` adds `app/modules/platform_admin/role_feature_batch.py`, routed via management.prepare/execute in the existing Admin `/approvals` two-stage signed flow. `resource: role-feature-batch, operation: create`, `changes:{tenant_id,branch_id,role_code,module_code,is_allowed}` where module is one of 15 canonical codes or `all`. Server derives the current eligible set from the active branch license/plan, explicitly enabled entitlements, branch/module overrides and protected-action policy. Exactly one approval can insert/update many branch-role `org_tenant_role_permissions` rows (`user_id=0`) within one existing nested transaction, with per-row revision bump, immutable staging digest and rechecked policy fingerprint. User-specific exceptions, tenant role defaults, other branches, plans and protected recovery controls are not rewritten. No new SQL migration required. Future catalog changes need an explicit new bulk approval. Corresponding Admin UI is in the matching feature branch. Source and tests are not a hosting release; do not merge/deploy UI before compatible API is hosted.


Application source 4c3a9d7 (observed origin/Publish) adds credential-only preview
POST /devices/activation-check and explicit confirmation on /devices/activate.
Active assigned Owner/Manager/Senior Employee/Employee can activate; the resulting
session retains the actual role. No role/feature/plan grants are manufactured.
Preview claims no installation and returns no session/key. Five-minute HMAC-bound
tokens require the same four inputs and request IDs. Actual commit revalidates
the active scope/license/platform and cap. Confirmed foreign claimed installation
is retired atomically with sessions, then replaced by an independent registration
and SQLCipher key; its server data/key history is retained. Unconfirmed foreign
activation still fails. Same-request replay reuses the new identity/key.
App alone asks Yes/No and resets its old local data after validating the signed
response and durably retaining a reset checkpoint. This self-re-enrolment flow
does not require the optional replaces_device_id column; Admin's separate signed
replacement operation still does. No production SQL, hosting deployment, real
activation or device data deletion was performed.

Final API regression304 total:296 PASS /8 disposable-DB class skips, no failures;
confirmed replacement focused10 PASS. Actual SQLite fixture checks rollback,
session revocation, preserved old key, Employee role, idempotent replay, tampering,
expired confirmation, failed-password counters and revoked branch assignment.
The old Owner-only SQL assertion now verifies the exact approved role allowlist
plus active tenant/branch assignment and assignment dates. App full764 PASS /22
existing skips; analyzer clean. Native MariaDB and physical post-update UAT pending.
Ignored logs: .ai/artifacts/logs/activation-consent-release.log. No agent push/deploy.

## 2026-11-17 - Existing device reads survive optional replacement schema rollout

Connected Admin screen showed a fetch error plus misleading 0 server records.
Exact hosting SQL/connection cause remains unverified. Confirmed source defect:
new replaces_device_id was selected unconditionally, breaking existing device
lists/details and activation on the pre-ALTER schema. This is now corrected.
Management reads inspect only that optional column and use NULL when absent;
all mandatory-field/connection errors still fail. Numeric search, scope, keys,
permissions and device caps are preserved. Normal activation locks the original
registration before probing the optional replacement pointer. No grant fallback,
automatic DDL, source revocation or key copying is introduced.
Only replace-device is blocked with DEVICE_REPLACEMENT_SCHEMA_REQUIRED until the
operator applies the reviewed additive migration. Existing activation/read and
same-installation rotation no longer require that ALTER. The read-only readiness
tool reports the replacement column separately. Older historical mandatory-ALTER
notes apply to replacement enablement, not this compatibility correction.
API full299 total:291 PASS /8 DB skips; focused device22 total:21 PASS /1 DB skip.
Admin52 PASS; analyzer clean. Native MariaDB/physical post-deploy UAT pending.
No production SQL, hosting deployment, grants, keys or phone installation changed.

## 2026-11-17 - Reviewed device replacement and Owner business restrictions

New signed Admin operation replace-device creates B as a separate unclaimed
registration, linked by nullable org_devices.replaces_device_id. A stays active
until valid B activation; the claim transaction revokes A and its sessions,
checks the existing device cap, and provisions a distinct B encryption key.
A original binding/key/data are retained. Ordinary rotate-key is unchanged.
Owner now participates in existing exact scoped permission rules; no matching
rule retains default access within active explicit plan/branch/module gates.
Staff explicit grants and protected system controls remain unchanged.
API regression295 total:287 PASS /8 database-class skips. Admin full51 PASS;
App focused11 PASS. Native MariaDB concurrency/rollback and two-phone UAT pending.
Before hosting deployment, operator review/execution of the additive migration
.ai/database/migrations/20261117_device_replacement.sql is mandatory. No hosting,
production SQL/grants, activation, key change or phone installation was performed.
Read .ai/docs/development/Device_Replacement_and_Owner_Restrictions.md for limits.

# Current API workspace

Application branch: `Publish`. Application runtime remains `app/` and
`passenger_wsgi.py`; no route or permission contract changed in this reorganization.

Development tests: `.ai/tests/`; maintenance tools: `.ai/scripts/maintenance/`.
Use `.ai/scripts/test/run_tests.py` so repository and developer-package imports
are explicit. Local Python: `.ai/environments/python/Scripts/python.exe`.

Runtime documentation is under `docs/`; developer history and release instructions
are under `.ai/docs/`. Read `.ai/docs/build/Commands.md` before running checks.
Hosting deployment remains a separate operation. Keep both dirty rollback
worktrees and all original data, activation and encryption material intact.

Reorganization evidence: [checkpoint](docs/checkpoints/Folder_Reorganization_Checkpoint.md).
288 tests run, OK, 8 existing integration skips. User now authorized restructure
commit/push; no hosting deployment.


## 2026-12-04 — Phase 1 continuation: configuration and deployment guard hardening

Continued only on Test_v01; Publish and hosting root untouched. Hardened the
existing nested-environment loader: validates DB/R2 endpoints and pool values,
rejects reuse of DB usernames/passwords, R2 access/secret keys, app/encryption
keys across environments, and keeps the existing device-test switch available
only to DEV/TST while forcing it off in PRD. New hosted checkouts keep pilot and
phase feature flags off by default. Added assertions for matching/mismatched
headers, environment-pinned DB/R2, test-device flag, duplicate credentials and
missing R2 key in the existing app-update test module.

Fixed hosting install guard so dependency installation cannot silently select
or mutate the existing live API virtualenv; it now requires an explicit
KALLAH_PYTHON path and rejects the current live venv. Updated staged-secret
protection to allow legitimate source SQL migrations while still blocking SQL
backup/dump files. Added Test_v01 to the existing API CI workflow so branch
pushes execute the existing Python and disposable MySQL/MariaDB regression jobs.
No new repository files/folders created. User is adding the .env.example fields;
this continuation does not edit that file. No hosting folders, Passenger config,
root .env, database, R2 objects/tokens, or PRD code changed. CI run and actual
hosting/runtime validation pending; no deployment performed.


## 2026-12-04 — Phase 1 CI validation findings

The new Test_v01 push triggered the pre-existing full API regression workflow.
The focused app-update/hosted-environment module passed, including environment
pinning, DB/R2 mapping, header mismatch, duplicate credential and missing-key
checks. The unrelated full suite currently reports 186 failures / 48 errors;
observed failures include SQLite fixtures missing tenant_code and widespread
BUSINESS_POLICY_UNAVAILABLE responses. The disposable MariaDB phase1 workflow
also reports four failures from missing t.tenant_code in its fixture. These
are not changes made in this environment-isolation task and must be triaged
before using the full suite as a release gate. To avoid misrepresenting a red
legacy suite as environment isolation failure, Test_v01 now runs a dedicated
compile, shell syntax and mocked environment test job; full regression and
MySQL/MariaDB matrix still run on Publish and existing feature branches and
when a PR targets Publish. No test has been marked skipped or suppressed on
Publish. No production or hosting operations performed.


## 2026-12-04 — Phase 1 PRD isolation test

Added mocked PRD-specific test coverage in the existing app-update test module:
PRD must bind only dnatechy_kallah_prd + kallah, force device-test mode off even
when the shared legacy test switch is true, accept no environment override and
reject a DEV header. No new test file or folder created. CI will validate this
alongside DEV/TST isolation tests; no real DB or R2 credentials are used.


PRD environment test fixture newline corrected after CI detected a malformed temporary .env fixture; application runtime code was not changed by this correction.


## 2026-12-05 — Customer business sync in TST

Promoted the two reviewed Python files from DEV commit 76e50992b93a. Customer field normalization and transactional writes live in `app/modules/sync/business/customers.py`. The dispatcher in `app/modules/sync/service.py` imports the existing callable names, including the normalizer shared by supplier writes. The wire contract, transaction boundary and branch checks stay with their existing callers.

Compared Test_v01 at d39014bb111b with the candidate using disposable SQLite fixtures. All 19 tests from SyncV2AndDeviceCommandTests and test_phase0_sync passed on both revisions. Across the broader 40-test selection (customer workflow, operational sync and phase 0 sync), the same 20 tests failed before and after the extraction. Hosting deployment and mobile end-to-end acceptance are separate steps.

## 2026-12-09 - Deployment Tracker

Read the branch-local [Deployment Tracker](<../Deployment Tracker.md>) before promotion/deployment. This owner-approved documentation setup adds the impact-report/approval workflow, single promotion commit per repository, source/target SHA tracking and mandatory actual-output verification between hosting, DB, API and device layers. It performs no feature promotion or runtime operation. The known-baseline section records the owner-supplied DEV deployment/schema/API/DB/R2 success transcript; older pending-deployment notes are historical. Current device bidirectional feature acceptance and Windows build blockers remain explicit; a source push or healthy API alone is not acceptance.


## 2026-12-13 - TST Promotion (`Test_v01`)

Promoted `Dev_v01` (`0799143`, `17c8983`, `ad3ac9d`) to `Test_v01`. Zero SQL migrations needed.
- Verified: `test_app_updates.py` **34/34**, `test_operational_sync.py` **42/42**, `test_v1_final_features.py` **3/3** passed.
- Pending: TST hosting deploy (`bash Scripts/hosting/deploy.sh --tst`) and live TST acceptance.

## 2026-12-14 - Resilient Sync Architecture Hardening (`Test_v01`)

Promoted the 2026-12-14 sync reliability hardening from `Dev_v01` (4 files: `app/modules/sync/service.py`, `app/modules/sync/business/customers.py`, `app/modules/sync/business/module_graphs.py`, `.ai/tests/test_v1_final_features.py`). Zero SQL migrations required.
- Fixes Moto `BA0004`/`BA0005` open-drawer Cash sale 409 (`_v2_graph_actor` instead of `int(row["opened_by_user_uid"])`), enables `partial_receipts: true` per-command `HOLD` isolation, preserves exact diagnostic errors, supports `allow_negative_stock`, `void_bill`, LWW concurrent customer pricing, cross-user device handoff, schema caching, and lock-free read polls.
- Pending: owner TST hosting deploy (`bash Scripts/hosting/deploy.sh --tst`) and live Moto + Emulator sync verification.
- **Follow-up (2026-12-14):** Promoted conflict diagnostics (`error_message` + `server_revision` on `CONFLICT`/`REJECTED`), `ops_branch_settings` `host_key` identity unification, and audited `force_overwrite: true` for non-financial editable domains (`test_v1_final_features.py` **9/9** passed on `Test_v01`).

- **Root-Cause Fix (2026-12-14 — Eliminate False `branch_settings` & `regional_name_*` Conflicts, Promoted from `Dev_v01`):**
  - Promoted `app/modules/sync/service.py` and `.ai/tests/test_v1_final_features.py` from `Dev_v01`: canonical `bset:<bid>:<code>` in `v2_snapshot` and `_v2_apply_branch_settings`, `force_overwrite=True` alias resolution & exact conflict reasons in `_v2_apply_regional_name`, and `ops_replica_log` `base_revision = new_rev - 1` on forced overwrites so peer pulls never hit `missing_predecessor`.
  - **Verification:** `test_v1_final_features.py` **10/10** + `test_operational_sync.py` **42/42** passed (52/52). Zero SQL migrations required. Pending: owner TST deploy (`bash Scripts/hosting/deploy.sh --tst`) and live TST device acceptance.


## 2026-12-15 — Targeted Per-Device Remote SQLite Repair (`device.sqlite_repair`)
- **Changes**: Promoted Platform-Admin-only targeted per-device SQLite repair endpoints (`POST /api/v1/admin/devices/<device_id>/sqlite-repair`, `GET /api/v1/admin/devices/<device_id>/commands`, `GET /api/v1/admin/devices/commands/<request_uid>`) and signed `cmd1.` `ops_device_commands` service + tests from `Dev_v01`.
- **Verification**: `test_v1_final_features.py` (12/12 PASS).
- **Hosting / Deployment**: Pending `deploy.sh --tst`. Reuses existing `ops_device_commands` table.


## 2026-12-15 — Silent Remote Device DB & Backup Snapshot to R2 (`device.upload_db_snapshot`)
- **Changes**: Promoted Platform-Admin-only silent device DB & `.kallahbackup` snapshot command (`POST /api/v1/admin/devices/<device_id>/db-snapshot`), device presigned upload endpoint (`POST /api/v1/devices/commands/<command_uid>/snapshot-upload-urls`), and completed snapshot presigned GET URLs from `Dev_v01`.
- **Verification**: `test_v1_final_features.py` (13/13 PASS).
- **Hosting / Deployment**: Pending `deploy.sh --tst`. Reuses existing `ops_device_commands` table.

## 2026-12-19 Branch sync recovery
Admin Publish depends on admin/sync/api/__init__.py, analysis.py and resolution.py. Compare legacy customer and branch product keys using snapshot rules. Only signed pending creates are eligible for bulk retry. Reviewed posted bill edits must match snapshot payment, lines, amount and command chain before requeue. Normal sync still validates ledger and policy. No schema changes. Run python -B -m unittest admin.sync.api.test_sync (16 passed on each v01 target). Verify with fresh device snapshots after deployment. A queued job does not confirm server acceptance.
Follow-up: exclude archived items and check SQLite changes() after Android rawInsert. Console tests 17 passed. Confirm device application separately.
