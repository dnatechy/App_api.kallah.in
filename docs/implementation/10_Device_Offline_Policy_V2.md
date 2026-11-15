# Device offline policy v2 and installation-key revision

**Added:** 2026-11-15  
**API branch:** `Publish`  
**Clients:** `App_Kallah:Dev_v02`; negotiated schema11 rollout on `App_Kallah:Dev_v01`

## Dev_v01 negotiated rollout (2026-11-15)

Authenticated business capabilities now advertises `offline_read_policy_version: 2`.
Updated Dev_v01 uses that field to select policy-v2, retaining policy1 behavior on
older hosting. Advertisement is compatibility metadata, not a grant. The signed
policy is still required, and all direct API reads/writes reauthorize normally.
App schema11 projects readable scoped feature/module decisions while retaining
the original signature as authority. Its old financial outboxes and receipt-first
delivery are preserved; the final43 relational migration is not complete. No new
production grants, data changes, server DDL or deployment are implied.

## Why this is additive

The existing `policy1` full-policy token is intentionally limited to 24 hours and the current session/refresh window. Dev_v01's offline verifier expects that contract. Extending policy1 would break compatibility, so Dev_v02 receives a separate `policy2` token.

## New endpoint

`GET /api/v1/sync/operational/policy-v2`

The endpoint uses the same current server-side evaluator and scoped identity as `/sync/operational/policy`. It returns the same complete sorted ALLOW/DENY feature decisions, reason codes, policy revision and scope, but signs a token with:

- prefix: `policy2.`
- `v: 2`
- `purpose: offline_effective_policy_v2`
- `policy_version: explicit-grants-v1`
- `write_authority: false`

Its validity is bounded by the earlier of the current license expiry and the current user's branch-assignment expiry. It is deliberately not bounded by the 24-hour legacy read lease or session refresh TTL. It grants only cached read/navigation authority; it never grants offline business writes, financial posting or sync upload.

The client must still verify the signature, canonical policy revision, tenant/branch/device/user/installation-instance scope, plan, license expiry and local clock monotonicity. On every successful reconnect, it refreshes the authenticated session, checks device status/key revision, and fetches a new policy2 token before updating visible modules.

## Device installation-key revision

Both `POST /api/v1/devices/activate` and `GET /api/v1/devices/status` now return:

`installation_key_revision = SHA256("kallah-install-key-revision-v1:" || install_key_digest)`

The digest is read from the existing `org_devices.install_key_digest`. It is a one-way revision marker, not an installation key and not a database encryption key. It is safe to return to the authenticated device because it reveals no raw key or digest.

When the existing Admin workflow rotates a device installation key, the digest changes. Dev_v02 detects the new revision after reconnect and returns to activation. Existing device status/license disable and revoke responses continue to fail closed. No new MySQL column/table or Admin UI change is required.

## Compatibility and rollout

- Existing `/sync/operational/policy` continues to issue policy1 with its original 24-hour/session-bounded expiry.
- Existing device offline lease remains unchanged.
- Dev_v01 is not required to understand policy2.
- The device activation/status endpoints retain the existing explicit `KALLAH_DEVICE_TEST_ENABLED` gate. Enable that only in the approved pilot environment; do not remove the gate or treat this source change as production activation approval.
- Publish must be deployed before a Dev_v02 build is used. The app expects the new `installation_key_revision` response and policy-v2 endpoint.
- Hosting deployment, environment variables, database backup and physical-device UAT are separate from GitHub source CI.

## Automated verification

- Added device identity test: changing the installation digest changes the revision while device/tenant/branch identity remains the same.
- Added operational policy test: policy1 remains 24-hour bounded; policy2 is longer and is capped by the current branch-assignment expiry.
- API Publish GitHub Actions run for the implementation commit: successful test job. No production database or hosting environment was modified by these source changes.
