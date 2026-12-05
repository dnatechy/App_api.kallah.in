#!/usr/bin/env bash
set -euo pipefail
HOSTING_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PROJECT_ROOT="$(cd -- "$HOSTING_SCRIPT_DIR/../../.." && pwd -P)"
LEGACY_ROOT="$(dirname -- "$PROJECT_ROOT")/kallah-api-legacy"
LEGACY_SHA=a09799b8fe816b0b78300be5e778986fea91538d
fail() { printf '%s\n' "$*" >&2; exit 1; }

require_gateway() {
  [[ "$PROJECT_ROOT" == "$HOME/api.kallah.in" ]] || fail "Unexpected gateway checkout path"
  [[ "$(git -C "$PROJECT_ROOT" branch --show-current)" == Hosting_v01 ]] || fail "Expected Hosting_v01"
  [[ -f "$PROJECT_ROOT/.env" ]] || fail "Private root .env is missing"
}

child_checkout() {
  local name="$1" action="$2" branch dest configured
  branch="$(git -C "$PROJECT_ROOT" config -f .gitmodules "submodule.$name.branch")"
  dest="$PROJECT_ROOT/$name"
  if [[ ! -e "$dest/.git" && "$action" == prepare ]]; then
    # Git creates empty gitlink directories on checkout. Clone only into empty paths.
    [[ ! -L "$dest" ]] || fail "Unexpected symlink at $dest"
    git clone --single-branch --branch "$branch" -- "$(git -C "$PROJECT_ROOT" remote get-url origin)" "$dest"
  fi
  [[ ! -L "$dest" && -e "$dest/.git" ]] || fail "Missing child checkout: $dest"
  [[ "$(git -C "$dest" rev-parse --show-toplevel)" == "$dest" ]] || fail "Wrong checkout at $dest"
  [[ "$(git -C "$dest" branch --show-current)" == "$branch" ]] || fail "Expected $name on $branch"
  configured="$(git -C "$dest" remote get-url origin)"
  [[ "$configured" == "$(git -C "$PROJECT_ROOT" remote get-url origin)" ]] || fail "Child origin mismatch at $dest"
}

legacy_checkout() {
  local action="$1"
  if [[ ! -e "$LEGACY_ROOT" && "$action" == prepare ]]; then
    git clone --no-checkout --no-hardlinks -- "$PROJECT_ROOT" "$LEGACY_ROOT"
    git -C "$LEGACY_ROOT" switch --detach "$LEGACY_SHA"
  fi
  [[ ! -L "$LEGACY_ROOT" && -d "$LEGACY_ROOT/.git" ]] || fail "Missing legacy checkout"
  [[ "$(git -C "$LEGACY_ROOT" rev-parse HEAD)" == "$LEGACY_SHA" ]] || fail "Unexpected legacy revision"
  git -C "$LEGACY_ROOT" diff --quiet HEAD -- || fail "Legacy tracked files differ from the approved baseline"
  if [[ ! -e "$LEGACY_ROOT/.env" && ! -L "$LEGACY_ROOT/.env" && "$action" == prepare ]]; then
    ln -s -- "$PROJECT_ROOT/.env" "$LEGACY_ROOT/.env"
  fi
  [[ "$LEGACY_ROOT/.env" -ef "$PROJECT_ROOT/.env" ]] || fail "Legacy checkout must use the same existing private .env"
}
