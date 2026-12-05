#!/usr/bin/env bash
# GitHub environment branch -> matching server checkout. Fast-forward only; never discard local work.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_environment_repo
if [[ -n "$(git status --porcelain)" ]]; then
  fail "Working tree has local changes. Commit/push or review them before pulling."
fi
confirm_environment_action pull
git pull --ff-only origin "$DEPLOY_BRANCH"
echo "Hosting files are up to date. Run restart.sh after code updates."
