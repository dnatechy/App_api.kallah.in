# KALLAH API — api.kallah.in

MilesWeb cPanel / Passenger Python API. **`Publish`** is the two-way Windows ↔ GitHub ↔ Hosting branch. Current `passenger_wsgi.py` is a placeholder; DB and Cloudflare R2 integrations are planned.

**Hosting (Linux / cPanel Terminal):**
```bash
cd /home/dnatechy/api.kallah.in && bash Scripts/hosting/deploy.sh
bash Scripts/hosting/push.sh "Server changes"  # or bash Scripts/hosting/restart.sh
```

**Windows (PowerShell / repo root):**
```powershell
.\Scripts\windows\install.ps1 -PythonVersion 3.10   # match the hosting Python version
.\Scripts\windows\pull.ps1; .\Scripts\windows\push.ps1 -Message "Dev changes"
```

Core packages: `requirements.txt`; optional future Supabase SDK: `requirements-supabase.txt`. Never commit `.env`, credentials, or cPanel virtualenv. More details: [Deployment guide](docs/DEPLOYMENT.md).
