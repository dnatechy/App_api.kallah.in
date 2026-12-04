# Hosting command compatibility

The existing command remains valid after a separately authorized source release:

```sh
cd /home/dnatechy/api.kallah.in
bash Scripts/hosting/deploy.sh
```

`Scripts/hosting/deploy.sh` is now a small compatibility launcher. Actual pull,
install, restart, verification and safety scripts live in `.ai/scripts/hosting/`.
The common script resolves the same project root from its new location; branch,
repository, source and secret checks retain their existing behavior.

This local reorganization did not run that command, deploy hosting, edit server
configuration, change its external venv or execute production SQL. Existing
runtime `.env`, Passenger `tmp/`, uploads and logs retain their runtime paths.

## DEV and TST preflight

The nested checkouts are `~/api.kallah.in/dev` (`Dev_v01`) and
`~/api.kallah.in/tst` (`Test_v01`). Each Passenger app uses its own Python
virtualenv with `passenger_wsgi.py` and callable `application`. The domain
is `api.kallah.in`, with `dev` or `tst` as the application URI. Preserve
the current root app and its legacy settings during Phase 1. Confirm with
the hosting panel that nested mounts can be registered independently before
creating either application.

Both checkouts read the private parent `.env`. Keep all legacy keys in that
file as they are. If the current root uses `DB_NAME_DEV` as its default,
set `DB_NAME_ISOLATED_DEV` to a separately provisioned DEV database. The
equivalent override for TST is `DB_NAME_ISOLATED_TST`. Nested startup
rejects an overlap with the legacy default recorded in the shared file.
Also confirm the live Passenger app has no overrides that point it to the
new database. Confirm each MySQL grant and R2 token scope with the provider.
The preflight verifies the chosen resources through read-only probes.

In the authorized checkout, replace the Python path with the environment's
actual cPanel virtualenv and run:

```sh
KALLAH_PYTHON=/path/to/dev/virtualenv/bin/python bash Scripts/hosting/deploy.sh --check
```

This command checks the checkout/branch, WSGI health identity, unauthenticated
diagnostics, wrong-environment header rejection, the selected MySQL database
and a read-only R2 listing. It does not pull, install, publish artifacts or
restart. Once the app and resources are approved and configured, run the
same command with `--skip-install` for a normal deployment with the
preflight before restart, or omit the switch to install into the dedicated
environment first. TST deployment operations retain the interactive yes/no
gates. Verify the expected `environment` at
`https://api.kallah.in/dev/api/v1/health` or
`https://api.kallah.in/tst/api/v1/health` after the corresponding restart.
