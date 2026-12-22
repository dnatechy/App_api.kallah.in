# Native Android DEV pilot

Only V05 on the DEV checkout. With the existing Passenger Python environment run python -B Scripts/v05/host.py from ~/api.kallah.in/dev. The default checks environment, UTC, the active Admin phone and required schema without creating data. After successful checks, the enable argument creates only org_v05_access if absent and sets a private checkout marker. The equivalent MariaDB DDL is in dev.sql. Do not run it on other environments. The disable argument removes the marker and preserves all rows. Leave KALLAH_V05 unset on hosting. The previous DEV checkout can then be restored with git switch Dev_v02.

HTTPS POST /dev/api/v1/v05/ with X-Kallah-Env dev and a JSON object. login/request returns a request ID and instance proof. Only the registered Admin phone can reveal a four digit code via signed pos-secret-access approval. Compare the full request ID and verify the actual tester separately. This does not verify SIM ownership. login/verify returns a bearer token for business, devices and sync. New owners use the existing tenant creation flow with a synthetic account, 30-day Silver DEV access and plan device limit. The app never asks for an activation key. Returning phones require Admin approval and can join only V05 shops.

The server uses org_tenants, org_users, org_user_branches, org_devices, org_plans, org_licenses and ops_replica_log. Only V05 branches use native-v05 journal entries. No legacy business table projection. A server checkpoint and UUID plus installation sequence protect retries. Duplicate ticket transitions are returned in review for local reconciliation. Basic synthetic tests live in .ai/tests/test_v05.py. Verify MariaDB, phone approval and real cross-device billing before wider testing.

## Protocol 3 and branch roles

Deploy the matching V05 API before using the dev.3 Android build online. No new tables or altered columns. The existing access table stores short-lived staff offers separately from login rows. The new client checks the protocol on login and checks an older saved owner session through business before opening its store. Older owner clients can continue the basic workflow but lack the new payment and stock projections. Upgrade all devices in a test shop before using those features.

1. The owner signs in and creates a V05 shop. A staff member requests a login code on a separate installation.
2. The owner independently checks the person, mobile and complete request ID. POST team with request_id, mobile and role (employee, senior_employee or manager) before the employee finishes verification. An existing V05 identity cannot be invited to a second shop.
3. The registered DEV Admin approves the login through the existing signed flow. The staff member verifies the code on the original installation and submits protocol 3 to business. The response identifies the offer, shop and role. Only an explicit join with the matching offer ID creates the assignment and claims a device under the branch plan.
4. POST team with an empty object lists members. To disable access the owner sends disable with the integer member ID. Reconcile pending offline sales first. Re-enrolment and role changes for existing members require separate administration.

Every sync checks the device, subscription, active branch assignment and requested role. Counter staff see sales, customers, orders and products. Private stock changes are reduced to inventory movements. Senior staff can submit returns and customer receipts. Managers can access purchases, supplier payments, stock and operating expenses. Device and team controls are owner-only. These fixed roles do not import Flutter feature overrides.

Invoice amounts use paise. The discount precedes a single additional tax in basis points rounded half up. Invoice-linked payments include the expected balance. Stale collections and losing ticket transitions go to review. The app does not move money. Check cash and stock against the actual transactions after offline conflicts.

Run python -m unittest discover -s .ai/tests -p test_v05.py -v with the project's test dependencies in an isolated test environment. Exercise the team and two-device flows on DEV before rollout. No live provisioning or host changes are part of this source update.

Protocol 3 validates optional partyId on new invoices against the customer or supplier event in the same shop. Ticket status changes, settlements and returns preserve it. Legacy free-text names are never merged. Feedback and follow-up records require senior access, supplier quotes and asset events require manager access, and leave, payroll and incentives are restricted to owners. These activity records are informational. They do not initiate payouts or update account balances.

## DEV.4 protocol

These changes are source-only. Do not deploy to TST or PRD. The phone and shop endpoints now identify protocol 4. Clients must refresh the profile on update. Upgrade all devices before recording weights or split payments. The server refuses to send fractional or split records to older clients. It continues to accept historical integer quantities. A scale of 1000 represents thousandths of kg, L or m. A scale of 1 means whole units. Line totals round once to paise. A split contains exactly two positive amounts and must equal the paid amount. Stock receipts referencing the same order and conflicting loyalty adjustments are reconciled under the branch writer lock. A bulk collection commits atomically on the originating device. Each allocation is resolved separately on sync. Review conflicts against actual funds.

### Optional SMS

Existing signed DEV Admin approval is the default. The optional Amazon SNS path is restricted to enrolled Indian DEV numbers. On a server set KALLAH_V05_SMS to sns, KALLAH_V05_SMS_TEST_MOBILES to a comma-separated test list, KALLAH_V05_SMS_SENDER to the registered sender, KALLAH_V05_SMS_ENTITY_ID and KALLAH_V05_SMS_TEMPLATE_ID to the approved values and KALLAH_V05_SMS_TEXT to the exact registered body with a single {otp} placeholder. The service uses the server's normal boto3 credentials in ap-south-1. Keep credentials and real test numbers out of Git and Android. Configure provider spend controls before enabling a paid service. Do not enable SMS merely by checking out this branch.

The SMS challenge is six digits with five-minute expiry and three attempts. Request proof, device binding, IP rate budgeting and mobile throttling apply. The server calls the provider outside the Admin lock and invalidates a failed request. No silent fallback to Admin if SMS is enabled. No OTP is included in the login response. Synthetic integration tests mock the provider. Neither actual delivery nor the DLT template is verified by these tests.

Verify with python -B -m unittest discover -s .ai/tests -p test_v05.py -v. The fixture replaces MariaDB with in-memory SQLite. Confirm real row locking, provider delivery and offline device reconciliation independently before enabling this backend.
