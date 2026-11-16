# API developer layout — 2026-11-16

User approved the three-project folder structure. Publish remains on unchanged
base `0a3181882b16b14b47502a58af6a811fccc78f8f`; the user now authorized restructure commit/push.

Runtime `app/`, Passenger entry, dependencies and route/security contracts are
unchanged. Tests/fixtures moved to `.ai/tests/`; developer `app/tools/` moved to
`.ai/scripts/maintenance/`. Use `.ai/scripts/test/run_tests.py` or the maintenance
runner rather than importing developer code as a runtime module. Review/staging
SQL is in `.ai/database/`; no SQL was executed. Product documentation remains
`docs/`; development/release history is in `.ai/docs/`.

Hosting helpers are in `.ai/scripts/hosting/`; `Scripts/hosting/deploy.sh` is a
compatibility launcher for the existing two-line hosting command. No hosting
script was run. External hosting venv, runtime config/uploads/logs/tmp and server
data remain unchanged. CI job metadata is preserved, command bodies in `.ai/ci/`.

Local Python was recreated at `.ai/environments/python/`: 28 installed packages
match the original versions, console entrypoints regenerated, `pip check` clean.
Original environment is backed up, not deleted, in ignored
`.ai/private/environment-backups/python-before-layout/`; do not execute that
relocated backup as an active venv. Full new-environment suite: 288 run, OK,
8 existing integration skips. Targeted staging target tests: 6 PASS. No fresh
MariaDB/production acceptance is claimed for this path-only refactor.

Private-policy fixtures retain OS temporary paths outside the app checkout;
this is required by the original security guard, which is not relaxed. Other
local logs/evidence live in ignored `.ai/artifacts/`.

Both dirty detached rollback worktrees under the App's `build/` remain untouched:
`api-device-qa-rollback-review` (61ea7741, nine status entries) and
`api-pilot-rollback-check` (96109a96, fifteen entries). No branch reset, deletion,
deployment occurred. Commit/push of the restructure is now explicitly authorized. App's folder checkpoint contains the combined audit.

Commands: [local development](../build/Commands.md),
[hosting compatibility](../deployment/Hosting.md).
