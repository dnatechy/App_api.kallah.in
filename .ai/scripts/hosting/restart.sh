#!/usr/bin/env bash
# Signal Passenger to restart the application (no server-wide restart).
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
cd "$PROJECT_ROOT"
mkdir -p tmp
touch tmp/restart.txt
echo "Passenger restart requested via $PROJECT_ROOT/tmp/restart.txt"
