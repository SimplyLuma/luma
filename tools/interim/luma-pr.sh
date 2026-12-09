#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# luma-pr.sh: pull requests on github.com/SimplyLuma/luma for agents (gh, signed in; no tokens).
#   luma-pr.sh open BRANCH "Title" [BODY_FILE]  pull request from BRANCH (already pushed to GitHub)
#   luma-pr.sh status N                         state, head, luma-build/checks status
#   luma-pr.sh check N                          exit 0 only when luma-build/checks passed on the head
#   luma-pr.sh merge N                          check, then run the merge job (.github/workflows/luma-merge-queue.yml)
#   luma-pr.sh adopt N                          fork pull request: show the diff summary, push its commits
#                                               unchanged to contrib/<author>/<branch> and open a pull
#                                               request from there that credits the author
# Checks run on every pull request from a branch of this repository; merges move main on
# luma-build (tools/interim/merge-branch.sh), never through GitHub's merge button.
set -euo pipefail
R=${LUMA_PR_REPO:-SimplyLuma/luma}
WF=luma-merge-queue.yml
cmd=${1:-}; shift || true
die() { echo "luma-pr: $*" >&2; exit 1; }
num() { [[ "${1:-}" =~ ^[0-9]+$ ]] || die "pull request number expected"; }
head_of() { gh pr view "$1" -R "$R" --json headRefOid -q .headRefOid; }
checks_state() { gh api "repos/$R/commits/$1/status" -q '[.statuses[]|select(.context=="luma-build/checks")][0].state // "none"'; }

case "$cmd" in
open)
  b=${1:?branch} t=${2:?title}; body=${3:-}
  gh api "repos/$R/branches/$b" -q .name > /dev/null 2>&1 || die "branch $b is not on GitHub: git push git@github.com:$R.git $b"
  args=(-R "$R" --base main --head "$b" --title "$t")
  if [ -n "$body" ]; then args+=(--body-file "$body"); else args+=(--body ""); fi
  gh pr create "${args[@]}" ;;
status)
  num "${1:-}"; n=$1
  gh pr view "$n" -R "$R" --json number,state,isDraft,headRefName,headRefOid,mergeable,title \
    -q '"#\(.number) \(.state)\(if .isDraft then " draft" else "" end) \(.headRefName) \(.headRefOid[0:12]) mergeable=\(.mergeable) - \(.title)"'
  echo "luma-build/checks: $(checks_state "$(head_of "$n")")" ;;
check)
  num "${1:-}"; n=$1; sha=$(head_of "$n"); s=$(checks_state "$sha")
  [ "$s" = success ] || die "#$n head ${sha:0:12}: luma-build/checks is $s"
  echo "#$n head ${sha:0:12}: checks passed" ;;
merge)
  num "${1:-}"; n=$1; "$0" check "$n"
  gh workflow run "$WF" -R "$R" -f pr="$n"
  sleep 3
  gh run list -R "$R" --workflow "$WF" --event workflow_dispatch --limit 1 --json url,status -q '.[0]|"\(.status) \(.url)"' ;;
adopt)
  num "${1:-}"; n=$1
  read -r author ref sha fork title < <(gh pr view "$n" -R "$R" --json author,headRefName,headRefOid,isCrossRepository,title \
    -q '"\(.author.login) \(.headRefName) \(.headRefOid) \(.isCrossRepository) \(.title)"')
  [ "$fork" = true ] || die "#$n is not from a fork"
  w=$(mktemp -d); trap 'rm -rf "$w"' EXIT
  git -C "$w" init -q --bare
  git -C "$w" fetch -q "git@github.com:$R.git" main "pull/$n/head:refs/pr"
  echo "== #$n by $author: $(git -C "$w" rev-list --count main..refs/pr) commits"
  git -C "$w" diff --stat main...refs/pr | tail -25
  if git -C "$w" diff --name-only main...refs/pr | grep -E '^(\.github/|tools/interim/|scripts/packages/run-in-rpm-builder\.sh|.*\.sh$)'; then
    echo "luma-pr: the change touches CI or build scripts (listed above): read those before adopting"
  fi
  [ "${LUMA_PR_ADOPT_YES:-}" = 1 ] || die "read the diff (gh pr diff $n -R $R), then rerun with LUMA_PR_ADOPT_YES=1"
  dest="contrib/$author/$ref"
  git -C "$w" push -q "git@github.com:$R.git" "refs/pr:refs/heads/$dest"
  printf 'Adopted from #%s by @%s; the commits are unchanged.\n\nChecks and the merge run from this branch, since a fork gets no luma-build job.\n' "$n" "$author" > "$w/body"
  url=$(gh pr create -R "$R" --base main --head "$dest" --title "$title" --body-file "$w/body")
  gh pr comment "$n" -R "$R" --body "Thanks! Checks and the merge continue in $url, from a branch of this repository with your commits unchanged."
  echo "$url" ;;
*) sed -n '2,13p' "$0"; exit 2 ;;
esac
