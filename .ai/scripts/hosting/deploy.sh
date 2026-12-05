#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_gateway
(( $# <= 1 )) || fail "Use --prepare, --preflight, --check or --restart"
case "${1:---check}" in
  --prepare) action=prepare ;;
  --preflight|--check|--restart) action=check ;;
  *) fail "Use --prepare, --preflight, --check or --restart" ;;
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
