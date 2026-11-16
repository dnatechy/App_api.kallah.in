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
