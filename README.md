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
