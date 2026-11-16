# Authenticated application boundaries

The API serves device activation/status, administration, business records and
scoped synchronization. Tenant and branch identities come from authenticated
context; request-supplied identifiers do not grant access.

Supplier references are tenant-owned. Use through a branch still requires the
existing authenticated membership, license and feature checks. Financial and
stock operations retain their transaction, audit and idempotency contracts.
