# KALLAH API — developer and hosting operations

## Scope
- Work on the exact `Publish` branch. The `main` branch is not the hosting branch.
- `/home/dnatechy/api.kallah.in` is the tracked application root on MilesWeb.
- `/home/dnatechy/virtualenv/api.kallah.in/<python-version>/` is the **existing** cPanel-managed virtual environment. Never commit, remove, or recreate it through Git.
- The checked-in `passenger_wsgi.py` currently serves a placeholder response. These scripts do **not** change it or implement DB/R2/Supabase connections.

## First-time Windows Git setup
If you have not cloned this repository locally, clone the hosting branch:
```powershell
git clone --branch Publish https://github.com/dnatechy/App_api.kallah.in.git
cd App_api.kallah.in
```
If you already cloned `main`, use `git fetch origin Publish` then `git switch --track origin/Publish` (or `git switch Publish` if your local branch already exists). Use Git Credential Manager/GitHub sign-in for this private repository.

## Windows PowerShell (from repository root)
```powershell
.\Scripts\windows\install.ps1 -PythonVersion 3.10
.\Scripts\windows\pull.ps1
.\Scripts\windows\push.ps1 -Message "Describe local changes"
# Later, when Supabase integration starts:
.\Scripts\windows\install.ps1 -WithSupabase
```
Match the Python minor version (e.g. 3.10 or 3.11) to cPanel's **Setup Python App** setting. `.venv` is intentionally ignored. Install scripts use the same pinned direct package versions on Windows and Linux; transitive/platform-specific packages can differ.

## MilesWeb Terminal (from application root)
```bash
cd /home/dnatechy/api.kallah.in
bash Scripts/hosting/pull.sh
bash Scripts/hosting/push.sh "Describe server changes"
bash Scripts/hosting/install.sh
bash Scripts/hosting/restart.sh
bash Scripts/hosting/deploy.sh
# Faster code-only deploy:
bash Scripts/hosting/deploy.sh --skip-install
# Later, after choosing Supabase:
bash Scripts/hosting/install.sh --supabase
```
`deploy.sh` runs a clean-tree fast-forward pull, installs core dependencies into **the existing cPanel Python environment**, then touches `tmp/restart.txt` for Passenger. `--skip-install` skips pip only. Failed pull/install stops before restart; no file cleanup, reset, or force push occurs.

If cPanel has multiple Python version folders under `~/virtualenv/api.kallah.in/`, specify the intended one:
```bash
export KALLAH_PYTHON=/home/dnatechy/virtualenv/api.kallah.in/3.10/bin/python
bash Scripts/hosting/install.sh
```
**Change 3.10 to the actual version shown in Setup Python App**. If cPanel offers a Restart button, it is an alternative to `restart.sh`.

## Configuration and later migration
Copy `.env.example` to a server/local-only `.env` and enter real values. Do not store keys in source code. `python-dotenv` provides the loader, but the API must call `load_dotenv()` when configuration code is added.

- `DB_PROVIDER=mysql`: current MilesWeb MariaDB/MySQL using PyMySQL and SQLAlchemy; no connection is created yet.
- `R2_*`: Cloudflare R2 access via `boto3` S3-compatible API. Keep storage credentials server-side.
- `DB_PROVIDER=supabase` and `SUPABASE_*`: reserved for the future; choose an implementation/migration plan and install `requirements-supabase.txt` then. Changing an environment variable **alone will not migrate data or switch the backend**. Supabase service-role keys are server-only; plan tenant isolation and RLS.

## Verify
```bash
git branch --show-current
git status
bash Scripts/hosting/install.sh
bash Scripts/hosting/restart.sh
```
After deploy, visit `https://api.kallah.in/` and check the response; inspect cPanel Python App logs on failure. Expect the current placeholder until the API is implemented. Maintain database backups before schema/provider migrations.
