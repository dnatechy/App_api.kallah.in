# KALLAH API hosting gateway

The root Passenger application dispatches marked activation requests to the independently mounted dev, tst and prd API checkouts. Their branches are recorded in .gitmodules. Existing unmarked clients use the preserved legacy API.

See [MilesWeb setup, verification and rollback](.ai/docs/deployment/Hosting.md).
