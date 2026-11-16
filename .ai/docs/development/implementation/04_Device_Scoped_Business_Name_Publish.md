# Device-scoped Business and Branch Name — Publish API

**Date:** 2026-11-04  
**Target branch:** `dnatechy/App_api.kallah.in / Publish`  
**Scope:** Provide authenticated KALLAH POS native clients with the true business/branch names for the device's registered license scope. **No database schema migration, public name lookup, backend plan change, SQLCipher key rotation, or Admin UI modifications.**

## 1. Existing source of truth

The platform Admin app stores one `org_tenants` row per branch. The table contains:
- `branch_id`, `tenant_id`: the tenant/branch scope of the registered device and license.
- `tenant_name`: registered Business Name. Same tenant may have multiple branches.
- `branch_name`: name of the individual branch.

`app/modules/devices/service.py` already verifies every first activation against `org_devices`, `org_licenses`, `org_tenants`, `org_plans`, and an active owner assignment. Authentication checks **both hashed 16-character keys** (`install_key_digest` and `activation_key_digest`), active license/device/tenant/branch status, registered installation UUID/request UUID and owner credentials. It does not accept a `tenant_id`, `branch_id`, or business name from the user to choose the business.

**This change only projects the existing** `t.tenant_name,t.branch_name` columns from that verified join.

## 2. Responses

`POST /api/v1/devices/activate` now includes non-secret fields `tenant_name` and `branch_name` in its successful response; all existing activation fields (including the SQLCipher-key rules and offline lease) remain unchanged.

`GET /api/v1/devices/status` now includes `tenant_id`, `branch_id`, `tenant_name`, `branch_name` with its existing `device_id`, `plan`, license expiration and signed lease. It is **Bearer-authenticated**, and its SQL matches `device_id` **AND** `tenant_id` **AND** `branch_id` from the validated server-side auth session. Inactive or revoked devices/licenses still receive errors, not names.

Illustrative fields from a successful response:
```json
{
  "activated": true,
  "device_id": 42,
  "tenant_id": 11,
  "branch_id": 20,
  "tenant_name": "Example Tea Shop",
  "branch_name": "Main Counter",
  "plan": "diamond"
}
```

Actual API responses also contain the existing token/key/lease or lease/expiration fields as applicable; **do not print or log activation responses or raw keys in production**.

## 3. Existing native POS app integration

`dnatechy/App_Kallah / LiveAppV01`, `lib/core/auth/activation_service.dart` already:
- reads `tenant_name`, `branch_name` on successful activation and persists them in the device's existing OS-secured record;
- updates those fields on `/devices/status`, storing the latest names during refresh/startup;
- exposes `businessName` and `branchName` to the UI;
- allows offline rendering of the most recently verified names (not proof of license validity; license authorization is separately enforced).

The `KallahWorkspace` header/sidebar uses `businessName`. **No reactivation needed** for a previously enrolled, valid device: its next successful authenticated `/devices/status` refresh retrieves current names. If the owner renames a tenant or branch in Admin, the next status check reflects it.

**Flutter Web** remains an unauthenticated static visual preview because native SQLCipher activation is unsupported there. An unactivated Web preview cannot display a real customer's business name; no public data endpoint was introduced to bypass that requirement.

## 4. Security and deployment

- No SQL DDL/migration; relies on columns already present in `org_tenants`.
- No unauthenticated license-key-to-business-name lookup, no cross-tenant enumeration, no new API route or rate-limit exception.
- No changes to `KALLAH_DEVICE_TEST_ENABLED`, existing access tokens or production activation gating.
- Adding fields is backward-compatible for clients that ignore unknown JSON keys.
- The `Publish` GitHub branch is **source code**, not proof of live-host deployment. Operator must use the normal verified Git sync process on the MilesWeb Passenger application and safely reload it. Do not paste installation/activation keys or bearer tokens into support logs or screenshots.
- Use the hosting's read-only WSGI smoke verification script; then confirm an already-activated device returns its own tenant and branch name after status refresh.

## 5. Isolated regression tests

```bash
python -m unittest discover -s tests -p 'test_device_business_identity.py' -v
```

New `.ai/tests/test_device_business_identity.py` uses synthetic data and a fake SQL connection; checks: successful activation response names after both-key+owner-scoped SQL, existing device status refresh with renamed business/branch, cross-branch status rejection and revoked device rejection. No real SQLCipher key, R2 object, MySQL row or external HTTP call is used by this test.

**Execution status:** Source and unit tests authored in GitHub. This assistant could not run Flask tests against the actual Publish source or inspect MilesWeb's current database/deployment in the environment. Operator should run the tests and deployment smoke checks before declaring live production verified.
