# Synchronization

Existing operational feeds use authenticated scope, policy revisions, bounded
pages and source hashes/checkpoints. Incomplete generations must not replace a
complete local source. Immutable operation identity and matching receipts govern
delivery; retries do not create a new financial transaction.

Unauthorized requests, stale sources, pending intents and confirmed records remain
distinct. A successful unauthenticated denial is not authenticated device acceptance.

## DEV Business Sync v2 — current negotiated contract (2026-12-05)

The DEV API accepts POS local schema versions **7 through 10**. Schema 10 is
the current POS SQLite schema; this range is compatibility metadata, not a
claim that every business module is writable.

The core v2 transport requires all columns in `ops_replica_log`,
`syn_replica_identity`, and `syn_replica_checkpoints`, plus
`org_tenants.replica_epoch`, `replica_floor_seq`, and `replica_head_seq`.
A partial table is not a valid v2 deployment. Domain capabilities are
advertised only when the corresponding hosting projection tables/columns
are present.

The currently negotiated write domains are:
- `customer`
- `branch_settings`
- `work_items`
- `inv_unit`, `inv_category`, `inv_product`, `inv_branch_item`
- `inv_stock_movement`, `inv_unit_conversion`,
  `inv_stock_reservation`, `inv_stock_cost`

The local module graph codecs are retained, but supplier/CRM/sales/orders/
purchase/returns/cash/credit/expenses/staff/branches/assets/reports graph
writes are **not advertised** until their API canonical writers and signed
snapshot projections are complete. This prevents the client from mistaking
an unsupported graph for an accepted business transaction. Pending commands
remain local and are not acknowledged or discarded.

DEV-only additive DDL is documented in
`.ai/database/migrations/20261205_business_replica_v2.sql`. It adds the
replica transport, work/settings, inventory helper, customer identity/version,
and branch-item extension schema without dropping or resetting data. It is
not auto-executed by GitHub deployment. Confirm the selected DEV database,
backup, existing columns/indexes and final metadata before running it.
Never run this migration on Test, PRD, or Publish.
