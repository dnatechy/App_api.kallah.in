## 2026-11-17 - Reviewed device replacement and Owner business restrictions

New signed Admin operation replace-device creates B as a separate unclaimed
registration, linked by nullable org_devices.replaces_device_id. A stays active
until valid B activation; the claim transaction revokes A and its sessions,
checks the existing device cap, and provisions a distinct B encryption key.
A original binding/key/data are retained. Ordinary rotate-key is unchanged.
Owner now participates in existing exact scoped permission rules; no matching
rule retains default access within active explicit plan/branch/module gates.
Staff explicit grants and protected system controls remain unchanged.
API regression295 total:287 PASS /8 database-class skips. Admin full51 PASS;
App focused11 PASS. Native MariaDB concurrency/rollback and two-phone UAT pending.
Before hosting deployment, operator review/execution of the additive migration
.ai/database/migrations/20261117_device_replacement.sql is mandatory. No hosting,
production SQL/grants, activation, key change or phone installation was performed.
Read .ai/docs/development/Device_Replacement_and_Owner_Restrictions.md for limits.

# Current API workspace

Application branch: `Publish`. Application runtime remains `app/` and
`passenger_wsgi.py`; no route or permission contract changed in this reorganization.

Development tests: `.ai/tests/`; maintenance tools: `.ai/scripts/maintenance/`.
Use `.ai/scripts/test/run_tests.py` so repository and developer-package imports
are explicit. Local Python: `.ai/environments/python/Scripts/python.exe`.

Runtime documentation is under `docs/`; developer history and release instructions
are under `.ai/docs/`. Read `.ai/docs/build/Commands.md` before running checks.
Hosting deployment remains a separate operation. Keep both dirty rollback
worktrees and all original data, activation and encryption material intact.

Reorganization evidence: [checkpoint](docs/checkpoints/Folder_Reorganization_Checkpoint.md).
288 tests run, OK, 8 existing integration skips. User now authorized restructure
commit/push; no hosting deployment.
