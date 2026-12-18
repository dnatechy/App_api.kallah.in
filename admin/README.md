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

Run tests from the API child using python -B -m unittest admin.sync.api.test_sync. The folder must ship with app/modules/platform_admin/routes.py. No DDL or shared environment changes. The existing signed command tables, device signing key, Platform Admin and R2 are prerequisites. Run python -B -m admin.check on hosting to verify the native cipher with a disposable file.

Build the matching Admin Flutter project with flutter build web --release --base-href /dev/ --dart-define=KALLAH_ENV=dev --pwa-strategy=none. Package from the API child with python -B admin/package_web.py dev PATH_TO_BUILD_WEB OUTPUT.zip. For future approved environments change both build environment and base path together. Package each environment separately. Do not overwrite the root Flutter site.

After DEV API deployment and smoke verification only, place KALLAH-Admin-DEV.zip in the cPanel home, outside the web root. Run bash admin/install_dev.sh ARCHIVE_SHA256 from the DEV API child with the independently verified lowercase ZIP digest. It installs the optional SQLCipher binary wheel in a private DEV-only directory if missing and refuses to replace an existing admin/dev directory. Hosting must support the wheel, Apache directory indexes and same-filesystem staging. For the v2 DEV upgrade, keep the original approved ZIP, upload KALLAH-Admin-DEV-v2.zip and append --upgrade to the installer command. An exact prior file match is required and the old directory is preserved privately. Verify mobile approval, fresh device results, selected-record acceptance and peer convergence before promotion.
