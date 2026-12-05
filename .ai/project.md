# 2026-12-05 — Hosting gateway

Hosting_v01 contains the common Passenger entry point, deployment scripts and the three independent environment gitlinks. The frozen sibling API serves legacy root sessions. LD, LT and LP use /dev, /tst and /prd. The root deployment guide covers checkout preparation, distinct Passenger mounts, resource checks and rollback. Run each child's resource preflight before cutover.

Local synthetic checks used three isolated WSGI processes, fixture authentication and SQLite to exercise common activation identity, push, receipt replay and direct pull, and verified legacy request preservation. Production resources, cPanel mounts and devices require deployment acceptance.

## 2026-12-05 — Owner-approved single-application correction

Replaced nested Passenger/HTTPS proxy dependency with one root WSGI dispatcher and private per-request worker processes using the existing root venv. Scoped configuration already reads the parent .env and pins DB/R2 credentials in process-global state; the worker boundary preserves that guard without modifying child business logic or gitlinks. All four requirements files (three children and legacy) match the gateway requirements.

Local Python synthetic fixture tests: legacy compatibility, LD/LT/LP common activation routing, direct and explicit routes, body and auth header forwarding, duplicate response cookies, mismatch rejection, HTTP rejection, oversized request rejection, and worker failure isolation passed (3 test methods). These tests used fixture WSGI apps, not production DBs or real child apps. Gateway script now supports local preflight and root-only restart. Live cPanel subprocess capability, actual API scoped resource preflight, load/latency, response limits, real activation and end-to-end sync remain pending. No hosting switch, restart, database write or Publish change is part of this commit.
