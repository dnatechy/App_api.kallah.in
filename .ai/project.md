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


## 2026-12-06 — Fix HTTP 500 on Registered-Device Session Refresh (`chk_org_auth_max30`)

- **Problem:** 15 minutes after activation (when the first access token expires), `POST /api/v1/auth/refresh` threw HTTP 500 `Internal server error` on MariaDB, causing POS devices (`emulator-5554` / `device_id=2027` and Moto) to stall on `session_refresh_unavailable` / `system_sync_unavailable` and stop pulling peer bills.
- **Root Cause:** `app/modules/auth/service.py:refresh_session` updated `org_auth_sessions.session_expires_at` and `refresh_expires_at` directly to `actor['valid_until']` (up to 1 year out), violating MariaDB's `CHECK` constraint `chk_org_auth_max30` (`session_expires_at <= created_at + INTERVAL 30 DAY`).
- **Fix:** Bounded `session_expires_at` to `min(valid_until, created_at + 30 days)` and `refresh_expires_at` to `min(valid_until, now + 7 days, session_expires_at)` (rolling `created_at` forward to `now` only when the 30-day window has elapsed for verified registered-device renewals), while keeping `license_expires_at` in the response equal to `valid_until`. No DB migration or POS/Admin rebuild required.
- **Verification:** Enforced matching `CHECK` constraints in `.ai/tests/test_device_replacement.py` (including 365-day license + 45-day expired session renewal); `test_device_replacement.py` (14/14) and `test_app_updates.py` (24/24) passed. Pending cPanel `bash Scripts/hosting/deploy.sh --dev` deployment and live multi-device sync verification.

## 2026-12-06 — Full LOCAL DEV Sync Audit & P0–P3 End-to-End Implementation (Dev_v01)

**Problem & Fixes Implemented:**
1. **Complete 26-Domain v2 Business Sync (`app/modules/sync/business/module_graphs.py`, `app/modules/sync/service.py`):**
   - Added canonical v2 graph writer `module_graphs.apply_module_graph` covering all 12 extended module domains (`supplier`, `supplier_catalog`, `crm_group`, `crm_engagement`, `order_document`, `purchase_document`, `return_document`, `expense_entry`, `staff_hr`, `branch_ops`, `asset_ops`, `report_def`) mapped to real MariaDB native and relational tables (`mst_suppliers`, `ops_documents`, `ops_document_items`, `fin_expenses`, `ops_branch_resources`, `ops_assets`, `ops_asset_maintenance`, `org_staff_profiles`, `org_staff_attendance`, `fin_payments`, `inv_stock_movements`).
   - Enabled all 26 domains in `V2_ENABLED_DOMAINS` with dynamic policy + schema gating in `_v2_enabled_domains_for_policy`; aligned `V2_PAGE_DOMAINS` (`returns`, `orders`, `purchase`, `dashboard`, `'credit'` alias).
   - Added `scanned_through` to `v2_changes` so quiet page streams advance checkpoints without false `410 REPLICA_SNAPSHOT_REQUIRED`.
   - Added `+ 1` bounded overflow checks (`413 SNAPSHOT_TOO_LARGE`) on snapshot queries; returned retryable `409 SYNC_V2_DOMAIN_UNSUPPORTED` instead of burning permanent `REJECTED` receipts for disabled domains.
2. **Real-Device MariaDB Compatibility Fixes Found During Live Dual-Emulator Testing:**
   - Fixed MariaDB `char(36)` `client_record_id` `DataError` overflow for >36-char POS UIDs (`cust-<32hex>`, `sup-...`, `exp-...`) via deterministic UUID5 mapping in `app/modules/sync/business/customers.py` and `module_graphs.py`, while preserving full original `entity_uid` in `syn_replica_identity` and `v2_snapshot` (`i.entity_uid AS replica_uid`).
   - Fixed `_v2_graph_actor` and `_v2_actor_matches` (`app/modules/sync/service.py`) to accept both numeric `"1"` and POS's real `"system:user:<tenant_id>:<user_id>"` format (strictly tenant-scoped), and preserved the prefix in `_v2_financial_project` for `fin_cash_sessions`.
   - Fixed initial `known_rev` fallback when `syn_replica_identity` is absent (`branch_settings`, `work_items`, `inv_unit_conversion`, `inv_stock_reservation`, `customer`).
3. **Security, Tenant/Branch Isolation, Media/Voice & Admin Policy Fixes:**
   - Added `AND tenant_id=:tid` defense-in-depth on v2 replica queries; guarded global `mst_units` against cross-tenant mutation/archive; enforced `inventory.stock_policy.allow_negative_stock` (default false) on `_v2_apply_inv_stock_movement` and mapped `inventory.stock_policy` in `app/modules/devices/service.py`.
   - Allowed staff to submit `PENDING_REVIEW` `work_items` while restricting `APPROVED`/`REJECTED`/`cancel` to `owner`/`manager`.
   - Added role/feature write guards to `app/modules/media_sync/service.py` (`_require_media_write_access`) and `app/modules/voice_models/service.py` (`_require_voice_upload_access`), plus R2 ETag optimistic concurrency (`IfMatch` with 3-attempt retry-merge) on `media_sync.upsert_manifest`.
   - Fixed `app/modules/platform_admin/role_feature_batch.py` 2-arg `m.bump(...)` crashes (lines 302 & 347 → 3-arg `m.bump(db, 'branch', f'{bid}:policy')`) and active-license selection (`status == 'active'`, `valid_until DESC`); passed `role_defaults` into `feature_policy.evaluate_catalog(...)` in `app/modules/platform_admin/management.py`.

**Verification Actually Run (LOCAL DEV ONLY):**
- `py_compile`: clean on all 9 modified/new Python files.
- Unit suites: `test_operational_sync.py` (33/33), `test_device_system_sync.py` (22/22), `test_app_updates.py` (24/24), `test_admin_feature_plan_role_permissions.py` (3/3), `test_admin_role_feature_batch.py` (`test_module_only_and_user_specific_deny_precedence` passed).
- Live LOCAL DEV (`https://192.168.1.4:8443/dev` + MariaDB `192.168.1.13:3306/dnatechy_kallah` + R2 `kallah-dev/local-dev/`) dual-emulator verification with Owner (`emulator-5554`) & Employee (`emulator-5556`):
  - Full 265-record Excel import, product price/stock update, R2 product image upload + peer download (`local-dev/tenants/K3F1A2-B3F/media/`), offline Cash Sale + cold-restart recovery, Customer create + soft-delete, Supplier create, Expense `canonical_graph` v1 create, Cash Register open shift (`275/275 APPLIED`, `0 non-applied`, `0 pending`, `0 conflicts`).
  - Rolled-back real Local MariaDB verification of all 12 extended `module_graphs` domains (12/12 `APPLIED`), cross-tenant `mst_units` guard (`CONFLICT`), negative stock guard (`CONFLICT`), staff `work_items` submit (`APPLIED`), Voice/Media RBAC (`403` for unauthorized Employee, allowed for Owner).

**Pending Acceptance / Deployment Guardrails:**
- LOCAL DEV only. No hosting deploy, no hosted DB/R2 mutations, and no `Hosting_v01` / `Test_v01` / `prd_v01` / `Publish` changes were performed.

## 2026-12-06 — LOCAL DEV MariaDB on owner's private LAN (approved)

The owner's actual MariaDB is at 192.168.1.13:3306, not on the Windows API machine (192.168.1.4). LOCAL DEV now pins KALLAH_LOCAL_DB_HOST to an explicit RFC1918 IPv4 host or 127.0.0.1. Hostnames, public addresses and wildcard addresses are rejected. Existing dnatechy_kallah DB name, dedicated non-root user, isolated activation secrets and shared kallah-dev R2 remain unchanged. Verified MariaDB TLS is required by default for LAN connections; optional KALLAH_LOCAL_DB_SSL_CA specifies its trusted CA (certificate must match IP SAN); the Windows trust store is used otherwise. Only on a trusted isolated development LAN with synthetic data, if the operator explicitly sets KALLAH_LOCAL_DB_ALLOW_PLAINTEXT_LAN=true and supplies no CA, unencrypted SQL is permitted with a startup warning. Do not forward port 3306 to the internet; restrict database grants/firewall to the API PC. API HTTPS stays mandatory. Read-only startup probes verify selected database and actual TLS cipher; each new TLS-required DB connection also checks its cipher. No hosting deployment or data mutations; mocked tests cover host acceptance, rejection, TLS policy and shared DEV R2. Real LAN authentication and TLS availability must be verified on the owner's PC.

## 2026-12-06 — LOCAL DEV reuses existing DEV R2 (owner correction)

LOCAL DEV connects to a pinned private LAN or loopback MariaDB and reuses R2_BUCKET_DEV=kallah-dev, R2_ACCESS_KEY_ID_DEV, R2_SECRET_ACCESS_KEY_DEV and common R2_ENDPOINT_URL/region settings from the private root .env. No fourth bucket or LOCAL R2 variables are needed; stale LOCAL R2 values are ignored. TST/PRD R2 credential reuse is rejected. Existing local activation/lease/DB secrets remain separate. Shared catalog and DEV app-update objects keep existing read paths; server-generated mutable test media manifests, image uploads, voice models/samples and storage helper keys use local-dev/ within the SAME bucket to avoid local DB ID collisions with hosted DEV. Hosted object paths are unchanged. API source changes only; no hosting deployment, data or R2 mutation. Mocked regression tests cover configuration and object scope; actual PC/R2/device acceptance is separate.

## 2026-12-06 — LOCAL DEV separated from hosted DEV (approved)

Supersedes remote MySQL local launcher. Windows launcher accepts a pinned private LAN IPv4 or 127.0.0.1 / dnatechy_kallah, dedicated non-root DB user, separately scoped KALLAH_LOCAL_* secrets and the existing kallah-dev R2 bucket. Process-private configure_local_dev is invoked only by Windows launcher, not hosted config or HTTP. API still uses DEV header and LD format, but publishes distinct stable local activation identity https://local-dev.kallah.invalid/dev (identifier, not network address). Existing hosted identity and branches remain unchanged. Local TLS remains required for app traffic; remote DB TLS path is not weakened. Existing platform-admin enroll-phone command can be run via launcher with physically verified phone public key. No business records copied, no hosted SQL or deployment. Local seed catalog and actual devices require operator verification.

Local Windows fixture regressions added to the existing app-update/environment unit suite: DEV-only dispatch, blocked sibling/source URLs, VS Code settings preservation, certificate SAN/idempotence and no .env mutation. These tests use temporary directories and no real DB or R2. CI execution pending at commit.

### Local Windows setup helper

`.ai/scripts/windows/setup_local_dev.py` prepares API-folder VS Code interpreter/launch configuration from the selected apienv executable and creates private local debug TLS files (loopback, emulator and explicitly supplied LAN IPv4). No hosted config, shared .env or OS CA store changes. Existing certs are reused if valid for requested addresses; changed IP/expiry requires deliberate renewal. Native client debug builds trust the public local CA via the explicit dart define only. Local setup/connection still needs owner verification.

## 2026-12-06 — Local Windows DEV diagnostics (owner approved)

Run the separate `.ai/scripts/windows/local_dev.py` with the local Conda apienv Python interpreter. It loads the single parent .env using existing DEV pinning, serves only HTTPS /dev/api/v1/*, uses canonical hosted identity in responses, requires verified remote MySQL TLS (CA and hostname), checks the selected database and encrypted connection plus DEV R2 before listening, and logs redacted route/status/error/request ID/timing. `app/core/database.py` adds a local-only TLS context; existing cPanel settings remain unchanged. No PRD/TST listener, no debugger/reloader, no schema change. Source checks pending; remote MySQL allowlist, server CA, local TLS certificate, credentials and device acceptance require owner setup. Do not copy PRD secrets into the local .env. Use a dedicated DEV DB user and test tenant; shared DB user is not an isolation boundary. Keep API keys and certificates private; no live deployment or SQL mutation performed.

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

## 2026-12-05 — Existing DEV binding compatibility

Owner confirmed the existing unscoped keys and legacy default database belong to DEV. The hosted configuration allows the existing DEV database overlap only with the exact legacy DEV security keys and no alternate DB override; other overlaps and cross-sector key reuse remain rejected. Root legacy routing is coordinated in Hosting_v01. Preserve encrypted device and license records; do not reset or rotate existing keys. Source review only; hosted resource checks and actual device acceptance pending.

## 2026-12-05 — Environment API mounting

Hosting_v01 routes marked activation to Dev_v01 (/dev, LD), Test_v01 (/tst, LT) or prd_v01 (/prd, LP). The process selects its DB and bucket from the private parent .env. Legacy root clients retain their previous bindings via a frozen Publish checkout. Public PRD releases accept the production bucket and legacy unmarked manifests. Environment preflight checks database identity, bucket, API identity and conflicting headers. The updated v2 test fixture includes the tenant code, branch code and registered platform read by session validation.

54 focused tests passed locally on this branch with synthetic providers, including update, identity, system sync, replay, branch isolation and v2 checkpoints. Look in Hosting_v01 for the common gateway, cPanel mount and rollback guide. Live resources, real devices and installers need hosting acceptance.

## 2026-12-04 — Phase 3 monitoring source

The optional HTTPS /check portal is authenticated by the shared .env username
and password hash. It uses an independent shared secret for short-lived
environment-specific monitoring requests to the fixed sibling API URLs.
Each API reports only its own DB, table/view metadata, R2 connectivity,
release versions and sync readiness. The portal can show an environment as
unavailable without failing the other environment rows. Readiness does not
indicate an observed device sync. Reports do not return tenant records or
signed download links. Enable and verify hosted routes later, and obtain
separate approval before the live root gains /check.

## 2026-12-04 — Phase 2 DEV API source

DEV issues LD licenses, TST issues LT licenses, and the existing LC keys keep
their current behavior. Admin issuance and license rotation use the server's
pinned environment. A marked license submitted to a different environment is
rejected before opening the activation database transaction. Device keys and
stored license digest formats use their existing contracts.

DEV/TST KALLAH POS installer requests verify the enrolled device's session
and registered platform. The selected R2 bucket and latest.json environment
must agree before a download can be signed. The public legacy release contract
is preserved. Existing system notices remain in the environment's pinned DB.
Client and release scripts must be updated before deploying the DEV/TST app
update requirement. Preexisting DEV/TST devices may continue using valid,
unmarked keys on their correct endpoint until reissued. No live hosting,
database, R2 or app installer changes were made in this source patch.

## 2026-12-04 — DEV Phase 1 hosting preflight

Reused the existing DEV deployment wrapper, hosting scripts, WSGI smoke test,
environment template and test workflow. On Dev_v01 the wrapper supports a
read-only preflight and invokes it before a normal DEV/TST restart. It checks
the dedicated virtualenv, pinned WSGI identity, rejection of unauthenticated
diagnostics and the wrong environment header, the selected MySQL database and
configured R2 bucket. The shared .env supports optional DB_NAME_ISOLATED_DEV
and DB_NAME_ISOLATED_TST overrides. A nested DEV/TST app refuses to start on
the legacy default database recorded in that file. Keep the existing root
application and config intact. No SQL migration, stored procedure, collation,
POS, app update routing or new repository path is part of this patch.

Python 3.10 syntax and local mocked config, WSGI, SQL identity and R2 checks
passed. Hosting shell execution, actual credentials, mounted endpoints and
device sync are pending. The last hosting audit recorded DB_DEFAULT_ENV=dev
on the live root, so confirm the active root DB and provision a separate DEV
schema if that overlap still exists. The original Windows checkout was
inaccessible in this session. No TST source promotion or live deployment.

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


## 2026-12-04 — Phase 1 schema comparison preparation

Reused the existing .ai/scripts/maintenance/inspect_pilot_schema.py; no new
file or folder created. Added an opt-in --compare-environments mode that uses
the private env file's separate DEV/TST/PRD database usernames and passwords,
pins each connection to the approved database name, and performs metadata-only
SELECTs against information_schema. Compares table/view types, engines and
collations, ordered column types/nullability/precision/charset, indexes,
foreign keys, constraints, triggers, routine metadata and events. Reports
per-environment base table/view counts and SHA-256 fingerprints plus bounded
differences against DEV. It does not read business records, secrets, defaults,
DDL, view/routine bodies or modify schema/data. It requires distinct DB users
and passwords and fails closed if a database mapping is wrong or metadata is
unavailable. User must create SELECT-only scoped DB users and populate private
.env before the command can run.

The same existing test module now covers fixed DB mapping, distinct users,
and metadata difference reporting. CI now includes Dev_v01 and runs focused
environment-isolation plus schema-tool tests on Dev_v01 and Test_v01; the
full historical regression/MySQL matrix remains enabled for Publish and
established feature branches / PRs to Publish. No folder structure changes,
hosting changes, DB queries, R2 writes or production changes performed.


## 2026-12-04 — Fix live schema comparison launcher failure

The first hosting run of --compare-environments failed before DB connectivity:
inspect_pilot_schema.py called dotenv_values() but imported only load_dotenv,
causing NameError. Fixed the existing import, added a regression test proving
the comparison reaches safe env validation, and changed redacted failure
reporting to show exception class only (never raw exception text, which could
contain connection details). This is code-only; no .env, DB, R2, hosting,
Passenger or Publish changes. After Dev_v01 CI passes, rerun the same read-only
comparison command using the fetched candidate checkout.


## 2026-12-04 — Safe environment validation diagnostics

The live schema comparison reached config validation and returned ValueError,
but the prior redaction hid which required setting was invalid. Added a
SafeConfigError for authored, non-secret validation messages: pinned DB name,
per-environment DB username/password presence, unique usernames/passwords,
DB_HOST, DB_PORT and DB_CHARSET. The CLI prints only these controlled messages;
raw DB-driver exceptions remain redacted to exception class. Added tests for
missing scoped credentials and duplicate users. This is Dev_v01 code-only;
no .env, DB, R2, hosting, Passenger or Publish changes.


## 2026-12-04 — Temporary shared MySQL account mode

Per the owner's explicit temporary approval, the schema comparison tool now
accepts the same DB_USER and DB_PASSWORD values for DEV, TST and PRD. Removed
only the duplicate-username/password rejection. Each connection remains pinned
to its exact configured database name (dnatechy_kallah,
dnatechy_kallah_tst, dnatechy_kallah_prd); wrong/missing database names and
missing credentials still fail closed. The shared MySQL account must be
granted the necessary read-only information_schema visibility and SELECT
access on all three databases for this schema audit. This shared credential
mode broadens the account's access blast radius; split per-environment users
remain recommended for the later hardening pass. Dev_v01 only; no .env, DB,
R2, hosting, Passenger or Publish changes.


## 2026-12-04 — Phase 1 live schema audit and shared DB runtime compatibility

Owner-provided live metadata report: all three databases have 84 base tables,
1 view, 1094 columns, 822 index entries, 241 FK entries and 11 triggers.
DEV has 451 constraint entries; TST/PRD each 407. The supplied DEV
CHECK_CONSTRAINTS CSV contains 157 checks, of which 44 table-level checks
across 30 tables correspond exactly to the reported missing checks. Twelve
 tables and 49 columns differ in collation; the platform-admin SQLAlchemy
model explicitly requires utf8mb4_bin. Routine names also differ; no procedure
body copied or maintenance/reset routine executed. The existing 30-table QA
staging DDL is not a complete live schema baseline. Review and test additive
TST repair separately, with backup and owner approval; PRD remains untouched.

The earlier shared MySQL account exception applied only to the audit CLI.
Runtime config also rejected duplicate DB credentials. Extend the temporary
owner-approved exception to DEV/TST runtime only, retaining exact DB/bucket
pinning, missing-field rejection, all R2/crypto uniqueness and the PRD strict
credential gate. Fix malformed newline test fixtures so negative assertions
exercise the intended duplicate checks, not invalid env formatting. No actual
.env, hosting, database or R2 mutation. No new repository paths. Focused CI
required; full regression and live deployment remain unverified.


## 2026-12-04 — Owner redirects Phase 1 to sync readiness; start Phase 2

Owner instructs stop general schema repair, collation normalization and stored
procedure work. Keep the audited differences as accepted development backlog;
no database DDL, repair script or maintenance procedure executed. Only schema
issues proven to block activation or actual sync should be fixed. Phase 1
source/DB connectivity verified; live DEV/TST hosting and R2 acceptance still
pending, PRD cutover reserved for Phase 4. Shared DB user temporary exception
remains for DEV/TST only; no production changes.

Correct prior PRD auth gate regression: KALLAH_DEVICE_TEST_ENABLED is the
existing mandatory real activation/login/refresh/authenticated sync switch,
not a credential bypass. Honor explicit owner setting in all pinned sectors.
Phase 2 first increment reuses existing activate, activation-check and status
routes, adding authoritative environment and canonical API base URL only on
server-pinned instances. Health also reports routing identity. Legacy root
has no new identity metadata. No gateway, client secure binding, lease trust,
release eligibility or live multi-device sync claimed complete. No new files.


## 2026-12-05 — DEV customer business sync extraction

Customer normalization and v2 customer writes now live in `app/modules/sync/business/customers.py`. The dispatcher in `app/modules/sync/service.py` imports them under their existing names. Supplier normalization uses the same function. Authentication, transaction ownership, receipts, changes, and checkpoints stay in their existing call paths. The wire format and database schema are unchanged.

Compared against Dev_v01 commit f94f221a5657 with disposable SQLite data. All 19 tests in SyncV2AndDeviceCommandTests and test_phase0_sync passed before and after, including command replay, changes, checkpoints, signed snapshot and branch scope. A separate SQLite probe returned identical customer results for create, edit, conflict, preferences, merge, archive, rejection and branch isolation. Both changed Python files compiled. A broader 40-test selection had the same 20 failures on both revisions. One reproduced cause is a fixture missing org_tenants.tenant_code during policy lookup. This DEV source change does not establish hosting deployment or mobile end-to-end acceptance.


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


## 2026-12-13 - DEV v1 Final Update (`Dev_v01`)

Implemented backend changes for the v1 final DEV update (zero SQL migrations required):
- **Customer price sync:** Added `"sales_document"` to `V2_PAGE_DOMAINS["customers"]` in `app/modules/sync/service.py`.
- **Overall bill discount (new + post-sale edit):** Updated `_v2_validate_sale_graph`, `_v2_graph_mapped_values`, `_v2_validate_financial_authority`, and `_v2_financial_apply_row` to split `item_discount_amount` / `bill_discount_amount` on existing `ops_documents` and sync `sales.billing.apply_bill_discount` edits across `ops_documents`, `fin_payments`, and `crd_obligations`.
- **In-app feedback R2 upload:** Added `app/modules/feedback/` (`POST /api/v1/feedback/upload-url`, `POST /api/v1/feedback/complete`) storing media + sidecar `.json` under `tenants/{tenant_code}-{branch_code}/support-feedback/{YYYY-MM}/{YYYYMMDD_HHmmss}_DEV-{device_id}_U-{user_id}_{short8}.{ext}` and indexing in existing `ops_revision_audit`.
- **Permission-first access (no hardcoded role gates):** Removed hardcoded `owner`/`manager`/`supervisor` role checks in `sync/service.py`, `devices/service.py`, `media_sync/service.py`, and `voice_models/service.py`; active branch assignment and Admin feature decisions remain enforced.
- **Verification:** `test_operational_sync.py` 42/42, `test_device_system_sync.py` 22/22, `test_v1_final_features.py` 3/3 passed (synthetic SQLite / mocked R2). Pending: owner DEV deploy (`bash Scripts/hosting/deploy.sh --dev`) and live device acceptance.
- Follow-up fix: restored `owner`/`manager` fast-path before DB lookup in `media_sync/service.py` and `voice_models/service.py` (keeping non-owner feature-permission uploads allowed without hardcoded `receipt_font`/`model` role blocks). `test_app_updates.py` **31/31 passed**.

## 2026-12-14 - Resilient Sync Architecture Hardening (`Dev_v01`)

Fixed the live Cash-sale open-drawer sync crash and hardened the entire v2 sync backend (zero SQL migrations required):
- **Root cause fix (`app/modules/sync/service.py:3374`):** `_v2_validate_financial_authority` previously ran raw `int(row["opened_by_user_uid"])` on `fin_cash_sessions` attached to Cash `sales_document` graphs; whenever a cash register was open (`opened_by_user_uid = "system:user:<tid>:<uid>"`), Python threw `ValueError`, which line `4337` swallowed into HTTP 409 `'Saved financial source is incomplete or malformed'`. Replaced with `_v2_graph_actor(db, scope, row["opened_by_user_uid"])`.
- **Per-command isolation (`partial_receipts: true`) & exact diagnostics:** `v2_commands` now supports `partial_receipts: true` returning per-command `HOLD` receipts (`error_code`, `error_message`, `http_status`) on command-scoped `400/403/409` errors while independent commands in the same batch commit and return `APPLIED` + `server_revision`. Validation exceptions in `_v2_apply_module_domain`, `v2_manual_record_repair`, and `v2_record_check` are now logged and include sanitized diagnostic error types.
- **Additional sync hardening:** Honor `ops_branch_settings['inventory.stock_policy'].allow_negative_stock` in sales stock deduction; tolerate sub-second truncation / 5s clock skew between cash payments and drawer close; defensive JSON parsing for cash-close variance approval `reason`; clean `POSTED -> VOID` bill voiding (`action: 'void_bill'`); multi-device offline `mst_customer_item_prices` LWW resolution across distinct sales; cross-user offline queue handoff for active branch members on the same device; fix `legacy_client(scope["tid"], ...)` for regional supplier names; guard non-numeric `host_key` in `business/customers.py`; fix `line_subtotal`, `purchase_in`, `inv_stock_balances` upsert, and `disabled` supplier status in `business/module_graphs.py`.
- **Performance & concurrency:** Added 60s non-SQLite table-column schema cache in `service.py` (eliminating ~58 metadata queries per 2s poll) and removed `FOR UPDATE` row locking from read-only `v2_changes`, `v2_capabilities`, and `v2_record_check`.
- **Verification:** `test_operational_sync.py` **42/42**, `test_v1_final_features.py` **8/8**, `test_app_updates.py` **31/31**, `test_device_system_sync.py` **22/22** passed (total **103/103**). Pending: owner hosting deploy (`bash Scripts/hosting/deploy.sh --dev`) and live multi-device acceptance.
- **Follow-up (2026-12-14 — Conflict Reason + Force Overwrite + Branch Settings UID Fix):** Updated `app/modules/sync/service.py` so `CONFLICT`/`REJECTED` receipts return clear `error_message` + `server_revision`; unified `ops_branch_settings` identity lookup by `host_key` to prevent UID-mismatch conflicts (`bset:` vs `system:branch:`); added audited `force_overwrite: true` support on non-financial editable domains (`branch_settings`, `regional_name_*`, `customer`, `supplier`, `inv_*`). Verified `test_v1_final_features.py` **9/9** and `test_operational_sync.py` **42/42** passed.

- **Root-Cause Fix (2026-12-14 — Eliminate False `branch_settings` & `regional_name_*` Conflicts):**
  - **`v2_snapshot` (`app/modules/sync/service.py`):** Emit canonical `bset:<bid>:<setting_code>` (or existing non-legacy `syn_replica_identity.entity_uid`) instead of raw `ops_branch_settings.record_uid`, preventing POS clients from starting edits at `base_revision=0` after snapshot recovery.
  - **`_v2_apply_branch_settings` (`app/modules/sync/service.py`):** Look up `syn_replica_identity` by `aggregate_uid`, canonical `bset:<bid>:<code>`, and `host_key`; normalize legacy `setting:<bid>:<code>` identities to canonical `bset:<bid>:<code>`.
  - **`_v2_apply_regional_name` (`app/modules/sync/service.py`):** Keep strict alias `CONFLICT` when `force_overwrite=False`, and update the canonical existing row cleanly when `force_overwrite=True` (previously even forced resolution failed on alias `record_uid` duplicates). Added specific conflict reason messages (`name_changed` vs `alias_duplicate` vs `hosting vN vs device vM`).
  - **`v2_commands` (`app/modules/sync/service.py`):** Record `base_revision = new_rev - 1` and canonical `aggregate_uid` in `ops_replica_log` on `APPLIED` forced overwrites so peer devices pull cleanly without `missing_predecessor`.
  - **Verification:** `test_v1_final_features.py` **10/10** + `test_operational_sync.py` **42/42** passed (52/52). Zero SQL migrations required. Pending: owner DEV deploy (`bash Scripts/hosting/deploy.sh --dev`) and live multi-device acceptance.


## 2026-12-15 — Targeted Per-Device Remote SQLite Repair (`device.sqlite_repair`)
- **Problem**: When a single POS device develops a local SQLite sync/state mismatch, operators need a safe way to send targeted SQLite repair statements via API to ONLY that exact device so it fixes its local DB and re-syncs 100% with hosting.
- **Changes**:
  - `app/modules/devices/service.py`: Added `DEVICE_SQLITE_REPAIR_SPEC`, SQL allowlist validator (`SELECT`/`INSERT`/`UPDATE`/`DELETE` only; rejects DDL/PRAGMA/ATTACH/multi-statement/comments), `admin_create_device_sqlite_repair()`, `admin_get_device_command()`, and `admin_list_device_commands()`. Reuses `ops_device_commands` + Ed25519 `cmd1.` signed envelopes bound to `(tenant_id, branch_id, device_id, installation_uid)`.
  - `app/modules/platform_admin/routes.py`: Added Platform-Admin-only endpoints `POST /api/v1/admin/devices/<int:device_id>/sqlite-repair`, `GET /api/v1/admin/devices/<int:device_id>/commands`, and `GET /api/v1/admin/devices/commands/<request_uid>`.
  - `.ai/tests/test_v1_final_features.py`: Added `RemoteSqliteRepairTests` covering SQL safety, targeted single-device delivery, Ed25519 `cmd1.` verification, and result retrieval.
- **Verification**: `test_v1_final_features.py` (12/12 PASS) and `test_app_updates.py` (31/31 PASS).
- **Hosting / Deployment**: Deploy updated API to DEV/TST/PRD (`deploy.sh --dev` / `--tst` / `--prd`). No new SQL migration required (reuses existing `ops_device_commands` table from `20261122_ops_device_commands.sql`).


## 2026-12-15 — Silent Remote Device DB & Backup Snapshot to R2 (`device.upload_db_snapshot`)
- **Problem**: Platform Admin needs to silently pull a targeted POS device's encrypted SQLCipher `.db` (openable with the device's encrypted key) AND portable `.kallahbackup` directly to R2 without notifying the device user/owner.
- **Changes**:
  - `app/modules/devices/service.py`: Added `DEVICE_DB_SNAPSHOT_SPEC`, `admin_create_device_db_snapshot()`, `create_device_snapshot_upload_urls()`, and `_snapshot_download_urls()` (attaches 10-min presigned R2 GET URLs to `admin_get_device_command()` when completed).
  - `app/modules/devices/routes.py`: Added `POST /api/v1/devices/commands/<command_uid>/snapshot-upload-urls`.
  - `app/modules/platform_admin/routes.py`: Added `POST /api/v1/admin/devices/<int:device_id>/db-snapshot`.
  - `.ai/tests/test_v1_final_features.py`: Added `test_admin_db_snapshot_queue_upload_urls_and_download_urls`.
- **Verification**: `test_v1_final_features.py` -> 13/13 PASS.
- **Hosting / Deployment**: Pending `deploy.sh --dev`. No new SQL migration required (reuses `ops_device_commands`).


## 2026-12-16 — Bulk Snapshot Query Optimization (Eliminate N+1 Timeout on Large Branches)
- **Problem**: New devices on live branches hit `network_timeout` on `/api/v1/sync/v2/snapshot` (`general` and `page:sales`) due to correlated `ops_replica_log` subqueries and per-bill `ops_revision_audit` (`sales_source`) N+1 queries.
- **Changes**: Replaced correlated `ops_replica_log` subquery with a single grouped join and pre-fetched latest `sales_source` rows in one bulk query in `v2_snapshot()` (`app/modules/sync/service.py`).
- **Verification**: `test_v1_final_features.py` -> 13/13 PASS.


## 2026-12-17 — Snapshot Customer Price Projection Fix (Unblock Edited Bills)
- **Root Cause**: When a posted customer bill was edited (`EDIT_POSTED_BILL`), old lines were soft-deleted and replacement lines had `customer_price_override=0`, yet `_v2_financial_projection()` still emitted stale/unmatched `mst_customer_item_prices` rows in `sales_document` snapshots, causing POS clients to throw `Customer price has no matching posted customer sale.` and pause sync.
- **Change (`app/modules/sync/service.py`)**: Added a post-pass in `_v2_financial_projection()` that drops projected active `mst_customer_item_prices` rows with no matching active posted `pos_sale_lines` row (`sale_uid`, `item_uid`, `unit_price_paise`) and sets `customer_price_override=1` on matching active lines so both existing and updated POS clients apply snapshots cleanly.
- **Verification**: `python -m py_compile app/modules/sync/service.py` -> PASS; full hosting unittest suite runs automatically via `deploy.sh`.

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
