#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_gateway
(( $# <= 1 )) || fail "Use --prepare, --check or --restart"
case "${1:---check}" in
  --prepare) action=prepare ;;
  --check|--restart) action=check ;;
  *) fail "Use --prepare, --check or --restart" ;;
esac
legacy_checkout "$action"
for name in dev tst prd; do child_checkout "$name" "$action"; done
if [[ "$action" == prepare ]]; then
  echo "Checkouts prepared. Configure the nested Passenger mounts, then run --check."
  exit 0
fi
if [[ "${1:-}" == --restart ]]; then
  "${KALLAH_PYTHON:-python3}" -B "$HOSTING_SCRIPT_DIR/verify_api.py" --before-restart
  mkdir -p -- "$PROJECT_ROOT/tmp"
  touch -- "$PROJECT_ROOT/tmp/restart.txt"
  echo "Gateway restart requested"
  for attempt in 1 2 3; do
    if "${KALLAH_PYTHON:-python3}" -B "$HOSTING_SCRIPT_DIR/verify_api.py"; then exit 0; fi
    sleep 2
  done
  fail "Public gateway verification failed after restart"
fi
"${KALLAH_PYTHON:-python3}" -B "$HOSTING_SCRIPT_DIR/verify_api.py"
