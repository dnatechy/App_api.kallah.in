# KALLAH Dairy · DEV

This is the isolated Python WSGI slice for App_Dairy on main. The public path is
`/dev/api/v1/Dairy/`. The source belongs in the DEV checkout under `Dairy/`.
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
   Check GET /dev/api/v1/Dairy/health. This route checks the DEV gate only.
   MilesWeb allows /dev/api/v1/ and the worker consumes /dev. The DEV-only registration
   at the end of app/__init__.py dispatches /api/v1/Dairy to a lazy child app. Legacy
   requests never import Dairy or read its configuration. No parent rewrite rule,
   Passenger startup change or shared restart is needed. Restore the previous DEV factory
   to disconnect this service. Keep a private copy before the first install.
5. The hosted worker uses ~/private/kallah-dairy-dev/config.json (mode 0600 in a 0700
   directory outside the web root). The three string keys are DAIRY_DEV_DB_USER,
   DAIRY_DEV_DB_PASSWORD and DAIRY_DEV_SECRET. The gateway sets KALLAH_DEPLOY_ENV.
   Keep the dedicated DEV database user separate. The voice schema is read-only.
   For local standalone tests use process variables instead of this file.
   Compare the existing DEV root and other known routes before and after installation.

## Android activation and account recovery

Use the current App_Dairy debug build. Choose the display language and mother tongue,
then enter a ten-digit Indian mobile number. DEV reuses the existing four-digit V05
approval in the biometric Admin queue. Match the device and last four digits before
approving. The Admin screen may still say POS or DEV V05 LOGIN. No SMS is sent.
Do not approve unfamiliar requests. A second number requires separate verification.
Admin challenges expire in five minutes. The encrypted setup ticket expires in 15 minutes.
Only the issuer handles the Admin transaction. No POS bearer or database password is
returned to the phone. V05 and Platform Admin must already be enabled on this DEV host.
The issuer adapter supports both the original two-argument and newer delivery interface.

The first successful activation starts 72 hours on server UTC, one phone per licence.
A new installation of the same number is held for operator recovery. A renewed session
cannot restart the free period. Android uses elapsed time plus boot count with an offline
ceiling of 20 hours. A reboot needs a connection. Normal writes require an unexpired
server-side licence. Keep the previous local database and key material if upgrading
from manual onboarding. Do not silently merge an unverified business or demo dataset.

The device protects its random SQLCipher passphrase using Android Keystore. A recovery
copy is encrypted on the host in the Dairy licence settings. Back up the host secret
separately using your secure credential store. Losing or rotating it without a key
migration breaks existing recoveries, phone lookups and sessions.

## Operator commands on MilesWeb

Use only the DEV checkout and the existing Python virtual environment. Omit the tenant
argument to enter a verified number privately, or append its tenant UUID. Never enter
an OTP, key, or password into command history.

```sh
cd ~/api.kallah.in/dev
export KALLAH_DEPLOY_ENV=dev
P="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
"$P" -m Dairy.operator status
"$P" -m Dairy.operator request
"$P" -m Dairy.operator fetch
```

Regular sync sends individual records only. There is no daily database upload.
For authorised support, request one recovery snapshot using the command above.
A request expires after 24 hours. Only a matching request for an active Dairy
licence can get an upload URL. The next connected worker on an updated device
can supply one encrypted copy up to 512 MiB. Completion consumes the request.
Fetch retrieves the most recently completed copy. Existing copies are preserved.
A consistent SQLCipher snapshot
uses TRUNCATE journaling and a short writer lock while copying, never during upload.
A signed PUT goes to kallah-dev under dairy/private/. The server checks size and ETag
before storing the completed pointer. Fetch downloads the latest completed encrypted
file into a new private directory with a checksum check. Expired phones cannot upload
until renewal. Existing objects are retained. Set a bucket lifecycle only after a
retention policy is agreed. A device migration and Android restore wizard are separate.

Only for an authorised recovery, run `"$P" -m Dairy.operator export-key` separately
to write the original 32 passphrase bytes to a different 0700 private folder. Never
place it under a web root, send it over chat, or put it alongside the backup. Remove
the temporary recovery key securely after use. No HTTP endpoint returns this key.

After independently confirming payment, use
`"$P" -m Dairy.operator paid --receipt RECEIPT_ID --tax-paise ACTUAL_TAX_PAISE`.
This records one month for ₹150 plus the actual tax amount. Reusing the same receipt
for that licence is rejected. This does not collect money or configure recurring billing.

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
- Scheduled delivery, push transport, SMS delivery, entitlement transfer, member lookup,
  translation endpoints, public ratings, full restore, unmatched requests,
  historic backfill and full contact sync remain separate work. Notifications are in-app reads.

## Verification

From the checkout root run `python -m pytest Dairy/tests` for the mount isolation test.
Full tests write synthetic data. Run them solely in a disposable local environment with
fresh copies of the five DEV schemas, the above variables and `DAIRY_FRESH_TEST=1`.
Do not set the test flag in hosting. Tests use independent local connections and cover
concurrent retries, wrong credentials and device scope, paging, journal balance, skips,
reversals, linked requests, both trade directions, stale versions and rollback on one-sided
posting failure. Verified locally on 10.11.18. Physical device acceptance is separate.

## Shop pages and sign-out snapshots (DEV)

The Android shop editor used to write only to Room. Activation and refresh now
ensure a stable random 16-character link on the Dairy DEV mount. The initial
page contains only the business name. POST storefront/read and storefront/save
require the current device token. Only paid licences can change the link.
GET /dev/api/v1/Dairy/m/{slug} and portal/m/{slug} check the subscription on
every request. Unpublished, archived and expired shops return 404. Save sends
a curated snapshot of public product names, units and sale prices, explicit
contact links and an optional resized JPEG (150 KiB maximum). No GPS coordinates,
personal contacts or internal prices are copied by default. Visitors use https://book.kallah.in/m/{slug}. Deploy the Book route first.
The old HTML path redirects active shops to Book. Legacy editors retain their
original response URL. Current clients send book_profile=true and use the saved slug.
Party sync seals both optional phone numbers into contacts_ciphertext and removes them
from change events. These numbers do not grant community access. No new table or gateway setting is required.

The sync queue, operator requests and logout snapshots are separate. Logout
uses auth/logout/upload and auth/logout/complete. Upload requires the current
refresh credential and access token. Only a matching storage HEAD permits release
of the installation. Two rotating R2 keys per tenant are reserved for sign-out.
A previously signed receipt can confirm a lost completion response. A new OTP
from the primary number is required for recovery. The new phone gets a short
download grant and a key envelope for its ephemeral RSA key. The device checks
the checksum, SQLCipher database and owner, then confirms auth/restore/complete.
One installation can claim the snapshot at a time. The original licence dates
and branch stay intact. A successful refresh closes the recovery retry window.
Never unlink a device manually. Upgrade the original installation before logging
out. A missing device with no logout snapshot needs separate support.

Changes are confined to Dairy's __init__, storefront, session, activation, store,
provision, tests/test_activation and this guide. Existing pre-upgrade access
tokens remain valid until expiry or logout. Eleven local tests passed with
disposable MariaDB and substituted OTP and object storage. An end-to-end
two-device acceptance test still requires the real owner and DEV Admin.

## Party edits and delivery eligibility

The existing sync push accepts party/update as a complete replacement of the editable
profile, scoped to the signed-in tenant and branch. Use the branch party revision as
base_version. Each edit advances it once. Replaying the same operation ID is safe.
Opening journals are create-only. Contacts remain sealed and separate from identity.
Customer and BOTH roles can have a sale plan. Supplier-only inputs never create sale
plans, including on older clients. Only an accepted linked Community trade can use
the opposite trading direction. No SQL schema change is required.

Deploy Dairy/ledger.py and Dairy/sync.py together in DEV before distributing the
Android editor. The test suite uses an isolated database, never hosted user data.

## One-sided Community invitations · DEV

Android App_Dairy 5bdd926 uses authenticated POST members/resolve with phone_e164.
Only matched is returned for another active, opted-in Dairy owner. The active licence
row serializes a rolling limit of 24 checks per 300 seconds across workers.
Only timestamps are retained for this limit. Never log lookup bodies.

Only the sender needs to save and sync the other registered number as the primary
contact. Incoming partner_request events expose the sender business and registered
primary number to the receiving account on authenticated sync pull only. Store the number
sealed in the event. The recipient can decline and the sender can withdraw.
Approval alone creates a missing BOTH party. Existing reciprocal contacts retain
their identities and roles. If the recipient saved a contact while pending, decline
and invite again. Never replay prior Quick Ledger entries as Community trades.

Deploy Dairy/partners.py, sync.py and __init__.py together in DEV. No server DDL.
Upgrade both clients. Test discovery, decline, withdrawal and acceptance with a new
pair of owners. Older clients ignore inbox-only requests. The isolated MariaDB
tests cover existing links, concurrent sends, repeated decisions and a subsequent
trade. Hosted device acceptance is separate.

## DEV • Profile Fetch, catalogue quantities and walk-in sales

Deploy Dairy/{__init__,partners,storefront,sync,ledger}.py together from V05.
Keep the DEV mount, environment and shared gateway unchanged. No DDL or backfill.
The original member check still returns only matched. An explicit profile=true
lookup can also return the published shop name and area. The private owner name
requires a separate, default-off licence preference in Shop page. The profile
requires current membership, opt-in and publication. No private location or
secondary number is returned. A lookup never initiates a relationship.

App_Dairy creates dairy_product/create operations for custom stock. A first
posting can carry catalog metadata for an existing local-only item. Existing
catalogue units and scales are authoritative. The legacy quantity_ml and
delta_ml fields hold integer base units at the item's scale. Only litre plans,
milk skips and litre Community trades can touch milk scheduling. Non-milk
documents and paid anonymous sales post to Commerce, inventory and Book.
A walk-in sends walk_in=true with no party_id and must use CASH or UPI.
Its sale or reversal never creates a route stop or party. Use the same op_id
for retries. Review previous conflicts separately before any resubmission.

Checked using 25 isolated pytest cases on disposable MariaDB 10.11 and all
five v1.0.2 schemas. Hosted smoke tests and device acceptance are separate.

## DEV catalogue and assisted requests

Deploy ledger.py, sync.py and activation.py together within the existing DEV Dairy mount.
There is no DDL, package, gateway, Book or other API change. Deploy before distributing
the matching Android client. Revert all three together if needed.

- dairy_product/update posts the previous name, prices and availability alongside
  the new fields. The server checks branch ownership and the previous values.
  Units, scales and posted documents remain immutable. Items shared across branches
  cannot be renamed here. A removed item stays in history and can be restored.
  Active plans, remaining stock and the last milk product block removal.
  Activation returns availability and up to 500 non-archived items.
- customer_request/update advances assisted requests from open to acknowledged
  or resolved. Only linked requests sync. Unassigned notes stay on the phone.
- Each edit commits a new event revision. Duplicate operation IDs are replay-safe.
  Regular changes are pushed from the phone. Only partner and trade events are
  applied by the phone on pull. The Book publication is still a separate snapshot.
- The annual offer is display-only on Android. No paid licences, renewal dates,
  entitlement gates or payment collection are changed by this patch.
- Verified all 27 Dairy tests using five disposable MariaDB 10.11.18 schemas,
  including scope isolation, stale updates, restore, request transitions and replay.

## DEV · Confirmed device switch (takeover)

Deploy `Dairy/activation.py` from `V05` within the existing DEV Dairy mount. No SQL DDL,
gateway, POS, Bill, Admin or Passenger change is required.

- When a verified primary owner signs in on a new installation while another device is still
  linked (and no logout snapshot is waiting), `POST auth/otp/verify` returns
  `takeover_required=true`, `business`, `owner` and a 5-minute signed `takeover` ticket.
- After explicit user confirmation on the warning dialog, `POST auth/takeover` atomically
  rebinds `device_licences.installation_uid` and `device_public_key`, seals the new device's
  database key, rotates `session_epoch` and `renew` (immediately invalidating the previous
  device's access and refresh tokens), and preserves `tenant_uid`, `branch_uid`, `starts_at`
  and `expires_at` without resetting the free period.
- Existing clean **More → Log out** backup restore (`restore=true`) continues to take priority
  whenever a logout snapshot is available.
