# MilesWeb API checkout and Passenger setup

| Application root under ~/api.kallah.in | Git branch | Application URI | R2 bucket |
| --- | --- | --- | --- |
| Root | Hosting_v01 | / | Dispatcher and legacy compatibility |
| dev | Dev_v01 | /dev | kallah-dev |
| tst | Test_v01 | /tst | kallah-tst |
| prd | prd_v01 | /prd | kallah |

Each mount uses passenger_wsgi.py and the callable application in an independent Passenger process. Keep app roots and the private .env outside publicly served static paths. The existing root venv remains the gateway/legacy venv. Use one dedicated venv per child. The child deploy commands accept its Python executable through KALLAH_PYTHON.

## First cutover

Use the cPanel terminal. Confirm the current root branch, commit, clean tracked files and actual live database, R2 and signing keys before switching the production checkout. Keep the original root environment variables, private .env, and Passenger configuration for rollback. The compatibility snapshot is Publish commit a09799b8fe816b0b78300be5e778986fea91538d. If the live revision differs, reconcile it first. Each existing root session must continue to resolve the same database, including its saved X-Kallah-Env value. Check for overrides supplied by cPanel.

1. Provision the three scoped settings from .env.example in the existing root .env. Use DB_NAME_ISOLATED_DEV or DB_NAME_ISOLATED_TST where a child would overlap the legacy default. Verify the MySQL grants, R2 bucket grants and device lease public keys against the actual POS build.
2. Stage the legacy checkout **before** switching the live root. From ~/api.kallah.in, use the commands below only for a new sibling path. On a retry, verify the existing sibling HEAD, tracked contents and .env target. Never replace an existing directory or private file.

   ```sh
   git clone --no-hardlinks --no-checkout . ../kallah-api-legacy
   git -C ../kallah-api-legacy switch --detach a09799b8fe816b0b78300be5e778986fea91538d
   ln -s "$PWD/.env" ../kallah-api-legacy/.env
   ```

3. Fetch Hosting_v01 and switch the clean root checkout to that branch during the cutover window. Use a normal Git switch with submodule recursion disabled. The parent tracks three gitlinks. The wrapper attaches each child to the branch named in .gitmodules. It reuses existing matching checkouts, and stops on a wrong branch or remote.

   ```sh
   cd ~/api.kallah.in
   git fetch origin Hosting_v01
   git -c submodule.recurse=false switch Hosting_v01
   bash Scripts/hosting/deploy.sh --prepare
   ```

4. Register the three nested URIs with cPanel. For each child, install its pinned requirements into its own venv. Run its own preflight with the absolute Python path. This checks the actual MySQL database, R2 and WSGI identity. Configure the root Passenger process to resolve its own HTTPS host so it can reach the child mounts.

   ```sh
   cd ~/api.kallah.in/dev
   KALLAH_PYTHON=/actual/dev/venv/bin/python bash Scripts/hosting/deploy.sh --check
   ```

   Repeat inside tst and prd with their respective venvs. The direct public health endpoints must answer under all three URIs before enabling the common gateway. If the host cannot provide independent nested mounts, keep the prior root deployment until that dependency is resolved.

5. From the root, run the following under its existing venv. Restart checks the child mounts before signalling the root and checks both public routes after the restart. The read-only check may be repeated.

   ```sh
   cd ~/api.kallah.in
   KALLAH_PYTHON=/actual/root/venv/bin/python bash Scripts/hosting/deploy.sh --restart
   bash Scripts/hosting/deploy.sh --check
   ```

6. From the POS, activate a disposable device with the matching license, check the returned environment and URL, then verify an actual branch-scoped queue operation, ACK, second-device pull and offline resume. Use dedicated test data and an authorized production acceptance window. /check uses the existing monitoring credentials. Health alone does not verify a device sync.

## Routing and releases

A fresh POS posts to /api/v1/devices/activate at the common address. LD, LT and LP select the respective mounted API. Its successful response supplies the canonical base. Subsequent device calls go directly to that mount. Direct activation and activation-check also work under each mount. A caller that needs the common address after activation can use X-Kallah-Route with dev, tst, or prd. The chosen child enforces its own authentication and branch authorization. X-Kallah-Env alone on the legacy root keeps its historical meaning. Unmarked licenses with existing root sessions continue through the frozen API. Explicit routing conflicts fail before upstream database access.

Pull each child independently from its own branch and restart that mount. The root wrapper does not pull or publish children. Use the gateway branch for gateway changes only. Keep Publish separate. For rollback, switch the clean root back to the verified original revision without recursing into children and restore the original Passenger mounting configuration. Never clear app data or reset a database as part of rollback.
