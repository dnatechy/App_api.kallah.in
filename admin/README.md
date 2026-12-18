# Branch sync console

The Admin web toolbar links to /dev/sync/, /tst/sync/ or /prd/sync/ according to the active Admin environment. A scoped Flutter web build uses its URL prefix even after a reload. The Admin phone must be foregrounded in that environment. Scoped builds use independent environment login and session cookies. The legacy root stays separate. A fresh mobile approval is required on first entry to each scope. No credentials or SQLCipher keys are returned by the console.

## Source map

- `admin/sync/api/` contains routes, read-only backup projections, guarded resolution and contract tests.
- `admin/sync/ui/` contains the scoped HTML, CSS and browser client. It is deployed as /<environment>/sync/.
- `admin/` holds shared packaging, hosting checks and the installer. Build the environment home from Flutter Admin. Leave the root site in place.

## Operator guide

1. Select a tenant and branch. Check status asks each activated device for a signed queue report. Recent replies within two minutes count as online. A timeout is not proof the device has no internet. Caught up means no outstanding commands or legacy pushes and a confirmed general cursor matching the branch head. A snapshot is a point-in-time observation. The app does not expose a reliable foreground pause flag.
2. Analyse branch queues fresh encrypted portable backups in the environment bucket. Only verified command results from the same branch and installation are read. Cipher runs on a private temporary copy. The existing backup retention policy applies in R2. A missing snapshot is not an empty device.
3. Review differences. Sales compare visible bill number, amount, state, quantities, prices, totals and payments. Other domains compare replica revisions and unresolved commands, with selected master fields where available. Device permissions can explain a missing row. This is not a complete audit of stock movements, cash or credit ledger legs.
4. Retry a pending record against the same hosting revision or request normal branch sync. For eligible customer, supplier, product, unit and category conflicts choose hosting or the reviewed device edit. Choosing the device archives that conflict and submits the saved command with a new operation at the reviewed revision. Hosting still checks permissions. Choosing hosting archives the conflict and requests a fresh general snapshot. An active competing proposal blocks these actions. Divergent posted financial records require owner review. Never force a financial overwrite from a database snapshot.
5. Reanalyse once devices respond. Queueing or completing a remote command does not prove that hosting accepted a record or that peer devices received it. The report is capped at 25,000 rows per projection and 64 MiB per backup. Run Analyse again after ten minutes.

## Build and deployment

Run python -B -m unittest admin.sync.api.test_sync. Deploy Test_v01 via the gateway --tst and run python -B -m admin.check. Deploy website from Admin Publish tst/ via fast-forward. Use the website repository for UI changes. Verify matching enrolled phone keys before testing SSO. PRD requires its own OTP for elevation.
