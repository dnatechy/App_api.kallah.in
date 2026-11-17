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
