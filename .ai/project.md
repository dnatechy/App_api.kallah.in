# 2026-12-05 — Hosting gateway

Hosting_v01 contains the common Passenger entry point, deployment scripts and the three independent environment gitlinks. The frozen sibling API serves legacy root sessions. LD, LT and LP use /dev, /tst and /prd. The root deployment guide covers checkout preparation, distinct Passenger mounts, resource checks and rollback. Run each child's resource preflight before cutover.

Local synthetic checks used three isolated WSGI processes, fixture authentication and SQLite to exercise common activation identity, push, receipt replay and direct pull, and verified legacy request preservation. Production resources, cPanel mounts and devices require deployment acceptance.
