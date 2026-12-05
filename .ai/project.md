# 2026-12-05 — Hosting gateway

Hosting_v01 contains the common Passenger entry point, deployment scripts and the three independent environment gitlinks. The frozen sibling API serves legacy root sessions. LD, LT and LP use /dev, /tst and /prd. The root deployment guide covers checkout preparation, distinct Passenger mounts, resource checks and rollback. Run each child's resource preflight before cutover.

Local synthetic checks used three isolated WSGI processes, fixture authentication and SQLite to exercise common activation identity, push, receipt replay and direct pull, and verified legacy request preservation. Production resources, cPanel mounts and devices require deployment acceptance.

## 2026-12-05 — Owner-approved single-application correction

Replaced nested Passenger/HTTPS proxy dependency with one root WSGI dispatcher and private per-request worker processes using the existing root venv. Scoped configuration already reads the parent .env and pins DB/R2 credentials in process-global state; the worker boundary preserves that guard without modifying child business logic or gitlinks. All four requirements files (three children and legacy) match the gateway requirements.

Local Python synthetic fixture tests: legacy compatibility, LD/LT/LP common activation routing, direct and explicit routes, body and auth header forwarding, duplicate response cookies, mismatch rejection, HTTP rejection, oversized request rejection, and worker failure isolation passed (3 test methods). These tests used fixture WSGI apps, not production DBs or real child apps. Gateway script now supports local preflight and root-only restart. Live cPanel subprocess capability, actual API scoped resource preflight, load/latency, response limits, real activation and end-to-end sync remain pending. No hosting switch, restart, database write or Publish change is part of this commit.

## 2026-12-05 — Legacy DEV binding

Owner confirmed original keys are DEV keys. DEV commit 1f311e3f allows only exact existing DEV overlap with matching legacy crypto. Gateway validates legacy effective DEV database, bucket and key identity; legacy TST/PRD header requests now dispatch to scoped workers, not the frozen DEV application. Old cross-environment sessions may need reauthentication; no existing key or data changed. Source review and remote ref verification only. Actual R2 legacy bucket mapping, TST encrypted license compatibility, client signing public keys and hosting preflight remain cutover gates.

## 2026-12-05 — Temporary shared DB account

Owner explicitly chose to keep the same current MySQL user/password for all three databases until separate accounts are needed. Removed only the cross-sector duplicate check for DB_USER and DB_PASSWORD on the three child branches and advanced their gitlinks. Fixed database and bucket mapping, unique R2 and crypto secrets, and DEV legacy binding remain unchanged. No new environment setting, live DB user, data mutation, or Publish change. Source review only; preflight pending. TST wrapped license and legacy R2 media mapping remain unresolved.

## 2026-12-05 — DEV R2 full copy and gateway binding

Owner terminal reported all three scoped API local preflights PASS, TST license re-encryption PASS with original digest preserved, and full R2 copy from kallah to kallah-dev: 71 objects, 263.72 MiB, 71 SHA-256 matches, identical object keys and metadata, zero source deletions. The legacy gateway now pins scoped DEV R2 credentials before loading the frozen Publish app while leaving unscoped settings unchanged for rollback. Verify actual local gateway process dispatch and legacy bucket binding before public cutover. The retained old source objects are DEV data, not authorized PRD releases; cleanup remains pending. POS and Admin client signing/configuration and device acceptance explicitly deferred. No Publish branch changes.

## 2026-12-05 — DEV/TST deployment and routine maintenance

Owner terminal confirmed DEV and TST app-update suites 18/18 each; all three local resource smoke checks, common/direct gateway routes and PRD hold passed after root Passenger restart. Initial static source path HTTP 200 caused successful rollback; owner applied a local cPanel .htaccess allowlist and re-deployed successfully, with 11 private paths blocked. First post-restart health probe failed; retry passed. Root Hosting_v01 0063dc0, DEV f94f221, TST d39014b, PRD 30f3b90. Publish a09799b preserved. Real activation/sync acceptance and retained PRD source R2 cleanup remain pending.

Owner approved routine deployment flags and safe root cleanup. Existing deploy script now supports independent candidate validation and fast-forward updates, explicit PRD approval, common root restart, and quarantine of redundant exact Publish blobs/bytecode. No change to gateway routing, child source, Publish, DB, R2 or secrets. Actual new commands require hosting verification; unknown files and active legacy sibling are deliberately retained.
