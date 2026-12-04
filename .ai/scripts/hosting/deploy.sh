#!/usr/bin/env bash
# Safe deployment: pull -> install dependencies -> Passenger restart.
# Options: --skip-install (faster), --with-supabase (optional SDK).
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
install=1
supabase=0
for arg in "$@"; do
  case "$arg" in
    --skip-install) install=0 ;;
    --with-supabase) supabase=1 ;;
    *) fail "Unknown option: $arg. Use --skip-install or --with-supabase." ;;
  esac
done
if (( install == 0 && supabase == 1 )); then
  fail "--skip-install cannot be combined with --with-supabase."
fi
require_environment_repo
if (( install == 1 )); then
  guard_environment_install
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
bash "$HOSTING_SCRIPT_DIR/restart.sh"
echo "Deployment finished. Verify the API URL and cPanel error logs."
