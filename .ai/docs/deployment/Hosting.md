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
