#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_gateway
export GIT_PAGER=cat PAGER=cat
usage() { fail "Use --dev, --tst, --common, --prd --approve-prd, --all --approve-prd, --cleanup, --prepare, --preflight, --check or --restart"; }
mode="${1:---check}"
case "$mode" in
  --prd|--all) [[ $# == 2 && "$2" == --approve-prd ]] || fail "Explicit PRD approval required; PRD release hold is not lifted by this command" ;;
  *) (( $# <= 1 )) || usage ;;
esac
case "$mode" in
  --prepare) action=prepare ;;
  --dev|--tst|--prd|--all|--common|--cleanup|--preflight|--check|--restart) action=check ;;
  *) usage ;;
esac
legacy_checkout "$action"
for name in dev tst prd; do child_checkout "$name" "$action"; done
if [[ "$action" == prepare ]]; then
  echo "Checkouts prepared. Keep the existing root Passenger app; run --preflight."
  exit 0
fi
KALLAH_PYTHON="${KALLAH_PYTHON:-$HOME/virtualenv/api.kallah.in/3.10/bin/python}"
[[ -x "$KALLAH_PYTHON" ]] || fail "Root Python executable missing"
"$KALLAH_PYTHON" -B - "$HOME/virtualenv/api.kallah.in/3.10" <<'PYTHON' || fail "Use the existing root Python virtual environment."
import sys
from pathlib import Path
if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != Path(sys.argv[1]).resolve():
    raise SystemExit(1)
PYTHON
preflight() {
  "$KALLAH_PYTHON" -m pip check
  cmp -s "$PROJECT_ROOT/requirements.txt" "$LEGACY_ROOT/requirements.txt" || fail "Legacy requirements differ"
  for name in dev tst prd; do
    cmp -s "$PROJECT_ROOT/requirements.txt" "$PROJECT_ROOT/$name/requirements.txt" || fail "Shared venv requirements differ: $name"
    git -C "$PROJECT_ROOT/$name" diff --quiet HEAD -- || fail "Child tracked files differ: $name"
    (cd "$PROJECT_ROOT/$name" && "$KALLAH_PYTHON" -B .ai/scripts/hosting/verify_api.py --environment "${name^^}")
  done
  "$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py" --before-restart
}
# All updates are fast-forward only. Never push from hosting.
review_candidate() {
  local dir="$1" branch="$2"
  git -C "$dir" diff --ignore-submodules=all --quiet HEAD -- || fail "Tracked changes in $dir"
  git -C "$dir" fetch --no-tags origin "refs/heads/$branch" >&2
  git -C "$dir" merge-base --is-ancestor HEAD FETCH_HEAD || fail "Non-fast-forward update: $branch"
  git -C "$dir" rev-parse FETCH_HEAD
}
stage_child() (
  set -euo pipefail
  local name="$1" revision="$2" stage
  umask 077
  mkdir -p "$HOME/.kallah-private"
  chmod 700 "$HOME/.kallah-private"
  stage=$(mktemp -d "$HOME/.kallah-private/release.XXXXXX")
  trap 'rm -rf -- "$stage"' EXIT
  mkdir -p "$stage/api.kallah.in/$name"
  ln -s "$PROJECT_ROOT/.env" "$stage/api.kallah.in/.env"
  git -C "$PROJECT_ROOT/$name" archive "$revision" | tar -xf - -C "$stage/api.kallah.in/$name"
  cd "$stage/api.kallah.in/$name"
  cmp -s requirements.txt "$PROJECT_ROOT/requirements.txt" || fail "Shared requirements changed; review common dependencies first"
  PYTHONPATH=. "$KALLAH_PYTHON" -B -m unittest discover -s .ai/tests -p test_app_updates.py -v
  "$KALLAH_PYTHON" -B .ai/scripts/hosting/verify_api.py --environment "$(printf '%s' "$name" | tr '[:lower:]' '[:upper:]')"
)
update_child() {
  local name="$1" branch revision
  branch=$(git -C "$PROJECT_ROOT" config -f .gitmodules "submodule.$name.branch")
  revision=$(review_candidate "$PROJECT_ROOT/$name" "$branch")
  "$KALLAH_PYTHON" -m pip check
  stage_child "$name" "$revision"
  git -C "$PROJECT_ROOT/$name" -c submodule.recurse=false merge --ff-only "$revision"
  echo "$name deployed at $revision; no nested Passenger restart"
  "$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py"
  echo "Child gitlink in Hosting_v01 is a reviewed snapshot; update it in GitHub for a promoted release."
}
update_common() {
  local revision name
  revision=$(review_candidate "$PROJECT_ROOT" Hosting_v01)
  for name in dev tst prd; do
    git -C "$PROJECT_ROOT" show "$revision:requirements.txt" | cmp -s - "$PROJECT_ROOT/$name/requirements.txt" || fail "Shared requirements differ: $name"
  done
  git -C "$PROJECT_ROOT" show "$revision:requirements.txt" | cmp -s - "$LEGACY_ROOT/requirements.txt" || fail "Legacy requirements differ"
  git -C "$PROJECT_ROOT" -c submodule.recurse=false merge --ff-only "$revision"
  echo "Common deployed at $revision; verifying and restarting root only"
  exec bash "$PROJECT_ROOT/Scripts/hosting/deploy.sh" --restart
}
cleanup_root() {
  # Quarantine only exact redundant Publish blobs and root Python bytecode.
  # Unknown files, runtime data, all child trees and the legacy app stay untouched.
  "$KALLAH_PYTHON" -B - "$PROJECT_ROOT" "$LEGACY_SHA" <<'PYTHON'
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(sys.argv[1]).resolve()
legacy_sha = sys.argv[2]
os.umask(0o077)
private = Path.home() / ".kallah-private"
private.mkdir(mode=0o700, exist_ok=True)
private.chmod(0o700)
backup = Path(tempfile.mkdtemp(prefix="root-cleanup.", dir=private))

def git(*args):
    return subprocess.check_output(["git", "-C", str(root), *args])

tracked = {os.fsdecode(p) for p in git("ls-files", "-z").split(b"\0") if p}
protected = {".git", "dev", "tst", "prd", ".env", ".htaccess", "tmp",
             "logs", "uploads", "backups", ".secrets", ".well-known",
             ".venv", "venv", "env", "virtualenv"}
def allowed(rel):
    return (rel.parts and rel.parts[0] not in protected
            and not any(part.startswith(".env") or part == ".htaccess"
                        or part == ".git" for part in rel.parts)
            and all(not (root.joinpath(*rel.parts[:i])).is_symlink()
                    for i in range(1, len(rel.parts) + 1)))

def move(rel):
    source = root / rel
    target = backup / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    print("QUARANTINED:", rel)

count = 0
for record in git("ls-tree", "-r", "-z", legacy_sha).split(b"\0"):
    if not record:
        continue
    meta, raw = record.split(b"\t", 1)
    mode, typ, sha = meta.decode().split()
    rel = Path(os.fsdecode(raw))
    source = root / rel
    if (typ != "blob" or mode not in ("100644", "100755")
            or str(rel) in tracked or not allowed(rel) or not source.is_file()):
        continue
    actual = git("hash-object", "--no-filters", "--", str(rel)).decode().strip()
    if actual == sha:
        move(rel)
        count += 1

# Restrict bytecode cleanup to regular .pyc files, never entire unknown dirs.
for folder, dirs, files in os.walk(root, topdown=True, followlinks=False):
    folder = Path(folder)
    dirs[:] = [name for name in dirs
               if allowed((folder / name).relative_to(root))]
    if folder.name != "__pycache__":
        continue
    for name in files:
        source = folder / name
        rel = source.relative_to(root)
        if (name.endswith(".pyc") and str(rel) not in tracked
                and allowed(rel) and source.is_file()):
            move(rel)
            count += 1

# Remove only empty obsolete directories under known former Publish source trees.
for name in ("app", "docs", ".github", "__pycache__"):
    base = root / name
    if base.is_dir() and not base.is_symlink():
        for folder, dirs, files in os.walk(base, topdown=False, followlinks=False):
            path = Path(folder)
            rel = path.relative_to(root)
            if allowed(rel) and not any(t == str(rel) or t.startswith(str(rel) + "/") for t in tracked):
                try:
                    path.rmdir()
                except OSError:
                    pass

print("QUARANTINED FILES:", count)
print("PRIVATE BACKUP:", backup)
print("REMAINING ROOT ENTRIES:")
for path in sorted(root.iterdir()):
    print(" ", path.name + ("/" if path.is_dir() else ""))
print("UNKNOWN FILES NOT DELETED; REVIEW REMAINING ENTRIES")
PYTHON
  "$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py"
}
case "$mode" in
  --dev) update_child dev; exit 0 ;;
  --tst) update_child tst; exit 0 ;;
  --prd) update_child prd; exit 0 ;;
  --all) update_child dev; update_child tst; update_child prd; update_common ;;
  --common) update_common ;;
  --cleanup) cleanup_root; exit 0 ;;
esac

if [[ "${1:-}" == --preflight ]]; then
  preflight
  exit 0
fi
if [[ "${1:-}" == --restart ]]; then
  preflight
  mkdir -p -- "$PROJECT_ROOT/tmp"
  touch -- "$PROJECT_ROOT/tmp/restart.txt"
  echo "Gateway restart requested"
  for attempt in 1 2 3; do
    if "$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py"; then exit 0; fi
    sleep 2
  done
  fail "Public gateway verification failed after restart; follow the documented rollback"
fi
"$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py"
