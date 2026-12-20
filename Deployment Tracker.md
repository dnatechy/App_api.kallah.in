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

Repository: **dnatechy/App_api.kallah.in**; this checkout: **TST / Test_v01**. Ledger below belongs only to this branch.

| ID / date | Source | Target base | Target commit | Scope / approval | Verification |
| --- | --- | --- | --- | --- | --- |
| DOC-20261209-API-TST / 2026-12-09 | N/A (documentation setup) | Test_v01@dd8bd0e5db15ac614597474ae46b83f6f152592b | SELF:DOC-20261209-API-TST | Owner requested tracker in all three branches; docs only | Branch/remote baseline and documentation checks; no feature promotion or hosting/DB/device operation |

### Known feature baseline (before tracker setup; not a promotion approval)

- POS DEV `89664f724e9833128a8f26c638e40975760b78ed`; API DEV `1516da6d54453aec6fd00441f324de705ecea400`. Receipt designs/fonts/custom-font media prerequisites + common regional names/SQLite11/print modes form the candidate scope; future AI must recompute exact live diff. POS target release channel must remain target-specific. DEV migration `.ai/database/migrations/20261208_regional_names.sql` selects `dnatechy_kallah`; never run it unchanged against TST/PRD.
- Owner-supplied cPanel transcript (attachment `1cf8f09f-a0c7-4ff3-8e35-45471f5a1e4c`, `Pasted text.txt`) confirms DEV API `1516da6` deployed, regional table created, schema_max=11, API health/protected diagnostics/environment/DB/R2 checks and `DEV_DEPLOY_AND_MIGRATION_OK`. Earlier context saying this deployment is pending is historical; this evidence supersedes that status only.
- DEV APK 1.3.9+15 built; owner reports app print OK. New feature A <-> hosting <-> B, offline recovery/custom-font delivery and exact installed-version acceptance remain unverified. Windows build blocked by PDFium dependency download. Do not infer full G5/G6 PASS from printing or hosting health.
- This docs-only setup does **not** promote these features to TST/PRD and does not deploy anything. Historical sync tests do not prove current feature acceptance. Future promotion must resolve remaining DEV evidence, re-read all heads and obtain the scoped report approval.


### PROM-20261210-DEV-TST / 2026-12-10

- Source Dev_v01@5dd0bca2d9fb7c1960ee16c6ce754f2232210789; prior source baseline 2fdf531. Target Test_v01@78c5914090d91760977f96f8c5e076518ce0d319 -> SELF:PROM-20261210-DEV-TST-API. Companion POS source Dev_v01@508e05c9a5e8d8c1f96e958953673f6f51555ea6; one promotion commit per repository.
- Owner 2026-12-10: "athulam panatha na manual ah test paniten nee test ku move panalam". Owner reports manual DEV testing and explicitly requests immediate TST promotion without another preview/acceptance round; this overrides the earlier preview and exact automated DEV acceptance gate for this batch only. No fabricated per-case PASS or automated ACCEPTED run.
- Update app/modules/devices/system_sync.py: allow inventory.print_categories, inventory.product_print_rules and ext.feature_config in existing REPLICABLE_BRANCH_SETTING_KEYS. Reuses ops_branch_settings; no DDL/dependency/routing/schema change. Preserve target regional migration USE dnatechy_kallah_tst and all target-only docs/configuration.
- G0 PASS owner approval; G1 PASS 22/22 isolated System Sync tests + Python syntax + exact app source parity. G2/G3/G4 WAITING_OUTPUT; G5/G6 new target live acceptance NOT_STARTED. Deploy only through Hosting_v01's existing Scripts/hosting/deploy.sh --tst; no hosting operation performed locally. Do not chain next unverified layer before owner output review.
- Known source limitations preserved for TST testing: (1) voidPostedBill sends financial tombstones which the current API financial-graph guard rejects; local bill deletion is not proof of successful hosting/peer sync. (2) FeatureJsonStore uses inventory.products.update (not in InventoryFunctionKeys) and catches write failures / offline incompatibility by persisting locally as SYNCED without enqueuing; branch print-setting delivery is not certified. These need separate corrective work; this source promotion does not fix or certify them.


### PROM-20261210-DEV-TST - hosting checkpoint, 2026-12-10

- Owner cPanel evidence: attachment 49b5bd0d-aafd-42e9-aa49-08960c2a57ed/Pasted text.txt. Live TST fast-forward observed: 5840671 -> e2d7a87e32f766fcbf39daa1458a5f84c5dd7851. Promotion source is deployed; no repeat deployment requested.
- Staging: 34/34 app-update tests PASS; API import/health/protected diagnostics/environment/DB/R2 smoke PASS. Public direct/common DEV/TST/PRD health identities and PRD Android/Windows GET/HEAD update checks also passed in the supplied output. These read-only checks do not certify device sync or schema readiness.
- G2 source deployment observed, final common postcheck FAIL: root verify_api.py:87 calls probe for POST/PUT/DELETE on the GET-only PRD update lookup; probe:19 parses every non-HEAD body as JSON. Actual rejected method/status/body type is not reported. A synthetic HTML 405 reproduces the parser error locally, but does NOT prove hosting returned 405. No gateway/PRD fix or retry performed.
- set -e stopped the owner block before TST_SOURCE_DEPLOY_PASS and before root/DEV/PRD/shared-.env post-snapshot assertions. Original before/after isolation proof remains unavailable; a subsequent unchanged snapshot only covers the verification interval. G3 schema WAITING_OUTPUT (no SQL executed); G4 complete public verification WAITING_OUTPUT; G5/G6 BLOCKED by remaining gates.
- Next: owner runs one read-only verification block. Reuse every existing common verifier assertion; only accept a non-JSON method-rejection body when the exact GET-only update URL returns expected HTTP 405 for POST/PUT/DELETE, print method/status/content-type, and fail on every other unexpected non-JSON response. No source file edit, skipped status check, deploy, restart, SQL or key/data mutation. Review actual output before the next layer.
### PROM-20261212-CLOUD-RELEASE
Owner requested DEV -> TST after DEV BB0007 release reached its peer. Source Dev_v01@ff5d692889ac7f8bcb10669de90e11bf3e0b1824, prior promoted 5dd0bca, target Test_v01@6a4fa3567a59cad98f8cf1a7cf55da7ea7630b70. One TST commit adds selected sale/customer canonical record-check in app/modules/sync/routes.py and service.py, focused test_operational_sync.py regressions and corrects the existing 20261206_customer_item_prices.sql migration to target dnatechy_kallah_tst. No gateway/environment/secret changes. 38 isolated operational sync tests PASS. Hosting deploy, TST column execution and live device confirmation await owner cPanel results. Companion POS Dev_v01@c7d2b74afd67f6eedb9bc5347ae03c797aec2f7e.

### 2026-12-12 - TST record verification and sales sync promotion

DEV source 707f5a6b6f4af5d285bcbf088345834862798657. TST base 04d4384c7dc7372d0f3d6eafb4c338b0f020527f already contains the first record-check endpoint, held-bill regression and the TST-only migration. This update matches DEV comparison normalization, bounded difference details, the report-issue route, and branch locking on the changes feed. Affected runtime paths: app/modules/sync/routes.py and app/modules/sync/service.py.

38 isolated operational sync tests passed on TST source. Companion DEV POS source 478b1aaf15f9721fcd317c913f7e3fa8c35360bc includes the replay fix verified with BC0010 and BC0011 on two DEV emulators. Use the existing hosting deploy command with --tst, and verify the nullable ops_document_items.deleted_at_ms column on dnatechy_kallah_tst for revised held draft lines. Live TST deployment and device checks await cPanel output.


### PROM-20261212-DEV-TST-BILLING-PROFILE

Owner approved DEV to TST first, with PRD as a later step. API source Dev_v01@eeae347af887c2847e51582365cb403a6cac258e, target base Test_v01@2896b5b880ab5c130084aceb9f29f6e8bc1219a1. Promote app/modules/sync/business/customers.py, app/modules/sync/service.py and .ai/tests/test_operational_sync.py. Existing contact-name, display-name and address fields carry customer and supplier billing profiles, supplier snapshots preserve contact details, and older omitted fields retain the saved contact. No schema migration is required.

38 isolated operational sync tests passed on TST. Companion POS DEV source 3c6cc3e2291690dbd56b924bb9ae3af11800e44f. Hosting deployment and TST device/physical print confirmation remain pending. Deploy the new Test_v01 source using the existing Hosting_v01 --tst mechanism.


### PROM-20261212-BILLING - hosting checkpoint

Owner cPanel output confirms Test_v01@4b30f2311797c346ee59060bd7bf7a0eda207271 deployed via the existing gateway mechanism. 34 staging tests, local API/DB/R2 smoke and direct/common TST health passed. An independent TST public health probe also passed. Final common verification still fails while parsing a non-JSON PRD unsupported-method response. That check remains open. No SQL was required. POS Tst_v01@a9c2993fc32a65155248eaf85f12b806eeb702eb debug APK compiled successfully, with com.dnatechy.kallahpos.tst and ARM64/x86_64 verified. APK SHA256 2891a0da700a9ac9aa970138ae129dea9db4559d30b0b97c2b5f4ee08cc41809. Customer/supplier peer sync, print and owner acceptance on this TST build await device results before PRD promotion.

### PROM-20261218-SYNC-TST

Dev_v01@2992ecf to Test_v01 base db339d1 target SELF:PROM-20261218-SYNC-TST. Owner confirmed DEV deployment and three-device tests. Sync-only promotion. Ignore stale price evidence on void or edit and issue a receipt for a matching duplicate cancellation. 46 isolated API tests passed. TST hosting and live acceptance pending. No schema or release change.

### ADMIN-SYNC-TST-20261218
Dev_v01@e1c594443db82ee7e9d87dc22530cdc05b619ee9 -> Test_v01 base c4f56ad87768896be8c94ebd41cabde0534ee0bc, SELF:ADMIN-SYNC-TST-20261218. Previous sync source 2992ecf. Owner confirmed DEV browser login, status and analysis and approved TST. Admin web aec3d65477e8ae8d157250ff975004b2ff6e06d6, /tst/ only. Added scoped console, signed jobs and backup analysis. No SQL, POS, gateway or root website change. TST hosting and live acceptance pending. Roll back with reviewed revert and restore only the scoped web build.
Local console 9/9, operational 46/46, TST web build and ZIP verified. SHA256 8e4134ac37ca703449bad3aaaa373f7798e2685f182427c1dd6e4d2891ead95d.

### ADMIN-SSO-TST-20261218
Dev_v01@3fbb3253aef4519029e28fcc4c334e249c64b69a -> Test_v01@25237ae21c00bbaed9db03f302c8306e8b41fd98 SELF:ADMIN-SSO-TST-20261218. Owner confirmed DEV OTP/status/analysis. Scoped Admin issuer validation, sync UI/API layout and checkpoint fixes. Publish DEV source 97ee415. Hosting and cross-environment tests pending. No DDL.

### PROM-V02-API-20261219
Dev_v02@efdebeb3ad4ec902863e1db1f35837c5813608e3 -> Tst_v02 base Test_v01@ec5d32b653145a94bf4d5ea163d4aba0b15e9dff SELF:PROM-V02-API-20261219. Bill recovery, financial sync modules, scoped TST mail alerts, device probe timing, v02 checkout guards. TST installer and DB isolation retained. Combined API tests 111 PASS. No SQL. Owner approved Git migration. Live acceptance pending. Rollback by reviewed revert of this promotion.

### 2026-12-20 | Tst_v02 | Legacy Sales visibility
- Enforce the parent module for sales.* entries in legacy Sales groups without explicit module codes. Explicit modules still take precedence. No migration.
- 122 isolated tests passed including revoked visibility, branch overrides, conflict recovery and financial sync. Hosting rollout and live employee verification pending.

### 2026-12-20 | TST B49 snapshot review
- Both v02 candidates passed 124 isolated tests each. Compare setting: and bset: aliases for the same branch and revision. Report device upload failures separately from backup integrity failures. No stored ID changes.
- Live pre-fix TST B49 showed identical receipt template revision 6 under both IDs. Devices 5 and 8 reported 31 bills, no outstanding commands. Device 7 reported a socket failure. Deployment and live post-check pending.

### 2026-12-20 | Encrypted snapshot relay | HOLD
- TST 5554 reached the API after DNS recovery. Direct R2 upload still failed TLS. POS dashboard showed All synced. No evidence of a corrupt backup.
- Authenticated POST fallback for claimed, unexpired portable backups only (8 MiB). Server derives the scoped object key. No schema, shared settings or trust changes. Old clients keep direct upload.
- 114/114 isolated tests per branch in the relay regression run. Live DEV/TST rollout, backup comparison and remaining device gates pending. Shared verifier also contacts PRD.

### 2026-12-20 | Admin backup transport
- DEV gateway rejects binary POST and limits bodies to 2 MiB. Advertise 512 KiB JSON parts, keep direct R2 first. Check the command scope per part and digest before publishing. Temporary encrypted spool in the existing private hosting directory.
- No schema, shared gateway or role changes. Keep release on hold until live analysis and device checks.
