#!/usr/bin/env bash
# Server -> GitHub Publish. Never force-push.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
require_publish_repo
message="${1:-Update KALLAH API from MilesWeb}"
guard_tracked_secrets
git add -A
guard_tracked_secrets
printf 'Files staged for commit:\n'
git diff --cached --name-only
if git diff --cached --quiet; then
  echo "No new changes to commit; checking for earlier unpushed commits."
else
  echo "Review the paths above. Application source may still contain hardcoded secrets."
  git commit -m "$message"
fi
git push origin Publish
echo "Pushed to origin/Publish."
