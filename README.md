# KALLAH API — Limited Device Login & Connectivity Test (`Publish`)

**Purpose:** A separate Flutter test screen can submit one existing
device's **email + password + numeric device_id**, get a short-lived
access token, and then check that MilesWeb MySQL and Cloudflare R2 are
reachable. **No Sync, Sales, Media Upload, AI or other business API routes
are included.** This is a test release, NOT production-ready device
cryptographic authentication.

## Prerequisites

1. Hosting MySQL must already have organization schema and numbered
   migration `02_offline_sync_foundation.sql` (device scoped key)
   plus `03_auth_security_foundation.sql` (`org_auth_sessions`).
   **GitHub Publish does NOT run SQL**. Verify actual DB schema first.
2. An **active** `org_users` row (login is `email`, not arbitrary username)
   whose `password_hash` is generated with Werkzeug-compatible
   `generate_password_hash`, and matching active
   `org_user_branches` **owner**, `org_devices`, `org_licenses`,
   `org_tenants` branch. Access date windows must be valid.
   No credentials, device registrations or sample users are created.
3. Copy missing variables from `.env.example` into the **existing,
   untracked hosting** `.env`: `APP_SECRET_KEY` (strong random 32+
   characters), `DB_*` and `R2_*` real values. Keep
   `DB_TIMEZONE=+00:00` (auth session times are UTC).
   Confirm old IST naive DATETIME values for assignment/license
   windows are interpreted correctly. **Do not commit actual secrets.**
4. Login test is **disabled by default**: set
   `KALLAH_DEVICE_TEST_ENABLED=true` in private hosting `.env`
   only during the test; turn it back to `false` afterwards.
   Device ID alone is **not proof of physical-device possession**;
   only the Owner-only diagnostic API is accessible in this release.
5. Use HTTPS and restrict/test-rate-limit the endpoint at your web edge
   when possible; server login uses failed-login lockouts as a partial
   defense, not a replacement for rate limiting.

## Deployment (operator action on MilesWeb)

```bash
cd /home/dnatechy/api.kallah.in
bash Scripts/hosting/deploy.sh
```

The **GitHub push does not deploy/restart the hosting app**. The existing
hosting deployment script fast-forward pulls `Publish`, installs
`requirements.txt` in the cPanel virtualenv and requests a Passenger
restart. Do not run a full Dev_v01 merge.

## Test endpoints (Base URL: https://api.kallah.in)

| Method | Path | Access | Result |
|---|---|---|---|
| GET | `/api/v1/health` | Public | App running; **no** DB/R2 probe |
| POST | `/api/v1/auth/login` | `email`, `password`, numeric `device_id` | Access + refresh token |
| POST | `/api/v1/auth/refresh` | `refresh_token`, `device_id` | Rotate session credentials |
| POST | `/api/v1/auth/logout` | Bearer access token | Revoke session |
| GET | `/api/v1/diagnostics/connections` | Bearer **Owner** token only | DB/R2 connected/unavailable |

JSON Login:
```json
{"email":"owner@example.com","password":"YOUR_PASSWORD","device_id":1}
```

Send `data.access_token` in `Authorization: Bearer <access_token>`
on the GET diagnostic. Expected success:

```json
{"success":true,"data":{"database":"connected","r2":"connected",
"uploads_enabled":false,"sync_enabled":false},"request_id":"..."}
```

An R2 failure gives `r2:"unavailable"`; its raw error and secrets
are not revealed. 401 = invalid/missing token or inactive session;
403 = non-owner; 503 = test disabled. Refresh: 7-day inactivity;
access: 15 minutes; session: 30-day absolute expiry. The separate
30-day session cleanup scheduler is **not** enabled by this Git push.

### Private read-only connectivity CLI

From the repository root on hosting, use the actual cPanel Python
binary confirmed by `Scripts/hosting/install.sh`:

```bash
"<CPANEL_VENV_PYTHON>" -m app.tools.check_connections --db --r2
```

Expected output: `DB_CONNECTED` and `R2_CONNECTED`. The command
performs MySQL `SELECT 1` and R2 `ListObjects` (`MaxKeys=1`);
it does not test write/upload permissions.

**Verification warning:** Python runtime tests against the actual
hosting DB and R2 must be done after operator deployment. Existing
`Publish` hosting scripts remain unchanged.


## Troubleshooting: DNS_PROBE_FINISHED_NXDOMAIN on api.kallah.in

**Cause/limit:** This means the browser cannot resolve `api.kallah.in` through
DNS. It happens **before** Python, Flask, .htaccess, R2 or MySQL can
receive any request. GitHub changes or Passenger restart cannot create
public DNS records. An app folder existing in File Manager does NOT
prove a DNS entry exists.

### Step A — Check where DNS is hosted (do not switch nameservers blindly)

From **Windows PowerShell**:

```powershell
nslookup -type=NS kallah.in 1.1.1.1
nslookup -type=A kallah.in 1.1.1.1
nslookup -type=A api.kallah.in 1.1.1.1
```

If the root `kallah.in` has no working NS/delegation, resolve the domain
registration/nameservers first. The registrar, Cloudflare DNS, or
MilesWeb DNS zone may be authoritative; **make the next change in the
DNS provider shown by the NS query**, not automatically in cPanel.
Cloudflare **R2 storage** is not the same as Cloudflare **DNS**.

### Step B — Correct the API A record in the AUTHORITATIVE DNS zone

Find the **Shared IP Address** (or correct hosting IPv4) in MilesWeb
cPanel → General Information; do not assume an IP from another domain.

In the DNS provider that actually controls `kallah.in`, create/edit:

| Setting | Value |
|---|---|
| Type | `A` |
| Host/Name | `api` (or `api.kallah.in.` if fully qualified) |
| IPv4 Address | **Actual MilesWeb hosting server IP** |
| TTL | Default or 300 where supported |

If using Cloudflare DNS, initially use **DNS only** for troubleshooting.
Do not create conflicting `api` CNAME/A records. If an external
provider hosts the authoritative zone, a duplicate cPanel Zone Editor
record may have **no public effect**.

### Step C — Verify DNS first, SSL second, Flask third

```powershell
nslookup api.kallah.in 1.1.1.1
nslookup api.kallah.in 8.8.8.8
```

Expected: A record resolves to the correct destination (after DNS cache
expiry). If still NXDOMAIN, troubleshoot authoritative NS and record.
Then in cPanel → Domains verify `api.kallah.in` points to the Python
application's intended hostname/root. Issue/check an SSL certificate
(AutoSSL/SSL/TLS Status). Next open:

`https://api.kallah.in/api/v1/health`

If DNS now resolves but an SSL/403/404/500 error appears, investigate
TLS/domain mapping, Passenger logs and Flask separately. Do not call an
NXDOMAIN response a Flask error.

### Step D — Test the repo WITHOUT DNS

On the **hosting Terminal** (in the application root):

```bash
cd /home/dnatechy/api.kallah.in
# Find the REAL cPanel virtualenv python (see Scripts/hosting/install.sh).
/path/to/actual/cpanel/venv/bin/python Scripts/hosting/verify_api.py
```

Expected:
```text
API_IMPORT_OK
API_HEALTH_OK
API_PROTECTED_DIAGNOSTICS_OK
API_NO_SYNC_OR_MEDIA_ROUTES_OK
API_LOCAL_SMOKE_TEST_OK
```

This checks Flask imports/route/security registration **without internet,
database connections, R2 calls, login or any writes**. It cannot repair
public DNS or prove HTTPS routing is configured. Preserve .env, SSL and
production data; do NOT run SQL reset scripts to fix DNS.


## New: Server-validated device activation (Modification 04)

Prerequisites before deploying: Apply and verify SQL/modification/04_device_activation_and_sqlite_key.sql from Dev_v01 manually, back up DB, install updated requirements, and configure two independent 64-hex secrets KALLAH_SQLITE_KEK_HEX and KALLAH_LEASE_PRIVATE_KEY_HEX ONLY in private hosting .env. Back up KEK separately. GitHub has no real keys or DB migration execution. Set KALLAH_DEVICE_TEST_ENABLED=true temporarily.

POST /api/v1/devices/activate JSON:

{"email":"owner@example.com","password":"...","activation_key":"AAAA-BBBB-CCCC-DDDD","installation_key":"K7MP-9XQR-4TBN-6WYZ","platform":"windows","installation_instance_id":"UUID","activation_request_id":"UUID"}

Example keys are placeholders. Owner must provide actual hashed license and installation keys. A successful response includes a fixed, one-time plaintext 32-byte sqlite_key_hex, numeric device_id, license expiry, ≤24-hour signed offline lease, access_token and refresh_token. Save key only in OS-backed secure storage and verify native SQLCipher encryption; never print/log it or send it twice except an exact short retry. Same instance/request id retry permitted for 10 minutes; different install gets 409.

GET /api/v1/devices/status (Bearer) returns current license expiry, plan, signed offline lease; access token renew using POST /api/v1/auth/refresh {refresh_token,device_id}. Old POST /api/v1/auth/login now gives 410 USE_DEVICE_ACTIVATION. 401 invalid credentials; 403 LICENSE_EXPIRED for expiry; 409 DEVICE_ALREADY_ACTIVATED for duplicate claim.

Two buttons, Owner-only: GET /api/v1/diagnostics/database and GET /api/v1/diagnostics/r2. Database and R2 report only connected/unavailable; no writes, sync, media upload or business routes deployed.

Private operator commands from hosting venv: python -m app.tools.device_key_admin --generate-codes; python -m app.tools.device_key_admin --lease-public-key; python -m app.tools.device_key_admin --recover-device-key ID --show-secret (sensitive; never share output). Source and SQL details: Dev_v01 SQL/modification/04_device_activation_README.md.

Native Android/Windows only in this first protected offline step. Web activation returns 403 NATIVE_REQUIRED pending a safe Web session/storage implementation. A device cannot prevent all data access on a compromised OS; expiry gates app operations, not cryptographic erasure of the key.

Apply migration 04 and restart/deploy by operator; this commit alone does not update live hosting. Cleanup scheduler still separate. Do not re-use demo keys on real shops.
