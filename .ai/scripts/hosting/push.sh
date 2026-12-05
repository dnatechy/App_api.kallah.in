#!/usr/bin/env bash
# Push only explicitly staged paths to the matching environment branch. Never force-push.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_environment_repo
message="${1:-Update KALLAH API from MilesWeb}"
guard_staged_secrets
printf "Staged changes (only these will be committed):\n"
git diff --cached --name-status
git status --short
confirm_environment_action push
if git diff --cached --quiet; then
  [[ -z "$(git status --porcelain)" ]] || fail "No staged changes; explicitly git add the intended paths."
  echo "No new staged changes; checking earlier unpushed commits."
else
  git commit -m "$message"
fi
git push origin "$DEPLOY_BRANCH"
echo "Pushed to origin/$DEPLOY_BRANCH."
