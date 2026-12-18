#!/usr/bin/env bash
# Run after the approved PRD API deployment, as the hosting account.
set -euo pipefail
root="$HOME/api.kallah.in"
py="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
private="$HOME/.kallah-private/admin-sync"
cd "$root/prd"
[[ "$(git branch --show-current)" == prd_v01 && "$(git -C .. branch --show-current)" == Hosting_v01 ]]
export PYTHONDONTWRITEBYTECODE=1
"$py" -B .ai/scripts/hosting/verify_api.py --environment PRD
"$py" -B - <<'PY'
from passenger_wsgi import application
from app.core.database import current_db_env
from app.integrations.r2 import bucket_name
assert current_db_env() == 'prd' and bucket_name()=='kallah'
assert application.config['PLATFORM_ADMIN_ENABLED']
assert '/api/v1/admin/sync-console/branches' in {r.rule for r in application.url_map.iter_rules()}
print('PRD_ADMIN_ROUTES_OK')
PY
umask 077
mkdir -p "$private"
if ! "$py" -B -m admin.check; then
  [[ ! -e "$private/prd" ]] || { echo STOP_CHECK_PRIVATE_CIPHER; exit 1; }
  stage=$(mktemp -d "$private/stage.XXXXXXXX")
  "$py" -m pip install --disable-pip-version-check --no-deps --only-binary=:all: --target "$stage" sqlcipher3-binary
  PYTHONPATH="$stage" "$py" -B -m admin.check
  mv -T -n "$stage" "$private/prd"
fi
"$py" -B -m admin.check
echo PRD_ADMIN_API_OK
