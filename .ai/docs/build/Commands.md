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

## Windows local HTTPS DEV with remote DEV resources

From the parent api.kallah.in checkout, use the existing Conda Python:

```powershell
& "C:\Users\mani1\.conda\envs\apienv\python.exe" -m pip install -r dev/requirements.txt
& "C:\Users\mani1\.conda\envs\apienv\python.exe" dev/.ai/scripts/windows/local_dev.py
```

The single private parent .env must contain valid DEV-scoped and matching legacy DEV crypto values, DB_HOST set to the remote TLS hostname, and DEV-only R2 credentials. Add KALLAH_LOCAL_DB_SSL_CA (hosting MySQL CA), KALLAH_LOCAL_TLS_CERT and KALLAH_LOCAL_TLS_KEY (local HTTPS certificate and private key), KALLAH_LOCAL_BIND (specific PC private IPv4 for physical phones, default 127.0.0.1), KALLAH_LOCAL_PORT (default 8443). Paths may be absolute or relative to the parent. Use a certificate with SAN matching the exact client address. Allow only the test device(s) through Windows firewall and the PC public IP through cPanel Remote MySQL; require verified TLS, never disable cert verification. No production credentials or data copy. Check API health on /dev/api/v1/health. Stop with Ctrl+C. Local launch is not a hosting deployment.

Run `dev/.ai/scripts/windows/setup_local_dev.py --lan-ip <PC-private-IPv4>` using apienv to prepare folder-level VS Code settings/launch and generate a private local HTTPS CA and certificate under ~/.kallah-private/local-dev-tls. Omit --lan-ip for emulator/loopback only. Existing valid certificate is reused; changed IP/expiry requires explicit renewal. The CA signing key is never persisted and the CA is not installed globally. Existing JSON settings/launch options are preserved except the API interpreter and the named KALLAH debug configuration. No .env is overwritten. Configure the printed TLS paths, hosting MySQL CA and bind address in the local .env manually.
