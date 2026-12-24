# KALLAH Dairy · DEV

This is the isolated Python WSGI slice for App_Dairy on main. The public path is
`/dev/Dairy/v1/`. The source belongs in the DEV checkout under `Dairy/`.
Importing the package leaves every gateway, application factory and legacy route unchanged.

## Before enabling the service

1. Use MariaDB 10.11 and the verified v1.0.2 DEV schemas from
   [Core_Kallah_Backend](https://github.com/mani-baskar/Core_Kallah_Backend/tree/v01).
   There is no further migration here. Never repeat fresh-install scripts on populated databases.
2. Reuse the host Python 3.10+ requirements. The module uses Flask, Werkzeug, itsdangerous,
   cryptography and PyMySQL. Keep credentials in the private DEV process configuration.
   Require `KALLAH_DEPLOY_ENV=dev`, `DAIRY_DEV_DB_USER`, `DAIRY_DEV_DB_PASSWORD` and a
   separate random `DAIRY_DEV_SECRET` of at least 32 bytes. The local DB port defaults to 3306,
   override with `DAIRY_DEV_DB_PORT`. Never commit those values or put them in Android.
3. Use one restricted local MariaDB user with SELECT, INSERT and UPDATE on the required
   tables of dnatechy_core_dev, dnatechy_commerce_dev, dnatechy_dairy_dev and dnatechy_book_dev.
   The voice schema remains available for the separate consent and audit feature.
   Customer requests use customer_messages. No stored audio or training data is uploaded.
4. Test standalone from the parent directory with `python -m flask --app Dairy:create_app run --host 127.0.0.1`.
   Check GET /dev/Dairy/v1/health. This route checks the DEV gate only.
   For a future approved MilesWeb integration the existing worker strips /dev.
   Call `from Dairy import mount_dev` and `mount_dev(app)` once on the DEV Flask instance
   before serving requests. Mount at /Dairy only. Do not add a second /dev or install
   this on the hosting parent. A directory alone does not publish the API.
   Compare a known legacy DEV GET before and after mounting. Removing the opt-in call
   disconnects this module without touching the schema. No mount or restart is included.

## Pair a DEV handset after the service is enabled

Use synthetic data. In the debug app, complete normal onboarding and open More → Sync Health →
Copy DEV registration. Review the business, IDs and catalog. Transfer that JSON privately
to a temporary file outside the web root. It contains the public key and business prices.
Run these commands from the parent of Dairy using the private DEV environment.

```sh
python -m Dairy.provision enrol < /private/path/device.json
python -m Dairy.provision token INSTALLATION_UUID
python -m Dairy.provision link DEVICE_A_UUID DEVICE_B_UUID
```

Use enrol once per new DEV tenant. This creates a new branch, owner, catalog and one
30-day zero-value trial binding atomically. It refuses ID reuse. Use token only to renew
the 24-hour bearer. Keep the output private and paste it into Sync Health, save, then sync.
The app verifies /me before sending data. The server rechecks current membership and
licence on each operation. The key is registered but proof-of-possession is still pending.
This is a manual DEV pairing flow. It does not issue paid licences, move devices or send OTPs.
Only use link after both businesses agree. Pull on both devices to populate Community.
Both catalogs need the same milk SKU. Accepting records one credit sale and one purchase.

## API coverage

- GET me, sync/pull, sync/bootstrap, notifications, trades/inbox, reports, report-schedules.
- POST sync/push accepts 1–50 operations per batch. Each operation is an independent
  transaction. Limit request bodies to 1 MiB. Retry the original op_id and timestamp unchanged.
  A committed replay returns duplicate. Reusing that ID with changed content is rejected.
  Missing dependencies can retry. Conflicts require review.
- GET portal/m/{slug} exposes only published store and product names and slugs.
- For reports use ISO from_date and to_date, at most 366 days. Recorded expectations cover
  touched slots. Ledger totals describe movements during the period. Android calculates
  full scheduled demand, including unvisited stops, and balances as of the end date.
- Pull uses signed, branch-scoped cursors. Bootstrap replays the retained event stream from
  the beginning with bounded pages. Keep all events until snapshot recovery exists.
  The phone consumes partner links and trade changes. A replacement phone cannot yet rebuild
  its financial history. Preserve the local database and pending queue.
- Mobile writes cover party creation with opening balances and base plans, litre-based
  sale/purchase/skip, reversal of local deliveries, payments, stock adjustments, linked
  requests, and trade propose/update/accept/decline/withdraw. Agreed references are unique
  for active trades in a branch pair. Require manual review for similar trades with no reference.
- Scheduled delivery, push transport, OTP/refresh, entitlement transfer, member lookup,
  translation endpoints, public ratings, full restore, later catalog edits, unmatched requests,
  historic backfill and full contact sync remain separate work. Notifications are in-app reads.

## Verification

From the checkout root run `python -m pytest Dairy/tests` for the mount isolation test.
Full tests write synthetic data. Run them solely in a disposable local environment with
fresh copies of the five DEV schemas, the above variables and `DAIRY_FRESH_TEST=1`.
Do not set the test flag in hosting. Tests use independent local connections and cover
concurrent retries, wrong credentials and device scope, paging, journal balance, skips,
reversals, linked requests, both trade directions, stale versions and rollback on one-sided
posting failure. Verified locally on 10.11.18. Hosting and device acceptance remain open.
