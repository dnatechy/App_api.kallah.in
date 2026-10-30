# KALLAH API — Production Hosting (`Publish`)

MilesWeb cPanel Python/Passenger application at `/home/dnatechy/api.kallah.in`. Development is in `Dev_v01`.

**Hosting deploy (Linux Terminal):**
```bash
cd /home/dnatechy/api.kallah.in && bash Scripts/hosting/deploy.sh
```
**Hosting push / restart:**
```bash
bash Scripts/hosting/push.sh "Server update"   # or bash Scripts/hosting/restart.sh
```

Install uses the existing cPanel Python environment and root `requirements.txt`; `requirements-supabase.txt` is future optional. Keep secrets in untracked `.env`. The current `passenger_wsgi.py` is a placeholder.
