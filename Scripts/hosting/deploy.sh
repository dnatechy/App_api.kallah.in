#!/usr/bin/env bash
# Compatibility entry for the existing two-line hosting command.
set -euo pipefail
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
exec bash "$PROJECT_ROOT/.ai/scripts/hosting/deploy.sh" "$@"
