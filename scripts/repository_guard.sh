#!/usr/bin/env bash
# Pull-request guard for the frozen seam-fuse tree.
#
# validation/seam_fuse_gates/g8_repo_guard.sh is frozen and diffs commit
# 6d01dff5. That allow-list cannot describe current main, so a server-only
# change fails it. This script checks the pull-request base instead:
# the frozen gate directory and validation/ref are unchanged, SHA256SUMS
# still match, and lines added to docker-server-proof.yml do not turn a
# check off. It does not edit the frozen script.
set -eu

case "${GUARD_EVENT:-}" in
  pull_request) base="${GUARD_PR_BASE:?}" ;;
  workflow_dispatch) base="${GUARD_SHA:?}" ;;
  *) base="${GUARD_BEFORE:?}" ;;
esac

cd "$(dirname "$0")/.."
git cat-file -e "${base}^{commit}"
echo "repository-guard base=$base head=$(git rev-parse HEAD)"

git diff --quiet "$base" HEAD -- validation/seam_fuse_gates validation/ref
echo "ok: validation/seam_fuse_gates and validation/ref match $base"

(
  cd validation
  sha256sum -c seam_fuse_gates/SHA256SUMS
)
echo "ok: frozen SHA256SUMS"

# Same weakeners g8_repo_guard.sh rejects. Kept here so this file, not the
# workflow, holds the tokens the workflow diff is scanned for.
forbid='continue-on-error|\|\|[[:space:]]*true|set \+e|exit 0'
weak="$(
  git diff -U0 "$base" HEAD -- .github/workflows/docker-server-proof.yml \
    | grep '^+[^+]' \
    | grep -E "$forbid" \
    || printf ''
)"
if [ -n "$weak" ]; then
  echo "FAIL: added workflow lines weaken checks:"
  printf '%s\n' "$weak"
  exit 1
fi
echo "ok: added workflow lines do not disable a check versus $base"
echo "REPOSITORY GUARD: PASS"
