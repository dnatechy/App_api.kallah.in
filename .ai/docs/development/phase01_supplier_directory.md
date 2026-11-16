# Phase 0/1 Increment B: normal Supplier directory reads (source only)

Adds GET /api/v1/supplier-directory and GET /api/v1/supplier-directory/<id> to the existing Supplier blueprint. Unlike legacy /suppliers QA CRUD, these are normal read-only routes protected by current authenticated session, org_plan_entitlements.supplier.view, and current explicit role/branch grants. Both routes reject client scope overrides; rows are tenant-filtered on server; deleted suppliers never appear in the directory or details (posted purchase snapshots remain accessible through separately authorized Purchase API). Search is literal, pages are bounded, statuses are active/disabled only, and dates/identities are not inferred.

Tests use synthetic disposable SQLite fixtures and deny negative grant/role/tenant/record/filter cases; they are not proof of live production entitlement rows. There is no ALTER TABLE, no new subscription/policy/plan grant, no QA bypass, no financial/stock write and no hosting deployment. API source branch publication requires the existing separate release process, CI and production operator approval.

This is an incremental source delivery; complete Supplier mutations/outbox, Phase 0 offline grants, Purchase receiving, Sales/Cash and device UAT remain NOT ACCEPTED.
