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
