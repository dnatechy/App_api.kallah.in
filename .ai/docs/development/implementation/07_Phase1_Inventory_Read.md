# Phase 1 / M01 — Branch Inventory Read (staging-only)

- Source branch: `phase1-inventory-api` (based on reviewed Phase-0 sync code).
- `GET /api/v1/inventory/products` is authenticated owner-only, tenant-and-branch scoped, keyset-paginated, and strictly read-only.
- Enabled only when `APP_ENV=staging` or `development`, and `KALLAH_PHASE1_INVENTORY_READ_ENABLED=true`. The API rejects production read requests even if the flag is accidentally set.
- The existing Phase-0 `/sync/bootstrap` query/DTO is reused for now to avoid duplicated SQL and retain product and unit/price/category metadata. A read route cannot post or edit stock, payments, suppliers, or prices.
- **Limitations**: No stock-on-hand, ledger, manual adjustment, reservations, customer/private product edits or R2 upload. Current global catalog revision consistency caveat persists; one-branch `sync_revision` does not capture globally edited products. Not production-ready.
- Test: existing `.ai/tests/test_phase0_sync.py` has `test_07b_phase1_inventory_read_only_and_flag` for pagination, wrong role, disabled flag, production guard, 405 write, cross-branch exclusion.
- Server configuration requires separate isolated staging DB and authenticated staging device. This branch is code-only; no MilesWeb cPanel or Passenger process was reconfigured.
