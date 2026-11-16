# Local test and maintenance commands

Run from the API root. Local development Python lives inside `.ai/`:

```powershell
& .ai/environments/python/Scripts/python.exe .ai/scripts/test/run_tests.py -v
& .ai/environments/python/Scripts/python.exe .ai/scripts/test/run_tests.py -p test_staging_target.py -v
& .ai/environments/python/Scripts/python.exe .ai/scripts/maintenance/run_tool.py
```

The maintenance launcher without a tool name only lists commands. Selecting a
maintenance command retains its original safety restrictions and does not confer
permission to mutate SQL, licenses or devices. Hosting venv paths are unchanged.

Tests, fixtures and database CI runners are in `.ai/tests/`; staging/review SQL
is in `.ai/database/`. CI command bodies live in `.ai/ci/`. They retain the
existing isolated service/marker/engine checks; no production SQL was executed.

Private-policy security tests deliberately use the OS private temporary area
outside the application checkout. Making those paths part of the application
would violate the guard being tested. The fixtures clean up their own temporary
files. Local logs and preserved evidence are under `.ai/artifacts/`.
