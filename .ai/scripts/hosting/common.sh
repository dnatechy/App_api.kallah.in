#!/usr/bin/env bash
# Shared safety checks for the Linux / MilesWeb scripts.
set -euo pipefail
HOSTING_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "$HOSTING_SCRIPT_DIR/../../.." && pwd)"

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_publish_repo() {
  command -v git >/dev/null 2>&1 || fail "Git is not installed."
  cd "$PROJECT_ROOT"
  [[ -d .git ]] || fail "Not a Git checkout: $PROJECT_ROOT"
  local branch
  branch="$(git branch --show-current)"
  [[ "$branch" == "Publish" ]] || fail "Expected Publish branch; found '${branch:-detached HEAD}'."
}

guard_tracked_secrets() {
  local path file
  while IFS= read -r -d '' path; do
    file="${path##*/}"
    case "$file" in
      .env) fail "Sensitive file is tracked: $path. Untrack it before pushing." ;;
      .env.*)
        [[ "$file" == ".env.example" ]] || fail "Sensitive file is tracked: $path"
        ;;
      *.pem|*.key|*.p12|*.pfx|*.sql|*.sql.gz)
        fail "Possible secret/backup is tracked: $path"
        ;;
    esac
  done < <(git ls-files -z)
}
