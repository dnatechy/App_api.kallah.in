# Current addition — 2026-11-15 · Dev_v02 offline module shell

The original `policy1` contract below remains the 24-hour/session-bounded lease used by Dev_v01. Dev_v02 uses the additive `policy2` contract documented in [10_Device_Offline_Policy_V2.md](10_Device_Offline_Policy_V2.md). Do not extend or change policy1 expiry: the Dev_v01 verifier intentionally rejects longer leases.

The device activation and `/devices/status` responses now include `installation_key_revision`, a SHA-256 fingerprint derived from the existing `org_devices.install_key_digest`. Admin's existing signed installation-key rotation changes that digest; Dev_v02 compares the returned revision after reconnect and locks when it differs. No schema or Admin application change is required.

The API changes and tests are committed on Publish. The Publish CI run for the implementation commit completed successfully (API test job). Hosted deployment and live environment flags are separate operator actions; source CI is not proof of hosted state.

---

## 2026-11-11 - Signed effective READ policy and canonical Dashboard sources

GET /sync/operational/policy validates the current licensed session, device,
tenant/branch, original user and assignment before issuing policy1 Ed25519
signed bytes. The complete sorted effective catalog includes ALLOW and DENY
with reason codes and the same device-bound SHA256 revision as online business
capabilities. It works with zero Customer grants. The current shared Admin
plan/branch/role/user evaluator remains authoritative; no new commercial grants
or Admin bypass. A final policy reload rejects changes during issuance.
Expiry is <=24h and bounded by license/session/refresh/assignment windows.
The client only consumes a fixed READ/navigation allowlist offline; signed
sales.post/customer.manage decisions NEVER become disconnected write authority.
The older Customer-only read1 contract remains compatible and unchanged.

GET /sync/operational/dashboard/{sales,payments,expenses,purchases,cash} requires
current policy_revision plus Dashboard and each underlying source/module grant.
It returns complete bounded canonical source records, identity, coverage and
SHA256, never totals/series or cached /dashboard/analytics response objects.
Sales/Purchase posted headers, confirmed/pending Sales payment facts and Expense
reference status rows reuse validated existing source queries. Current Cash
transmits opening plus ALL reconciled current-session ledger entries; overlapping
sessions, invalid payment links or oversized generations fail closed. No active
session is represented only after an authoritative complete read. Client SQLCipher
computes integer-paise totals/buckets. History-enabled coverage is the last30 UTC
calendar dates, otherwise Today; older custom periods and stock projections are
not delivered. Stored DATETIME date semantics remain unconverted. Each generation
is <=5000 rows and independently scoped/policy-checked before and after its read.

No production SQL/migration/seed/grant or signing-key change is required. Admin
writes already feed the current evaluator and are reflected at the next full
policy refresh; no event table or new Admin UI is necessary for this mechanism.
No server mutation/upload is authorized by this read feed. Existing financial
server commit-time authorization/idempotency/stock/receipt checks remain unchanged.
Tests: full Python269 run (261 PASS/8 gated skips), owned MariaDB23/23 including
two licensed devices receiving branch+parent denies and exact Cash row parity.
The runner import failure was corrected before executing the successful owned
schema; no production connection. Exact source/CI pins are in App checkpoint13.

# KALLAH API — Effective business feature authorization implementation contract

## 2026-11-10 — Customer read revalidation and Branch assignment directory

Customer directory/profile reads now use the shared READ COMMITTED transaction
boundary and recheck customer.view after reading, so late revocation returns no
profile data. Existing Customer versions, original UUID/hash receipts, tombstones,
consent and CAS semantics stay intact. Flutter's schema7 derived profile storage
is actor/device/branch/policy-bound inside the existing fixed-key SQLCipher store;
it grants no offline access and never supplies a fallback after failed live reads.
Customer edit conflicts can be manually compared with current profiles. Only a
fresh missing-receipt check permits an atomic LOCAL replacement: new UUID/pending
intent plus retained original body/identity/audit. Save and server Send remain
separate. Committed receipt recovery never creates replacement work; this workflow
cannot replace financial, consent, archive or create operations.

GET /branches/staff requires branches.branch_users and its branches.view parent.
The caller's tenant, branch, licensed session, active assignment, explicit plan
entitlement and current role/user/branch policy are authoritative on entry and
after the read. Only bounded ascending assignment-ID pages are accepted; caller
tenant/branch/user filters and POST are rejected. Assignment windows are selected
at server UTC read time; active/disabled accounts are distinguished. Deleted
accounts, inactive/expired/future assignments and foreign branches/tenants are
excluded. Fields are assignment/user IDs, role, account status, stored access
window, self-marker and observed UTC time. No email, contacts, password material,
permission rows, keys or new grants are exposed. Role labels are not effective
access and do not authorize a role editor. Existing signed Platform Admin changes
appear on subsequent reads; no POS assignment/rebind/grant mutation is added.

Full Python246 run/238 PASS/8 gated skips; fresh owned MariaDB21/21 PASS, including
current assignment role/status changes and no financial/stock/outbox side effects.
Customer late-revocation tests and three Branch directory policy/isolation tests
pass. No canonical SQL migration/seed or production data/grant change is required.

## 2026-11-10 — Audited complete CSV, branch devices and open maintenance

POST /reports/{sales,payments,purchases,expenses,items,cashbook,attendance}/export
accepts an exact snapshot and optional paired dates. It reuses the bounded source
reader (31 dates/5000 rows), requires reports.export AND every underlying source
permission/module parent, and reauthorizes before commit. CSV includes ALL source
rows rather than just displayed pages, exact decimal IDs/paise, source totals and
provenance. Formula-like cells are escaped, UTF-8 output is limited to 2 MB, and
SHA-256 plus an immutable org_audit_logs generation event accompany the no-store
response. Changed snapshots, missing permissions or audit failures return no CSV.
No financial, stock, payment, entitlement or outbox records are written. This is
an export-generation audit, not evidence of delivery, settlement or profit.

GET /branches/devices requires branches.branch_device_list and branches.view.
It returns current-branch registration labels/platform/status/recorded times,
with bounded ascending device-ID pages. Installation digests, instance IDs, keys
and license identifiers are excluded. Registration status does not establish
online presence or current licensing. Rebind/revoke/provisioning remain signed
Platform Admin workflows; no mutation endpoint or inferred grant is introduced.

GET /assets/maintenance-queue requires assets.service_reminders plus
assets.maintenance_log and assets.view. Current-branch scheduled/in-progress jobs
join assets on tenant/branch/identity, use descending bounded ID pages and retain
open work on retired assets. No expense amounts, notes, overdue timezone policy,
automatic notification or financial posting is inferred. Both reads reauthorize
after querying. Existing canonical audit/device/asset tables suffice; no new SQL
migration or production seed is needed for these source additions.

## 2026-11-10 — Display preferences and source cash/attendance Reports

GET /branches/preferences/{contact,hours,receipt} returns only that section of the
current activated branch. A missing preference row is explicitly unconfigured
(version0/null values), not a seeded business. Migration09 is a separate manual
prerequisite; a missing/mismatched table never manufactures settings or grants.
branch_contact_update and branch_hours_update require their corresponding read
feature plus branches.manage. pos_receipt_update requires admin.receipt_template
plus admin.manage. Shared plan/role/user/branch/license/session and module-parent
gates apply on initial authorization, after the branch lock and before commit.
Exact fields, expected version, branch-wide serialization, original actor/device
hash receipts and immutable change versions protect creation/edit/clear/replay.
One shared preference version prevents cross-section lost updates. Failures roll
back settings, revision, audit and receipt together. No tax/payment/license/role
settings are accepted. Contact/address, hours text and receipt footer are display
metadata only. Sales receipt reads expose only the current footer as separate
branding; no posted invoice values are modified and no Admin read grant follows.

GET /reports/cashbook requires reports.cashbook + cash.ledger and their parents.
It sums bounded validated cash entries by entry_at, separately in/out. Sessions,
directions, manual-entry reasons and same-scope confirmed cash/posted-Sale payment
links must reconcile. Unsupported/void/foreign/broken sources fail closed. Opening
cash, counted variances, period closing balances, settlement and profit are not
inferred. GET /reports/attendance requires reports.employee + employee.attendance
and parents. It returns closed intervals selected by clock-in date, retains exact
cross-midnight elapsed seconds and historical user IDs, excludes open/void records
and reveals no contacts/notes. It does not calculate payroll/overtime. Both reuse
the existing 31-date/5000-record exact snapshot and changed-source paging checks.

Checks: Python232 run/224 pass/8 gated skips; targeted preference4/4 and Reports3/3;
fresh owned MariaDB19/19 including cross-section CAS, actual source Reports, scoped
FKs and positive-version CHECK (asserted MySQL/MariaDB constraint codes). Source
migration09 DDL matches the integration fixture. No production SQL, data, grants,
hosting or activated device changes. Exact-source CI remains a publication check.

## 2026-11-10 — Stock report and committed POS activity

`GET /reports/stock` requires reports.stock_on_hand and inventory.view, including
both module parents and the current licensed assignment/plan/branch/role policy.
It reuses the actual active branch catalog and stock-ledger reconciliation.
Missing baselines or mismatched balances return unknown quantity/version with
stock_reconciled=false, never zero. Products retain their individual units;
there is no mixed-unit total, valuation or implied full-branch snapshot. Bounded
ascending product keyset pages are current reads and can change between pages.
Only limit/after_product_id filters are accepted. Shared catalog reads now use
READ COMMITTED and recheck all required grants before returning.

`GET /administration/activity` requires admin.activity_log and admin.view.
Descending operation_row_id pages expose only current tenant/branch applied
BUSINESS_ receipts: action, original actor/device, entity reference, operation UUID,
change sequence and stored timestamp. No payload, hash, configuration, keys or
platform-admin log is returned. Rejected attempts, signed Admin actions and other
posting channels are outside this explicitly labelled coverage. UUID knowledge
does not relax the existing original-user/device receipt restrictions. It is not
a settlement report. Current grants are rechecked before returning; queries cannot
select another tenant/branch. These reads create no business or financial rows.

Validation: full Python225 run/217 pass/8 gated skips; focused inspection3/3;
newly owned disposable MariaDB17/17, including actual committed branch edits,
stock reads, activity metadata and branch grant revocation. Existing financial,
authorization, migration safety, rollback and concurrency assertions remain.
MySQL8/current exact-source CI must be verified after publication. No schema,
dependency, production grants/data, hosting or activated device changes.

## 2026-11-10 — Author-owned unposted Expense requests

Normal `/expenses` and `/expenses/<id>` read real current-branch references under
expense.view. Search/status filtering separately requires expense.expense_search.
Expense.create permits creating a zero-tax unposted request and editing/voiding
only the same original author's new unposted draft. There is no catalog
expense.manage grant to infer broader editing authority. UI/handler both restrict
other authors, legacy records, approved/paid/void states, nonzero tax, paid fields
and any cash-linked record. Void retains the row; nothing financial is hard-deleted.

Existing foundation UUID/version/branch uniqueness and shared counter transport
provide version conflicts, exact actor/device/hash replay, ordered audit changes
and immutable receipt versions. Codes/category/name/payee/note, positive exact
paise and an explicit UTC reference time are validated. Ordinary edits can preserve
the existing stored DATETIME explicitly (preserve_expense_time=true and no
replacement time), without relabelling legacy timezone or erasing hidden fields.
Recorded amount/status is reference data, not proof of a confirmed payment.

Approval limits, tax/settlement/split rules and Expense payment posting are not
approved, so no approve/pay handler or fake button is enabled. Draft creation,
edit/void never posts stock, payment or cash entries. No grants, production SQL,
schema execution or existing device data is changed. The canonical Expense table
and foundation02 columns already exist in the owned integration fixture; no new
migration/dependency was introduced.

Five SQL/HTTP tests plus thirteen real MariaDB cases cover author/state/scope/
grant/tier denial, corrupt cash-linked draft restriction, immutable receipts,
concurrent edits, preserved time, rollback and unchanged stock/payment/cash counts.
Full approval/payment/native/hosted acceptance remains blocked, not passed.

## 2026-11-10 — General Orders and atomic cash-sale handoff

Normal `/orders` queue and `/orders/<id>` detail require their distinct actions
and parent view. New general orders use existing canonical `ops_documents` order
headers/stages, lines and foundation versions. Create requires explicit
orders.create + inventory.view; draft line replacement requires manage + inventory.
Optional customers require current customer.view and active same-branch identity.
Current available prices/product versions, exact quantities/paise and positive
totals are checked. Draft creation/edit never reserves stock or collects payment.

Manage+status-update permits acceptance/cancellation; preparation/ready additionally
requires preparation-queue. Drafts alone can replace lines. Final cancelled or
fulfilled orders remain immutable, with original rows retained. Unsupported legacy,
tax/discount, advance-paid or externally linked orders reject mutation; original
header/line arithmetic is rechecked before any transition. No table/KOT, advance,
reservation, partial fulfilment, price override, tax/discount or UPI conversion
handler is enabled. These absent workflows are never implied by plan names.

Cash conversion requires explicit order-to-invoice/manage/detail, Inventory view,
Sales create/post/cash-checkout and Cash-sale-entry (including all parent views).
It requires a confirmed order, every original quoted line, current exact branch
price/product/stock versions and the reviewed open cash snapshot. The existing
cash-sale transaction validates stock/amount/payment and writes a posted Sale
linked by canonical source_document_id. The order becomes fulfilled/posted;
order version, linked Sale, stock, payment, cash entry, ordered changes and actor/
device/hash receipt commit together. Branch serialization + order CAS + replay
identity prevent duplicate conversion. The immutable receipt returns both the
resulting order version and the distinct linked sale_document_id. Posted records
are not edited/deleted. A changed quote/current price rejects instead of silently
changing a confirmed customer's price.

Five SQL/HTTP cases and the twelfth real MariaDB case prove draft/version/scope/
grant denial, no stock/payment on mere order creation, atomic rollback on a late
receipt failure, concurrent edits and exactly one cash conversion under two racing
operation IDs. MySQL/MariaDB CI and App/native/device evidence must be verified
for the exact published increment. Existing schema only; no production SQL/data,
grants, app installation or hosting execution. Source acceptance remains partial.

## 2026-11-10 — Employment references and online self-attendance

Normal employee profile reads require `employee.profile` plus parent view and
a current time-effective assignment of the target in this branch. Explicit
`employee.manage` + profile actions create/update the existing tenant-wide staff
reference only: display name, international phone, joined date, employment type
and HR status. No user account, password, login status, role, assignment, payroll
or permission is changed. Profile creation requires an existing assigned user.
Inactivation retains the profile and attendance; it is not account revocation.

Profile writes lock the tenant user row across branches and compare a canonical
server snapshot of the entire existing profile, including its stored update time.
The snapshot is the CAS authority; no fictitious profile version column is added.
Branch-local sync revisions and immutable original-actor/device/hash receipts
retain the change audit. Profile metadata is shared across this tenant's branches;
the caller still needs explicit current-branch actions and target assignment.

`employee.attendance` reads only the current branch's bounded attendance history,
including retained records for a staff member transferred out of this branch.
Self clock state additionally requires `employee.clock_in_out`. Clock operations
always derive the subject from the current actor; user/time/backdating fields are
rejected. They require current online license/session/assignment and both action
grants. A staff profile must already exist. A tenant-user lock prevents overlapping
open shifts across branches; stale last-attendance IDs and server time regressions
reject. New times/shift-date use server UTC **at delivery**, not device/save time.
Second precision matches canonical DATETIME; same-second clock-out safely rejects
until time progresses. Closed/void rows cannot be edited or reopened. Existing
stored legacy times are not relabelled or converted. Other-branch open records
require authorized review; this does not grant a branch-switch/repair bypass.

Existing Phase3 staff/profile attendance tables are prerequisites. No schema or
production execution is introduced; the narrow fixture copies canonical DDL only
into newly owned test schemas. Five SQL/HTTP tests plus eleven real MariaDB cases
cover profile CAS, entitlement/role/branch/session denial, two concurrent clock-ins,
midnight, transfer history, atomic rollback and unchanged account provisioning.
Durable clock delivery still needs receipt review after a lost response and cannot
grant offline/backdated attendance, employee authentication, salary or payroll.

## 2026-11-10 — Fixed assets and maintenance (source; hosting excluded)

Normal `/assets`, `/assets/<id>`, `/assets/<id>/purchase-details` and
`/assets/<id>/maintenance` read actual current-branch records with bounded
keyset pagination and literal search. Profile reads omit purchase cost/warranty;
the legacy generic Assets directory also omits these protected details.
Purchase/warranty reads independently require `assets.purchase_details`.

`asset_create`/`asset_update` require `assets.manage` and its parent view.
`asset_purchase_details` additionally requires `assets.purchase_details`; changing
to a supplier requires current `supplier.view` and an active same-tenant supplier.
Ordinary profile edits cannot erase hidden purchase fields. Costs use exact
integer paise and are reference metadata, never an expense or payment.

Maintenance create/update requires all of `assets.manage`,
`assets.maintenance_log`, `assets.service_reminders` and their parent view.
It reuses the branch-serialized counter transaction, immutable actor/device/hash
receipt, and parent asset `record_version` CAS. Child and parent changes commit
together; the receipt includes the immutable resulting parent version and child
maintenance ID. Parent CAS prevents concurrent profile/job changes overwriting
one another without introducing an unreviewed child schema migration.

New jobs are scheduled/in-progress; they can progress to completed/cancelled.
Final jobs are immutable, in-progress cannot regress to scheduled, and open jobs
block retirement. Retirement retains every row/history; disposed assets remain
read-only. New schedule input explicitly uses UTC; completion time is server UTC.
Updates require explicit `preserve_schedule` (no replacement time when true),
preserving legacy DATETIME without inventing its timezone. No hard delete,
inventory movement, depreciation/disposal accounting, expense linking, payment,
background automation, production grants or startup DDL is enabled.

Schema prerequisites remain canonical Phase3 Assets/maintenance plus existing
foundation02 UUID/version/branch-unique identity. A narrow test-only fixture copies
that DDL into newly owned empty schemas. Five SQL/HTTP Assets regression cases and
the tenth real MariaDB integration case cover grants/tier/scope, immutable history,
concurrent parent CAS, exact cost, lost-response replay, late-receipt rollback and
unchanged stock/cash/expense counts. Physical SQLCipher/offline/hosted acceptance
remains pending. This extends the Customer checkpoint below.

## 2026-11-10 — Customer reference operations (source; hosting excluded)

The latest user instruction authorizes tested GitHub Publish source updates,
separately from hosting. Do not deploy, execute production SQL or seed grants.
Current normal Customer operations reuse `/business/operations`, original actor/
device receipts, branch serialization, current shared authorization and ordered
`customer` changes. `customer.manage` gates create/update/archive;
`customer.contact_preferences` separately gates explicit marketing consent.
New customers start opted out. Editing profile fields cannot change consent.
Legacy marketing flags without a stored date are not verified consent evidence.

Customer UUID/code uniqueness is branch-local; phone is not an identity or merge
key. Version conflicts reject stale edits. Archive is a tombstone and never
deletes posted bills. Receipt versions come from immutable change events, so
later edits do not rewrite earlier receipts. Actor/device, operation hash and
device sequence remain mandatory. Reference changes have create/update/delete
audit kinds; no financial transaction is inferred. Read projections include
tenant/branch/client identity. `/customers/<id>/history` requires both Customer
purchase-history and Sales-history decisions, including their parent views.

This uses existing migration02 Customer UUID/version/unique-index columns;
there is no startup DDL or production migration execution. Existing QA routes
and offline financial restrictions remain intact. Normal queues require current
online permissions and durable retry; this is not an offline staff grant.

Verification: six Customer SQL/HTTP workflow tests, full Python regression run,
and nine newly owned loopback MariaDB10.11 integration cases. The new integration
activates two synthetic licensed devices, races Customer edits (one success,
one stale-version rejection), verifies receipt device isolation, posts a synthetic
customer sale, and preserves its history after archive. These are disposable
database tests, not two physical devices or hosted UAT. App/native/hosted complete
module acceptance remains pending; older checkpoints below are historical.

**2026-11-09 · API `Publish` · source implementation checkpoint, unreleased**

## Current source checkpoint — shared policy and normal Supplier delivery

`app/core/feature_policy.py` now supplies one evaluator to Admin effective preview,
normal Purchase reads, Supplier reads and granular Supplier mutations. Missing plan
entitlements and staff rules DENY. Tier ceiling, branch OFF including Owner,
branch-user > branch-role > tenant-user > tenant-role, tie DENY and parent `.view`
gates are enforced. Tenant Owner recovery remains a separate Admin trust path.
No production grants, subscriptions or SQL were changed.

Authenticated GET `/api/v1/business/capabilities` returns scope, feature decisions,
reasons, stable effective-policy revision and at most 60-second validity bounded
by session/license/current-assignment expiry. It explicitly provides no offline
authority. Missing policy schema returns safe 503; there is no default-ON fallback.

The previously orphaned Supplier candidate `78a0dfe` was read from GitHub and
reviewed against current Publish, without switching or replacing branches.
Normal `/supplier-directory` list/details now use this shared policy. Additive
POST `/supplier-directory/operations` and GET `/supplier-directory/receipts/<id>`
reuse existing transaction/idempotency mechanics with exact `supplier.create`,
`supplier.update`, `supplier.archive` grants. Legacy QA gates remain intact.
Archive preserves records/history, emits tombstones to each active branch in the
tenant and supports receipt-first reconciliation of a deleted supplier projection.

Checks: Python suite 168 run, 160 passed / 8 environment-gated skips; separate
fresh owned loopback MariaDB 10.11.14 schema 6/6 passed, including real activation,
current policy, exact invoice data, Supplier receipts and branch tombstones.
MySQL8 CI, new API publication/deployment, hosted schema preflight and physical
device acceptance remain pending. No live database or business transaction ran.

This checkpoint supersedes the prior behavior described below. Normal Supplier
draft queueing is currently online-authorized; restart delivery is durable, but
offline staff authority and full Phase0/1 are NOT ACCEPTED. Next work: normal
Purchase drafts/receiving, Inventory, Sales and Cash under this same evaluator.

Authoritative cross-repository specification: [POS feature access by Plan → Branch → Role/User](https://github.com/dnatechy/App_Kallah/blob/Dev_v01/docs/implementation/17_Feature_Plan_Branch_Role_Implementation.md), [Admin two-tab permission rollout](https://github.com/dnatechy/App_Kallah_Admin/blob/Dev_v01/docs/03_Feature_Branch_Role_Rollout.md).

Source catalog/migrations are **not in Publish**: API `Dev_v01` [03 catalog](https://github.com/dnatechy/App_api.kallah.in/blob/Dev_v01/SQL/Testing%20Data/03_seed_15_modules_plan_tier_feature_catalog.sql), [07 branch switches](https://github.com/dnatechy/App_api.kallah.in/blob/Dev_v01/SQL/modification/07_branch_feature_overrides.sql), [08 action gates](https://github.com/dnatechy/App_api.kallah.in/blob/Dev_v01/SQL/modification/08_feature_tier_and_action_permissions.sql). The 08 migration has not been run on hosting by this work. It adjusts 12 codes to Mini and adds 12 granular permission codes; 366 features across 15 groups, first eligible tier counts 105/80/99/82.

## Prior source behavior at 4a4f6f9 — historical defects repaired locally above

- `app/modules/platform_admin/management.py` has `eligible_for_plan`, `plan_feature_enabled`, `branch_feature_enabled`, and `effective_permissions`. It currently treats **missing global entitlement = enabled** when the tier is otherwise eligible and **no explicit staff role row = allowed**; explicit OFF is enforced. The Admin service tests cover signed branch feature overrides and global/tier ceilings.
- `app/core/business_access.py:require_business_read`, used by normal `/purchases` reads, currently INNER JOINs to `org_plan_entitlements e.is_enabled=1`, demands an explicit non-owner role grant, and **does not check** `org_branch_feature_overrides` or `min_plan_level`. This is inconsistent with Admin current effective preview.
- Existing `/suppliers` CRUD route is QA/pilot gated; a normal `/supplier-directory` read-only candidate commit `78a0dfe14d659a1677e406a12b96d555f1a82dd6` was drafted against an older Publish parent. It is **not** an approved/deployed release and must be reviewed/rebased against latest Publish before use. Do not claim it is live or enable QA flags to emulate normal use.
- Older owner/Diamond-only `/phase1` endpoints are experimental and may not be exposed to standard customers simply by removing build-mode checks. Existing hosted Purchase code-only deployment was verified only for unauthenticated route availability; signed/entitlement/real-data acceptance is separate.

## Effective permission evaluator — implement and test once

Inputs must be derived from verified current server scope, not client-selected tenant/branch/user IDs. For each feature: active authenticated session, device and license; current tenant, branch, user and time-effective role assignment; active plan; active feature; tier and global plan entitlement; branch override for `(tenant_id,branch_id,feature_id)`; most-specific role/user rule with deny-wins at equal priority; underlying operation safety invariants.

- **Tier ceiling:** `min_plan_level` 1 Mini / 2 Silver / 3 Gold / 4 Diamond; missing/disabled plan, status, or above-tier capability = DENY.
- **Plan entitlement:** explicit `is_enabled=0` always DENY. **Decision gate DEC-011:** decide whether missing row is inherited ON at tier level or missing-row DENY; align Admin and POS before production grants change. During migration prefer fail-closed; do not silently grant newly catalogued write codes merely because their tier is Mini.
- **Branch feature:** no row inherits allowed plan result; 0 DENY including Owner; 1 ON only within plan/tier. System-owner recovery controls remain outside ordinary customer branch switches.
- **Staff:** branch+user > branch+role > tenant+user > tenant+role; tie DENY. No grant can cross tenant, current assignment, expired license or disabled branch. DEC-011 must also resolve no-row role default (Admin allows; `business_access` denies).
- **Owner:** intrinsically authorized only within the branch's effective licensed plan and feature; no role exception row for owner. Platform Admin identity is a separate trust domain and is not a tenant owner grant.
- **Safety:** negative-stock prevention, immutable financial documents, payment confirmation truthfulness, audit, receipt-first idempotency, secure SQLCipher/offline grant validation are non-disableable regardless of catalog labels.

Avoid copy/pasting divergent evaluators for Purchase/Supplier/Inventory/Sales/Cash. Do not relax production restrictions until the exact commercial default policy is reviewed, tested and approved. A `supplier.manage`-style broad grant must not automatically imply future `supplier.archive`; define a backward-compatibility transition with explicit tests. Feature catalog registration is not an API permission.

### Suggested authenticated POS capability wire contract (proposal, not an existing endpoint)

```json
{
  "tenant_id": 0,
  "branch_id": 0,
  "device_id": 0,
  "user_id": 0,
  "plan_code": "mini",
  "policy_revision": "opaque-server-issued-revision",
  "valid_until": "server-issued-expiry",
  "features": [
    {"feature_code": "purchase.view", "allowed": false, "reason_code": "ENTITLEMENT_OR_ROLE_DENIED"}
  ]
}
```

Values above illustrate only field names; the zeros are **not** real IDs and must never be accepted as scope claims. A capability snapshot is for **UI visibility**, not authorization or offline write grants. Source `/sync/capabilities` currently reports Phase 0 readiness, not verified 366-action effective POS permissions; choose a reviewed extension or additive secured endpoint. Include a server-side stable policy revision, expiry and explicit scope, protect against cache/branch/user swap and revoke on policy change.

## API work breakdown — acceptance not yet earned

1. **Policy decision + migration analysis:** secure default for absent global entitlement and absent role row approved; examine existing customer grants in a backed-up replica; decide grandfathering/version rollout with no unexpected privilege expansion.
2. **Evaluator:** current access checks include plan tier, explicit entitlements, tenant+branch overrides and role precedence, owner exceptions, system flags, user/device/time validity; use the same function for Admin effective preview and normal POS reads/writes. Prevent disabled parent-view action access from alternative detail routes.
3. **Capabilities:** authenticated per-device+user+branch code decisions, reason codes, revision, bounded validity and safe cache invalidation.
4. **Normal domains:** Supplier create/edit/archive (tombstones), Purchase draft/edit/cancel/receive with exact stock IN, Inventory branch price/availability and stock audit, Sales drafts/receipts with exact stock OUT, Cash ledger/shift review and trusted UPI statuses. Recheck access at transaction commit and outbox replay. No QA override.
5. **Quality:** deterministic tests against MySQL8 + MariaDB10.11 for Owner/staff/tier/branch/role/user, explicit and absent rows, revocation, cross-tenant leakage, concurrent feature edits, offline delayed writes, stock/payments idempotency, audit records and SQL rollback.
6. **Rollout:** verify live installed 03 catalog and branch 07 schema; approved reviewed 08 manual SQL (not an automatic app migration); explicit production grants or user-approved tier defaults; code review+CI; separate API code-only publish/hosting approval with pinned SHA; phone-signed Admin approvals; then POS/Admin rollout and scoped UAT. No source commit proves hosted state.

## Security regression table

| Scenario | Expected result |
|---|---|
| Two branches, same plan; branch A OFF, B inherits | A denied for Owner and staff, B unaffected if licensed |
| Branch ON but global plan OFF or above tier | DENY |
| Staff branch-role deny vs tenant-role allow | DENY in that branch |
| Staff branch-user allow vs branch-role deny | Only specifically assigned user allowed if plan+branch permit |
| Owner branch OFF | DENY except genuine system-only recovery controls |
| Revoked license/device/session, expired assignment | DENY even if cached UI still shows old button |
| Cross-tenant supplier/purchase ID | No data disclosure, no mutation |
| Customer feature disabled during queued offline operation | Never silently post on reconnect; conflict/manual review |
| Posted bill retry/network timeout | Same receipt/operation ID; no duplicate cash/stock |
| Security/audit/negative stock OFF requested | Mandatory invariant still enforced |

**This document changes no application source, CI results, database rows, QA flags or hosting environment.** Phase0/1 and DEC-004/011 approvals remain pending. Before deployment, verify exact current branch SHA and separate operator acceptance.

## 2026-11-10 — Bounded source Reports

GET /reports/{sales,payments,purchases,expenses} replaces the historical mixed
summary cache. Each requires its exact reports action and the underlying current
source permission/parent view. Custom date_from/date_to additionally requires
reports.date_range; no caller tenant/branch/user is accepted. Missing dates default
to the current UTC calendar date applied to stored DATETIME values, without
conversion. This is explicitly not an approved historical timezone/business-day
cutoff. New responses identify event_field (document_at/payment_at/expense_at),
stored_datetime_unconverted, period, UTC read timestamp and cached=false.

At most31 dates/5000 source rows are read under the branch coordination lock with
fresh final authorization. Exceeding the bound fails413 instead of returning
partial totals. Exact integer sums use canonical decimal-to-paise validation and
are serialized as strings (aggregate amounts can exceed JS/single-invoice limits).
Document totals use headers only; payment rows cannot multiply invoices. Payment
report is Sales-only: confirmed collection/outflow requires posted same-branch
Sale; pending sums and anomalous confirmed-unposted counts stay separate. Expense
figures are reference amounts by recorded status/date, not verified cash/tax math.

Pages are at most100 rows; continuation requires the original SHA256 source
snapshot. Changed source/period/status/amount fails409; no mixed-page totals.
Old /business/directories/reports returns410 after reports.view authorization;
it cannot expose stale mixed finance figures under a single parent grant. No
cache, profit/COGS, dues, tax liability, export or business posting is invented.
Source reconciliation, huge exact totals, foreign scope, stale snapshots, missing
grants, bounds and source-state anomalies have synthetic automated coverage;
fresh owned MySQL/MariaDB tests exercise canonical report queries. Hosting/UAT
remains separate and production SQL/grants are unchanged.

## 2026-11-10 — Dashboard source parity

GET /dashboard/sources/{sales,payments,expenses} uses exactly the Reports source
query, bounded snapshot, date basis, validation and integer-string sums. Independent
dashboard.today_sales/today_collections/today_expenses actions and underlying
Sales-history/Expense-view grants apply with their current parent views. Reports
access is neither inferred nor required by a separately entitled Dashboard action.
These routes accept no query/scope/date/export input; only the explicitly labelled
default UTC calendar date applied to unconverted stored timestamps is available.
No tax/COGS/profit/dues or Expense payment authority is inferred. Full source
reconciliation and same-period snapshot equality are tested on disposable SQL.
Flutter uses its lifecycle/expiry gate, clears old metrics while inactive, shows
failed/restricted data without fake zero and preserves the two-column layout.
No periodic financial history polling or new cache/offline grant was added.

## 2026-11-10 — Original posted item Sales evidence

GET /reports/items additionally supports reports.item_sales with current
sales.history and sales.receipt_view plus both parent views. Posted same-branch
Sale lines are joined to their scoped source headers, ordered/paged by line_id
and protected by the same bounded period/snapshot contract. Draft/pending bills,
returns and foreign lines are excluded. Exact positive three-decimal quantities
retain historical product/unit snapshots; quantities from different units are
never combined. The exact line-total sum is labelled before bill-level adjustments
and returns, not net sales, profit or COGS. Original header report totals remain
independent of item joins. Corrupt quantity/missing context fails reconciliation.
No migration, source mutation, unit conversion or financial policy is introduced.

## 2026-11-10 — Development batch: Branch profile, Expense references, Returns inspection

GET /branches/profile requires branches.branch_profile/current parent and returns
only activated-branch IDs, display name/code/status and sync revision. Operation
branch_profile_update requires branches.manage + branch_profile; exact payload is
expected_version and branch_name. The existing branch lock and sync revision CAS
coordinate competing edits. Name update, ordered branch_profile event and original
actor/device/hash receipt commit together. No tenant identity, branch code/status,
license, assignments, permissions, timezone, prices or historical document changes.
The POS Administration link uses the same separately granted Branch workflow;
it neither impersonates Platform Admin nor enables missing production grants.

asset_maintenance_expense_link requires assets.manage/maintenance_log/repair_expenses
and expense.view, all parents current. Exact asset/job/Expense IDs and asset version
are mandatory. Only an open unlinked job on a non-retired/non-disposed asset can
gain a non-void same-branch Expense reference. Existing links/final jobs are never
replaced/deleted. Parent CAS and immutable maintenance-ID receipts protect retries.
GET /assets/<id>/expenses requires repair_expenses + maintenance_log + expense.view;
EXISTS projects each original Expense once even when multiple jobs reference it.
These are reference relationships, not allocations or new expenses/payments/cash/
stock. A subsequently voided draft remains visible as a retained void reference.

GET /returns and /returns/<id> inspect actual branch return documents. Details
additionally need returns.original_receipt and Sales-receipt/Purchase-view grants.
Original header must be posted, same branch/tenant and correct source type before
any original line quantity is exposed. Original line/product/unit linkage is
checked; per-line evidence explicitly does not establish aggregate outstanding
quantity, refundable balance, payment confirmation or restock permission. No new
return/refund/credit/restock write handler is enabled while DEC-007 is unresolved.
New read transactions use READ COMMITTED/final current authorization on MySQL.

Flutter reuses the fixed-key encrypted counter outbox, separate Save/Send, scope
and lifecycle gates. Saves pin session/scope across asynchronous capability/bind
steps, and local counter_save verifies the expected bound scope. Branch receipts
cannot match product-price receipts; link receipts must match the exact job ID.
No new dependency, production migration/data/grant, deployment or phone install.
Targeted SQL/UI/durable-delivery and canonical disposable concurrency tests cover
the new flows. Full batch checks and remaining acceptance are recorded in App13/18.

