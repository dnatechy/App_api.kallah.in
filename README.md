# KALLAH API hosting gateway

One cPanel Passenger application, one Python virtualenv and one private .env serve the common address and /dev, /tst, /prd. Each scoped request runs in a short-lived isolated worker using the same interpreter environment. The independently maintained source branches are recorded in .gitmodules. Existing unmarked DEV clients use the preserved legacy DEV API; TST/PRD header requests use their respective scoped workers.

See [MilesWeb setup, verification and rollback](.ai/docs/deployment/Hosting.md).
