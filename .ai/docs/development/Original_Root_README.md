## Device-scoped Sales numbering (2026-11-15)

Business capabilities advertise `sales_document_number_version: 1` as protocol
support, never authorization. Normal Sales optionally accept `sale_number`:
`<authenticated numeric device ID>-S-DDMMYY-000` (three digit daily suffix).
The App reserves this with its immutable encrypted SQLite outbox before delivery.
The API validates the device/date/shape and rejects an already-used branch Sales
number with `SALE_NUMBER_CONFLICT`, under the existing branch transaction lock.
UUID operation ID, request hash, original actor and receipt replay stay unchanged.
Legacy requests and already committed numbers remain valid and are not rewritten.

Cash remains posted + confirmed atomically with stock/payment/cash entries.
UPI remains pending/draft until trusted provider confirmation; numbering does not
authorize confirmation, credit, refunds or editing posted invoices. No DDL,
production data/grants or deployment changes. Validation: Python 285 run / 8
skips; owned disposable MariaDB 26/26 PASS (including concurrent Cash, numbering,
replay/collision and pending UPI integrity). Physical-device acceptance is separate.

## Normal encrypted module entity feeds (2026-11-11)

GET /api/v1/sync/operational/entities/<domain> serves bounded100-row pages of
authorized canonical entity records, not cached response pages or report totals.
Domains: inventory, sales, sale_receipts, suppliers, purchases, expenses, assets,
orders, order_details, returns, employees, branch_profile. The current session,
license, plan, branch, user and explicit source features are revalidated before
and after extraction. Scope overrides are rejected. Continuations bind policy
revision, full content digest and branch cursor; master changes also invalidate
the digest. No server DDL, seed, entitlement, business mutation or QA flag change.
Additional domains: cash_sessions and report_sales/report_payments/report_purchases/
report_expenses/report_items/report_cashbook/report_attendance (20 total).
Cash transmits reconciled raw headers/entries, not expected balances, and requires
both cash.view and cash.ledger. Reports transmit a complete bounded canonical
source envelope with explicit calendar coverage, including for empty results;
current-date-only coverage applies when reports.date_range is denied. Client
calculations use these encrypted source records, never server total caches.
Paid cash Expense links are validated by tenant/branch, paid status/method/time,
positive exact zero-tax amount and one-to-one debit. Unsupported tax cases remain
restricted; no expense payment/approval or offline posting authority is enabled.
Deploy this code before the matching App SQLCipher10 module reader rollout.

# KALLAH API — Safe Publish (Activation + Gated Phase-0/Phase-1 Endpoints)

> **Current feature-access documentation:** [effective Plan → Branch → Role/User backend contract](implementation/09_Feature_Entitlement_Runtime_Contract.md). Admin permission preview and normal business read checks presently have **different defaults**, and branch OFF is not yet enforced by the normal Purchase helper. SQL 08 and production grants are separate approvals. This note does not deploy new code.


Current scope: native device activation, Admin, owner-only DB/R2 diagnostics, plus an authenticated **readiness** route and opt-in experimental Phase-0 sync-probe / Phase-1 read-only Inventory routes. On `APP_ENV=production`, experimental sync and Inventory functions are **hard disabled** even if their flags are accidentally set. No business payments/stock/sales writes have been published. Pushing GitHub code does not deploy to MilesWeb. See [Publish deployment and verification](../deployment/implementation/08_Publish_Rollout_Gates.md).

## Mandatory hosting prerequisites

1. Back up the actual MilesWeb KALLAH database. Apply SQL/modification/04_device_activation_and_sqlite_key.sql from API Dev_v01 **manually**, after schema and migrations 01–03. Run its read-only verification. The Publish branch intentionally contains no SQL.
2. In the **untracked hosting .env**, preserve existing DB/R2 credentials. Add TWO separate random 64-hex secrets: KALLAH_SQLITE_KEK_HEX and KALLAH_LEASE_PRIVATE_KEY_HEX. Back up the wrapping secret separately from the MySQL database. Use DB_TIMEZONE=+00:00; verify historical IST branch/license records. Set KALLAH_DEVICE_TEST_ENABLED=true only during the test.
3. In a private hosting venv run: python .ai/scripts/maintenance/run_tool.py device_key_admin --generate-codes, obtain independent license and installation keys, and record their SHA256 hex. After backup and confirming exact IDs, update only intended existing demo digest columns in org_licenses and org_devices (full instructions in API Dev_v01 SQL/modification/04_device_activation_README.md). You cannot reverse existing SHA-256 hashes back to keys.
4. Install current requirements (cryptography added), then operator deploys via: cd /home/dnatechy/api.kallah.in && bash .ai/scripts/hosting/deploy.sh. Restart Passenger. No real secret belongs in GitHub or Flutter.

## Live API paths: https://api.kallah.in

- GET /api/v1/health — public app liveness ONLY.
- POST /api/v1/devices/activate — real one-time owner setup. Input JSON keys: email, password, activation_key (LICENSE), installation_key (DEVICE), platform (android/windows), installation_instance_id (UUID), activation_request_id (UUID). Both human keys use XXXX-XXXX-XXXX-XXXX; the UUIDs are generated by the client and retained for idempotent retry. NO numeric device_id requested.
- Activation data response: activated=true, numeric device_id, tenant_id, branch_id, tenant_name, branch_name, plan, license_expires_at, sqlite_key_hex (one fixed per-device key, **SECRET**), signed offline_lease (max 24 hours or earlier license expiry), offline_lease_expires_at, access_token, rotating refresh_token, expires_in=900. Never log/display tokens/SQLite key.
- POST /api/v1/auth/refresh — JSON {refresh_token,device_id}; stores only current SHA256 refresh hash on server. Keep new refresh token atomically on client. Tokens expire after 15 minutes; refresh inactivity 7 days; session absolute 30 days.
- GET /api/v1/devices/status — Bearer token. Current license expiry/plan, authenticated tenant_id/branch_id, tenant_name/branch_name and signed, refreshed offline lease. No SQLite key returned. Use on native app reopen/daily online check.
- GET /api/v1/diagnostics/database — Bearer owner. DB connected; already established via authorized session verification.
- GET /api/v1/diagnostics/r2 — Bearer owner. Cloudflare R2 connected/unavailable (read-only object listing, never upload).
- POST /api/v1/auth/logout — Bearer. Revoke current session.
- POST /api/v1/auth/login — HTTP 410 USE_DEVICE_ACTIVATION (old numeric-device-ID-only login removed).

## Phase-0/Phase-1 API routes (readiness safe, business operations blocked)

- `GET /api/v1/sync/capabilities` — authenticated **owner only**, returns safe feature-flag status without DB secrets or mutation. On production it reports `feature_enabled=false`, `ready_for_production=false`. This is the mobile Debug → Check sync API handshake.
- `GET /api/v1/sync/bootstrap`, `POST /api/v1/sync/push`, `GET /api/v1/sync/pull` — **disabled in production**, even if `KALLAH_SYNC_PHASE0_ENABLED=true`; allowed only with an isolated staging/development environment plus explicit feature flag. Only nonfinancial `sync_probe` is accepted (no sales/stock writes).
- `GET /api/v1/inventory/products` — **disabled in production**; staging-only branch-scoped read after `KALLAH_PHASE1_INVENTORY_READ_ENABLED=true`. No create/edit/stock transactions.
- **No schema auto-migrations** run when these routes are registered. The read-only `python .ai/scripts/maintenance/run_tool.py check_phase0_readiness` reports missing prerequisite tables/indexes. Do not enable experimental operations without schema/backup verification.
- Existing `KALLAH_DEVICE_TEST_ENABLED` gate applies to authenticated routes; it is independent of experimental feature flags.

## Expected failure codes

- 400 INVALID_KEY_FORMAT, 401 INVALID_ACTIVATION, 403 LICENSE_EXPIRED / LICENSE_NOT_STARTED / NATIVE_REQUIRED / DEVICE_LIMIT_REACHED / DEVICE_DISABLED, 409 DEVICE_ALREADY_ACTIVATED, 429 ACCOUNT_LOCKED, 503 DEVICE_TEST_DISABLED. Distinguish connection failures from credential/permission failures. Owner-only diagnostics reject employee/manager.
- No data is migrated or modified by /health or connectivity endpoints. The real activation endpoint writes registered claims, a wrapped key and a refresh session. It must not be used until SQL 04 is applied and the two private secrets exist.

## SQLite key / offline security

- Every device has a stable, random 32-byte SQLCipher key. It is stored AES-256-GCM wrapped in MySQL; server KEK lives in private .env. An authorized hosting operator can recover with python .ai/scripts/maintenance/run_tool.py device_key_admin --recover-device-key ID --show-secret (sensitive terminal output, never share). The license expiry does not delete the key or encrypted SQLite file.
- The native app stores its key in OS-backed secure storage and must use an actual SQLCipher library. SQLite-only libraries may silently ignore PRAGMA key — reject unencrypted fallback. No POS tables in the first Flutter task.
- Signed Ed25519 offline lease: backend public verification key printed by python .ai/scripts/maintenance/run_tool.py device_key_admin --lease-public-key (safe to embed in app). App must verify signature, bound device and expiration. Device compromise/time manipulation cannot be fully prevented client-side.
- Web activation currently returns 403 NATIVE_REQUIRED; no secure Web persistent offline encryption/session has been shipped.

## Live verification and rollback

1. GET https://api.kallah.in/api/v1/health should return data.status=ok after operator deploy.
2. Enter real registered owner email/password and BOTH keys on native Flutter setup. Check returned license expiry and device ID. Wrong key: 400/401; already claimed: 409; expired license: 403.
3. With Bearer token separately call /diagnostics/database and /diagnostics/r2 and inspect results. R2 connected only proves list permission, NOT upload.
4. In a private server terminal, python .ai/scripts/maintenance/run_tool.py check_connections --db --r2 performs read-only operator checks.
5. When testing finishes set KALLAH_DEVICE_TEST_ENABLED=false and restart Passenger. Do not run destructive SQL reset. For release rollback, restore reviewed Publish commit and redeploy with operator consent.

No runtime tests were run against your hosting database or live keys by GitHub authoring.

Reauthentication after 30-day session expiry: on the SAME registered native installation, re-enter owner email/password and both activation keys and reuse the securely saved installation_instance_id plus activation_request_id. Server creates a fresh session without returning sqlite_key_hex again after the first 10-minute retry window; keep using the existing OS-secured SQLite key. A different installed instance still receives 409 DEVICE_ALREADY_ACTIVATED, requiring authorized admin recovery/rebinding. Never regenerate the local key on reauthentication.


## Device-scoped business-name response (2026-11-04)

The registered business and branch names are returned by both `/devices/activate` and `/devices/status` from the existing `org_tenants.tenant_name` and `org_tenants.branch_name` columns, **only after** device/owner/license authentication. No public license-key lookup or new database columns. Already activated native POS devices get current names from status refresh without resetting their SQLCipher key. See [.ai/docs/development/implementation/04_Device_Scoped_Business_Name_Publish.md](implementation/04_Device_Scoped_Business_Name_Publish.md) for security, rollout and tests. GitHub changes must still be pulled/restarted on the MilesWeb Passenger app before they affect `api.kallah.in`.
