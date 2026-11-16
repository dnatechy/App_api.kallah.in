#!/usr/bin/env bash
# GitHub Publish -> Server. Fast-forward only; never discard local work.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_publish_repo
if [[ -n "$(git status --porcelain)" ]]; then
  fail "Working tree has local changes. Commit/push or review them before pulling."
fi
git pull --ff-only origin Publish
echo "Hosting files are up to date. Run restart.sh after code updates."
