# Phase 0 — Backend Sync Transport (Isolation Branch)

**Branch:** `dnatechy/App_api.kallah.in/phase0-sync-api`  
**Parent:** `Publish` at `2b6241730ae7746859ba77f6f12a66d5b4a4060b`  
**Status:** Code/isolated tests authored; **not deployed**, live MySQL prerequisites unverified.

## Explicit functional boundary

The new `/api/v1/sync/bootstrap`, `/sync/push`, `/sync/pull` endpoints
are **disabled by default** (`KALLAH_SYNC_PHASE0_ENABLED=false`).
Their authentication uses the existing Bearer token and *current server session*
(tenant/branch/device/user/role), including its existing
`KALLAH_DEVICE_TEST_ENABLED` gate. For Phase 0, **owner only**.

Only `entity_type=sync_probe, operation_kind=update` can be pushed.
No billing, stock, customer, cash, supplier, images or permissions can be
mutated by this route. The operation is a safe nonfinancial sync transport
probe, not a business row. A dedicated Phase 1 operation handler must do
business validation and commit in the same transaction as its receipt/event.

### Wire contract
- `GET /sync/bootstrap?limit=50&after_product_id=0&expected_revision=<optional>`:
  branch-bound product projection, names/plan, record versions, server cursor.
  Valid `limit` 1..100; paginated by stable numeric product ID.
- `POST /sync/push`:
  `{"operations":[{"operation_id":"<uuid>","local_sequence":1,
  "entity_type":"sync_probe","operation_kind":"update",
  "payload":{"nonce":"<alphanumeric_or_underscore>"}}]}`
  max 20. Only server-authenticated scope; idempotency sha256 canonical request.
- `GET /sync/pull?cursor=0&limit=50`:
  monotonic branch revision events, next_cursor, server_cursor, has_more;
  missing events demand rebootstrap and unknown future entities require upgrade.

### Atomicity and replay
- Transaction locks `org_tenants` branch row with `FOR UPDATE` on MySQL;
  checks existing operation ID / payload hash and checks device-local sequence.
- Same ID+hash+device = identical receipt with `replayed=true`.
  Different digest or device = 409; reused sequence with a different ID = 409.
- One transaction updates branch `sync_revision`, inserts
  `ops_sync_changes`, and commits the `ops_sync_operations` receipt.
  No business mutations are part of the Phase-0 probe.
- Pull returns **metadata only** because existing SQL sync-change rows do
  not contain document snapshots. Phase-1 business events MUST add
  typed, scoped hydration/snapshot logic; never pretend generic events
  can be reconstructed from `ops_sync_changes` alone.

### Security and dependencies
- Requires **existing** Dev SQL modification 02 schema:
  `ops_sync_operations`, `ops_sync_changes`,
  `org_tenants.sync_revision`, `mst_branch_products.record_version`,
  and their indexes/FKs. GitHub Dev SQL drafts are NOT deployment evidence.
- `python .ai/scripts/maintenance/run_tool.py check_phase0_readiness` is an optional
  **read-only** runtime metadata inventory. Back up DB first and
  separately rehearse restore **before any future schema update**.
- Pagination consistency uses the branch revision: a changed revision
  triggers `REBOOTSTRAP_REQUIRED`. However **global catalog updates are
  not yet represented in the branch change stream** and table reads across
  HTTP pages do not hold a single DB snapshot. Thus full concurrent catalog
  bootstrap acceptance (T0-15) is **not passed** until a catalog version/snapshot
  protocol is approved. Do not enable general production sync on this basis.
- Existing SQL timestamps are mixed IST drafts/UTC auth. The script only
  displays session timezone; real migration/serialized date policy needs review.
- No application secrets or raw bearer tokens are returned in diagnostics.

### Test commands
```bash
python -m compileall -q app tests
python -m unittest discover -s tests -v
python .ai/scripts/maintenance/run_tool.py check_phase0_readiness  # optional read-only with configured DB
```

`.ai/tests/test_phase0_sync.py` uses in-memory SQLite fixture, exercising
HTTP auth gate, scope isolation, paginated branch catalog, duplicate
idempotency, stable cursor, missing history, invalid envelopes. SQLite
does **not** prove MySQL row-level concurrency, deadlock recovery,
production license status, real hosted migration availability, or data
consistency under concurrent global product edits.

**Staging acceptance prerequisite:** two actual registered devices +
two branches + a dedicated staging MySQL schema and full negative/auth
checks, concurrency stress with lock order, packet drop/retry, SQLCipher
native integration, and operator approval. Keep default gate off until then.

## Authenticated capability discovery and production guard (2026-11-04)

Added `GET /api/v1/sync/capabilities`: bearer-authenticated **owner-only** non-secret status reporting contract version, feature flag state, permitted diagnostic operation, and the explicit `ready_for_production=false` marker. This endpoint responds even when Phase-0 writes are disabled so the mobile debug screen can distinguish an older API deployment (404) from gate disabled (200 with `feature_enabled=false`). It contains no DB rows, tokens, keys or raw secrets. A missing/expired session still rejects the request.

`_enabled()` now requires both `KALLAH_SYNC_PHASE0_ENABLED=true` and (`APP_ENV=staging` or `APP_ENV=development`), except explicitly isolated `TESTING=true` fixtures. `APP_ENV=production` returns 503 for bootstrap/push/pull regardless of an accidentally set feature flag. Operator must still verify actual staging MySQL schema (read-only) and deploy a staging Passenger instance manually; GitHub commits do not configure a running MilesWeb site.
