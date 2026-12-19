#!/usr/bin/env bash
# Run after the approved DEV API deployment, as the hosting account.
set -euo pipefail
root="$HOME/api.kallah.in"
web="$HOME/admin.kallah.in"
py="$HOME/virtualenv/api.kallah.in/3.10/bin/python"
zip="$HOME/KALLAH-Admin-DEV.zip"
if [[ "${2:-}" == --upgrade ]]; then zip="$HOME/KALLAH-Admin-DEV-v2.zip"; fi
private="$HOME/.kallah-private/admin-sync"
cd "$root/dev"
[[ "$(git branch --show-current)" == Dev_v02 && "$(git -C .. branch --show-current)" == Hosting_v01 ]]
[[ -f "$web/index.html" && -f "$zip" && ! -L "$web" && ! -L "$zip" ]] || { echo STOP_CHECK_WEB_ROOT_AND_ZIP; exit 1; }
[[ ! -L "$web/dev" && ( ! -e "$web/dev" || "${2:-}" == --upgrade ) ]] || { echo STOP_EXISTING_ADMIN_DEV; exit 1; }
[[ "$(sha256sum "$zip" | cut -d' ' -f1)" == "$1" ]] || { echo STOP_ARCHIVE_CHANGED; exit 1; }
export PYTHONDONTWRITEBYTECODE=1
"$py" -B .ai/scripts/hosting/verify_api.py --environment DEV
"$py" -B - <<'PY'
from passenger_wsgi import application
from app.core.database import current_db_env
from app.integrations.r2 import bucket_name
assert current_db_env() == 'dev' and bucket_name()=='kallah-dev'
assert application.config['PLATFORM_ADMIN_ENABLED']
assert '/api/v1/admin/sync-console/branches' in {r.rule for r in application.url_map.iter_rules()}
print('DEV_ADMIN_ROUTES_OK')
PY
umask 077
mkdir -p "$private"
if ! "$py" -B -m admin.check; then
  [[ ! -e "$private/dev" ]] || { echo STOP_CHECK_PRIVATE_CIPHER; exit 1; }
  stage=$(mktemp -d "$private/stage.XXXXXXXX")
  "$py" -m pip install --disable-pip-version-check --no-deps --only-binary=:all: --target "$stage" sqlcipher3-binary
  PYTHONPATH="$stage" "$py" -B -m admin.check
  mv -T -n "$stage" "$private/dev"
fi
"$py" -B -m admin.check
umask 022
"$py" -B - "$zip" "$web" "${2:-}" <<'PY'
from pathlib import Path
from zipfile import ZipFile
from tempfile import TemporaryDirectory
import sys
root=Path(sys.argv[2])
with ZipFile(sys.argv[1]) as z, TemporaryDirectory(dir=root.parent) as tmp:
    assert all(p.startswith('dev/') and '..' not in Path(p).parts for p in z.namelist())
    assert z.testzip() is None
    z.extractall(tmp)
    folder=Path(tmp)/'dev'
    assert '<base href="/dev/">' in (folder/'index.html').read_text()
    for name in ['index.html','style.css','sync.js','.htaccess']:
        assert (folder/'sync'/name).read_bytes()==(Path('admin/sync/ui')/name).read_bytes()
    target=root/'dev'
    assert not target.is_symlink()
    previous=None
    if target.exists():
        assert sys.argv[3]=='--upgrade'
        # Refuse unknown files, local changes and symlinks. Preserve the
        # approved earlier web build outside the document root for rollback.
        import hashlib
        original=root.parent/'KALLAH-Admin-DEV.zip'
        assert not original.is_symlink()
        assert hashlib.sha256(original.read_bytes()).hexdigest()=='b6fe8b53121414d51f48590bf5d08c7f5008d4e500dacdf107afee05792f133b'
        with ZipFile(original) as old:
            files=list(target.rglob('*'))
            assert not any(p.is_symlink() for p in files)
            assert {p.relative_to(root).as_posix() for p in files if p.is_file()}==set(old.namelist())
            for name in old.namelist():
                assert (root/name).read_bytes()==old.read(name), 'STOP_CHANGED_FILE '+name
        import tempfile
        previous=Path(tempfile.mkdtemp(dir=root.parent/'.kallah-private/admin-sync',prefix='rollback-'))/'dev'
        target.rename(previous)
        print('DEV_ROLLBACK_PATH',previous)
    try:
        folder.rename(target)
    except BaseException:
        if previous and not target.exists():
            previous.rename(target)
        raise
print('DEV_ADMIN_WEB_INSTALLED')
PY
curl --fail --silent --show-error https://admin.kallah.in/dev/sync/ | grep -F 'Branch sync' >/dev/null
echo DEV_ADMIN_WEB_OK
