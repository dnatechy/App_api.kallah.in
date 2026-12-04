#!/usr/bin/env bash
# Safe deployment: pull -> install dependencies -> DEV/TST preflight -> Passenger restart.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
install=1
supabase=0
check_only=0
for arg in "$@"; do
  case "$arg" in
    --skip-install) install=0 ;;
    --with-supabase) supabase=1 ;;
    --check) check_only=1 ;;
    *) fail "Unknown option: $arg. Use --check, --skip-install or --with-supabase." ;;
  esac
done
if (( install == 0 && supabase == 1 )); then
  fail "--skip-install cannot be combined with --with-supabase."
fi
require_environment_repo
if (( check_only == 1 )); then
  [[ "$DEPLOY_ENV" != PRD ]] || fail "--check is for DEV/TST only."
  (( install == 1 && supabase == 0 )) || fail "--check cannot be combined with install options."
fi
if (( install == 1 )) || [[ "$DEPLOY_ENV" != PRD ]]; then
  guard_environment_install
fi

check_environment() {
  "$KALLAH_PYTHON" -B "$HOSTING_SCRIPT_DIR/verify_api.py" --environment "$DEPLOY_ENV"
}

if (( check_only == 1 )); then
  check_environment
  exit 0
fi
# pull, install and restart each enforce their own environment gate.
bash "$HOSTING_SCRIPT_DIR/pull.sh"
if (( install == 1 )); then
  if (( supabase == 1 )); then
    bash "$HOSTING_SCRIPT_DIR/install.sh" --supabase
  else
    bash "$HOSTING_SCRIPT_DIR/install.sh"
  fi
fi
if [[ "$DEPLOY_ENV" != PRD ]]; then
  check_environment
fi
bash "$HOSTING_SCRIPT_DIR/restart.sh"
echo "Deployment finished. Verify the API URL and cPanel error logs."
