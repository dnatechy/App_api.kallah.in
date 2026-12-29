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

Repository: **dnatechy/App_api.kallah.in**; this checkout: **DEV / Dev_v01**. Ledger below belongs only to this branch.

| ID / date | Source | Target base | Target commit | Scope / approval | Verification |
| --- | --- | --- | --- | --- | --- |
| DOC-20261209-API-DEV / 2026-12-09 | N/A (documentation setup) | Dev_v01@1516da6d54453aec6fd00441f324de705ecea400 | SELF:DOC-20261209-API-DEV | Owner requested tracker in all three branches; docs only | Branch/remote baseline and documentation checks; no feature promotion or hosting/DB/device operation |

### Known feature baseline (before tracker setup; not a promotion approval)

- POS DEV `89664f724e9833128a8f26c638e40975760b78ed`; API DEV `1516da6d54453aec6fd00441f324de705ecea400`. Receipt designs/fonts/custom-font media prerequisites + common regional names/SQLite11/print modes form the candidate scope; future AI must recompute exact live diff. POS target release channel must remain target-specific. DEV migration `.ai/database/migrations/20261208_regional_names.sql` selects `dnatechy_kallah`; never run it unchanged against TST/PRD.
- Owner-supplied cPanel transcript (attachment `1cf8f09f-a0c7-4ff3-8e35-45471f5a1e4c`, `Pasted text.txt`) confirms DEV API `1516da6` deployed, regional table created, schema_max=11, API health/protected diagnostics/environment/DB/R2 checks and `DEV_DEPLOY_AND_MIGRATION_OK`. Earlier context saying this deployment is pending is historical; this evidence supersedes that status only.
- DEV APK 1.3.9+15 built; owner reports app print OK. New feature A <-> hosting <-> B, offline recovery/custom-font delivery and exact installed-version acceptance remain unverified. Windows build blocked by PDFium dependency download. Do not infer full G5/G6 PASS from printing or hosting health.
- This docs-only setup does **not** promote these features to TST/PRD and does not deploy anything. Historical sync tests do not prove current feature acceptance. Future promotion must resolve remaining DEV evidence, re-read all heads and obtain the scoped report approval.

### 2026-12-20 | Dev_v02 | Legacy Sales visibility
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


## 2026-12-27 · KALLAH VCard Studio · V05 DEV

Owner authorized the complete DEV dashboard, editing, preview/publish, QR stand activation and V05 Admin OTP as payment simulation. V05 base 24c5ef1b61aea894bed512d61be4dd8651cd0354. DEV child checkout had an existing Dairy overlay. Verified its app factory against the branch before applying the isolated mount. Outside the scope of this change are TST, PRD, the shared gateway, Admin mobile build, real payments and the protected live gallery.

- Core_Kallah_Backend v01 commit 3a21a843f78f28dd5b1624a710022478b0cc1a6f adds the dedicated DEV schema and checks. The API change only modifies app/__init__.py for the lazy DEV mount and adds vCard/ code, web UI, CLI, preparation scripts and tests. See vCard/README.md for the runbook.
- https://api.kallah.in/dev/api/v1/vCard/ supports 21 themes and one account with multiple profiles. A verified web order allocates a fresh ID. A sold QR stand requires a one-use key and an owner approval, preserving its preset plan. No prepaid checkout. Draft edits keep the current published snapshot online. Only first publication starts the clock. A one-time alias preserves the printed QR.
- Nine isolated tests passed locally and on hosting. Chromium at 320, 390, 768 and 1366 CSS pixels passed both paths with a test issuer. All 21 samples rendered at 390, 768 and 1366. External playback was not part of those offline checks. Hosted HTTPS gate, session, both private QA stand plans, samples t001 and t021, alias availability and Dairy health passed. 100 units in stock plus 2 QA-only sold units. No real OTP was issued. Owner Admin-device OTP acceptance WAITING_OUTPUT. No TST or PRD promotion.

## 2026-12-27 • V05 VCard domain and editing update

The owner confirmed vcard.kallah.in as the private DEV entry. The hosting update points that domain's index at a private copy of vCard/front.php. Only the fixed DEV upstream is enabled. Old DEV QR URLs forward to the site domain. The API gateway, app factory, Dairy, schema, TST and PRD were untouched. Backups are in the private release directories kv-card-28a and kv-card-28b. See vCard/README.md for configuration and rollback.

- vCard/__init__.py, store.py, model.py and starter.py handle the 30-minute absolute session, encrypted reuse of the verified phone for new approvals, isolated OTP deadlines, editable sample values, draft projection, image limits and metadata. Existing published versions stay unchanged. Check highlighted example fields before publishing.
- vCard/web now provides six-digit input, audience-specific professions, full-window navigation, click-to-edit fields, mobile quick editing, three compressed photo slots, a PNG tab icon and optional metadata. pack.py and metadata.py restore public post lookup, viewport-aware grid playback and external fallbacks. All 21 private HTML shells were regenerated. No customer images, keys or private theme assets in source.
- 13 backend tests passed locally and in the hosting virtual environment. Chromium loopback checks passed at 320, 390, 768 and 1366 pixels for the 21 themes, purchase and QR flows, edits, image upload, alias, publication and a muted test clip. Hosted HTTPS checked the private gate, session revocation, QR redirect, stand, gallery and templates. Two sampled Instagram posts returned playable sources and two required external viewing. Physical-device playback and real Admin OTP acceptance remain unverified. No payments, activation or test OTP requests against live accounts.

## 2026-12-28 · DEV VCard Shop

Customers had a receipt and no operator dispatch queue. The DEV Shop now lists digital, physical and combined orders once. Platform Admin can filter by status, search by receipt, VCard ID or tracking prefix, open an audited delivery address, add or hide products, change prices and mark parcels packed, dispatched or delivered. Owners see manual tracking updates in Shop → Orders. No payment capture or courier booking.

The existing scoped DEV browser sign-in and signed phone approval plus six-digit commit code apply. Keep API V05, Admin Dev_v01 and the Site_vCard v01 shop overlay together. Apply the two additive tables in studio/shop/operations.sql on VCard DEV only, after orders.sql. No shared environment or POS schema changes.

Tested using isolated SQLite fixtures with the original Platform Admin signed challenge and a temporary signing device, plus 37 Studio and Shop tests. Chromium at 320, 390, 768 and 1366 verified adding a photo, changing a price, hiding a product, searching a dispatch, updating tracking and reading the customer API. Three customer checkout paths passed per width using independent fixtures to respect the OTP cooldown. No real OTP or delivery. Flutter SDK unavailable here, so no new Flutter build, phone install or physical-device acceptance. Source verification is independent of hosting.

V05 DEV source only. Scope limited to app/modules/platform_admin/routes.py and service.py plus context documents. Deployment must retain all child-only overlays. TST, PRD, shared gateway, credentials, mobile and POS are excluded.

## 2026-12-28 · DEV Shop buyer lookup and product gallery

VC-SHOP-GALLERY | dnatechy/App_api.kallah.in V05@1e5f943e5c13f7a355ca54258ba0da16e3f1a825 | SELF:VC-SHOP-GALLERY-API | In-place DEV feature requested by the owner. Search verified mobile across orders, link WhatsApp and support product photos and videos. Update app/modules/platform_admin/routes.py plus the two existing context files and this ledger. Pair with Site_vCard v01 and App_Kallah_Admin Dev_v01. No migration, PRD/TST rollout, gateway, R2, Flutter or POS change.

Source tests passed on isolated data including CSRF, authentication, a signed gallery approval and 42 Studio / Shop tests. At commit time DEV hosting verification and owner acceptance are pending. Verify original checksums and keep backups of only affected files. Install the matching DEV Shop manager and customer bundle with these routes before the web console. Roll back those files together if required.

## 2026-12-29 · DEV VCard Shop QR inventory

VC-STAND | V05@7aa6e3612b33b4677f402fdcdcd38c8afe443d73 | SELF:VC-STAND-API | Owner requested in-place DEV Admin lookup, reveal/copy, sale and activation identity. Update app/modules/platform_admin/routes.py and service.py, .ai/project.md, .ai/ChatGPTHandBook.md and this tracker. Pair with Admin Dev_v01 and VCard Studio v01. Existing authenticated workspace, audit log and signed change review are required. Keep all stock and private exports in place. No migrations, gateway, TST, PRD, app builds or POS changes.

47 isolated regressions passed. Separate signed Platform Admin fixture passed. Preflight matched the seven previous hosted files against source, checked available keys in memory and verified retired key refusal. Deploy only the paired DEV files listed in the handbook. Preserve its private backup for rollback. Source results are separate from handset acceptance.

## 2026-12-29 · DEV Print Studio source

VC-PRINT | V05@7e18d4b2395daf8e4e35f8039045a678aaebae83 | SELF:VC-PRINT-API | Owner requested reusable artwork, batches, stock, orders and production accounting. Source only. Pair platform_admin routes.py and service.py with Admin Dev_v01 Shop UI and Site_vCard v01 Shop printing overlay. See updated project context and Shop README.

68 isolated vCard/Shop tests and 60 Admin tests passed, plus paired signed approval, downloads and browser checks. No environment changed. Pending DEV impact review, backup, dependency preflight, six additive vc_print_* tables in the isolated vCard database, paired hosting verification and owner acceptance. Keep inventory files and existing data on rollback. No promotion.

## 2026-12-29 · VC-PRINT DEV rollout

VC-PRINT-HOST | V05@838ab2207bebce8e351480975402ce22e6139a61 | SELF:VC-PRINT-HOST | Existing V05 DEV checkout at 18c7ebd947fdcac7c94ac74376003512d71fd155 with matching Shop overlay. Owner approved DEV rollout, six additive tables in dnatechy_vcard_dev and pinned dependencies. Matched expected installed API routes.py, service.py, vCard/shop/{__init__.py,manager.py} and Admin shop/{index.html,shop.js,shop.css}. Retain current overlays and gateway. Companion commits start from Site_vCard v01 d047185 and Admin Dev_v01 a696b2c. Protect old receipts and all existing stock. New gateway-compatible chunk and ZIP transfer tests passed. G0 approved. Runtime evidence pending at source checkpoint.

## 2026-12-29 · VC-PRINT-HOST deployment evidence

VC-PRINT-HOST | V05 base 838ab2207bebce8e351480975402ce22e6139a61 → 8f424fc5dc4eecf64e25aed673b65792bcc50c4a | Admin Dev_v01 9b3d0688bf2ba8df22becfe3f008c85af7de588d | Site_vCard v01 962c037342df56ceb679f95a701888baf9a94103 | SELF:VC-PRINT-HOST-EVIDENCE

- G0 PASS. The owner requested DEV hosting, the six tables and dependencies. Existing private overlays retained. Before deployment the installer matched source hashes and verified the private ten-table dump and original file copies.
- G1 PASS. The three release commits were pushed and verified. Local suites passed 60 Admin and 68 Shop/vCard tests. Isolated signed test, large upload and ZIP checks passed. DEV private wheel imports and decode passed.
- G3 PASS before G2. The restricted app account could not run CREATE. cPanel phpMyAdmin executed USE and six additive statements from Site_vCard studio/shop/printing.sql in dnatechy_vcard_dev. No grant changes. The app account verified all six InnoDB schemas, nullability, primary and unique keys and foreign keys. Deployment completed with unchanged legacy snapshots.
- G2 PASS. cPanel rollout output confirmed DEV V05 checkout 18c7ebd947fdcac7c94ac74376003512d71fd155 plus the eight hashed files from the exact source revisions above. Private release kv-print-1229b recorded backup, packages, qa, db, backend, signed, real, api, web and https PASS. Rollback restores only the scoped files, leaving the new schema and data in place.
- G4 WAITING_OUTPUT for enrolled-phone HTTPS acceptance. DEV health and vCard health returned 200. Anonymous orders, templates and original downloads returned 401. Browser reached Admin sign-in. Signed fixture and actual InnoDB rollback tests passed separately. Both categories passed link and stock runs with 12 decoded PNGs and four sale/payment flows. No persistent test rows. All 528 previous design previews and legacy data checks passed. R2 is outside this private file workflow.
- G5 WAITING_OUTPUT for physical scan and enrolled phone use. No app release, POS sync or device installation in scope.
- G6 WAITING_APPROVAL for owner acceptance. No promotion to another environment.

## DEV VC-PRINT-SESSION · 2026-12-29

In-place request from the owner to remove the per-template phone code. API V05 base b0095e4e9f44988d9fd2a247a9b7256e68fba78b paired with Admin Dev_v01 base cb7896761736ff7f819231a733a3e16bd61c97f6 and the current numbered template overlay. Update only the two existing platform_admin source files and three existing Shop files above, plus the platform test and context records. Scope is DEV Print Studio and the existing owner session. No promotion, dependencies, DDL or common hosting changes. Verify previous hashes and back up those five runtime files together. Install the API first, run isolated tests, then check the served UI, health and anonymous rejection. Restore the five files from the private backup on failure.

## 2026-12-29 · VC-PRINT-SESSION live in DEV

DEV Admin Dev_v01 c9ec14b0695c266e604f43a1ced87448ac6baa00 and API V05 cf91988ff976b4542b375afcbcc5602b6096b82c are installed. Verified the V05 checkout, prior file hashes and unchanged numbered template overlay. Rollback copies of the five files are stored privately in kv-print-session-29dec. The hosting-side isolated fixture passed create, update, archive, stale rejection, CSRF, scope, QR validation and audit with zero approvals. No real templates, orders or stock were changed. HTTPS returned the exact HTML, print.js?v=6 and shop.js?v=print2. Both DEV health endpoints returned 200. Anonymous template access and writes returned 401, including the new upload route with a 40 KB body. The browser showed the normal sign-in page. No live owner session or handset was used. No database migration, restart, TST or PRD change.

