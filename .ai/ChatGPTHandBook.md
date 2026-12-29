## 2026-12-29 · VC-PRINT-SESSION live in DEV

DEV Admin Dev_v01 c9ec14b0695c266e604f43a1ced87448ac6baa00 and API V05 cf91988ff976b4542b375afcbcc5602b6096b82c are installed. Verified the V05 checkout, prior file hashes and unchanged numbered template overlay. Rollback copies of the five files are stored privately in kv-print-session-29dec. The hosting-side isolated fixture passed create, update, archive, stale rejection, CSRF, scope, QR validation and audit with zero approvals. No real templates, orders or stock were changed. HTTPS returned the exact HTML, print.js?v=6 and shop.js?v=print2. Both DEV health endpoints returned 200. Anonymous template access and writes returned 401, including the new upload route with a 40 KB body. The browser showed the normal sign-in page. No live owner session or handset was used. No database migration, restart, TST or PRD change.

## 2026-12-29 · DEV Print Studio template saves and deletes

The owner requested no phone prompt or one-time code per template during large editing sessions. The existing signed-in DEV Platform Admin browser can create, update, duplicate and archive templates using POST /vcard-shop/print/template. The server sets the resource and operation. Only the editor and the validated, versioned template renderer are in scope. Session, CSRF, owner and DEV checks, audit, QR verification, original assets, template numbering, conflict handling and batch history remain. Delete requires a confirmation click and archives the template. The other print operations including bulk generation, sales and payments still need signed approval. The original signed endpoint remains compatible with older clients. A new five-minute budget per editor operation separates previews, saves and upload chunks from approval attempts.

The paired rollout updates API V05 app/modules/platform_admin/{routes.py,service.py} and Admin Dev_v01 web/shop/{index.html,shop.js,print.js}. The existing Site_vCard v01 e451aff97fecb009aede06bcccc0804847169040 overlay is unchanged. No migration, gateway, dependency, app installation, TST or PRD change.

Isolated results before hosting. 61 API and 71 vCard/Shop tests passed. Another fixture passed 132 template creations, one edit and 132 archives with 265 audit records, no approval rows, preserved PNGs and stale-write rejection. The signed workflow suite still passed. Chromium with a local Flask test client passed desktop and mobile saves, numbered edits, duplication, cancel and confirm delete, filter retention and large uploads.

## 2026-12-29 · Print Studio deployed to DEV

Open https://admin.kallah.in/dev/shop/#print/library with the registered DEV Admin phone. This deployment replaces the earlier source-only status. The DEV Shop uses App_Kallah_Admin Dev_v01 9b3d0688bf2ba8df22becfe3f008c85af7de588d (web/shop/index.html, shop.js, print.js and print.css), App_api.kallah.in V05 8f424fc5dc4eecf64e25aed673b65792bcc50c4a (app/modules/platform_admin/routes.py and service.py) and Site_vCard.kallah.in v01 962c037342df56ceb679f95a701888baf9a94103 (studio/shop/artwork.py and printing.py deployed under the DEV vCard/shop overlay). Hosting retains its existing V05 checkout and companion overlays. Avoid resetting it.

The approved backup is in the private kv-print-1229b release folder. Its rollback action verifies file hashes and restores the prior files, retaining the database and assets. Installed Pillow 12.3.0, qrcode 8.3.1 and zxing-cpp 3.1.1 under the private DEV vCard print-python-v1 folder. Applied studio/shop/printing.sql in dnatechy_vcard_dev via cPanel. No database grant, gateway, shared environment, TST or PRD change.

Verified all six InnoDB definitions, 61 columns, six foreign keys and unique indexes. On hosting, 67 isolated tests passed. One Node-dependent test skipped there and passed locally. The paired signed test used a temporary device fixture. Two isolated transactions on the actual DEV DB exercised pasted links and new Visiting IDs for both categories, checked activation key lookup for temporary stock, ID filenames, 12 decoded PNGs in four ZIPs, sales, stock transitions and payments. Both transactions rolled back. Original card, product, order and dispatch fingerprints matched. All 528 original design previews passed CRC and WebP checks. HTTPS delivered the five matching Admin files, both health checks passed and protected reads rejected anonymous access. Browser verified the DEV sign-in page. Pending owner acceptance with an enrolled phone and physical print scan. No handset build or install.

## 2026-12-29 · Print Studio DEV rollout approval and transfer checks

The owner approved installing the three pinned Python packages, adding the six isolated vc_print_* tables and deploying the paired Print Studio files in DEV. The existing shared gateway and other environments stay untouched. The previous Shop and API file hashes matched hosting. API V05 checkout carries a private overlay. Do not reset the checkout. Include chunk handling in routes.py and printing.py, browser ZIP support in print.js and the isolated wheel path in artwork.py. The scoped Flask check verified exact reassembly and normal request rejection. 60 API and 68 vCard/Shop tests passed alongside an 85 MB, 100-entry ZIP comparison. See the DEV deployment evidence for subsequent live status.

## 2026-12-29 · VCard Print Studio · DEV source

Operators needed one PNG placement per QR or keychain design, reusable across new stock, pasted links and existing orders. Open /dev/shop/#print/library after the coordinated deployment. Print Studio adds an editable QR overlay, normalized JSON, versioned private originals, design filtering, scan-verified PNGs, streamed ZIPs and resumable batches of 1–1,000. Stock creation is independent of sale. Orders and QR Inventory can open the generator directly. The separate production ledger records manual marketplace, local and dealer orders, receipts, fees, delivery, supplier cost, later payments and balances. It never charges a customer or imports external orders.

Pair App_Kallah_Admin Dev_v01 web/shop/{index.html,shop.js,print.css,print.js}, App_api.kallah.in V05 app/modules/platform_admin/{routes.py,service.py} and Site_vCard.kallah.in v01 studio/shop/{artwork.py,printing.py,printing.sql,print-requirements.txt}. The gateway limits transfers to 2 MiB per request and 64 MiB per response. Use encrypted, session-bound upload chunks for large PNGs and browser ZIP assembly above 48 MB. A signed approval still binds the original bytes. Use DEV-only print-python-v1 for the pinned wheels. Writes retain the signed phone challenge and six-digit browser commit. Old shop routes have no renderer dependency. Preserve private stock CSVs and all existing overlays. Deployment, storage, rollback and test steps are in the Shop README.

Passed 68 isolated vCard/Shop tests, 60 Admin tests, the paired signed Flask check, JavaScript syntax checks, an overlay build and a Chromium walkthrough at 1366 and 390 px using fixture data. Tests cover 100 new IDs and independent ZIP scans, 100 pasted links with resume, 2400 × 3600 at 600 DPI with unchanged pixels outside the QR, stale sales, overpayments, and original checkout. Linux x86-64 CPython 3.10 wheels were resolved separately. The tests ran locally with SQLite and temporary signing keys.

Pending owner-approved DEV rollout with a private backup, the six additive vc_print_* tables in the dedicated vCard DEV database, Python dependencies and verified paired files. Check real MySQL locking, web server upload limits, disk and memory, enrolled phone confirmation and a physical scan. No hosting, SQL migration, real stock, sale, device, TST, PRD or shared gateway action in this change.

## 2026-12-29 · VCard Shop QR Inventory on DEV

Open https://admin.kallah.in/dev/shop/#inventory with the existing scoped browser login. Operators can search a printed Visiting ID or prefix, paste a KALLAH scan link and filter by plan or state. Select one row for its batch, term and sale reference. In stock and Sold allow audited, rate-limited key reveal from the private batch CSV after matching the stored verifier. The browser hides it on close, tab change or after 30 seconds. Copy uses the system clipboard. Activated and Voided keys stay retired. Never put exports, key values, phones or private configuration in Git.

Mark as sold requires a unique order-line reference and the existing signed Admin phone confirmation. Only an unassigned stock row can change to sold. An approved sale enables the prepaid claim. The term still begins at first publish. Activated by uses the verified owner ID, encrypted mobile where available and a separately labelled published name. An older activated account with no stored contact can populate it at the next verified login. Website purchases are excluded.

Paired deployment uses App_Kallah_Admin Dev_v01 web/shop/{index.html,shop.css,shop.js}, App_api.kallah.in V05 app/modules/platform_admin/{routes.py,service.py} and Site_vCard.kallah.in v01 studio/shop/{manager.py,checkout.py}. The latter installs as vCard/shop/{manager.py,__init__.py} in the DEV overlay. Requires the existing vc_order_contacts and private stand batch files. No schema change. Install matched files with checksum checks and a private backup. Restore the same seven files together for rollback. Preserve other overlays.

Verification before release: 47 isolated Studio and Shop tests passed with the existing DEV sample assets. A Flask fixture exercised browser scope, CSRF, key audit, signed phone confirmation, claim and replay refusal. The unrelated sync registration was stubbed locally. A DOM test with stubbed API and clipboard covered the inventory tab, URL search, paging, filters, reveal, copy, hiding, sale, owner and sign out. DEV read-only checks verified matching keys and retired access. A physical phone login and real stock mutation were not part of testing.

## 2026-12-28 · DEV Shop buyer search and product galleries

Operators could only find receipts by ID or tracking. Web Shop now sends searches in the body of a CSRF-protected POST to /vcard-shop/orders. A complete Indian mobile number matches one verified account across digital, physical and combined orders, including older receipts. The results and counters share the same search. Prefix a numeric tracking reference with # to disambiguate. An audited receipt offers separate phone and WhatsApp links. Opening chat leaves sending to the operator.

Products support one to five ordered WebP photos and up to three YouTube links. The editor uses /vcard-shop/product-approval for the existing signed approval flow. The 60,000 byte request limit is scoped to that handler. The platform's other handlers retain 32,768 bytes. Administration and checkout share the original product record. The cover remains compatible with the original single-image client. Only digests go to the phone for image approval.

Verified 42 Studio and Shop tests, paired signed admin route tests and JS syntax. Chromium at 320, 390, 768 and 1366 pixels exercised search and filtering, contact targets, signed product creation and edits, gallery display, the player URL and fallback, dispatch and all three checkout paths using isolated fixtures. The unrelated sync registration was stubbed locally. External playback, physical device acceptance and real approvals were excluded. No schema, credentials, app build or POS changes.

The changes in app/modules/platform_admin/routes.py depend on Site_vCard v01 studio/shop/manager.py and App_Kallah_Admin Dev_v01 web/shop. Keep the DEV child overlays and existing phone approvals in place.

## 2026-12-28 · DEV VCard Shop

Customers had a receipt and no operator dispatch queue. The DEV Shop now lists digital, physical and combined orders once. Platform Admin can filter by status, search by receipt, VCard ID or tracking prefix, open an audited delivery address, add or hide products, change prices and mark parcels packed, dispatched or delivered. Owners see manual tracking updates in Shop → Orders. No payment capture or courier booking.

The existing scoped DEV browser sign-in and signed phone approval plus six-digit commit code apply. Keep API V05, Admin Dev_v01 and the Site_vCard v01 shop overlay together. Apply the two additive tables in studio/shop/operations.sql on VCard DEV only, after orders.sql. No shared environment or POS schema changes.

Tested using isolated SQLite fixtures with the original Platform Admin signed challenge and a temporary signing device, plus 37 Studio and Shop tests. Chromium at 320, 390, 768 and 1366 verified adding a photo, changing a price, hiding a product, searching a dispatch, updating tracking and reading the customer API. Three customer checkout paths passed per width using independent fixtures to respect the OTP cooldown. No real OTP or delivery. Flutter SDK unavailable here, so no new Flutter build, phone install or physical-device acceptance. Source verification is independent of hosting.

app/modules/platform_admin/routes.py registers the scoped reads. service.py delegates only vcard-products and vcard-dispatch to the installed VCard manager. DEV-only environment and role checks gate reads, stages and commits. Image data stays out of phone summaries. The signed payload retains its digest. Do not roll the whole API branch over the deployed child. Deploy these two modules only after verifying the installed originals and the companion overlay. A transaction gap between the platform and vCard stores is guarded by revision and last approval ID. On interrupted saves check both the order and the approval before retrying.

## 2026-12-19 - DEV posted bill stock reconciliation

POS retires the original lines and preserves their inventory movements. Check the scoped document's original line and movement identities before accepting a price edit or a quantity increase. Only the incremental stock is new. Keep missing history, excess stock and unsupported decreases held for review. Original posting still requires exact line evidence. No migration or manual re-entry.

123 local tests passed including repeat delivery and peer pull. Tablet POS-C0013-e97737 showed one stock mismatch and four later updates waiting. Live retry remains unverified.

## 2026-12-19 - DEV sync module map

Keep existing routes and public service calls. No SQL, new credentials or client contract changes.

| Change | app/modules/sync/ |
| --- | --- |
| Request handling, partial receipts, changes, checkpoints | service.py |
| Protocol and stream limits, branch scope, identity, permissions | replica_contract.py, replica_store.py, replica_policy.py |
| Branch settings and regional names, inventory, suppliers and CRM | business/branch.py, inventory.py, partners.py |
| Validate and map financial graphs, ledgers, canonical reads | business/finance/graph.py, validation.py, mapping.py, ledger.py, projection.py |
| Apply sales, payment, cash and credit writes | financial_sync.py |
| Signed recovery, record checks, alerts | snapshots.py, record_recovery.py, sync_alerts.py |

112 local tests passed. Owner confirmed receipt of the DEV test email on 6e8e0aa. Recurring cron delivery is unverified. The updated structure still needs a DEV deploy and live check.

## 2026-12-19 - DEV sync isolation and alerts

Dev_v01 holds an invalid command body or a database constraint failure after scope verification in partial batches. Independent operations continue. Financial writers moved to financial_sync.py. Only read-only console status probes now wait 30 minutes for Android jobs. The web page still stops waiting earlier. Check again for a later reply.

After DEV deploy, run from the hosted dev directory with the shared Python 3.10 virtualenv. Replace the example address. First confirm delivery with test=True, then schedule the second command every five minutes in cPanel.

```sh
python -B -c "import passenger_wsgi; from app.modules.sync.sync_alerts import deliver; deliver('owner@example.org', test=True)"
python -B -c "import passenger_wsgi; from app.modules.sync.sync_alerts import deliver; deliver('owner@example.org')"
```

Cron reads the last 24 hours of sync reports, conflicts/rejections and expired unanswered console probes. Local sendmail submits a grouped digest. Per-branch and reason cooldown is one hour. Private watermarks live under ~/.kallah-private/sync-alerts. No shared env or hosting schema changes. A disconnected device cannot report until it reconnects.

98 local API checks passed. Live deploy, email receipt and three-device acceptance pending.

## 2026-12-18 - Validate scoped browser sessions at the original Admin API

Scoped browser OTP issuer controls environment access. PRD may enter DEV or TST. Lower environments cannot enter PRD. Require an active matching enrolled key and local session with CSRF, recheck issuer over fixed HTTPS and revoke on logout. Legacy and mobile authentication stay separate. 13 isolated console tests passed with mocked cross-host responses. Hosting connectivity, same key enrolment, staged acceptance and production promotion pending. Website Publish 97ee415.

## 2026-12-18 - Separate Admin sync API and UI and isolate scoped logins

Split admin/sync/api and admin/sync/ui. Platform Admin routes and service separate scoped cookies from the root site and each environment. Ignore foreign and reset checkpoints, show all queued edits, prevent stale green comparisons. DEV installer checks previous ZIP and preserves a private rollback folder. Requires matching Admin web v2 build. 11 console, 46 operational and 12/14 platform tests passed. Two pre-existing key rotation failures remain. JS mismatch and upgrade backup tests passed. DEV hosting, devices and acceptance pending.

## 2026-12-18 - Admin sync console (DEV)

New admin/ sync console plus platform_admin/routes.py registration. Branch-scoped signed probes, portable R2/SQLCipher backup comparison, exact pending retries and selected master conflict choices. No financial overwrite. The standalone web assets ship under each approved Admin environment alongside its Flutter build. 9 console and 46 operational tests passed. The Admin suite passed 12 of 14 with the same two key-rotation failures on the clean baseline. JavaScript smoke and installer syntax passed. No live SQLCipher, OTP, deployment or recovery acceptance. See admin/README.md.

## 2026-12-18 - Edited and voided sale recovery (DEV)

Older clients attach remembered prices to voids and reassigned bills. The DEV writer ignores void price hints and limits active edit rates to the current customer and active item/price evidence. It rejects foreign sale references. A second device cancelling the same preceding revision receives its own replayable receipt only when the already-cancelled sales, line, payment and linked stock facts match the stored event and current projection. No second feed entry or ledger mutation. Other mismatches remain conflicts.

Operational sync tests 46/46 passed with disposable databases, including retired lines and two-device retries. No schema change. Hosting rollout and real device replay remain unverified. Check accepted receipts separately from change events because a matching duplicate has a null change sequence.

## 2026-12-13 - Owner single-record repair (DEV)

POS can preview and confirm a Sales bill or Customer repair via the existing record-check route. The timed confirmation binds the owner, scope, local payload and hosting preview. One transaction uses existing writers, publishes the peer event and writes a manual_record_repair audit with before/after evidence. Retry returns the same receipt. Stale previews, unrelated records and attempts to rewrite immutable posted evidence are rejected. No schema migration. Operational sync suite passed 42 tests, and the final evidence-omission guard passed all four focused repair tests. DEV deployment and live acceptance remain pending.

## 2026-12-12 - Held bill checkout transition

Two isolated financial sync tests verify that an unchanged draft posts without an item tombstone column and the peer feed delivers POSTED for the same UID. If edited lines require tombstones, the existing writer rolls back and keeps the draft when the column is absent. After the fixture adds the column, resending the original operation posts once without duplicate payments. Use the existing per-environment migration contract for any confirmed missing column. Updating only ops_documents.doc_status in SQL cannot create a financial sync event. This commit changes tests and documentation only.

## 2026-12-11 - DEV single-record sync verification

Authenticated `POST /api/v1/sync/v2/record-check` validates activation, installation, branch, epoch and the enabled business domain. It reads one customer master or one sales graph, compares hosting records against the portable POS copy, and can return canonical data for a newer revision. Sale verification reads physical bills, lines, payments, inventory movements and the linked evidence without trusting an APPLIED receipt. App and API must both have this feature for the cloud action to verify a record. The write path remains the normal signed/idempotent commands endpoint.

Verified 13 synthetic FinancialSyncV2Tests, including mismatched customer fields, a wrong branch, an absent bill and a missing payment behind an existing receipt. DEV hosting/device acceptance remains pending. No schema migration is needed. The first supported domains are customer and sales_document.

## 2026-12-06 — Full LOCAL DEV Sync Audit & P0–P3 Implementation (Dev_v01)

Paired with POS `v1.0.1` and Admin `Dev_v01`. Implemented canonical v2 graph replication for all 12 extended modules (`app/modules/sync/business/module_graphs.py`), enabled all 26 domains dynamically gated by branch policy/schema in `app/modules/sync/service.py`, added `scanned_through` checkpoint advancement and bounded snapshot overflow protection (`413 SNAPSHOT_TOO_LARGE`), and enforced cross-tenant `mst_units` protection, `allow_negative_stock` policy checks, `work_items` approval RBAC, and Media/Voice RBAC + R2 ETag manifest optimistic concurrency (`app/modules/media_sync/service.py`, `app/modules/voice_models/service.py`). Fixed `role_feature_batch.py` 3-arg `m.bump(...)` and active-license queries, and `management.py` `role_defaults` evaluation.

Live dual-emulator verification on LOCAL DEV (`192.168.1.4:8443/dev`, MariaDB `192.168.1.13:3306/dnatechy_kallah`, R2 `kallah-dev/local-dev/`) also uncovered and resolved two real-world MariaDB/POS contract mismatches: (1) `char(36)` `client_record_id` overflow on 37-char POS UIDs (`cust-<32hex>`) fixed via deterministic UUID5 mapping in `customers.py`/`module_graphs.py` while keeping full `entity_uid` in `syn_replica_identity` and `v2_snapshot`, and (2) `_v2_graph_actor` / `_v2_actor_matches` rejecting POS's `system:user:<tid>:<uid>` identity on `fin_cash_sessions`. End-to-end verified across both emulators (`275/275 APPLIED`, `0 non-applied`, `0 pending`, R2 media sync, offline cold-restart recovery, and 12/12 extended module domains on Local MariaDB). Automated unit suites passed (`test_operational_sync`: 33/33, `test_device_system_sync`: 22/22, `test_app_updates`: 24/24, `test_admin_feature_plan_role_permissions`: 3/3, `test_admin_role_feature_batch`: pass).

Scope boundary: LOCAL DEV verified only; Hosting DEV deployment, TST promotion, and PRD promotion remain pending explicit owner approval. No hosted DB, `Hosting_v01`, `Test_v01`, `prd_v01`, or `Publish` files modified.

## 2026-12-05 — Owner-approved temporary shared MySQL account

All three hosted sectors may temporarily use the same MySQL username/password. DB selection remains pinned by server checkout and the three database names remain distinct. The existing suffixed DB_USER/DB_PASSWORD settings still support separate accounts later without code changes. Do not add a new environment file or flag. R2 credentials and application/encryption/signing keys must remain distinct across sectors. A shared DB account is not a database-grant security boundary; separate scoped accounts are recommended when the owner is ready. Source review only; live preflight and real-device tests pending.

## 2026-12-05 — Existing DEV binding compatibility

Owner confirmed the existing unscoped keys and legacy default database belong to DEV. The hosted configuration allows the existing DEV database overlap only with the exact legacy DEV security keys and no alternate DB override; other overlaps and cross-sector key reuse remain rejected. Root legacy routing is coordinated in Hosting_v01. Preserve encrypted device and license records; do not reset or rotate existing keys. Source review only; hosted resource checks and actual device acceptance pending.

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

## 2026-11-17 — Sales offline edit: confirmed-but-unpaid UPI status compatibility

Companion to App_Kallah Dev_v01 offline Sales local preview beginning at
App baseline 9cfa64e. API `sale_draft_update` previously rejected
`doc_status='confirmed'` despite the current UPI sale-creation workflow
recording unpaid pending-provider bills in that state. This led to
`SALE_DRAFT_NOT_EDITABLE` without any concurrent device change.
`_sale_draft_update` accepts `draft` or `confirmed` only when not posted;
all expected-version, provider-unlinked pending payment, branch scope,
product/version/stock balance, stock-movement/cash-link and dependent
document restrictions remain. No paid/posted bill is repriced.
Two `SALE_VERSION_CONFLICT` descriptions no longer assert that another
device caused the version mismatch; same-device stale caches are possible.
Updated existing `.ai/tests/test_sales_changes.py` to explicitly assert
that new pending UPI sales are `confirmed` and payment is `pending` before
a same-ID/amount edit. API Publish commits 62c16bb7, dfc55d4.
No database migration, hosted deployment, live data write or production
UAT occurred. This environment could not execute the API regression;
GitHub Actions failures also predate these changes, with unavailable job
logs. Hosting must pull/restart Publish before the fix affects live sync.
# API developer handbook

- [Current workspace](project.md)
- [Local commands](docs/build/Commands.md)
- [Hosting compatibility](docs/deployment/Hosting.md)
- [Preserved original README/history](docs/development/Original_Root_README.md)
- [Preserved implementation documents](docs/development/implementation/)

Developer code has moved into `.ai/`; runtime API application code and its
authorization/financial rules remain unchanged. Tests must retain their assertions,
production denial guards and owned-disposable-database requirements.

Current [folder checkpoint](docs/checkpoints/Folder_Reorganization_Checkpoint.md)
records tests, preserved environment backup and dirty rollback worktrees.

## 2026-11-17 — SALES-DELTA-001: canonical cursor transport and safe bill correction

- New `GET /sync/operational/sales/changes` reads existing scoped `ops_sync_changes` events after a device checkpoint; returns up to 100 change events and canonical summary/receipt only for changed sales. No new cloud history/cache table. Rechecks read authorization and protects scope.
- `sale_metadata_update` uses the existing business operation idempotent receipt/outbox contract, checks expected `record_version`, keeps `ops_documents.document_id` and doc number/lines/prices/amounts/payments/stock/cash unchanged. Changes note and (when separately authorized) customer ID only; fails with `SALE_VERSION_CONFLICT` if stale.
- Added `.ai/tests/test_sales_changes.py` for delta provenance, actor identity, scoped access, same-ID corrections and conflicts.
- **Verification:** GitHub code committed to `Publish`; API tests, staging deployment, MySQL integration runs, physical-device UAT and production rollout **NOT RUN** here. Do not advertise live availability until deployed and tested.
- **Known limit:** Existing `ops_sync_changes` events store actor/revision metadata, not complete field-wise historical patches. Device audit captures before/after only for versions observed locally; rapid intermediate versions are shown as history gaps, never falsely attributed.

## 2026-11-17 — SALES-DELETE-008: Versioned cancellation of unpaid UPI drafts

- Added normal authenticated, branch-serialized and idempotent business operation `sale_cancel_pending` requiring Sales view/post/draft-edit permissions and `{document_id,expected_version}`.
- Only a `draft` Sale with pending inbound UPI payment, no `posted_at`, no linked cash entries, inventory movements or dependent return/source document can be cancelled; stale version / other tenant / posted cash all rejected. A successful cancel marks original `ops_documents.doc_status='cancelled'`, increments `record_version`, voids pending payment, emits `sale_document` upsert and original actor/operation kind `delete`. No physical DELETE or new schema.
- API preserves Bill ID, document number, lines, amount and local audit compatibility. Other devices receive cancellation through existing changed-bill cursor feed.
- Added tests in `.ai/tests/test_sales_changes.py` for pending cancellation idempotency, linked change event and rejecting confirmed cash without stock/cash/ledger mutation.
- **Status:** Changes pushed to `Publish`; production deploy, MySQL disposable test, two-device UAT NOT RUN. Refund/return reversal for settled Cash is separate unfinished functionality. App sibling `App_Kallah:Dev_v01` adds the red Delete button and user confirmation. Do not interpret the button as physical removal of financial history.

### 2026-11-17 — SALES-DRAFT-FIX-009: unpaid UPI draft update without payment confirmation

**Why:** Tablet Sales record status `Draft` hid Edit because Flutter only supported Posted. A pending UPI draft needs a same-ID editable bill and usable Delete state, without forging payment confirmation or cash/stock movements.

**New API normal business operation:** `sale_draft_update` with exact `{document_id,expected_version,customer_id,note,lines}` payload. Requires Sales view/post/draft-edit and inventory read permissions; optional changed customer additionally requires customer access. Inside branch-serialized, original-actor/device-checked, idempotent business operation transaction, validates original sale `draft`, no `posted_at`, exactly one inbound UPI payment with `pending` status and no provider reference/confirmation, no stock/cash movements or linked dependent document. Lines must be unique, 1–100, priced against current available branch catalog and product version/stock balance; amount is recalculated in integer paise, without fractional paise or negative stock. Original Bill ID/number/payment ID retained; unpaid document line snapshots and pending payment amount are updated; document version +1, canonical sales event `update` emitted; **no cash entry, no stock decrease, no paid status**.
- Existing `sale_cancel_pending` now also refuses provider-linked UPI requests. It records `cancelled` and voids unpaid payment, never hard-deletes a posted financial record.
- Updated disposable SQLite business-counter fixture to include existing production `ops_documents.source_document_id/updated_at` and `fin_payments.provider_name/payment_reference/updated_at`; no production SQL migration required. Added focused same-ID pending edit/provider-link rejection tests in `.ai/tests/test_sales_changes.py`.
- API code pushed to `Publish`, **production hosting not deployed/verified**. Run existing `Scripts/hosting/deploy.sh` per hosting instructions, then verify via scoped QA and two-device Sales polling. Paid UPI confirmation is not implemented because there is no connected trusted payment-provider webhook; do not invent one or mark unverified payment as paid. SQL/real hosting mutation and disposable fixture tests NOT RUN.

### 2026-11-17 — POS-SALE-STATUS-010: UPI checkout is a recorded Sale, payment remains pending

**Reason:** KALLAH POS users create a Sale at checkout. UPI awaiting provider verification is a payment state, not a Sale draft. Older UPI bills were incorrectly saved as `ops_documents.doc_status='draft'`, making the UI show Draft after the cashier completed checkout.

**Change:** `sale_upi_pending` inserts `ops_documents.doc_status='confirmed'` (recorded Sale) with original Bill ID, number and lines. `fin_payments.payment_status='pending'` and `confirmed_at=NULL`; no cash entry, no stock movement, no `posted_at`, no false funds collection. Cash checkout continues `posted` with confirmed cash and stock movement. The existing `ops_documents.doc_status` enum supports `confirmed`; production SQL migration not required.
- Versioned `sale_draft_update` (internal backward-compatible action name), `sale_cancel_pending` and Sale metadata correction accept the new `confirmed` state as well as older `draft` UPI records **only when** payment is unverified, not provider-linked and no cash/stock/dependent activity exists. Paid/posting rules stay fail-closed; immutable Bill ID, audit and idempotency are retained.
- Updated tests `.ai/tests/test_business_counter.py` and `.ai/tests/test_sales_changes.py` now assert recorded Sale + independent UPI pending payment, same-ID edit/delete, and a regression for pre-upgrade rows still stored as `draft`.
- **Accounting boundary:** Existing reports count `posted` sales only; recorded UPI pending is not recognized as settled sales/cash nor deducted from stock. Genuine UPI confirmation, credit receivables, and stock posting policy remain separate work. Never claim a provider-confirmation webhook exists.
- Source pushed to API `Publish`; hosting deployment, disposable SQL tests and real device UAT **NOT EXECUTED HERE**. Deploy with existing sanctioned `bash Scripts/hosting/deploy.sh` after validation; no production SQL reset.

## 2026-11-19 — POS Secret Page: trusted Admin phone OTP gate

**Scope:** API Publish; companion Flutter Admin Dev_v01; POS client integration is maintained separately in mani-baskar/App_Kallah_POS:v1.0.1. This is additive and does not change normal POS activation, tenant auth, sales or sync.

**Flow:** An authenticated active POS session posts /api/v1/devices/secret-access/request. The API creates a 90-second request bound to the exact POS session, device, tenant, branch, user and role; POS receives only request ID/status/expiry, never the OTP. The trusted enrolled Admin Android app sees the request through its existing 5-second foreground polling, displays device/tenant/branch identity, and requires a fresh Android Keystore biometric signature over an action-specific server challenge. Only after signed confirmation does the API generate a four-digit code and return it once to that Admin phone. POS posts request ID and code to /api/v1/devices/secret-access/verify; the API checks the same session/device/user/branch binding, expiry, three-attempt lock, one-time consumption and active Admin phone. Only verified=true permits the POS Secret Page.

**Security/reuse:** Reuses the existing platform-admin P-256 challenge/signature, HMAC code verifier, constant-time comparison, three-attempt backoff, 90-second TTL, enrolled-phone revocation check, shared rate limiter and audit log. Plain OTP is never stored; only a purpose-bound HMAC verifier is stored. Request queue cap is three. POS request/verify is HTTPS + authenticated device bearer and is fail-closed when Platform Admin is disabled or the additive migration is absent. Existing browser login OTP remains unchanged. Foreground polling is not a background push notification; Admin app must be open, foreground and unlocked.

**API files:** app/modules/platform_admin/tables.py, service.py, routes.py; app/modules/devices/routes.py; existing .ai/tests/test_platform_admin.py; new additive .ai/database/migrations/20261119_pos_secret_access_DRAFT.sql and matching read-only verifier. The new table is org_admin_pos_secret_requests; no existing POS table is altered.

**Manual schema prerequisite:** Review/backup and apply the DRAFT SQL only after confirming the base Platform Admin tables are installed. Run the read-only verifier. No live SQL, hosting deployment, feature-flag enablement, enrollment or production OTP was performed by this code change.

**Verification note — 2026-11-19:** Final API Publish head for this task is 54cd7a90277f1ae16ca84536d75c95cd88f84127. GitHub Actions run 44549849399 was retried and still concluded failure; its three jobs exposed no step list/log output through the connected GitHub interface. The API workflow also failed on the preceding baseline commit c516acab0675d165b12269ecf32570be0055fd06. No Python/MySQL/MariaDB pass is claimed; source and test cases are committed but need a working CI/local test run. Admin companion branch is Dev_v01; POS companion branch is v1.0.1. No live SQL or hosting deployment was performed.


## 2026-11-20 — Common R2 app-updates API (Publish)

Scope: API Publish only; no Flutter, Admin, database schema, R2 object writes, or hosting deployment.
Public read-only endpoint: `GET /api/v1/app-updates/latest?app=kallah-pos&platform=android`.
Supports lowercase hyphenated app slugs such as kallah-pos, kallah-mybook, kallah-myhome,
with Android and future Windows as platforms; no per-app Python route needed.

Storage reuses the existing private R2 bucket and existing boto3 client:
`app-updates/{app}/{platform}/latest.json` and
`app-updates/{app}/{platform}/releases/{installer-filename}`.
The operator-maintained JSON fields are: `version` (e.g. 1.0.2),
`version_code` (positive integer), `apk_key` (Android release filename or full
R2 key; `artifact_key` also accepted), `sha256` (64 hex digits),
`force_update` (Boolean), `release_notes` (text). Future Windows
metadata uses `artifact_key` or `installer_key`, and extension
.exe/.msi/.msix/.zip, with the same other fields.

The starter latest.json containing null version/version_code/apk_key/sha256
returns HTTP 200 with `release_available:false` and no download URL.
Published manifests are size-limited and validated. Only a direct installer
under the matching app/platform releases/ prefix can be signed; the
installer's existence is checked via R2 HeadObject. The GET link expires in
600 seconds and is generated by the server. Access credentials, R2 exception
strings, and unvalidated object paths are never returned.

No SQL table or new Python dependency required. The endpoint intentionally
does not require a POS device token, allowing fresh or expired installations
to retrieve a new installer. It therefore returns public release metadata
and a temporary URL; do not put private release notes or secrets into JSON.
The APK signature must still be checked by Android, and the Flutter client
will later verify SHA-256 and request Android's installation confirmation.
No silent installation is implemented.

Tests: `.ai/tests/test_app_updates.py` mocks R2; covers placeholder,
signed Android and Windows paths, validation, missing objects, and safe
provider failures. An isolated 6-case service mock test passed during
preparation; complete repository/CI and hosted smoke test must still run
on the actual deployed environment. Deploy using the existing approved
`Scripts/hosting/deploy.sh` path and verify with a populated release.


## 2026-11-20: Activation-screen Secret Access recovery

- Added POST `/api/v1/devices/secret-access/recovery/request` and `/recovery/verify`. They accept the original saved signed POS bearer token (including an expired timestamp) plus `installation_instance_id`; request also requires `purpose: secret_page`, verify requires `request_id` and `code`.
- An inactive/expired/revoked **login session** can establish historical identity for recovery. The original server session row, enrolled installation, active device/user/tenant/branch and current active branch assignment must still match. Revoked devices and revoked licenses remain denied. License date expiry alone does not block Admin-authorized local recovery.
- Recovery never issues or refreshes business-login tokens. Its OTP binding uses a separate deterministic UUIDv5 identity, preventing interchange with normal-session OTPs. The Admin pending response includes `access_mode: recovery`. Existing signed Admin-phone confirmation, 90-second OTP expiry, three-attempt lock, one-time consumption, rate limits and audit records are reused.
- Existing normal POS auth remains unchanged. No SQL migration or new environment variable is needed. Deploy API before installing the updated POS build. The existing Admin pending-request/confirmation UI remains compatible.
- POS opens only its existing SQLCipher file with the original protected key after the API returns `verified: true`. It creates no replacement database or key and does not reactivate business access.


### Recovery validation and delivery checkpoint

API source commit `15f0293` on `Publish` was pushed. The focused local suite passed **24 tests**: 11 recovery identity/Admin-OTP tests, 10 app-update/startup regression tests and 3 existing normal Secret Access tests. Fixtures use SQLite and synthetic signing material; hosted MariaDB concurrency and a completed physical-phone Admin OTP exchange are separate acceptance checks. No migration or environment-variable change is required. Normal login middleware remains unchanged. The POS counterpart is included in source commit `9ce95a8` on `v1.0.1`; that commit also fixes fresh reactivation being overwritten by an older stored session.

The user requires detailed continuity documentation plus descriptive commit and push after every implementation. This is now recorded in root `AGENTS.md`. Do not describe a pushed commit as a hosting deployment or claim device acceptance from unit tests.


## 2026-11-20 — Lightweight hourly System Sync (API Publish)

**Owner scope:** Only device activation validity, effective modules/features, app-update notices, license renewal (30-day window) and extension detection in the Flutter client. No promotions, general announcements, orders, WebView, 2-second business PUSH/PULL or notification delivery workers. These require separate approval.

**Endpoint:** `GET /api/v1/devices/system-sync` with the existing authenticated device Bearer token and optional `catalog_revision`, `notices_revision`, `app_version=major.minor.patch`. It reuses the live `load_business_policy` evaluation and activated device + valid license checks; never trusts client tenant/branch/device IDs. Returns stable SHA-256 revisions and sends modules/features or notice payloads only when the corresponding revision differs. Absent change => `catalog_changed=false` and/or `notices_changed=false`, arrays `null`. Platform is read from registered server device, never client query parameters.

**Module contract:** The canonical 15 feature groups map to the existing Flutter asset IDs (`admin -> administration`, `customer -> customers`, `supplier -> suppliers`, etc.). Effective module visibility is true only if at least one live scoped feature is allowed; each feature decision supplies `module_key`, `feature_key`, `enabled`, `reason_code`. These are display/cache hints and NOT offline posting authorization.

**Notices:** Only `APP_UPDATE` rows from the optional, manually provisioned `org_system_notices` table; version comparison is numeric major/minor/patch. Independently, a license renewal notice is derived from the authoritative license expiry only when 1–30 calendar days remain. App detects a license extension by comparing successive authenticated expiry snapshots. Notice payload includes unique `id`, `kind`, `title`, `message`, `dismiss_policy` (`once` or `repeat`), and `condition`. This API does not send advertisements, announcements, push notifications or order actions.

**Paths:** `app/modules/devices/routes.py` (existing), `app/modules/devices/system_sync.py` (new), `.ai/database/migrations/20261120_system_notices.sql` (new manual DDL), `.ai/tests/test_device_system_sync.py` (new synthetic tests) and this existing handbook. Existing device status service and business policy files are reused unchanged.

**Deployment:** The migration is NOT auto-applied. SQL backup, operator review/manual apply and `Publish` hosting pull/restart are separate steps. Until migration, `app_updates_configured=false` and license/module checks continue safely; no fake update notices are generated.

**Verification limitation:** Source-level contract and synthetic unit tests authored; integration against hosted MariaDB, staging and physical Android/Windows UAT must be reported separately. Do not claim server deployment/SQL execution merely because code was pushed.


## 2026-11-20 — System Sync: same-branch device + assigned-user roster

**Approved scope:** Only hourly System Sync identity metadata for all activated devices registered to the authenticated tenant/branch, and employees/users with *currently active* assignment to that same branch. No Sales History, business event sync, orders, promotions, announcements, notification worker or WebView changes.

**No migration/SQL table:** Existing hosted `org_devices`, `org_user_branches`, `org_users`, and optional `org_staff_profiles` are queried read-only. SQL binds both `tenant_id` and `branch_id` from the authenticated session, never from URL params. Active, activated, non-revoked branch devices only; active assignments within `access_from/access_until` and users with status active/disabled only. Staff profile is optional for human-readable display names; fallback is `User {user_id}`. Per-user private email, phone, credential, key, installation token and authorization grants are never returned.

**One existing System Sync endpoint:** `GET /api/v1/devices/system-sync`. Keep its existing `catalog_revision` query parameter. That SHA-256 revision now hashes the effective module/feature catalog *plus* two branch lists; no new endpoint, param or network call. On revision change, `branch_devices` is an array of `device_id,label,platform,status` and `branch_users` is an array of `user_id,display_name,role_code,status`; when unchanged both are `null`. Bound read projections at 100 devices and 300 users with explicit error instead of silent truncation. The current token's own device identity remains checked by the existing System Sync authentication flow. Every device in the same branch receives the same branch roster, while effective feature entitlements remain device/user-specific.

**Existing modified code:** `app/modules/devices/system_sync.py`, `.ai/tests/test_device_system_sync.py`, and this handbook. Device activation/status, sales and business sync modules are not modified. Synthetic tests cover 4 active devices, branch isolation, label updates, removal, optional staff profile and revision no-change behavior. Run full API regression and hosted MariaDB UAT separately before claiming verified deployment.


## 2026-11-20 — Real local SQLite device/employee roster follow-up

**Owner correction:** The POS must populate physical SQLCipher `org_users` and `org_user_branches` rows, plus a minimal FIVE-column `org_devices` table (hosted device_id, local branch_id, Admin device_label, platform, status). The previous JSON-only `app_settings` roster is retired by Flutter. This is strictly hourly System Sync metadata; nothing related to orders, Sales History, 2-second business sync or advertising.

**Existing API route remains unchanged:** `GET /api/v1/devices/system-sync` already returns only branch-scoped users/devices and SHA-based changed-data detection. It now returns all non-revoked ACTIVE registered branch devices, even when activation_claimed_at is null, so a branch assigned four devices receives all four. Access is still restricted to the invoking session's activated/verified device. `branch_devices[].label` is the Admin `org_devices.device_label` stripped of surrounding whitespace; a missing label uses generic `POS Device` with **NO numeric ID**. Device IDs remain available only internally as stable record identity; UI provider strips them from display data. No sensitive identity, registration keys, passwords, phone numbers or token fields returned.

**Modified API files only:** `app/modules/devices/system_sync.py`, `.ai/tests/test_device_system_sync.py`, this handbook. No new route, SQL migration, table, branch or folder. Synthetic tests cover exact custom label, no-ID fallback and pending activation registration. Production hosting deploy and API CI verification are separate.


## 2026-11-21 — Hourly System Sync branch plan snapshot (Publish)

**Approved API-only scope:** The existing authenticated `GET /api/v1/devices/system-sync` now supplies `data.plan` and `data.plan_limits`, for the pre-existing Flutter `applySystemPlan()` projection into SQLCipher `app_settings` keys `plan.current` and `plan.import_limits`. No new endpoint, new file/folder, database migration, Flutter change, business PUSH/PULL, or marketing/order alerts.

**Authoritative lookup:** The existing `load_business_policy` validates the active user+device+branch+license and returns its server-owned `plan_id` and `license_valid_until`. One indexed `org_plans` read by that *verified* plan_id returns `plan_code`, `plan_name`, `status='active'`, and `device_limit`. No plan/branch/device selector is accepted from the client. Inconsistent/missing plan data returns `SYSTEM_PLAN_UNAVAILABLE` 503, never fabricated values.

**Response when `catalog_changed=true`:**
```json
{
  "plan": {
    "code": "gold",
    "name": "Gold",
    "status": "ACTIVE",
    "valid_until": "<license-valid-until UTC ISO 8601>"
  },
  "plan_limits": {"devices": 4}
}
```
The numbers above illustrate a configured Gold device quota, not a hardcoded lookup. All values come from the current hosting tables. **Important:** Current `org_plans` has `device_limit`, but no authoritative employee or product import quota columns. Never send guessed `employees`/`products` values (including zero, unlimited or draft proposal numbers). Add those keys only after approved quotas exist in hosted schema.

**Lightweight revisions:** `catalog_revision` now hashes plan and device limit alongside modules/features/branch devices/branch users. A plan name, plan limit, or license expiry extension invalidates the revision. When `catalog_changed=false`, both `plan` and `plan_limits` are `null` so Flutter avoids repeated SQLite writes; the existing `license_expires_at` remains present for activation/renewal checks. The first hourly request from an older client receives a different revision and automatically seeds the local plan settings. `notices_revision` remains independent.

**Files:** `app/modules/devices/system_sync.py`, `.ai/tests/test_device_system_sync.py`, and this handbook only. Synthetic regression tests cover expected plan shape, no-change payload, name/limit change, expiry extension, authorized plan-id binding, and fail-closed invalid/missing plan records. No production data or hosting migration is modified. Deploying/restarting the Passenger API and running Flask tests against MariaDB are separate required actions.


## 2026-11-21 — System Sync module discovery from ALL org_features.feature_group values

**Owner-approved correction:** The module registry MUST always derive its module identities from every distinct `feature_group` in the entire Hosting `org_features` table, with NO status/plan/entitlement/role/branch filtering for **discovery**. A new `feature_group = 'Credit'` and `feature_code = 'credit'` must create a module snapshot `{"module_key":"credit","title":"Credit","enabled":false}` even if no permissions are granted. The new feature must likewise be included with `enabled=false`, not silently skipped. A valid effective permission decision (existing `load_business_policy` and `feature_policy.evaluate_catalog`) alone controls `enabled=true/false`. Discovery is not a permission grant.

**Existing one-request hourly API:** `GET /api/v1/devices/system-sync` runs an unfiltered `SELECT feature_code, feature_name, feature_group FROM org_features ORDER BY feature_group,feature_code` (same distinct groups as `SELECT DISTINCT feature_group`). All features, including inactive/system-only/plan-denied, enter the response with a false effective permission flag where appropriate; unsupported code/group identities raise an explicit error, never vanish silently. Known 15 groups map to existing Flutter IDs (e.g. Admin→administration), while unknown groups use deterministic collision-safe keys (Credit→credit). `modules` now includes server group `title`; `features` includes feature_name/group metadata and reason_code. Both lists remain scoped for *permission results* to the authenticated session, not for group existence. `catalog_revision` hashes full modules/features, so adding a Credit row invalidates the prior revision automatically and returns the new catalog; unchanged requests remain delta-only.

**Flutter companion:** `lib/core/database/app_database.dart` inserts previously unseen `app_modules` using the server-supplied group title, with a generic existing group/icon fallback for new module keys (Credit has account_balance_wallet). Existing SQLite-local custom module title, icon and display order are deliberately preserved. `app_features` UPSERTs by branch-scoped stable feature_uid and safely moves a feature to its new parent module when Hosting changes feature_group. No new SQLite table or screen, no hardcoded Credit visibility. Effective enabled=0/1 remains controlled by current permissions and this is NOT an offline authorization grant.

**Scope:** Existing API files `app/modules/devices/system_sync.py`, `app/core/feature_policy.py`, `.ai/tests/test_device_system_sync.py` and this handbook. No Admin, Business Sync, sales/orders/promotions or new branch touched. Synthetic tests cover 15→16 Credit, denied 0→allowed 1, unknown/renamed groups, all 415 sample rows, stable delta, distinct group labels. Verify deployment and native device tests separately.


## 2026-11-22 — Sync v2 business replication pilot, signed write leases & device command inbox (Publish)

**Problem / Goal:** Complete the API-side backend for KALLAH POS v2 business replication, offline signed write leases, and authenticated Hosting-to-device read-only diagnostic commands while preserving all existing v1 sync routes and failing closed for unsupported domains or missing optional tables.

**What changed (existing files only; zero new folders or live SQL execution):**
- `app/core/device_crypto.py`: Added `lease_key_id()`, `sign_write_lease()` (`write1.`), `sign_device_command()` (`cmd1.`), `sign_snapshot_manifest()` (`snap1.`), and `verify_signed_envelope()` using existing Ed25519 `KALLAH_LEASE_PRIVATE_KEY_HEX`.
- `app/modules/devices/system_sync.py`: Attached optional `signed_write_lease` (`write1.`) to `GET /api/v1/devices/system-sync` when `KALLAH_LEASE_PRIVATE_KEY_HEX` and `org_devices.installation_instance_id` are present; omitted safely when absent so existing callers/tests stay compatible.
- `app/modules/sync/routes.py` & `app/modules/sync/service.py`: Preserved all existing v1 routes untouched; added v2 routes reusing existing Hosting tables (`org_tenants.replica_epoch/replica_floor_seq/replica_head_seq`, `ops_replica_log`, `syn_replica_identity`, `syn_replica_checkpoints`, `ops_revision_audit`, `mst_customers`) and `app.modules.business_counter.customer`:
  - `GET /api/v1/sync/v2/capabilities` (contract v2, schema 7..7, negotiated `epoch`, enabled `customer` domain only, `device_commands` flag gated on `ops_device_commands` table presence)
  - `POST /api/v1/sync/v2/commands` (authenticated scope/actor/policy validation, SHA-256 `request_hash` verification, idempotent `(branch_id, record_uid)` receipts `APPLIED`/`CONFLICT`/`REJECTED`, `customer` aggregate handler, unsupported domains rejected)
  - `GET /api/v1/sync/v2/changes` (branch-scoped ordered change stream; HTTP 410 on epoch mismatch or cursor outside `[replica_floor_seq, replica_head_seq]`)
  - `POST /api/v1/sync/v2/checkpoints` (upserts `syn_replica_checkpoints`)
  - `GET /api/v1/sync/v2/snapshot` (bounded canonical snapshot with SHA-256 digest and Ed25519 `snap1.` signed manifest)
- `app/modules/devices/routes.py` & `app/modules/devices/service.py`: Added authenticated Hosting-to-device read-only command inbox routes (`POST /api/v1/device-data/requests`, `GET /api/v1/device-data/requests/<request_uid>`, `GET /api/v1/devices/commands`, `POST /api/v1/devices/commands/<command_uid>/result`) with allowlisted queries (`device.queue_summary`, `device.replica_status`, `device.audit_summary`), Ed25519 `cmd1.` signing, atomic claim, expiry/scope checks, and fail-closed `503 DEVICE_COMMANDS_SCHEMA_REQUIRED` when optional `ops_device_commands` table is absent.
- `.ai/tests/test_operational_sync.py`: Added `SyncV2AndDeviceCommandTests` covering v2 capabilities, idempotent commands, unsupported domain rejection, changes, 410 epoch mismatch, checkpoints, signed snapshot, and device command inbox round-trip.

**Checks run:**
- `python -m py_compile` on all 6 modified API modules: exit 0.
- `test_device_system_sync.py`: 19/19 PASS.
- `test_phase0_sync.py`: 12/12 PASS.
- `test_operational_sync.py` (`SyncV2AndDeviceCommandTests`): 2/2 PASS. (Note: 3 pre-existing `OperationalSyncTests` cases calling `test_customer_workflow.create()` hit an unrelated SQLite `OperationalError` in the pre-existing fixture.)

**Deployment / Remaining requirements:**
- Source push only — no live Hosting SQL executed and no production deployment performed.
- Enabling `device_commands` on live Hosting requires operator review and manual creation of the additive `ops_device_commands` table (DDL proposed in delivery report); until then, `device_commands` reports `false` and command endpoints fail closed with 503.
- Only the `customer` domain is enabled in v2; all other business domains remain disabled until validated adapters are implemented.

### 2026-11-22 — Fix System Sync HTTP 500 regression (`_revision`/`_version`/`_utc`) & role-code normalization

**Problem:**
Commit `095c465` accidentally removed `REVISION_RE`, `VERSION_RE`, `_revision`, `_version`, and `_utc` from `app/modules/devices/system_sync.py` when deleting `FLUTTER_MODULE_KEYS`. Every call to `GET /api/v1/devices/system-sync` crashed with HTTP 500 (`NameError: name '_revision' is not defined`), causing POS `SystemSyncEngine.syncNow()` to abort before writing `org_devices`, `org_users`, `org_user_branches`, `app_modules`, `app_features`, `business`, or `plan` into SQLite (leaving only `app_settings`/`org_branches` from activation status).

**What changed:**
- `app/modules/devices/system_sync.py`: Restored `REVISION_RE`, `VERSION_RE`, `_revision`, `_version`, and `_utc`; trimmed `_feature_group` in `_catalog()` so whitespace in `org_modules.feature_group` cannot cause spurious 503 mismatches.
- `app/core/feature_policy.py`: Normalized `roles` and `rule['role_code']` to stripped lowercase in `evaluate()` so mixed-case role values (`SENIOR_EMPLOYEE` vs `senior_employee`) never silently fail to match grants.
- `.ai/tests/test_feature_policy.py`: Added mixed-case `SENIOR_EMPLOYEE` role grant assertion.

**Cross-project dependency (POS `v1.0.1`):**
- Companion POS changes persist `business.tenant_name` from System Sync, apply Hosting-owned `org_modules` metadata (`group_key`, `icon_key`, `display_order`, `title`) into `app_modules`, refresh `_businessName` on catalog change, and isolate `signed_write_lease` validation errors so they never abort System Sync catalog/roster persistence.

**Checks run:**
- `test_device_system_sync.py`: 20/20 PASS (previously 19 errors + 1 failure).
- `test_feature_policy.py`: 8/8 PASS.
- `test_admin_feature_plan_role_permissions.py`: 3/3 PASS.

**Deployment / Remaining requirements:**
- Source pushed to `Publish`; deploy updated API `Publish` to Hosting (MilesWeb Passenger) before re-testing live POS activation/System Sync on device/emulator.



## 2026-11-22 — Authenticated current-user identity in device status and System Sync

Activation already returns the authenticated user's top-level `user_id` and `role_code`, but the POS client was not retaining that actor identity. The device's Admin-assigned user is a separate operational relationship and must never be treated as the employee currently authenticated on the device.

- Authenticated `GET /devices/status` now returns `current_user: {user_id, role_code}` when those values are present in the validated session; legacy direct service callers without actor claims remain compatible.
- Existing `GET /devices/system-sync` includes `current_user` on every response, including unchanged catalog revisions. The role is taken from the authenticated session and must match an active assignment in the same branch roster; a missing or mismatched actor fails closed. No client-selected user ID, new endpoint, table, or SQL migration is added.
- Companion POS stores user ID and role in protected activation storage, injects the authenticated user ID into the existing SQLite manager, and reads the user's branch role from existing `org_users` / `org_user_branches`. The device-assigned role remains separately readable and is not used as the logged-in actor.
- Updated synthetic API tests cover actor projection, branch isolation, unchanged revisions and status response. No live SQL or Hosting deployment is implied by source push.


## 2026-11-23 — Administration Owner Device Management, Branch Permissions, Branch Settings & Business Sync v2 Adapters (Publish)

**Problem / Goal:** Complete the Hosting API contracts required for live KALLAH POS Administration across all 7 submodules, including Designated Owner Device Management, dynamic plan device quota enforcement, branch-scoped role/function permission updates within plan ceiling, branch settings synchronization, and Business Sync v2 `branch_settings` and `work_items` domain adapters.

**What changed (existing files only; zero new files, folders, tables, or migrations):**
- `app/modules/devices/system_sync.py`:
  - Added `resolve_owner_device_id()`, `read_device_assignments()`, and `read_branch_settings()` reading existing `ops_branch_settings` (`security.owner_device_id`, `security.device_assignments`, and allowlisted `admin.business.*` / `admin.security.session_policy`) and active `org_auth_sessions` fallback.
  - Included `owner_device_id`, `is_owner_device`, `branch_settings` (when `catalog_changed=true`), and `branch_devices[].assigned_user_id` in `GET /api/v1/devices/system-sync` and hashed them into `catalog_revision`.
- `app/modules/devices/service.py` & `app/modules/devices/routes.py`:
  - Included `owner_device_id` and `is_owner_device` in `GET /api/v1/devices/status`.
  - Added Designated Owner Device guard `_require_designated_owner_device()` verifying active branch Owner assignment + designated primary Owner device identity (denies secondary Owner devices and non-Owner roles with `403 OWNER_DEVICE_REQUIRED`) and logging every action to `org_audit_logs`.
  - Added POS Owner-authenticated endpoints reusing existing tables (`org_devices`, `org_licenses`, `org_plans`, `org_user_branches`, `org_tenant_role_permissions`, `ops_branch_settings`, `ops_work_items`, `org_audit_logs`, `org_auth_sessions`):
    - `POST /api/v1/devices/owner/enroll` (dynamic `org_plans.device_limit` enforcement, one-time `XXXX-XXXX-XXXX-XXXX` installation key generation, staff/role assignment, plan-bounded module validation)
    - `POST /api/v1/devices/owner/<int:target_device_id>/assign` (reassign non-owner device to active branch staff/role; protects primary Owner device with `409 OWNER_DEVICE_PROTECTED`)
    - `POST /api/v1/devices/owner/<int:target_device_id>/revoke` (revokes target device + active `org_auth_sessions`; protects primary Owner device)
    - `POST /api/v1/devices/owner/license-rotate` (rotates active branch license key digest & wrapped vault key, returns one-time key)
    - `GET /api/v1/devices/owner/permissions` & `POST /api/v1/devices/owner/permissions` (reads/updates `org_tenant_role_permissions` for `employee`/`senior_employee`/`manager` strictly bounded by plan tier, entitlements, branch module overrides, branch feature overrides, and non-system-owner-only)
    - `GET /api/v1/devices/branch-settings` & `PUT /api/v1/devices/branch-settings` (reads/writes allowlisted replicable branch settings into `ops_branch_settings`, rejects device-local printer/backup keys, and mirrors updates into Business Sync v2 `ops_replica_log` + `ops_revision_audit`)
    - `POST /api/v1/devices/owner/work-items` (records Owner-governed catalog/policy work items in `ops_work_items`)
- `app/modules/sync/service.py`:
  - Extended Business Sync v2 `V2_ENABLED_DOMAINS` to `{"customer", "branch_settings", "work_items"}` and `V2_PAGE_DOMAINS` (`administration` -> `{"branch_settings", "work_items"}`, `sales` -> `{"customer", "branch_settings"}`).
  - Added `_v2_apply_branch_settings()`, `_v2_apply_work_items()`, `record_direct_branch_setting_change()`, conflict detection on stale `base_revision`, and signed `snap1.` snapshot materialization for `branch_settings` and `work_items`.
- `.ai/tests/test_operational_sync.py`: Added `OwnerAdministrationAndSyncV2Tests` covering non-owner & secondary-owner denial, dynamic quota enforcement, enroll/assign/revoke/license-rotate, plan-bounded permission updates, direct branch settings + rejection of device-local printers, and v2 commands/conflict/changes/signed snapshot.

**Checks run:**
- `python -m py_compile` on all 4 modified runtime Python files: exit 0.
- `test_device_system_sync.py`: 22/22 PASS.
- `test_operational_sync.py` (`SyncV2AndDeviceCommandTests` + `OwnerAdministrationAndSyncV2Tests`): 3/3 PASS.

**Deployment / Remaining requirements:**
- Zero new SQL migrations required (reuses existing `ops_branch_settings`, `ops_work_items`, `ops_replica_log`, `syn_replica_identity`, `syn_replica_checkpoints`, `ops_revision_audit`, `org_devices`, `org_licenses`, `org_tenant_role_permissions`, `org_audit_logs`).
- Operator must pull `Publish` on Hosting and restart Passenger before Phase 2 live two-emulator testing.

### 2026-11-23 — Configurable Single/Multiple Owner Device Policy & Canonical Write Permission Enforcement

**Problem / Goal:**
- Allow authorized KALLAH Platform Admins to configure per-tenant, per-branch POS Owner Device Policy (`single` default vs `multiple` optional with explicitly approved active Owner devices) using the backward-compatible `ops_branch_settings` (`security.owner_device_id`) JSON structure.
- Remove broad `admin.view` fallback from Owner write endpoints and enforce canonical write permissions on `PUT /api/v1/devices/branch-settings`.

**What changed (existing files only; zero new files, folders, tables, or migrations):**
- `app/modules/devices/system_sync.py`:
  - Added `_active_owner_eligible_device_ids()` and `resolve_owner_device_policy()` supporting legacy `{"device_id": 2023}` (`single` mode) and extended `{"device_id": 2023, "mode": "multiple", "additional_owner_device_ids": [2019]}` while dynamically validating every authorized device against active claimed `org_devices` and active Owner assignment (never authorizing Senior Employee or non-Owner devices).
  - Exposed `owner_device_policy` alongside `owner_device_id` and `is_owner_device` in `GET /api/v1/devices/system-sync` and included it in `catalog_revision` so policy updates propagate automatically.
- `app/modules/devices/service.py`:
  - Updated `get_status()` and `_require_designated_owner_device()` to enforce `owner_policy["authorized_owner_device_ids"]`.
  - Removed broad `admin.view` fallback from all write endpoints (`owner_enroll_device`, `owner_assign_device`, `owner_revoke_device`, `owner_rotate_license`, `owner_update_permissions`, `owner_create_work_item`), failed closed when canonical 3-part `admin.*` keys exist without grant, enforced canonical write permissions + DB role assignment on `put_branch_settings()`, and protected all authorized Owner devices from local self-revocation/reassignment.
- `app/modules/platform_admin/management.py` & `app/modules/platform_admin/routes.py`:
  - Added `GET /api/v1/admin/branches/<branch_id>/owner-device-policy` (`@authenticated()`), `POST /api/v1/admin/branches/<branch_id>/owner-device-policy/challenge` (`@authenticated(mobile=True)`), and `POST /api/v1/admin/branches/<branch_id>/owner-device-policy` (`@authenticated(mobile=True)` with `s.proof()`), plus `resource='owner-device-policy'` support in `prepare()`/`execute()` for Browser Admin staged `/approvals`.
  - Enforced `expected_revision` concurrency lock (`409 STALE_REVISION`), active license `device_limit`, active claimed Owner-only device validation (`403 NON_OWNER_DEVICE_DENIED` / `409 INVALID_OWNER_DEVICE`), revision bump, and dual audit (`org_admin_audit` + `org_audit_logs`).
- `.ai/tests/test_operational_sync.py`: Added `test_single_and_multiple_owner_device_policy` verifying Single mode denial, non-Owner staff rejection, stale revision rejection, Multiple mode activation + System Sync propagation + secondary Owner authorization, and revert to Single mode revocation.

**Checks run:**
- `python -m py_compile` on all 4 modified Python files: exit 0.
- `test_device_system_sync.py`: **22/22 PASS**.
- `test_operational_sync.py` (`SyncV2AndDeviceCommandTests` + `OwnerAdministrationAndSyncV2Tests`): **4/4 PASS**.

**Deployment requirements:**
- Zero new SQL migrations required. Pull `Publish` on Hosting and restart Passenger before live testing.

### 2026-11-23 — Inventory & Stock Bi-Directional Business Sync v2 Adapters (Publish)

**Problem / Goal:**
- Enable bi-directional Device A -> Hosting API -> Hosting MariaDB -> Device B synchronization for all 8 Inventory & Stock aggregate domains alongside `inventory.stock_policy` branch settings and `work_items` adjustment reviews, strictly enforcing canonical 3-part `inventory.<submodule>.<function>` permissions and existing MariaDB schema constraints.

**What changed (existing files only; zero new files, folders, tables, or migrations):**
- `app/modules/devices/system_sync.py`: Added `"inventory.stock_policy"` to `REPLICABLE_BRANCH_SETTING_KEYS`.
- `app/modules/sync/service.py`:
  - Added all 8 `V2_INVENTORY_DOMAINS` (`inv_unit`, `inv_category`, `inv_product`, `inv_branch_item`, `inv_stock_movement`, `inv_unit_conversion`, `inv_stock_reservation`, `inv_stock_cost`) to `V2_ENABLED_DOMAINS` and `V2_PAGE_DOMAINS` (`inventory`, `sales`, `orders`, `purchase`, `returns`, `dashboard`).
  - Updated `_v2_enabled_domains_for_policy(decisions, db)` to advertise each Inventory domain only when Inventory access is allowed AND the corresponding Hosting tables exist.
  - Added `_v2_authorize_inventory_command()` enforcing strict fail-closed canonical 3-part `inventory.*` authorization with legacy catalog fallback when 3-part keys are absent.
  - Added transactional MariaDB adapters `_v2_apply_inv_unit`, `_v2_apply_inv_category` (cycle-safe parent walk), `_v2_apply_inv_product` (`UNCATEGORIZED` default category handling + barcode uniqueness conflict), `_v2_apply_inv_branch_item` (exact paise/milli decimal conversion + `inv_stock_balances` initialization), `_v2_apply_inv_stock_movement` (one-time `OPENING` check, `expected_balance_milli` stale-count conflict check, atomic `ops_documents` + `ops_document_items` + `inv_stock_movements` + `inv_stock_balances` update), `_v2_apply_inv_unit_conversion`, `_v2_apply_inv_stock_reservation`, and `_v2_apply_inv_stock_cost`.
  - Wired all 8 Inventory domains into `v2_commands` dispatch and topological-order Ed25519-signed `v2_snapshot` emission (preserving `ops_documents.client_created_ms` timestamps).
- `.ai/tests/test_operational_sync.py`: Added `InventorySyncV2Tests` verifying capabilities, all 8 domains Device A -> MariaDB -> Device B changes/checkpoints/signed snapshot, cycle rejection, duplicate barcode conflict, duplicate `OPENING` conflict, stale `expected_balance_milli` conflict, unauthorized staff rejection, and immediate 403 block on disabled device.

**Checks run:**
- `python -m py_compile app/modules/sync/service.py app/modules/devices/system_sync.py`: exit 0.
- `unittest` (`test_device_system_sync`, `test_feature_policy`, `SyncV2AndDeviceCommandTests`, `OwnerAdministrationAndSyncV2Tests`, `InventorySyncV2Tests`): **35/35 PASS**.

**Deployment requirements:**
- Zero new SQL migrations required (reuses existing Hosting tables). Pull `Publish` on Hosting and restart Passenger before live multi-device UAT.

### 2026-12-02 — Sync v2 Schema Compatibility (`V2_SCHEMA_MAX = 9`), Customer Envelope Normalization & Mandatory Schema-Bump Contract (Publish)

**Problem / Root Cause:**
- POS `v1.0.1` bumped local SQLCipher `DatabaseTables.version` from `7` → `9` (for local-only notification engine tables), while Hosting `app/modules/sync/service.py` still advertised `V2_SCHEMA_MAX = 7`.
- Because POS `InfrastructureEngine.checkCompatibility()` fails closed when `DatabaseTables.version > schema_max`, all v9 POS devices received `Contract: 2 · v2 Business Writes: Disabled · Enabled v2 Domains: None reported`, pausing all v2 PUSH/PULL replication across Owner/Manager/Employee devices.
- In addition, `ModuleFoundation.saveBranchParty` in `App_Kallah_POS` emits extra envelope keys (`table`, `uid_col`, `uid_val`, `row`, `expected_row_version`), `status='inactive'`, optional `customer_code`/`contact_name`/`email`, 10-digit phones, JSON `address_line`, plus `save_preferences` and `merge_profiles` actions on domain `customer`, which previously failed strict `cust.fields()` key-set equality and could reject/stall an aggregate's `local_seq` queue.

**What changed (existing file only; zero new files or migrations):**
- `app/modules/sync/service.py`:
  - Raised `V2_SCHEMA_MAX` from `7` to `9` (preserving `V2_SCHEMA_MIN = 7` so v7, v8, and v9 POS devices remain compatible).
  - Updated `_v2_enabled_domains_for_policy()` to enable `"customer"` for canonical 3-part `customers.*` permissions (in addition to legacy `customer.view`/`customer.manage`), fixing `"customer"` missing from `Enabled v2 Domains`.
  - Fixed HTTP 500 `TypeError` in `_v2_apply_module_domain()` where `_v2_upsert_identity()` was called missing its 8th `existing` (`identity`) argument, and allowed valid snake_case module actions (`V2_IDENTIFIER_RE`) so all 15 business modules replicate cleanly without rejecting or stalling queues.
  - Added `_normalize_v2_customer_fields()` so `_v2_apply_customer()` accepts both canonical 8-field `cust.FIELDS` payloads and `ModuleFoundation.saveBranchParty` envelopes (normalizing 10-digit phones to `+91...`, `inactive` → `disabled`, auto `CUST-...` code when omitted, JSON address unwrap, uppercase GSTIN) before still running strict `cust.fields()` validation.
  - Added support for `save_preferences` and `merge_profiles` actions in `_v2_apply_customer()` (archiving merged duplicate customer when mapped in `syn_replica_identity` and advancing revision cleanly).

**Mandatory Rule for All Future Agents (ChatGPT / Codex / Antigravity) — Sync v2 Schema & Payload Compatibility:**
1. **Whenever POS SQLite `DatabaseTables.version` (`App_Kallah_POS/lib/core/database/database_tables.dart`) is incremented — EVEN for local-only tables that do not touch Hosting MariaDB:**
   - **Check & update `V2_SCHEMA_MAX`** in `api.kallah.in/Publish/app/modules/sync/service.py` so `V2_SCHEMA_MAX >= DatabaseTables.version` (keep `V2_SCHEMA_MIN = 7` unless breaking migrations drop old clients).
   - **Document the bump in BOTH places** with date, old version → new version, and reason:
     1. Hosting: `api.kallah.in/Publish/.ai/ChatGPTHandBook.md`
     2. POS App: `App_Kallah_POS/.ai/AGENT_RULES.md` (Section `5.2`)
   - **Tell the user explicitly** that Hosting `app/modules/sync/service.py` must be deployed/restarted before v(N) POS devices can resume Sync v2 PUSH/PULL.
2. **Whenever a POS module adds a new `action` or payload field shape to `syn_replica_commands` (`ModuleFoundation.commitEnvelope` / `saveBranchParty`):**
   - Verify the matching `_v2_apply_<domain>` handler in `app/modules/sync/service.py` accepts that `action` and normalizes/validates its `fields`. Never ship a POS command `action` that returns `REJECTED` on Hosting, because a rejected command blocks all subsequent `local_seq` commands for that same `(aggregate_kind, aggregate_uid)`.
3. **Quick diagnostic check if multi-device sync stops:** Open POS **Administration → Backup & Sync** and inspect `Contract`, `v2 Business Writes`, and `Enabled v2 Domains`. If `Contract: 2` shows `v2 Business Writes: Disabled` and `Enabled v2 Domains: None reported`, check `DatabaseTables.version` vs Hosting `V2_SCHEMA_MAX` first.

**Checks run:**
- `py_compile.compile('app/modules/sync/service.py', doraise=True)`: PASS.
- Python venv unit assertions covering `V2_SCHEMA_MIN == 7`, `V2_SCHEMA_MAX == 9`, `ModuleFoundation` customer envelope normalization (`+91`, JSON address, GSTIN, `inactive` → `disabled`), and canonical 8-field payloads: PASS.

**Deployment requirements:**
- Zero new SQL migrations required. Deploy updated `app/modules/sync/service.py` to Hosting and restart Passenger; then tap Sync on Owner device followed by Manager/Employee devices.


## 2026-12-03 - Device sync root-cause repair, phase 1 (approved API scope)

The user explicitly approved changes to only app/modules/sync/service.py,
.ai/tests/test_operational_sync.py and this handbook. No Hosting SQL, schema
change, deployment, Admin change or new file is authorized by that approval.

Live-device diagnosis belongs to the POS repository, commit 136f122 on v1.0.1.
Both existing Android installations were updated in place without data reset.
Physical phone retained activation and successfully refreshed its saved token.
Emulator TLS failed under Norton HTTPS inspection; user-added API Safe Web
exclusion restored a normally verified Let's Encrypt connection. After an
unrelated Android system_server failure, cold boot without loading a snapshot
restored the emulator. It remains activated, capability-compatible, FK-clean,
with 54 legacy PUSH/PENDING events and v2 totals 162 APPLIED / 36 CONFLICT /
10 PENDING. Its honest hold is snapshot_blocked_by_local_work. Phone has no
local outbox and holds incomplete server business projections. None of those
records were deleted, rewritten or marked APPLIED by diagnostic tooling.

Confirmed API defect: _v2_apply_module_domain advanced identity and returned
APPLIED after echoing action/fields, without canonical business persistence.
Old successful receipts therefore do not prove recoverable invoices, cash,
assets, payroll or related child graphs.

Phase 1 source changes:
- Supplier master upsert/archive now persists mst_suppliers transactionally,
  reuses existing supplier validation and customer envelope normalization,
  derives tenant/actor scope from the authenticated context, serializes shared
  tenant references, checks stale revisions and duplicate identities, and
  produces a complete POS mst_parties row from the saved canonical master.
- Long device UIDs stay in replica identity; a deterministic UUID is used only
  for the existing 36-character hosted client_record_id. Missing or historical
  nonnumeric identity mappings require reconciliation instead of a new insert.
- Supplier snapshot recovery reads canonical masters, including when receipt
  event_body payloads are compacted/missing. Historical echo-only identities
  with no master remain explicit unavailable items; they are not silently
  dropped from an acknowledged snapshot.
- Other generic module intents now return repairable HTTP 409
  SYNC_V2_CANONICAL_PROJECTION_REQUIRED instead of inventing APPLIED. This
  preserves an unsent operation without creating a terminal REJECTED receipt.
  Existing receipts/replays, v1 routes, policy, branch and actor checks remain.

Basic checks: two focused synthetic tests pass (real supplier create/update,
long UID, stale base, disabled state, before/after canonical projection,
snapshot without retained log and missing-master hold; unsupported module
intents create no identity/receipt). The existing v2 protocol round-trip
fixture returns BUSINESS_POLICY_UNAVAILABLE 503 before capability negotiation.
The same failure was reproduced with the committed baseline service loaded
only in memory, so no protocol pass is claimed. No live database was used.

Remaining phases (not complete):
- Replace the remaining action-only module writers with validated domain
  transactions and complete canonical source/child projections. Do not deploy
  this intermediate phase as complete multi-module sync.
- Establish an explicit reviewed legacy/CONFLICT reconciliation workflow; never
  mutate old immutable receipts or bulk-ACK the emulator's historical queue.
- Old thin financial events lack authoritative amounts/children. Recovery needs
  the owning source graph; do not manufacture zero invoices or inferred cash.
- All source changes still require separately authorized Hosting rollout before
  they can affect device convergence. Source push is not deployment.


## 2026-12-03 - Module mutation permission binding

The generic module authorizer could accept an allowed function from another
module. It now requires an active supported business role and a function prefix
owned by the aggregate domain before evaluating effective grants. The real
Supplier writer additionally binds upsert/archive to its matching mutation
permission, preserving the POS canonical create_supplier key and appropriate
legacy create/update/archive/manage keys. A read/view key cannot write a
supplier. Existing per-feature deny behavior still applies to Owner devices.

Three focused synthetic checks pass, including cross-domain key substitution,
unsupported role, read-key rejection, canonical supplier persistence and
unsupported-intent hold. This closes an authorization gap before more domain
writers are implemented; it is not completion of those writers.

The POS companion context now contains a concrete proposal for its missing
canonical graph producers. The approved three API files cannot manufacture
totals/children omitted by old POS commands. Additional POS feature-service
paths need user approval under the existing file-scope rules. No new files,
schema or dependencies are proposed. Hosting deployment remains unperformed.

## 2026-12-03 - Canonical group persistence and shared supplier identity

The user approved all POS graph-producer paths listed in the companion
PROJECT_CONTEXT.md. The existing shared transaction/adapter files can be
extended without new files, tables, schema versions or dependencies.

API service changes in this phase:
- CRM group upserts now validate the complete saved source, exact mutation
  permission, classification permission, scope, duplicate labels and revision
  before inserting/updating crm_groups. Recovery reads the canonical group,
  independently of retained receipt payloads. Unsupported group actions remain
  a repairable projection-required hold.
- Supplier references reuse a stable tenant-wide master/UID across branch
  identities. The canonical record version governs cross-branch conflicts;
  snapshots preserve the original device UID instead of generating aliases.
- A receipt revision ahead of its canonical supplier/group source is held for
  reconciliation. It cannot label stale source data with a newer receipt version.

Verification: five selected synthetic operational-sync tests passed, covering
canonical supplier/group writes, shared supplier branch identity, stale base
and missing-source holds, domain/action permissions and unsupported intent
handling. Python syntax compilation and git diff --check passed. No live SQL,
Hosting deployment or device queue reconciliation was performed. The previously
documented baseline BUSINESS_POLICY_UNAVAILABLE protocol-fixture failure remains
unresolved; no full round-trip acceptance is claimed. Remaining domain graphs
and reviewed historical receipt/legacy reconciliation are still in progress.

## 2026-12-03 - Safe canonical graph rollout negotiation

The approved POS shared engine and Sales service now capture the actual saved
owner graph inside the original SQLite transaction. Commands contain action
and canonical_graph {version:1,intent_hash,rows}; original intent parameters
are omitted from the wire. Rows use explicit table/UID/full portable source
envelopes, bounded to 512 rows/512 KiB. Existing v1 and Inventory formats remain.

POS verifies canonical_graph_version=1 before transmitting a graph. Older
Hosting versions can otherwise create terminal REJECTED receipts for an unknown
shape. This service advertises graph version recognition and explicitly raises
repairable SYNC_V2_CANONICAL_PROJECTION_REQUIRED 409 for unfinished module and
customer graph writers. It never falls through to a partial master write or
echo-only APPLIED receipt. Recognition is NOT completion of business writers.

One selected synthetic test passed, extended to cover Supplier/CRM/Sales graph
holds with no identity/receipt creation. Python syntax compilation and diff
checks pass. POS basic tests: three focused graph tests plus the existing Sales
checkout test extended for complete saved financial facts and historical import.
Targeted POS analysis: zero errors/warnings. No Hosting SQL, deployment or new
device installation occurred. Canonical graph persistence/recovery for remaining
domains and historical reviewed reconciliation are still in progress.

### 2026-12-04 - Offline-first local import caps clarification

User explicitly authorized correcting import behavior: local Excel/CSV upload
must validate/write existing SQLite tables offline, without requiring Hosting to
supply an absent product/category/unit row-cap key. This supersedes the earlier
POS handoff that treated missing row caps as a blocking policy prerequisite.

- app/modules/devices/system_sync.py: clarify _current_plan's existing contract.
  Confirmed org_plans schema supplies only device_limit; response remains
  {devices:N}. Missing row-cap keys require no online lookup or fabricated
  quota. No endpoint, response fields, schema or permissions changed.
- POS existing data_import_service.dart enforces explicit cached caps against
  local SQLite counts, permits absent row caps/snapshot, and retains Owner/
  Manager, active branch/device, feature, write-lease, duplicate and transaction
  checks. The POS fix works with the already deployed devices-only response;
  this API comment clarification needs no Hosting deployment for import to work.
- Existing .ai/tests/test_device_system_sync.py already asserts devices-only
  snapshots, revisions, scoped plans, valid licenses and unavailable-plan
  rejection; no duplicate test was added. All 22 mocked tests passed using the
  existing local test runner. No live Hosting SQL, deployment or Admin edits.
- POS native build and actual emulator save acceptance are recorded separately
  in App_Kallah_POS/.ai/PROJECT_CONTEXT.md; source/tests are not proof of sync
  acceptance or completed historical conflict reconciliation.

### 2026-12-05 — DEV inventory import replication

- `app/modules/sync/service.py` accepts the revision advertised for an older
  unit, category, product or branch price first delivered by a v2 snapshot.
  Once the row has a replica identity, commands use its stored revision.
  Product and price code lookups require the authenticated branch catalog.
- `.ai/tests/test_operational_sync.py` covers writes from Device A, idempotent
  retries, Device B changes and another branch's catalog boundary. Operational
  Sync, Phase 0 and System Sync passed 56 tests with disposable databases.
- The POS import and sync tests used the actual 121-product workbook. The
  local Flask API accepted 263 commands and the second POS SQLite database
  applied all 121 products and branch prices. A legacy import also replicated
  its opening stock and settled the source queue after the API receipts.
- No schema migration is required. Live DEV hosting and physical-device
  acceptance are pending. The 15 broader module graph domains still require
  complete canonical writers and projections before they can be negotiated.


## 2026-12-06 - Retain registered-device login across refresh retries (DEV)

Owner preapproved fixing POS activation/session and multi-device sync defects,
including tests without waiting for further approval. This is the clean DEV
checkout at D:/My Project/WebApp/api.kallah.in/dev on Dev_v01. Publish/PRD,
TST, Admin, live SQL, keys, grants, R2 and schema are unchanged. No new repository
files/dependencies/migrations were introduced.

Problem: a lost refresh response can leave the app holding the previous token;
legacy retry rejected it and could revoke the active session. Auth-session
inactivity/absolute expiry also forced activation despite unchanged registration.
Identical activation retries previously revoked their own first session.
The exact historical INVALID_SESSION reason on the owner's devices remains
unconfirmed without hosting session/log metadata.

Changed existing files:
- app/modules/auth/service.py: optional registered refresh protocol 2 accepts
  installation_instance_id, refresh_request_id, installation_proof, license_proof.
  HMAC proofs bind device ID, installation, request UUID and presented token to
  existing device/license key digests. Current or same-generation retry returns
  the same deterministic successor; only its hash is stored. Invalid/stale tokens
  reject without revoking a login. A valid registered request can renew expired
  auth-session windows after rechecking all current device/license/tenant/branch/
  user grants, key proofs and finite license expiry. Explicit revoked_at remains
  authoritative. Access tokens retain their 15-minute TTL. Legacy refresh requests
  retain the old contract/expiry, with stale-token revocation removed.
- app/modules/auth/routes.py: forwards those optional protocol fields.
- app/modules/devices/service.py: same installation/request/actor activation retry
  in the existing ten-minute window returns its original deterministic initial
  refresh/session. Different actors use normal reauthentication. A session whose
  refresh already advanced returns ACTIVATION_ALREADY_COMPLETED instead of
  reverting or revoking it. Encrypted SQLite key continuity is preserved.
- .ai/tests/test_device_replacement.py: disposable SQL tests for lost replies,
  repeated requests, old-generation replay, wrong proofs/installation, key/access
  changes, expired login renewal, offline retry after date renewal, and explicit
  session revocation. No live session is reenabled.
- .ai/tests/test_device_business_identity.py: current branch fields and new
  initial-refresh helper in its existing synthetic fixture.

POS dependency: App_Kallah_POS v1.0.1 persists the pending refresh UUID in the
existing secure activation record before network delivery. Retries after timeout
or restart reuse it until the successor is saved. Raw keys/passwords are not
sent in refresh requests. POS now checks current online license renewal before
rejecting an outdated cached expiry; existing offline lease restrictions remain.
Deploy DEV backend before relying on full retry/registered renewal behavior.
Old servers ignore the optional fields and retain the old refresh behavior.

Validation: 64 related local tests passed (device replacement, system sync,
business identity, operational sync), including 14 activation/refresh tests.
Tests use disposable configuration and databases; no live SQL/DDL. Separate
synthetic checks verified all eight typed inventory handlers accept POS receipt
metadata without changing command hash/replay/scoping behavior. POS verification
is documented in its PROJECT_CONTEXT.md: 84 affected tests, Android debug build,
in-place emulator installs, retained login, online/offline local bill saves.
No production or hosted acceptance is implied by local tests or Git push.

Remaining: complete canonical writers/read projections for 15 V2_MODULE_DOMAINS
(including sales_document) remain absent from sync/service.py and are deliberately
not advertised. Auth deployment DOES NOT enable Sales replication. Never advertise
these domains or return echo/partial APPLIED receipts until full domain financial,
stock, identity and recovery mapping is implemented and tested. Existing hosting
ops_documents/ops_document_items/fin_payments differ from local pos_sales graphs.
On-device test bills are safely PENDING/NOT_SYNCED; do not reset queues or delete
hosting records. Both emulators reopened Dashboard without new credentials after
APK update; this is not proof of the new backend protocol being live. Moto was
not connected for final installation. No SSH profile/hosting connector was
available for deployment; Downloads env DB settings were hosting-local.

DEV-only hosting command (after pushing this commit; no dependency change):
```bash
(
set -euo pipefail
root="$HOME/api.kallah.in"
[[ "$(git -C "$root" branch --show-current)" == Hosting_v01 ]] || exit 1
[[ "$(git hash-object "$root/passenger_wsgi.py")" == 2539d0aef17bf29d07d912f691d7889aa898b79e ]] || { echo "Gateway differs from reviewed worker implementation; stop."; exit 1; }
cd "$root/dev"
[[ "$(git branch --show-current)" == Dev_v01 ]] || exit 1
export KALLAH_PYTHON="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
[[ -x "$KALLAH_PYTHON" ]] || exit 1
bash .ai/scripts/hosting/pull.sh
"$KALLAH_PYTHON" -B .ai/scripts/hosting/verify_api.py --environment DEV
)
```
The live Hosting_v01 gateway starts a fresh scoped subprocess per request using
one shared virtualenv. The dedicated-venv deploy/install guard is not compatible
with this hosting layout. Use the existing guarded DEV pull and read-only API
preflight instead; no dependency install or Passenger restart is needed for
DEV-only Python source updates. Use the full audit block below for deployment.
Deployment was NOT run in this session.
Already explicitly revoked historical sessions require normal authorized
reauthentication/recovery, not a blanket SQL update to clear revoked_at.


### 2026-12-06 - Owner-operated cPanel audit and DEV deployment

Owner confirmed /home/dnatechy/api.kallah.in stays on Hosting_v01, with DEV
child Dev_v01, TST Test_v01, PRD prd_v01, preserved Publish. External SSH is
provider restricted; owner executes cPanel Terminal commands and returns output.
Root has an unexpected untracked `t prd; do`; inspect it without execution or
removal before DEV changes. Do not switch root branches or alter shared .env.
Owner verified the shared Python path /home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python.
The reviewed Hosting_v01 gateway launches a fresh child process per scoped request;
DEV-only Python updates need no Passenger restart. The existing dedicated-venv
install/deploy guard intentionally remains unchanged. Use the guarded pull.sh
and verify_api.py without installing dependencies or restarting the shared gateway.
The following block audits only DEV, prints schema metadata and safe session/log
summaries, and verifies public DEV health plus unauthenticated endpoint rejection.
It does not claim authenticated sync passed.
The owner reported deploying auth d139c88, but Sales remains PENDING because its
canonical writer is absent; schema output is needed before the next writer patch.
No direct hosting access or actual results are available to this local session.

```bash
(
set -euo pipefail
kallah_root=/home/dnatechy/api.kallah.in
[[ "$HOME" == /home/dnatechy ]] || { echo 'Unexpected hosting account'; exit 1; }
[[ "$(git -C "$kallah_root" branch --show-current)" == Hosting_v01 ]] || { echo 'Hosting root must remain on Hosting_v01'; exit 1; }
kallah_root_head=$(git -C "$kallah_root" rev-parse HEAD)
kallah_env_hash=$(sha256sum -- "$kallah_root/.env")
git -C "$kallah_root" status --short
[[ "$(git hash-object "$kallah_root/passenger_wsgi.py")" == 2539d0aef17bf29d07d912f691d7889aa898b79e ]] || { echo "Gateway differs from reviewed worker implementation; stop."; exit 1; }
export KALLAH_PYTHON=/home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python
[[ -x "$KALLAH_PYTHON" ]] || { echo "Shared hosting Python not found"; exit 1; }
"$KALLAH_PYTHON" -B - <<'PY'
import sys
from pathlib import Path
expected = Path("/home/dnatechy/virtualenv/api.kallah.in/3.10").resolve()
assert sys.prefix != sys.base_prefix and Path(sys.prefix).resolve() == expected, "Wrong shared virtualenv"
print("SHARED_PYTHON_OK")
PY

# Inspect the unexpected file. Never execute, delete or move it.
"$KALLAH_PYTHON" -B - <<'PY'
from pathlib import Path
import hashlib,re
p=Path('/home/dnatechy/api.kallah.in/t prd; do')
if p.exists() or p.is_symlink():
    st=p.lstat()
    print('UNTRACKED_FILE',p.name,'bytes',st.st_size,'mode',oct(st.st_mode))
    if p.is_symlink() or not p.is_file() or st.st_size>65536:
        raise SystemExit('Unexpected file requires manual inspection; no deployment performed')
    raw=p.read_bytes()
    print('UNTRACKED_SHA256',hashlib.sha256(raw).hexdigest())
    for line in raw.decode('utf-8',errors='replace').splitlines()[:20]:
        if re.search(r'password|secret|token|authorization|private|credential|key\s*=|DB_',line,re.I):
            print('[credential-related line omitted]')
        else:
            print(re.sub(r'[A-Za-z0-9_+/=-]{28,}','[long value omitted]',line[:250]))
else:
    print('UNTRACKED_FILE_NOT_PRESENT')
PY

cd "$kallah_root/dev"
[[ "$(git branch --show-current)" == Dev_v01 ]] || { echo 'Expected independent DEV checkout on Dev_v01'; exit 1; }
[[ -z "$(git status --porcelain)" ]] || { git status --short; echo 'DEV local changes need review; stopped'; exit 1; }
# Reuse the environment checkout guard, and verify DEV using the shared venv.
# The dedicated-venv install guard is not applicable to the shared gateway.
source .ai/scripts/hosting/common.sh
require_environment_repo
"$KALLAH_PYTHON" -B .ai/scripts/hosting/verify_api.py --environment DEV
"$KALLAH_PYTHON" -B - <<'PY'
from passenger_wsgi import application
from app.core.database import get_engine,current_db_env
from app.core.config import required
from app.integrations.r2 import bucket_name
from sqlalchemy import inspect,text
assert current_db_env()=='dev' and bucket_name()=='kallah-dev','Wrong DEV binding'
with get_engine().connect() as db:
    selected=db.execute(text('SELECT DATABASE()')).scalar_one()
    assert selected==required('DB_NAME'),'Unexpected database'
    print('DEV_DATABASE',selected,'BUCKET',bucket_name())
    print('DB_UTC',str(db.execute(text('SELECT UTC_TIMESTAMP()')).scalar_one()))
    schema=inspect(db)
    for table in ('ops_documents','ops_document_items','fin_payments','inv_stock_movements',
                  'inv_stock_balances','fin_cash_sessions','fin_cash_entries',
                  'crd_obligations','crd_allocations','mst_party_terms','mst_customer_item_prices',
                  'ops_document_steps','ops_schedules','syn_replica_identity','ops_replica_log',
                  'org_auth_sessions','org_devices'):
        if not schema.has_table(table):
            print('TABLE_MISSING',table)
            continue
        print('TABLE',table,[(c['name'],str(c['type']),c['nullable']) for c in schema.get_columns(table)])
    # Existing test devices only. Never expose session IDs, tokens or key digests.
    rows=db.execute(text('SELECT device_id,COUNT(*) AS sessions,'
        'SUM(CASE WHEN revoked_at IS NULL THEN 1 ELSE 0 END) AS unrevoked,'
        'MAX(created_at) AS latest_created,MAX(last_rotated_at) AS latest_refresh,'
        'MAX(refresh_expires_at) AS refresh_until,MAX(session_expires_at) AS session_until '
        'FROM org_auth_sessions WHERE tenant_id=:tid AND branch_id=:bid '
        'AND device_id IN (2027,2028) GROUP BY device_id'),
        {'tid':5886507036009367961,'bid':2016}).mappings().all()
    print('DEVICE_SESSION_METADATA',[dict(row) for row in rows])
    print('SALES_RECEIPT_COUNTS',[dict(r) for r in db.execute(text(
        "SELECT result_code,COUNT(*) AS records FROM ops_replica_log "
        "WHERE tenant_id=:tid AND branch_id=:bid AND aggregate_kind='sales_document' GROUP BY result_code"),
        {'tid':5886507036009367961,'bid':2016}).mappings()])
PY

# The gateway starts a fresh DEV process per request; pull only DEV and verify.
# No dependency install, no shared Passenger restart, no SQL migration.
bash .ai/scripts/hosting/pull.sh
"$KALLAH_PYTHON" -B .ai/scripts/hosting/verify_api.py --environment DEV
git log -1 --format='DEV_COMMIT %h %s'
"$KALLAH_PYTHON" -B - <<'PY'
import json,re
from pathlib import Path
from urllib.request import Request,HTTPRedirectHandler,build_opener
from urllib.error import HTTPError
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
opener=build_opener(NoRedirect())
for path,expected in (('/api/v1/health',200),('/api/v1/sync/v2/capabilities',401),('/api/v1/devices/status',401)):
    req=Request('https://api.kallah.in/dev'+path,headers={'X-Kallah-Env':'dev','Accept':'application/json'})
    try:
        with opener.open(req,timeout=20) as response: code,raw=response.status,response.read(65536)
    except HTTPError as error: code,raw=error.code,error.read(65536)
    assert code==expected,(path,code,'unexpected HTTP status')
    if path.endswith('/health'):
        data=json.loads(raw)['data']
        assert data.get('environment')=='dev','Wrong live API environment'
        print('LIVE_DEV_HEALTH',data)
    else: print('PROTECTED_ENDPOINT',path,code)
found=False
for name in ('stderr.log','passenger.log','log/passenger.log','logs/passenger.log','tmp/stderr.log'):
    p=Path(name)
    if not p.is_file() or p.is_symlink(): continue
    found=True
    with p.open('rb') as stream:
        stream.seek(max(0,p.stat().st_size-131072))
        lines=stream.read().decode('utf-8',errors='replace').splitlines()[-300:]
    matches=[line for line in lines if re.search(r'INVALID_SESSION|ACTIVATION_|INSTALLATION_MISMATCH|DEVICE_ACCESS_INACTIVE|LICENSE_EXPIRED|auth/refresh|Traceback|ERROR',line,re.I)]
    print('DEV_LOG',name,'matching_lines',len(matches))
    for line in matches[-30:]:
        if re.search(r'authorization|password|refresh_token|access_token|device_key|license_key|secret',line,re.I):
            print('[credential-related log line omitted]')
        else: print(re.sub(r'[A-Za-z0-9_+/=-]{28,}','[long value omitted]',line[:400]))
if not found: print('DEV_LOG_FILES_NOT_FOUND: provide the DEV Passenger log location from cPanel')
print('E2E_NOT_YET_VERIFIED: capability support, matching receipts and both devices must be checked')
print('PENDING_RECOVERY: retain queues; do not clear data, change receipt states or replay financial SQL')
PY
[[ "$(git -C "$kallah_root" branch --show-current)" == Hosting_v01 && "$(git -C "$kallah_root" rev-parse HEAD)" == "$kallah_root_head" ]] || { echo 'Unexpected root change'; exit 1; }
[[ "$(sha256sum -- "$kallah_root/.env")" == "$kallah_env_hash" ]] || { echo 'Shared .env changed unexpectedly'; exit 1; }
echo 'DEV audit/deploy completed; root branch/commit and shared .env unchanged. Return the output for review.'
)
```


## 2026-12-06 — DEV canonical financial sync implementation handover

Owner requested committing current work and handing over before the context limit.
Live DEV is still owner-verified 19deafcb; the changes below are NOT deployed.
Hosting_v01, TST, PRD, Publish, shared .env and activation/device keys were not changed.

Implemented in the existing sync service:
- Canonical sales graphs write ops_documents, ops_document_items, fin_payments,
  inv_stock_movements and stock balances within the existing command/receipt transaction.
  Integer totals, scoped UID parents, permissions, immutable posted facts and
  allocation/evidence limits are checked. Repairable failures leave no rejected receipt.
- Customer price UIDs resolve customer/product/sale/actor parents; deterministic
  scope identity, positive prices, versions and soft deletion are validated.
  The owner's proposed customer price DDL needs no correction or physical SQLite FKs.
- Cash register/manual entries and customer receivable/payment/direct-settlement
  rows use existing canonical tables. Cash close checks current canonical balance.
- Snapshot graphs re-read canonical values; complete sale source graphs are preserved
  in existing ops_revision_audit under sales_source. Cash, sales and credit snapshot
  dependencies are ordered. Existing receipt/item-report reads exclude draft tombstones.
- Reusable migration: .ai/database/migrations/20261206_customer_item_prices.sql.
  Besides the owner's exact price-table definition, it adds nullable line deleted_at_ms
  without rewriting existing rows, and CREATE IF NOT EXISTS standalone settlements.
  The migration is pinned to dnatechy_kallah. It has NOT been executed on hosting.

Validation actually completed:
- 75 API auth/system/business/inventory/financial tests pass on disposable SQLite
  with verified DEV column contracts. Eleven financial tests cover two-device API
  directions, replay, canonical amounts, insufficient-stock retry, final-receipt
  rollback, scope/total tampering, direct customer settlement, cash close, draft
  tombstones and customer price identity/version/deletion.
- POS 61 targeted tests pass (sqlite_system_sync, sales_billing, cash_module,
  credit_dues_module). APK arm64/x64 debug built and installed using adb install -r
  on emulator-5554/5556. APK SHA256:
  455e96ee6d7b640b38161e0e4b8d343565cc26760c3194640e3973fc3265584e.
- Live unauthenticated DEV health returned HTTP 200; this is the OLD deployed API.
  Neither pending receipt recovery nor actual cross-device sync has passed yet.

Required continuation (do not mark complete):
1. Review the canonical graph writer on MariaDB/MySQL, especially scope/action
   tampering, cash approval/custody, snapshot dependencies, stale shared rows and
   migration compatibility. SQLite tests do not prove live MySQL behavior.
2. Explicit repairable holds remain for supplier obligation/payment source mapping,
   advance/return-credit/write-off/reversal evidence and non-sale payment writers.
   Do not claim all financial functions or every business table is finished.
3. Deploy ONLY Dev_v01 using existing pull.sh and shared Python
   /home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python. The gateway creates a
   fresh child per request; no shared restart/install or root branch switch.
   Apply the reviewed DEV migration, inspect the owner's existing price table
   keys/columns, then verify API health/capabilities and item UID identity mapping.
4. Keep original device queues/hashes/data. Tablet original pending sale UID
   a6572ff95c9fd5f2968584a32024f1c1, bill POS-1796523333897651-1fe227,
   Rs25 cash service BADAM MILK; phone offline bill POS-1796523463394917-6aa14d.
   Item UID ob-item-e6bdaf01bc5103037e0a7937a01ee465 must resolve through the
   scoped canonical product identity. Verify existing bodies unchanged, APPLIED
   receipt uniqueness and both actual bill histories before declaring recovery.
5. Post-install both sessions stayed active on DEV dashboard (2027 owner/2028
   employee). Last controller hold was system_sync_unavailable; original pending
   counts phone 1/tablet 3 (tablet also two branch-item commands). Legacy unresolved
   queue counts phone 3/tablet 4 need inspection, never deletion or forced ACK.
   Both devices have validated connectivity; inspect actual request failures.
6. Flutter attach could not establish its HTTP debugger connection even though
   native VM WebSocket summary worked. Fresh runtime SQL evaluation failed with
   code 113 (no compilation service). Temporary private VM URL/log/diagnostic
   files live in the owner's TEMP directory; never print URLs/tokens/keys.
7. Verify System, Business and Infrastructure channels; original bills; A ->
   Hosting -> B and B -> Hosting -> A; offline queue replay; auth refresh/restart.
   Moto was disconnected and is not verified. No SQLite or hosting data was cleared.


## 2026-12-08 - DEV branch receipt-font media transfer

Owner explicitly approved offline POS font assets and branch-wide custom font-file sync. API work is confined to Dev_v01 and reuses the existing R2 media routes/manifest; no database migration, dependency, shared .env, Hosting_v01, TST, PRD or Publish change.

- `app/modules/media_sync/service.py`: add receipt_font with font/ttf and font/otf MIME types and a 5 MB cap. Only authenticated owners/managers may upload or publish fonts. All authenticated devices in the same branch can read them. New font originals use the existing environment bucket and tenant/branch/device namespace with a full SHA-256 object suffix. Before manifest publication, validate primary branch font scope, extension, stored length, actual SHA-256 and bounded standalone SFNT Unicode Tamil cmap/table structure. Invalid/unavailable originals remain unpublished; image contracts stay unchanged.
- `app/modules/media_sync/routes.py`: fonts are returned only when GET /api/v1/media/manifest includes include_receipt_fonts=1. Default omission protects older image-only clients. Existing authentication, conditional manifest merge/retry and signed original-download paths are reused.
- POS Dev_v01 1.3.8+14 stores only font UID/hash/name and built-in font IDs in the existing branch_settings receipt template. Originals travel through media sync; pending/invalid files retain the previous complete local design. A new immutable scoped UID identifies each imported revision, preventing partial font changes from replacing a working design. The client revalidates both incoming and outgoing bytes and rejects cross-branch UIDs.
- `.ai/tests/test_app_updates.py`: 31/31 tests passed (24 existing plus 7 receipt-font tests). Covers actual route opt-in, same-branch reads, role/extension/size gates, namespace isolation, full-hash object names and corrupt/hash/Latin-only font rejection against fake R2. Actual bundled Noto Sans/Serif Tamil bytes also passed backend validation; Lato correctly failed the Tamil requirement. POS targeted regression: 122/122 tests passed using real bundled fonts and independent local A/B stores with fake HTTP/R2, offline restart/retry and reverse transfer. These are not live hosting/device acceptance.

Deploy this Dev_v01 commit using `bash Scripts/hosting/deploy.sh --dev` from /home/dnatechy/api.kallah.in on Hosting_v01. The existing script stages/tests the candidate, uses the shared root Python virtualenv, fast-forwards only DEV and verifies gateway isolation. No DDL, shared restart, root branch switch, secret overwrite or manual manifest edit is needed. Hosting deployment and live branch custom-font delivery remain unverified until the owner executes the consolidated commands and supplies output; physical print acceptance also remains pending.


## 2026-12-08 - DEV common regional-name sync (owner scope correction)

Owner corrected the active feature to DEV only, completing/testing DEV before any TST promotion. Earlier uncommitted Test_v01 edits were backed up and restored to dd8bd0e; no TST push/deployment/schema change or APK installation occurred. API work is solely Dev_v01; Hosting_v01, PRD, Publish, shared .env, license/device/session keys and existing data were not modified.

- New reusable .ai/database/migrations/20261208_regional_names.sql creates mst_regional_names only in existing DEV dnatechy_kallah. Physical columns include tenant/branch, record UID, entity_type/entity_uid/entity_host_key, name_field/name/regional_name/regional_language, source SHA256, manual/auto origin, actor, positive record version and modification/deletion times. Composite scope keys and two logical/canonical unique indexes prevent aliases from duplicating a name. No polymorphic FK is invented against nonexistent SQLite master tables: server resolves existing syn_replica_identity mappings and verifies canonical tenant/branch membership (supplier masters are existing tenant-owned references; each translation remains branch-owned).
- app/modules/sync/service.py raises schema max 10 -> 11 with min 7 preserved; adds strict PRODUCT/CUSTOMER/CATEGORY/SUPPLIER common writer, revision/source conflict checks, archive tombstones, canonical identity binding, page snapshots after parent records, and four permission-filtered name domains sharing one table. Schema/parent permission gates and X-Kallah-Regional-Names: 1 opt-in protect older apps and inventory-only devices. Existing command receipts/oplog/audit/checkpoint retry semantics remain in use; no new endpoint or arbitrary environment routing.
- Optional bounded regional_names_snapshot_json on sale/purchase graph lines is retained in the existing immutable canonical audit images for consistent reprint and cold recovery. Validate supported language keys and 180-character names. No canonical financial column rewrite or command-body backfill is introduced. app/modules/sync/business/module_graphs.py validates the same metadata for purchase/order graphs.
- app/modules/media_sync/service.py extends existing verified font objects to the selected supported regional scripts; existing SHA256, object scope, owner/manager writes, opt-in manifest and 5 MB limits stay in force. POS Dev_v01 v1.3.9+15 bundles correct fonts, one reusable editor, offline name table and receipt template language modes; schema11 requires this API deployment before APK installation.
- .ai/tests/test_operational_sync.py tests actual A -> API -> B and B -> API -> A name changes against disposable SQLite, lost-response replay without duplication, exact mutation permissions, source/hash/stale revision conflicts, canonical alias and foreign-branch rejection, soft deletion, signed cold snapshots after parents, and legacy opt-out behavior. These are synthetic local tests, not hosted/device acceptance.

Hosting deployment and SQL execution remain owner controlled. Use Hosting_v01 Scripts/hosting/deploy.sh --dev (shared existing Python venv, no root branch switch or nested restart). Run the migration only after checking current_db_env=='dev', configured DB_NAME and SELECT DATABASE() are both dnatechy_kallah, and R2 bucket is kallah-dev. Never run the TST deployment flag or create a new environment database for this feature.


DEV verification results (2026-12-08): test_operational_sync 35/35 passed, including the two new regional-name actual-route tests; test_app_updates 31/31 passed in a separate process. These use synthetic disposable databases/fake R2. POS targeted 150-test set: 149 passed, then the corrected optional-column export test passed in isolation; analyzer zero errors/warnings. DEV APK v1.3.9+15 com.dnatechy.kallahpos.dev was built and aapt checked (SHA256 8fd173486b2d42b41e46dd1ef1be07fe507c1934c8f64ce5dd4d09a8815022c8). It has not been installed: Moto retains DEV v1.3.8+14. Windows compilation is blocked by the printing plugin's PDFium dependency download. No live deployment, SQL execution, device name sync or physical print acceptance has been claimed.

## 2026-12-09 - Deployment Tracker

Read the branch-local [Deployment Tracker](<../Deployment Tracker.md>) before promotion/deployment. This owner-approved documentation setup adds the impact-report/approval workflow, single promotion commit per repository, source/target SHA tracking and mandatory actual-output verification between hosting, DB, API and device layers. It performs no feature promotion or runtime operation. The known-baseline section records the owner-supplied DEV deployment/schema/API/DB/R2 success transcript; older pending-deployment notes are historical. Current device bidirectional feature acceptance and Windows build blockers remain explicit; a source push or healthy API alone is not acceptance.

## 2026-12-12 - Record-check timestamp normalization & bounded diff details (`Dev_v01`)

- Updated `app/modules/sync/service.py`:
  - Extracted `_v2_sale_row_diff(db, scope, uid, rows, canonical_rows)` called by `_v2_check_sale_rows` and `v2_record_check`.
  - Normalized `Decimal` and `datetime`/`isoformat(sep=" ")` / `.000000` comparisons identically to `_v2_apply_graph`.
  - Added bounded `diff` (`missing`, `extra`, `diffs`, `counts`) when `status == "different"` (both `sales_document` and `customer`) and explicit `reason` (`missing_source_audit`, `canonical_check_failed`, `comparison_error`) when `status == "unverified"`.
- Verification: `FinancialSyncV2Tests` passed **14/14**. No schema migration required; owner must deploy `Dev_v01` to DEV hosting via `deploy.sh --dev` for live `BB0004`/`BB0005` diagnostics.

## 2026-12-12 - Ignore native bookkeeping columns in record-check & add sync issue report endpoint (`Dev_v01`)

- Live emulator check (`BB0004`/`BB0005`/`BB0007`) reported `Different fields: crd_obligations.modified_at_ms` even though both emulators held identical business data.
- Updated `app/modules/sync/service.py` & `app/modules/sync/routes.py`:
  - `_v2_sale_row_diff` now skips `modified_at_ms` and `record_version` for `_V2_GRAPH_NATIVE` tables (matching `_v2_apply_graph`). All material business columns remain strictly verified.
  - Added authenticated `POST /api/v1/sync/v2/report-issue` (`v2_report_issue`) writing bounded structured sync error reports (tenant, branch, device, actor, installation, domain, uid, label, status, reason, diff, message, timestamp) into existing `ops_revision_audit` (`aggregate_kind='sync_issue_report'`). Zero DB migration required.
- Verification: `modified_at_ms` diff returned `match`, `report-issue` returned `200` with `stored_in: 'ops_revision_audit'`, `FinancialSyncV2Tests` passed **14/14**.

## 2026-12-12 - Serialize v2_changes snapshot with branch lock (`Dev_v01`)

- **Problem:** Live test on `emulator-5554` / `emulator-5556`: Device A held `HB0008` (`DRAFT`), Device B resumed and paid it as `BB0008` (`POSTED`), and Device A stayed stuck showing `HB0008` in Held Drafts until manual cloud-sync on `HB0008` immediately fetched revision 2 and moved it to `BB0008` in Bill History.
- **Root Cause:** `v2_changes` was the only v2 read/write endpoint using `lock_branch=False` (line 4557). Under concurrent `v2_commands` writes, `replica_head_seq` and `ops_replica_log` were not read under the same branch lock, allowing `scanned_through = head_seq` to advance a peer's checkpoint past an uncommitted/just-committed change.
- **Fix:** Switched `v2_changes` to `lock_branch=True` in `app/modules/sync/service.py`, matching `v2_capabilities`, `v2_commands`, `v2_checkpoints`, `v2_record_check`, and `v2_snapshot`.
- **Verification:** `FinancialSyncV2Tests` passed **14/14**. Zero DB migration required; deploy `Dev_v01` via `bash Scripts/hosting/deploy.sh --dev`.


## 2026-12-12 - Customer and supplier invoice profiles

DEV POS uses the existing customer/supplier display-name and contact-name columns for an optional business and the named person. It uses the existing address_line for billing. Supplier command responses and snapshots now preserve the existing contact name, email and address in the SQLite projection. Older clients can omit the contact fields on edit without clearing a saved contact. Explicit blank business/contact edits from the updated app still clear that contact.

38 isolated operational-sync tests passed, including the supplier command and snapshot round trip. Deploy Dev_v01 for supplier peer delivery. The hosted database columns already exist.


## 2026-12-13 - v1 Final Update on DEV (`Dev_v01`): Customer Price Sync, Overall Bill Discount, In-App R2 Feedback API & Permission-First Access

- **Customer-specific price sync (`app/modules/sync/service.py`):**
  - Added `"sales_document"` to `V2_PAGE_DOMAINS["customers"]` so `mst_customer_item_prices` updates pulled on the Customers page sync cleanly across peer devices.
- **Overall Bill Discount on New Sales & Post-Sale Edits (`app/modules/sync/service.py`):**
  - Updated `_v2_validate_sale_graph` to validate overall bill-level discounts (`bill_disc = header_disc - sum(line_disc) >= 0`, `header_total = header_sub - header_disc + header_tax`) and reconcile `fin_payments` & `crd_obligations` against `header_total`.
  - Updated `_v2_graph_mapped_values` to split `item_discount_amount` vs `bill_discount_amount` using existing `ops_documents` columns (zero schema migration).
  - Added `"sales.billing.apply_bill_discount"` to `_v2_validate_financial_authority` writable keys and enabled post-sale overall discount updates in `_v2_financial_apply_row(..., allow_bill_discount=True)` across `ops_documents`, `fin_payments`, and `crd_obligations`.
- **In-App Feedback Recording R2 API (`app/modules/feedback/`, `app/__init__.py`):**
  - Added authenticated `POST /api/v1/feedback/upload-url` and `POST /api/v1/feedback/complete` (bypassing Flask's 2 MB body limit via presigned R2 `put_object` URLs, bounded to <=25 MB & <=65 s).
  - R2 key structure: `tenants/{tenant_code}-{branch_code}/support-feedback/{YYYY-MM}/{YYYYMMDD_HHmmss}_DEV-{device_id}_U-{user_id}_{short8}.{ext}` + companion `.json` metadata file, plus best-effort audit index in existing `ops_revision_audit` (`aggregate_kind='feedback_report'`, zero DB migration).
- **Remove Hardcoded Role Restrictions (`app/modules/sync/service.py`, `app/modules/devices/service.py`, `app/modules/media_sync/service.py`, `app/modules/voice_models/service.py`):**
  - Removed hardcoded `owner` / `manager` / `supervisor` role-code denials across financial authority, manual record repair, branch settings, work items, device data requests, receipt fonts, and voice model uploads; authorization now honors active branch assignment + Admin-configured feature decisions.
- **Verification (synthetic SQLite + mocked R2):**
  - `test_operational_sync.py`: **42/42 passed**
  - `test_device_system_sync.py`: **22/22 passed**
  - `test_v1_final_features.py`: **3/3 passed** (feedback R2 presigned upload/complete/scope/duration, new & post-sale overall bill discount sync, `customers` page `sales_document` domain).
- **Pending Hosting Acceptance:** Zero SQL migrations needed. Deploy `Dev_v01` to DEV hosting via `bash Scripts/hosting/deploy.sh --dev` and verify live R2 feedback upload + cross-device customer price / bill discount sync.

- **Follow-up fix (2026-12-13):** Restored `owner`/`manager` fast-path before DB policy lookup in `app/modules/media_sync/service.py` and `app/modules/voice_models/service.py` (while still keeping hardcoded `receipt_font` / voice `model` role-denials removed so any non-owner with granted Admin feature permissions succeeds). Verified `test_app_updates.py` **31/31 passed** (`deploy.sh --dev` pre-deploy gate).

DEV sync recovery | financial_sync.py verifies equivalent concurrent bill edits against the latest event and canonical facts. service.py acknowledges matching retries once and holds divergent edits. Regression in test_operational_sync.py.

## 2026-12-22 V05 pilot

See Scripts/v05/README.md for the DEV-only /api/v1/v05 API, Admin approval, rollout and rollback. Separate V05 owners and journal only. No legacy business migration.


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
