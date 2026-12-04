#!/usr/bin/env bash
# Install into cPanel's EXISTING virtualenv, never system Python.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_environment_repo
guard_environment_install
confirm_environment_action install
option="${1:-}"
[[ -z "$option" || "$option" == "--supabase" ]] || fail "Use: bash .ai/scripts/hosting/install.sh [--supabase]"
if [[ -n "${KALLAH_PYTHON:-}" ]]; then
  PYTHON_BIN="$KALLAH_PYTHON"
else
  shopt -s nullglob
  candidates=("$HOME"/virtualenv/api.kallah.in/*/bin/python)
  shopt -u nullglob
  if (( ${#candidates[@]} != 1 )); then
    fail "Found ${#candidates[@]} cPanel Python environments. Set KALLAH_PYTHON=/home/dnatechy/virtualenv/api.kallah.in/<version>/bin/python"
  fi
  PYTHON_BIN="${candidates[0]}"
fi
[[ -x "$PYTHON_BIN" ]] || fail "Python executable not found: $PYTHON_BIN"
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ is required"'
echo "Installing with $PYTHON_BIN"
req="requirements.txt"
[[ "$option" == "--supabase" ]] && req="requirements-supabase.txt"
"$PYTHON_BIN" -m pip install --disable-pip-version-check -r "$PROJECT_ROOT/$req"
"$PYTHON_BIN" -m pip check
echo "Dependencies installed and checked in cPanel virtualenv."
