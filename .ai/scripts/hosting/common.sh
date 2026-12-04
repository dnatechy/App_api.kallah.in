#!/usr/bin/env bash
# Shared safety checks for the Linux / MilesWeb scripts.
set -euo pipefail
HOSTING_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "$HOSTING_SCRIPT_DIR/../../.." && pwd)"

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

require_environment_repo() {
  command -v git >/dev/null 2>&1 || fail "Git is not installed."
  cd "$PROJECT_ROOT"
  [[ -d .git ]] || fail "Not an independent Git checkout: $PROJECT_ROOT"
  local base actual_branch
  base="$(cd -- "$HOME/api.kallah.in" && pwd -P)" || fail "Hosting root not found."
  case "$(pwd -P)" in
    "$base/dev") DEPLOY_ENV=DEV; DEPLOY_BRANCH=Dev_v01 ;;
    "$base/tst") DEPLOY_ENV=TST; DEPLOY_BRANCH=Test_v01 ;;
    "$base/prd") DEPLOY_ENV=PRD; DEPLOY_BRANCH=Publish ;;
    *) fail "Unapproved checkout location. Legacy production root is intentionally excluded." ;;
  esac
  actual_branch="$(git branch --show-current)"
  [[ "$actual_branch" == "$DEPLOY_BRANCH" ]] || fail "Expected $DEPLOY_BRANCH; found $actual_branch."
}

confirm_environment_action() {
  [[ "$DEPLOY_ENV" == DEV ]] && return 0
  local answer
  printf "\n%s %s (%s) in %s\n" "$DEPLOY_ENV" "$1" "$DEPLOY_BRANCH" "$PROJECT_ROOT"
  [[ -t 0 ]] || fail "Interactive owner confirmation required."
  read -r -p "Proceed? [yes/NO]: " answer || fail "Confirmation not received."
  [[ "$answer" == yes ]] || fail "Cancelled; no action performed by this command."
}

guard_environment_install() {
  [[ "$DEPLOY_ENV" == PRD ]] || fail "DEV/TST dependency installation blocked until isolated Python runtime is verified. Use --skip-install only after runtime readiness."
}

guard_staged_secrets() {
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
  done < <(git diff --cached --name-only --diff-filter=ACMR -z)
}
