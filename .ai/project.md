## 2026-12-07 — Promote verified Test_v01 (`dd8bd0e`) 26-domain v2 sync, auth refresh & RBAC updates to prd_v01

Promoted all reviewed backend changes from `Test_v01` (`dd8bd0e`, promoted from verified `Dev_v01` `ce28700`) onto `prd_v01` (parent `30f3b90`; prior production snapshot remains preserved on `Publish`):
- Complete 26-domain Business Sync v2 support (`app/modules/sync/business/module_graphs.py`, `app/modules/sync/service.py`, `app/modules/sync/business/customers.py`, `app/modules/business_counter/reports.py`) and customer/item pricing migrations (`.ai/database/migrations/20261205_business_replica_v2.sql`, `20261206_customer_item_prices.sql`).
- Auth session refresh & device registration hardening (`app/modules/auth/routes.py`, `app/modules/auth/service.py`, `app/modules/devices/service.py`): fixed HTTP 500 `chk_org_auth_max30` expiry constraint, device registration preservation across refresh/activation retries, and bound device/license proofs.
- Media/Voice RBAC hardening (`app/modules/media_sync/service.py`, `app/modules/voice_models/service.py`), Admin policy evaluation alignment (`app/modules/platform_admin/management.py`, `role_feature_batch.py`, `app/modules/phase1/service.py`), LOCAL DEV isolation guards (`app/core/config.py`, `app/core/database.py`, `app/integrations/r2.py`), CI workflow (`.github/workflows/phase0-api.yml` including `prd_v01`), and isolated unit test suites.

**Verification on `prd_v01`:**
- `python -m compileall -q app .ai/tests .ai/scripts/maintenance`: passed.
- Isolated CI suites (`PYTHONPATH=.;.ai/scripts`): `test_app_updates.py` (24/24), `test_pilot_schema_inspection.py` (6/6), `test_device_system_sync.py` (22/22), `test_operational_sync.py` (33/33), `test_dashboard_source_sync.py` (2/2), `test_phase0_sync.py` (12/12) — **99/99 passed**.
- Extra `test_admin_management_regressions.py`: 32/33 passed (1 pre-existing `str` `'2'` vs `int` `2` `display_order` formatting assertion failure in `test_module_catalog_metadata_requires_signed_approval`).
- Read-only Hosting PRD preflight (`verify_api.py --environment PRD` against `dnatechy_kallah_prd` / `kallah`): `API_IMPORT_OK`, `API_HEALTH_OK`, `API_PROTECTED_DIAGNOSTICS_OK`, `API_ENVIRONMENT_HEADER_OK`, `DATABASE_OK`, `R2_OK`, `API_LOCAL_SMOKE_TEST_OK`.
- `requirements.txt` matches `Hosting_v01` byte-for-byte.

**Pending Hosting Deployment:**
- Execute `cd ~/api.kallah.in && bash Scripts/hosting/deploy.sh --prd --approve-prd` on cPanel to pull `prd_v01` into the `/prd` checkout (note: `Hosting_v01` gateway `PRD_RELEASE_PENDING` hold behavior requires separate explicit owner instruction to lift if `/prd` live traffic is enabled).
- Optional additive PRD SQL columns (`dnatechy_kallah_prd`): `ops_document_items.deleted_at_ms` and `mst_customers.deleted_at_ms` (handled dynamically by `_v2_table_cols` when absent; all 86 base + 11 v2 tables already exist).

## 2026-12-05 — Owner-approved temporary shared MySQL account

All three hosted sectors may temporarily use the same MySQL username/password. DB selection remains pinned by server checkout and the three database names remain distinct. The existing suffixed DB_USER/DB_PASSWORD settings still support separate accounts later without code changes. Do not add a new environment file or flag. R2 credentials and application/encryption/signing keys must remain distinct across sectors. A shared DB account is not a database-grant security boundary; separate scoped accounts are recommended when the owner is ready. Source review only; live preflight and real-device tests pending.

## 2026-12-05 — Environment API mounting

Hosting_v01 routes marked activation to Dev_v01 (/dev, LD), Test_v01 (/tst, LT) or prd_v01 (/prd, LP). The process selects its DB and bucket from the private parent .env. Legacy root clients retain their previous bindings via a frozen Publish checkout. Public PRD releases accept the production bucket and legacy unmarked manifests. Environment preflight checks database identity, bucket, API identity and conflicting headers. The updated v2 test fixture includes the tenant code, branch code and registered platform read by session validation.

54 focused tests passed locally on this branch with synthetic providers, including update, identity, system sync, replay, branch isolation and v2 checkpoints. Look in Hosting_v01 for the common gateway, cPanel mount and rollback guide. Live resources, real devices and installers need hosting acceptance.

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

## 2026-12-09 - Deployment Tracker

Read the branch-local [Deployment Tracker](<../Deployment Tracker.md>) before promotion/deployment. This owner-approved documentation setup adds the impact-report/approval workflow, single promotion commit per repository, source/target SHA tracking and mandatory actual-output verification between hosting, DB, API and device layers. It performs no feature promotion or runtime operation. The known-baseline section records the owner-supplied DEV deployment/schema/API/DB/R2 success transcript; older pending-deployment notes are historical. Current device bidirectional feature acceptance and Windows build blockers remain explicit; a source push or healthy API alone is not acceptance.

## 2026-12-15 - Promote Reviewed `Test_v01` (`a96e270`) to `prd_v01`

Promoted owner-approved TST backend changes to `prd_v01` (zero new SQL migrations required; existing `dnatechy_kallah_prd` migrations preserved untouched):
- **v1 Final Update:** Customer price sync (`sales_document` in `V2_PAGE_DOMAINS["customers"]`), overall bill discount (new + post-sale edit), in-app feedback R2 upload (`app/modules/feedback/`), permission-first access (removed hardcoded role gates while keeping active branch assignment and Admin feature decisions enforced), and record repair endpoints.
- **OneDrive-style Resilient Sync Architecture & Open-Drawer Cash Sale Fix:** Fixed `int(row["opened_by_user_uid"])` crash on `system:user:<tid>:<uid>` in `app/modules/sync/service.py`, added `partial_receipts: true` per-command batch isolation, 60s non-SQLite table-column schema cache, lock-free read queries, `allow_negative_stock` branch policy in sales, `void_bill` transition, multi-device `mst_customer_item_prices` LWW resolution, cross-user offline queue handoff, `customers.py` numeric `host_key` guard, and `module_graphs.py` fixes.
- **Sync Conflict Root-Cause & Resolution Fixes:** Enriched `CONFLICT`/`REJECTED` receipts with exact `error_message` + `server_revision`; canonical `bset:<bid>:<code>` in `v2_snapshot` and `_v2_apply_branch_settings`; audited `force_overwrite: true` on non-financial editable domains (including regional-name alias resolution); recorded `base_revision = new_rev - 1` and canonical `aggregate_uid` in `ops_replica_log` on forced overwrites so peers pull cleanly without `missing_predecessor`.
- **Verification:** `test_v1_final_features.py` **10/10**, `test_operational_sync.py` **42/42**, `test_app_updates.py` **34/34**, `test_device_system_sync.py` **22/22** — total **108/108 PASS**.
- **Pending:** Owner PRD hosting deploy (`cd /home/dnatechy/api.kallah.in && bash Scripts/hosting/deploy.sh --prd`) and live PRD multi-device acceptance.


## 2026-12-15 — Targeted Per-Device Remote SQLite Repair (`device.sqlite_repair`)
- **Changes**: Promoted Platform-Admin-only targeted per-device SQLite repair endpoints (`POST /api/v1/admin/devices/<device_id>/sqlite-repair`, `GET /api/v1/admin/devices/<device_id>/commands`, `GET /api/v1/admin/devices/commands/<request_uid>`) and signed `cmd1.` `ops_device_commands` service + tests from `Dev_v01`.
- **Verification**: `test_v1_final_features.py` (12/12 PASS).
- **Hosting / Deployment**: Pending `deploy.sh --prd`. Reuses existing `ops_device_commands` table.


## 2026-12-15 — Silent Remote Device DB & Backup Snapshot to R2 (`device.upload_db_snapshot`)
- **Changes**: Promoted Platform-Admin-only silent device DB & `.kallahbackup` snapshot command (`POST /api/v1/admin/devices/<device_id>/db-snapshot`), device presigned upload endpoint (`POST /api/v1/devices/commands/<command_uid>/snapshot-upload-urls`), and completed snapshot presigned GET URLs from `Dev_v01`.
- **Verification**: `test_v1_final_features.py` (13/13 PASS).
- **Hosting / Deployment**: Pending `deploy.sh --prd`. Reuses existing `ops_device_commands` table.

## 2026-12-19 Branch sync recovery
Admin Publish depends on admin/sync/api/__init__.py, analysis.py and resolution.py. Compare legacy customer and branch product keys using snapshot rules. Only signed pending creates are eligible for bulk retry. Reviewed posted bill edits must match snapshot payment, lines, amount and command chain before requeue. Normal sync still validates ledger and policy. No schema changes. Run python -B -m unittest admin.sync.api.test_sync (16 passed on each v01 target). Verify with fresh device snapshots after deployment. A queued job does not confirm server acceptance.
Follow-up: exclude archived items and check SQLite changes() after Android rawInsert. Console tests 17 passed. Confirm device application separately.

## B97 Admin comparison
Admin sync API GET hosting now mirrors snapshot fallback keys for units, categories, branch products and product regional revisions. Recovery eligibility unchanged. Read-only PRD backup replay 143 to 0 revision differences. Isolated CatalogTests passed. Full suite blocked locally by missing Flask. Deployment and browser acceptance pending. No DB or POS changes.
