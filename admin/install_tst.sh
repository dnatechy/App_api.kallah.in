#!/usr/bin/env bash
# Run after the approved TST API deployment, as the hosting account.
set -euo pipefail
root="$HOME/api.kallah.in"
web="$HOME/admin.kallah.in"
py="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
zip="$HOME/KALLAH-Admin-TST.zip"
private="$HOME/.kallah-private/admin-sync"
cd "$root/tst"
[[ "$(git branch --show-current)" == Test_v01 && "$(git -C .. branch --show-current)" == Hosting_v01 ]]
[[ -f "$web/index.html" && -f "$zip" && ! -L "$web" && ! -L "$zip" ]] || { echo STOP_CHECK_WEB_ROOT_AND_ZIP; exit 1; }
[[ ! -e "$web/tst" && ! -L "$web/tst" ]] || { echo STOP_EXISTING_ADMIN_TST; exit 1; }
[[ "$(sha256sum "$zip" | cut -d' ' -f1)" == "$1" ]] || { echo STOP_ARCHIVE_CHANGED; exit 1; }
export PYTHONDONTWRITEBYTECODE=1
"$py" -B .ai/scripts/hosting/verify_api.py --environment TST
"$py" -B - <<'PY'
from passenger_wsgi import application
from app.core.database import current_db_env
from app.integrations.r2 import bucket_name
assert current_db_env() == 'tst' and bucket_name()=='kallah-tst'
assert application.config['PLATFORM_ADMIN_ENABLED']
assert '/api/v1/admin/sync-console/branches' in {r.rule for r in application.url_map.iter_rules()}
print('TST_ADMIN_ROUTES_OK')
PY
umask 077
mkdir -p "$private"
if ! "$py" -B -m admin.check; then
  [[ ! -e "$private/tst" ]] || { echo STOP_CHECK_PRIVATE_CIPHER; exit 1; }
  stage=$(mktemp -d "$private/stage.XXXXXXXX")
  "$py" -m pip install --disable-pip-version-check --no-deps --only-binary=:all: --target "$stage" sqlcipher3-binary
  PYTHONPATH="$stage" "$py" -B -m admin.check
  mv -T -n "$stage" "$private/tst"
fi
"$py" -B -m admin.check
umask 022
"$py" -B - "$zip" "$web" <<'PY'
from pathlib import Path
from zipfile import ZipFile
from tempfile import TemporaryDirectory
import sys
root=Path(sys.argv[2])
with ZipFile(sys.argv[1]) as z, TemporaryDirectory(dir=root.parent) as tmp:
    assert all(p.startswith('tst/') and '..' not in Path(p).parts for p in z.namelist())
    assert z.testzip() is None
    z.extractall(tmp)
    folder=Path(tmp)/'tst'
    assert '<base href="/tst/">' in (folder/'index.html').read_text()
    for name in ['index.html','style.css','sync.js','.htaccess']:
        assert (folder/'sync'/name).read_bytes()==(Path('admin/sync/ui')/name).read_bytes()
    assert not (root/'tst').exists() and not (root/'tst').is_symlink()
    folder.rename(root/'tst')
print('TST_ADMIN_WEB_INSTALLED')
PY
curl --fail --silent --show-error https://admin.kallah.in/tst/sync/ | grep -F 'Branch sync' >/dev/null
echo TST_ADMIN_WEB_OK
