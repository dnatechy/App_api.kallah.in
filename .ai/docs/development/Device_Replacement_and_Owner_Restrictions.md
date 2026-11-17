# Reviewed device replacement and Owner restrictions

Implementation source only; no hosting deployment, production SQL, grant update,
phone activation/reset or existing key mutation was performed by this task.

## Operator release prerequisite

This is **not a code-only release**. Before deploying this API, an authorized
operator must review/backup and apply
`.ai/database/migrations/20261117_device_replacement.sql` to add the nullable
`org_devices.replaces_device_id` column and its index. Check the column/index
first; the ALTER is intentionally not a blind repeatable migration. Existing
rows receive NULL. Do not run a tenant dump, seed script or key regeneration.
The existing read-only activation readiness tool now checks the new column.
Deployment and actual database execution remain pending operator action.

## Approved flow

1. Admin opens an active claimed POS device and chooses **Replace device / new
   installation key**. Ordinary **Rotate** still reissues a credential for the
   same installation; it is intentionally distinct from a phone replacement.
2. Existing immutable request, exact resource revision, trusted-phone signature
   and server commit are required. Commit creates B in A's tenant, branch,
   license and platform with a new one-time key. A and its key/session remain
   untouched at this point. A source-version bump prevents concurrent stale
   approvals; a second active unclaimed replacement is rejected.
3. A fresh B provides valid Owner credentials, current license key and the new
   replacement key. Activation locks the registration/license and verifies A's
   current exact scope. In one transaction it revokes A and all A's sessions,
   checks the live claimed-device cap, claims B, creates B's own wrapped random
   SQLCipher key and returns B's session/lease. Any later failure rolls it back.
4. A's encrypted file, wrapped key, original claim and pending work are retained.
   Pending A work is **not transferred or replayed** on B. A's access and refresh
   sessions stop online; offline A is bounded by its already signed lease. A
   cannot receive instantaneous revocation while disconnected.
5. B retries preserve its device ID/key. Another instance cannot claim B.
   A populated installation cannot silently adopt a foreign device ID/key:
   existing App identity/key guards remain in force. This is not a local database
   rebind, lost-key recovery or destructive reinstall procedure.

## Owner policy

Owner inherits only explicitly entitled, active plan/branch/module features by
default. Exact tenant/branch/user/role feature rows now participate for Owner,
using the existing precedence: branch over tenant, user over role, equal-ranked
denials win. An absent matching rule retains the Owner default; staff still
require explicit grants. System recovery controls stay outside business rules.
No plan grants, subscriptions or financial/offline policies are enabled here.

The same evaluator governs direct API access, capability responses, signed
effective-policy snapshots and Admin previews. The App already verifies those
signed decisions and persists them in encrypted local storage; it never grants
features merely because a local role label says Owner. No App runtime or local
schema change was needed. Sync delivers new restrictions; offline restart uses
the persisted restriction until refreshed/expired, with existing fail-closed
lease behavior.

## Evidence and acceptance

- API regression: 295 tests, 287 PASS /8 explicitly skipped database classes.
- New signed Admin/activation transaction tests: replacement key delivery,
  independent key, A access/refresh revocation, B retry, cap reuse at Mini limit,
  wrong password/license/platform/registered identity, pending replacement,
  changed source and late-key failure rollback.
- Owner role/user rules: signed Admin staging/commit, protected-control rejection,
  exact-scope precedence, direct Customer API denial and changed signed policy.
- Admin full Flutter: 51 PASS. App focused: 11 PASS, including offline process
  restart after signed Owner denial with original key/outbox bytes preserved.
- Native MariaDB rollback/concurrent-claim test is added to the existing guarded
  disposable Purchase suite. No local disposable MariaDB service was available;
  this test and actual two-phone activation UAT are **pending, not passed**.
- Full App regression was not repeated: App runtime is unchanged; targeted local
  policy/activation regressions were run. No APK build/install or hosting action.

Do not treat this source checkpoint as production acceptance. Gate release on
the additive migration review, disposable native DB suite and two-device UAT.
