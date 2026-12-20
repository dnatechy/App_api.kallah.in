# Deployment Tracker

AI entry rule: **`migrate`, `promote`, `deploy` sonnaal mudhalil PREVIEW_ONLY.** Current source/target compare panni Tamil/Tanglish impact report koduthu owner approval vaanganum. Approval varum varai target files, commits, pushes, hosting, SQL, app release/install execute panna koodathu. Read-only inspection allowed. Existing explicit approval-ai adhe scope-kku marubadi ketka vendam.

## 1. Branch / environment map

| Repository | DEV | TST | PRD |
| --- | --- | --- | --- |
| mani-baskar/App_Kallah_POS | Dev_v01 | Tst_v01 | Prd_v01 |
| dnatechy/App_api.kallah.in | Dev_v01 | Test_v01 | prd_v01 |
| API URL | https://api.kallah.in/dev | https://api.kallah.in/tst | https://api.kallah.in/prd |
| Existing hosted database | dnatechy_kallah | dnatechy_kallah_tst | dnatechy_kallah_prd |
| R2 bucket | kallah-dev | kallah-tst | kallah |

Actual checkout/config mapping-ai read-only verify pannunga; secrets print panna vendam. Common gateway **Hosting_v01**, single shared `.env`, preserved **Publish** unchanged. Hosting root-ai child branch-kku switch panna koodathu. DEV -> TST -> PRD mattum; PRD promotion/deployment-kku separate explicit approval mandatory. Admin dependency irundhaal mattum owner-approved repo/branch-ai batch-la serkkavum.

## 2. Approval-kku mun impact report

1. Current branch instructions/context, indha tracker, Git status, existing deployment scripts padikkavum. Unrelated local changes preserve pannavum. Approved branch refs mattum fetch seithu source **full SHA**, target **full base SHA**, last accepted promotion source SHA pin pannavum. Baseline illai endraal adhai report pannavum; guess panna vendam.
2. Source/target tree diff + last accepted source-to-current source range + target-only changes compare pannavum. Latest commit mattum cherry-pick / entire DEV folder copy panna vendam. Renames, deletions, binary/assets, dependencies, migrations, permissions, tests, target environment differences include pannavum; EOL-only churn-ai semantic change-nu solla vendam.
3. Owner-kku keezhe ulla report Tamil/Tanglish-la kodukkavum. **Ella changed file paths-um** list aaganum; additions/deletions/new folders/dependencies/SQL explicit-a approve aaganum. Full reviewed manifest-ai commit body-lum retain pannavum.

| Required report | Enna sollanum |
| --- | --- |
| Batch ID / pinned route | Repo; source branch@full SHA -> target branch@full base SHA; previous accepted baseline |
| File impact table | ADD / UPDATE / REMOVE / RENAME; exact path; yen; before -> after behavior; app/API/DB effect and dependencies |
| Target protection | Target-only fixes eppadi preserve aagum; environment config/release channel/version differences; excluded changes and reason |
| Plan | Required tests/builds; schema/hosting/app deployment order; compatibility, data/downtime risk; backup/rollback plan |
| Approval | WAITING; concrete scope-ku owner approval reference/message; unresolved blockers |

Source/target head approval-kku piragu maarinaal diff refresh panni changed scope-kku approval vaangavum. Old approval-ai use panni silently extra changes serkka koodathu. Previous environment acceptance pending endraal next environment ready-nu solla koodathu.

## 3. Approved changes: one promotion commit

- Approved source state-oda required changes/dependencies ellam target-la integrate pannavum; target-only fixes, release channel, existing tracker history preserve pannavum. DEV `.env`, DB/R2 identifiers, credentials/key material target-kku copy panna koodathu. Unrelated cleanup/schema/collation/SP changes vendam.
- Tests pass aanadhum **implementation + tests + target tracker entry = ore squash promotion commit per repo per Batch ID**. POS/API separate repos; ore Git commit rendu repos-kku possible illai. Same Batch ID, repo-specific Tracker-ID, ovvoru repo-kum ore commit use pannavum. Commit body-la why, complete file manifest, source SHA, target base SHA, approval reference, actual validations include pannavum.
- Tracker `Target commit`-la **SELF:<Tracker-ID>** use pannavum; adhe ID-ai unique `Tracker-ID: <ID>` commit trailer-la podavum. Own SHA-ai adhe commit-kulla ezhudha mudiyadhu; fake SHA / adhukkaga second promotion commit vendam. Actual target SHA resolve: `git log -1 --format=%H --fixed-strings --grep="Tracker-ID: <ID>"`.
- Owner-approved target branch-kku mattum push; no force-push or published history rewrite. Cross-repo partial commit/push-ai PARTIAL-nu report pannavum; batch ready/deploy panna vendam. Source pushes, hosting deployment, DB migration, app install separate statuses.
- Deployment output approval-kku piragu varum; adharkana evidence update thevai endraal explicit **docs-only verification checkpoint**-a record pannavum; adhu second code-promotion commit alla. Pending gates-ai pass-nu fill panna vendam. Failures-ku required corrective commits-ai transparent-a link pannavum; single-commit wish-kaga published commit rewrite / failed checks hide panna vendam.

## 4. Mandatory layer gates: output confirm aanal mattum next

**Oru layer PASS + owner actual output-ai AI verify seitha confirmation illamal adutha layer-ku poga koodathu.** Error vandhaal adhe layer STOP -> fix -> rerun -> output verify. Previous environment ACCEPTED aagamal next environment promotion vendam.

| Gate | Evidence / next step condition |
| --- | --- |
| G0 Source + approval | Source/target pinned; Tamil/Tanglish file impact approved; previous environment accepted; rollback/backup readiness |
| G1 Target source | Required tests/build checks pass; one promotion commit per repo pushed; all approved dependencies accounted for |
| G2 Hosting deployment | Existing gateway deployment mechanism; exact target branch + deployed full SHA + environment confirmed from actual output |
| G3 Database | Target DB identity, pre-migration definition/backup readiness, required migration/table creation, post-migration schema/constraints/indexes/UID mapping/versioning/soft-delete checks pass; existing data retained |
| G4 API + DB + R2 | Actual target API health/import/version/environment, authenticated relevant endpoints and negative isolation checks, DB connectivity/schema readiness, R2 bucket access pass; no secret output |
| G5 App / devices | Correct target package/version; in-place update; activation/session retained; System/Business/Infrastructure Sync checked; A -> hosting -> B AND B -> hosting -> A, offline queue/reconnect/restart, pending recovery/no duplicates, changed feature/print acceptance verified |
| G6 Owner acceptance | Evidence references and remaining issues recorded; owner accepts this environment. App/Windows build failures or missing device evidence remain explicit blockers |

G2/G3 order-ai actual backward compatibility/deployment scripts-ku etrapadi approved report-la fix pannavum. Schema first thevai endraal G3 -> G2; **rendu gates-um verified aagamal G4/app update vendam**. Existing script deployment+SQL inseparable endraal ore bounded layer-a declare panni rendu evidence-um verify pannavum; later gates separate-a irukkanum.

### Owner run panna vendiya commands

- AI **ovvoru hosting/DB/API layer-kum** exact copy-paste-ready cPanel Bash block kodukkanum. Existing scripts/actual schema/path/venv/endpoint inspect pannitu target branch/SHA/API URL/DB/bucket assert pannavum; placeholders/guessed commands kodukka vendam. Next unverified layer commands-ai automatic-a chain panna vendam.
- Block fail-fast (`bash` + `set -euo pipefail` and explicit assertions); relevant HTTP status AND response/environment validate panni stage-specific PASS/STOP print pannavum. Failure-ai `|| true` pottu success-a maraikka vendam. Credentials shared `.env`/existing secure mechanism moolam mattum; keys/tokens/connection strings-ai print/paste panna vendam.
- DB migration SQL reusable-a Git-la approved path-il retain pannavum. Live target definition vs sync contract compare pannavum; FK canonical UID mapping, tenant/branch isolation, soft deletion, record version and identity resolution verify pannavum. Existing table-na definition validate pannavum; `CREATE IF NOT EXISTS` success mattum schema proof alla. Partial DDL rerun/recovery plan thevai; destructive drop/recreate vendam.
- **Owner block run panni actual output anuppanum; AI output padithu API/DB errors illai-nu evidence-based confirmation kodukkanum.** Source push / local mock tests / commands koduthadhu / "run panniten" mattum hosting success illa. Output missing-na WAITING_OUTPUT; error-na FAIL; next layer blocked. Owner already supplied valid output-ai repeat panna solla vendam.
- Current architecture/isolation retain pannavum. Shared `.env`, gateway, TST/PRD/Publish, existing data, device/license keys-ai unrelated-a touch panna vendam. Rollback target commit/app only as approved; DB data delete panna vendam, schema compatibility verify pannavum.

## 5. Tracking rules

Target tracker history-ai **append** pannavum; DEV tracker-ai target mela overwrite panna vendam. Oru batch-kku source repo/branch/full SHA, target branch/base SHA, target commit reference, file impact/approval reference, tests, migration path and every gate status/evidence irukkanum. Secrets/personal business data store panna vendam. Status values: NOT_STARTED / WAITING_APPROVAL / WAITING_OUTPUT / PASS / FAIL / BLOCKED / NOT_APPLICABLE (reason). `ACCEPTED` requires G6; Git push mattum completion alla.

New promotion row template: `Batch-ID | source repo/branch@full SHA | target branch@base SHA | SELF:<Tracker-ID> | scope + owner approval reference | G0..G6 statuses + sanitized evidence reference`. Detailed manifest/why/tests commit body-la; owner output transcript reference + verified observations tracker-la. Post-deploy checkpoint actual target SHA-ai resolve panni record pannavum. Ledger source SHA approval-time snapshot; later source development adhai maatra koodathu.

## 6. This checkout / ledger

Repository: **dnatechy/App_api.kallah.in**; this checkout: **PRD / prd_v01**. Ledger below belongs only to this branch.

| ID / date | Source | Target base | Target commit | Scope / approval | Verification |
| --- | --- | --- | --- | --- | --- |
| DOC-20261209-API-PRD / 2026-12-09 | N/A (documentation setup) | prd_v01@b46029de8cc46d2752cd9a61488affde401ff46a | SELF:DOC-20261209-API-PRD | Owner requested tracker in all three branches; docs only | Branch/remote baseline and documentation checks; no feature promotion or hosting/DB/device operation |

### Known feature baseline (before tracker setup; not a promotion approval)

- POS DEV `89664f724e9833128a8f26c638e40975760b78ed`; API DEV `1516da6d54453aec6fd00441f324de705ecea400`. Receipt designs/fonts/custom-font media prerequisites + common regional names/SQLite11/print modes form the candidate scope; future AI must recompute exact live diff. POS target release channel must remain target-specific. DEV migration `.ai/database/migrations/20261208_regional_names.sql` selects `dnatechy_kallah`; never run it unchanged against TST/PRD.
- Owner-supplied cPanel transcript (attachment `1cf8f09f-a0c7-4ff3-8e35-45471f5a1e4c`, `Pasted text.txt`) confirms DEV API `1516da6` deployed, regional table created, schema_max=11, API health/protected diagnostics/environment/DB/R2 checks and `DEV_DEPLOY_AND_MIGRATION_OK`. Earlier context saying this deployment is pending is historical; this evidence supersedes that status only.
- DEV APK 1.3.9+15 built; owner reports app print OK. New feature A <-> hosting <-> B, offline recovery/custom-font delivery and exact installed-version acceptance remain unverified. Windows build blocked by PDFium dependency download. Do not infer full G5/G6 PASS from printing or hosting health.
- This docs-only setup does **not** promote these features to TST/PRD and does not deploy anything. Historical sync tests do not prove current feature acceptance. Future promotion must resolve remaining DEV evidence, re-read all heads and obtain the scoped report approval.


### PROM-20261210-TST-PRD

- Tracker-ID PROM-20261210-TST-PRD-API. Source Test_v01@6a4fa3567a59cad98f8cf1a7cf55da7ea7630b70 -> prd_v01 base 1ec4befa4ea1014af5a917c531693b762a9011f8 -> SELF:PROM-20261210-TST-PRD-API; prior source baseline 5840671. Companion POS source Tst_v01@20a48cceddd0b665825a35a035aaa3db6053b771; one promotion commit per repository.
- Owner 2026-12-10 explicitly requested moving current TST to PRD and bypassing testing/release gates for this release while preparing the R2 publish process. This scoped override authorizes source promotion/process preparation without another preview or ACCEPTED run; missing tests are not fabricated as PASS. Existing branch/package/bucket/hash guards remain enabled. No R2 upload or live hosting operation is performed by this source task.
- app/modules/devices/system_sync.py: add inventory.print_categories, inventory.product_print_rules and ext.feature_config to existing replicable branch-setting allowlist. No DDL/dependency/auth/routing changes. Preserve PRD-specific regional migration USE dnatechy_kallah_prd and all target-only project/tracker history; never copy TST SQL database names to PRD.
- G1 PASS: 22/22 existing isolated System Sync tests (synthetic resources only), Python syntax and exact app-source parity; PRD SQL preserved. Deployment/schema/API/device evidence remains WAITING_OUTPUT/NOT_STARTED, not inferred from source push or TST observations. Deploy through existing Hosting_v01 Scripts/hosting/deploy.sh --prd only; root branch/shared .env/Publish unchanged. Current common postcheck's unsupported PUT response is 403 HTML rather than expected 405, still an open verifier mismatch; it is not fixed or silently labelled PASS here.
- Known source limitations carried unchanged: posted-bill soft deletion emits financial tombstones rejected by the current API; FeatureJsonStore can fall back to local SYNCED settings without queuing. Online peer sales/payment success does not certify these separate flows.

### PROM-20261212-TST-PRD-SALES-SYNC

The owner authorized this TST to PRD promotion and a one-release exception for manual release acceptance. Source Test_v01@2896b5b880ab5c130084aceb9f29f6e8bc1219a1 and target base prd_v01@d686ca7910cf405b119e71794acd36ba22aeccc0. Promote app/modules/sync/routes.py and service.py plus test_operational_sync.py for bill/customer record verification, bounded differences, Send Error reporting and serialized sync cursors. The existing 20261206_customer_item_prices.sql now targets dnatechy_kallah_prd. The hosting step checks the existing nullable ops_document_items.deleted_at_ms column and adds it if missing. The update routes depend on existing ops_revision_audit.

Three runtime/test files match their TST counterparts. All 38 isolated operational sync tests passed. Live PRD API and schema verification await cPanel output. Use the approved Hosting_v01 deployment command with --prd --approve-prd. Companion POS source is Tst_v01@78f52c1079f2d70be58ad639a5b321a2c62f1dd8.


### PROM-20261212-TST-PRD-BILLING-PROFILE

Owner approved TST to PRD migration of customer and supplier business/address profiles. API source Test_v01@6ca33e9b77aca4685787fc873f54a3b229148f72, target base prd_v01@22afe8ebe1c9fc89ee1e8c9877d3f5df4dc9e4b0. Runtime feature source is TST 4b30f23. Promote app/modules/sync/business/customers.py, app/modules/sync/service.py and .ai/tests/test_operational_sync.py. Existing canonical columns carry business/contact names and billing addresses. Supplier snapshots include contact metadata and older edit payloads preserve omitted metadata. No SQL is required for this feature.

All 38 isolated API sync regressions passed on PRD source. Feature files match TST ignoring line endings. TST hosting deploy at 4b30f23 and local smoke checks were confirmed by the owner, with the separate common method-check parse failure still recorded. Companion POS source Tst_v01@95d8ba114f55314f5c7be8db1f89a374f4af41d6. Live PRD deployment and device confirmation await owner output. Use Hosting_v01 Scripts/hosting/deploy.sh --prd --approve-prd before the app release.


### PRD billing profile - hosting confirmation

Owner transcript 99abfc11-7f3c-43b3-b59f-e0a30311b505 confirms API d3513e68fa8a936fadb4189267f4a7de3fc3bfe3 deployed. 34 staging tests, API import/health/protected diagnostics, environment, DB and R2 checks passed. Independent public PRD health returned 200 and report-issue returned AUTH_REQUIRED 401. Final common unsupported-method verifier still has the existing non-JSON parse failure.

Android release is pending. A concurrent external production publisher was detected after a second publisher started. The agent stopped its own publisher before upload. The shared local pubspec now reads 1.4.5+21. Verify the remaining publisher's actual APK version, staged manifest and signing identity before declaring publication complete. The last observed public PRD Android release remained 1.4.2+18.

### PROM-20261218-SYNC-PRD

Test_v01@c4f56ad to prd_v01 base ca9e38b target SELF:PROM-20261218-SYNC-PRD. Owner confirmed TST deployment and three-device tests. Sync-only promotion. Preserve price history on legacy voids and bill edits. Match peer cancellations against stored and current facts before issuing a second receipt. 46 isolated operational sync tests passed. PRD hosting and live acceptance pending. No schema or release change.

### ADMIN-SSO-PRD-20261218
Test_v01@ec5d32b653145a94bf4d5ea163d4aba0b15e9dff -> prd_v01 base 2d3a292a23865cc97c568afbc1f5b9b34c2f13d9 SELF:ADMIN-SSO-PRD-20261218. TST deployment and acceptance confirmed by owner. PRD issuer grants scoped Admin access subject to active phone checks. Sync console and private SQLCipher check. Website Publish source 3dccc40. No SQL. Live PRD verification pending.

### PRD-V02-api-01 / migration only / release HOLD
Tst_v02@6097530b2ed4b55d54d23f304401363cdc7756c9 -> prd_v02 from 2069afb2b70cc9c576202e3f8613b17b1105d194. Owner approved migration after B49 snapshots on four devices with zero differences. Conflict recovery and backup retries, sales, printing and background sync. Test devices used mixed builds. Stock and cross-branch live tests deferred. No public release or schema change. Rollback target 2069afb2b70cc9c576202e3f8613b17b1105d194.
