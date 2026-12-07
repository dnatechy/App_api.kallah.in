# MilesWeb single application / single virtualenv setup

| Checkout under ~/api.kallah.in | Branch | Public path | R2 bucket |
| --- | --- | --- | --- |
| Root | Hosting_v01 | / | Gateway and legacy compatibility |
| dev | Dev_v01 | /dev | kallah-dev |
| tst | Test_v01 | /tst | kallah-tst |
| prd | prd_v01 | /prd | kallah |

Keep **one** cPanel Python application: api.kallah.in, URI /, startup passenger_wsgi.py, entry point application, Python 3.10. Keep its existing virtualenv at ~/virtualenv/api.kallah.in/3.10 and the single private ~/api.kallah.in/.env. Do not register nested Passenger applications, create separate venvs, or copy credentials into child .env files.

The root routes marked requests in-process to a local worker launcher, not to HTTP upstreams. Each scoped request launches a short-lived Python process from that same venv, imports only its own checkout, and loads only its pinned settings from the common .env. This is necessary because the backend uses process-global os.environ, app imports and cached DB/R2 clients. No worker is a separately registered cPanel app or listening server. Legacy DEV requests retain the original application in the root Passenger process after its effective DB, R2 bucket and cryptographic identity are checked. Worker execution is bounded to 45 seconds, requests to 2 MiB, responses to 64 MiB; a failed worker returns 502 without retry or cross-environment fallback. Scoped DB pools do not persist across requests. Validate latency, hosting process limits and sync payloads before cutover.

## Before switching the live checkout

1. Confirm the root is Publish at a09799b8fe816b0b78300be5e778986fea91538d with clean tracked files. Verify the actual live database, R2 and signing keys, cPanel overrides and saved client X-Kallah-Env values; preserve original .env and Passenger config. Verify app roots and .env are not publicly served as static paths.
2. Ensure the sibling ~/kallah-api-legacy is the frozen Publish revision, with clean tracked files and .env referring to the same private root file. For a new sibling only:

   ```sh
   git clone --no-hardlinks --no-checkout . ../kallah-api-legacy
   git -C ../kallah-api-legacy switch --detach a09799b8fe816b0b78300be5e778986fea91538d
   ln -s "$PWD/.env" ../kallah-api-legacy/.env
   ```

3. Verify all scoped settings from .env.example, including signing/encryption keys. Preserve legacy DB and signing configuration. The owner-confirmed legacy default is DEV (dnatechy_kallah). Copy the four original unscoped DEV crypto values to the matching DEV suffixes; do not rotate them. The old root may share this exact DEV database only. The legacy gateway now explicitly binds the scoped DEV R2 settings before importing the frozen legacy application; unscoped R2 values are retained for Publish rollback. The owner confirmed all 71 old source objects belong to DEV and verified an identical copy into kallah-dev (71 SHA-256 matches, no source deletion). Do not publish old source objects as PRD; clean up the retained source only after verified gateway preflight and a controlled maintenance cutover. TST/PRD keys must remain independent; inspect any wrapped license/device records before provisioning new keys. Owner temporarily permits one existing MySQL account for all three DBs; no new DB user, .env file or flag is needed. Keep the existing suffixed values; separate users can be assigned later without code changes. This is routing isolation, not database-grant isolation. Verify DB grants, R2 grants, and POS lease public keys. The raw DB/R2 probe is not a substitute for the actual API preflight.
4. The root and child requirements must match. Do not upgrade a shared live venv without a separately approved maintenance window. Using the existing root venv, run read-only child resource preflight even while root remains on Publish:

   ```sh
   cd ~/api.kallah.in
   PY="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
   "$PY" -m pip check
   for name in dev tst prd; do
     (cd "$name" && "$PY" -B .ai/scripts/hosting/verify_api.py --environment "${name^^}") || break
   done
   ```

   Stop on any failure. No child deploy/restart script is used in this single-mount layout; the old child scripts were written for nested Passenger applications.

## Owner-approved cutover only

With the current live revision and legacy snapshot verified, fetch Hosting_v01 and use a normal non-recursive switch. Never force, clean or delete child folders.

```sh
cd ~/api.kallah.in
git fetch --no-tags git@github-milesweb:dnatechy/App_api.kallah.in.git refs/heads/Hosting_v01:refs/remotes/origin/Hosting_v01
git -c submodule.recurse=false switch Hosting_v01
bash Scripts/hosting/deploy.sh --prepare
bash Scripts/hosting/deploy.sh --preflight
bash Scripts/hosting/deploy.sh --restart
bash Scripts/hosting/deploy.sh --check
```

If Hosting_v01 already exists locally, verify it is the reviewed revision before use. Do not restart after any preflight failure; restore the original checkout and Passenger configuration. The preflight uses the root venv, checks all three real API resource identities and invokes the gateway locally with HTTPS WSGI test requests. The restart signals only root Passenger and verifies public legacy health, direct and common route identities, and mismatch rejection. Public health is not proof of a successful activation or sync.

## Routing and independent releases

Fresh POS activation posts to /api/v1/devices/activate at the common address. LD, LT and LP select /dev, /tst and /prd. The child response supplies the canonical base URL. Direct requests route by prefix; common post-activation requests may use X-Kallah-Route. Conflicting hints are rejected. Unmarked DEV root requests retain the frozen legacy DEV application; root TST/PRD headers dispatch to the corresponding isolated worker and require that environment's own authentication. Old TST/PRD sessions signed using DEV keys will require reauthentication. Authentication and branch authorization remain inside the selected API.

Maintain each branch independently. The root deploy wrapper does not pull children or push branches. DEV may be updated independently; TST and PRD changes require owner review and confirmation. For a reviewed child release, use a normal fast-forward pull in the correct child checkout, run the shared-root preflight, and check the affected public route. Scoped workers import code fresh per request; no nested restart is required. Use a maintenance window for PRD; code changes should not overlap active requests. Shared dependency upgrades and gateway code changes affect all environments and require a root maintenance window.

Complete acceptance with disposable devices, dedicated test data, activation identity, branch-scoped queue push, ACK/replay, second-device pull and offline resume. Do not run live SQL migrations or reset app data as part of this deployment. For rollback, return the root to the verified original Publish revision without submodule recursion, restore original Passenger config and restart only root; check legacy health. Do not modify the Publish branch, clear device data or reset a database.

## DEV/TST-only cutover (2026-12-05)

Owner requested DEV and TST completion before PRD acceptance. Root pins the updated test-only DEV/TST revisions. PRD code/gitlink remains unchanged. Gateway returns 503 PRD_RELEASE_PENDING for PRD business routes until a separate PRD release; only health/index and protected monitoring are reachable. The verifier checks this hold. Retained DEV copies in the old kallah bucket are not authorized PRD builds; any separate website/public bucket links are outside this gateway hold and require later cleanup. Run the isolated app-update unit suite in both DEV and TST before switching the root. No nested restart. Source changes committed; actual hosting tests/cutover not yet confirmed.

## Routine deployment and root cleanup

Run from ~/api.kallah.in on Hosting_v01:

- bash Scripts/hosting/deploy.sh --dev : fetch only Dev_v01, require fast-forward, stage private candidate tests and read-only resource smoke, merge DEV, verify public gateway without nested restart.
- bash Scripts/hosting/deploy.sh --tst : same for Test_v01 after review.
- bash Scripts/hosting/deploy.sh --common : fast-forward only Hosting_v01 without recursively pulling children; reject incompatible requirements, use root preflight and restart. Use a maintenance window; preflight failure after merge requires review/rollback.
- bash Scripts/hosting/deploy.sh --prd --approve-prd : explicitly approved PRD source update only; test failures stop deployment. Does not lift PRD business route hold.
- bash Scripts/hosting/deploy.sh --all --approve-prd : sequential DEV/TST/PRD/common updates, not atomic; stops on first failure. No implicit promotion or PRD enablement.
- bash Scripts/hosting/deploy.sh --cleanup : quarantine exact redundant frozen Publish blobs not tracked by the current gateway, plus untracked root Python bytecode; remove empty old source directories only. Private backup under ~/.kallah-private. Unknown files, child repos, legacy sibling, .env, .htaccess, logs and runtime data are retained. Do not use git clean -fdx.
- bash Scripts/hosting/deploy.sh --check : public gateway verification only.

Each environment gitlink in the root is a reviewed snapshot, not an automatic pin enforcement during routine independent pulls. Record promoted revisions in GitHub; never commit/push from cPanel. Keep the legacy sibling until the new POS/Admin integration and compatibility retirement are separately accepted.

## PRD public POS downloads (2026-12-07)

Owner approved a narrow exception to the PRD release hold: direct HTTPS GET/HEAD `/prd/api/v1/app-updates/latest` only for exactly one `app=kallah-pos` and one `platform=android` or `platform=windows`. Existing PRD worker configuration must bind the production `kallah` bucket; the two manifests are `app-updates/kallah-pos/android/latest.json` and `app-updates/kallah-pos/windows/latest.json`. Existing service verifies platform-scoped installers and returns PRD identity and a 600-second signed URL if a release exists. No DEV/TST fallback or common URL alias is allowed. Missing or intentionally unpublished production manifests expose no download; never use old DEV release objects as PRD. PRD business routes remain held, and existing health/index/protected monitoring behavior is unchanged.

Deploy the reviewed gateway using `bash Scripts/hosting/deploy.sh --common` during the root maintenance window. Both platform GET/HEAD checks and PRD hold checks are now part of the root verifier; it never prints a signed download URL. An unpublished or missing manifest is allowed, but invalid metadata, storage errors or a missing referenced installer must stop verification. Actual production downloads require uploaded PRD manifests and installers. No Publish or child branch update is required for this gateway change.

## PRD release hold lifted (2026-12-07)

Owner approved lifting the temporary `503 PRD_RELEASE_PENDING` gateway hold in `passenger_wsgi.py` after `prd_v01` (`b46029d`) was deployed. All PRD routes (`/prd/api/v1/admin/*`, `/prd/api/v1/devices/*`, `/prd/api/v1/auth/*`, `/prd/api/v1/sync/*`, and `LP-` common activation) now forward to the isolated `prd` worker (`dnatechy_kallah_prd`, `kallah`), while preserving strict query validation (`app=kallah-pos&platform=android|windows`) on public `GET/HEAD /prd/api/v1/app-updates/latest`. Ensure `KALLAH_PLATFORM_ADMIN_ENABLED_PRD=true` and `KALLAH_ADMIN_CODE_SECRET_HEX_PRD` are configured in `~/api.kallah.in/.env`, and deploy via `bash Scripts/hosting/deploy.sh --common`.
