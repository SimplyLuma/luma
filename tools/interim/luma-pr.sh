#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# luma-pr.sh: pull requests on github.com/SimplyLuma/luma for agents (gh signed in; no tokens).
#   luma-pr.sh open BRANCH "Title" [BODY_FILE]  pull request from BRANCH (already pushed to GitHub)
#   luma-pr.sh status N                         state, head and the luma-build checks result
#   luma-pr.sh check N                          exit 0 only when luma-build's checks passed on the head
#   luma-pr.sh merge N                          check, then merge on luma-build (main moves there and
#                                               is pushed to GitHub, which marks the pull request merged)
#   luma-pr.sh adopt N                          fork pull request: show what it changes, then (with
#                                               LUMA_PR_ADOPT_YES=1) push its commits unchanged to
#                                               contrib/<author>/<branch> and open a pull request from there
# No GitHub Actions: luma-build's luma-github-prs.timer runs merge-branch.sh --checks-only for
# open pull requests from branches of this repository (a fork's only after adoption) and keeps
# the result there. Merges run tools/interim/merge-branch.sh on luma-build, never GitHub's button.
# Each command makes at most one or two GitHub API calls; don't loop on status.
set -euo pipefail
R=${LUMA_PR_REPO:-SimplyLuma/luma}
B=${LUMA_BUILD_HOST:-luma-build}
JOB=/srv/dev-storage/projects/luma-interim/github-pr-job.sh
cmd=${1:-}; shift || true
die() { echo "luma-pr: $*" >&2; exit 1; }
num() { [[ "${1:-}" =~ ^[0-9]+$ ]] || die "pull request number expected"; }
view() {  # N -> "state cross-repo branch sha"
  gh pr view "$1" -R "$R" --json state,isCrossRepository,headRefName,headRefOid \
    -q '"\(.state) \(.isCrossRepository) \(.headRefName) \(.headRefOid)"'
}
result() { ssh "$B" "$JOB" result "$1" "$2" "$3"; }  # N BRANCH SHA -> pass|fail|running|none

case "$cmd" in
open)
  b=${1:?branch} t=${2:?title}; body=${3:-}
  git ls-remote --exit-code "https://github.com/$R.git" "refs/heads/$b" > /dev/null || die "push $b to git@github.com:$R.git first"
  args=(-R "$R" --base main --head "$b" --title "$t")
  if [ -n "$body" ]; then args+=(--body-file "$body"); else args+=(--body ""); fi
  gh pr create "${args[@]}" ;;
status|check|merge)
  num "${1:-}"; n=$1
  read -r state fork branch sha < <(view "$n")
  [ "$fork" = false ] || die "#$n is from a fork: adopt it first (luma-pr.sh adopt $n)"
  r=$(result "$n" "$branch" "$sha")
  if [ "$cmd" = status ]; then echo "#$n $state $branch ${sha:0:12} checks=$r"; exit 0; fi
  [ "$state" = OPEN ] || die "#$n is $state"
  [ "$r" = pass ] || die "#$n head ${sha:0:12}: checks $r"
  if [ "$cmd" = check ]; then echo "#$n head ${sha:0:12}: checks passed"; exit 0; fi
  ssh "$B" "$JOB" merge "$n" "$branch" "$sha" ;;
adopt)
  num "${1:-}"; n=$1
  read -r author ref fork title < <(gh pr view "$n" -R "$R" --json author,headRefName,isCrossRepository,title \
    -q '"\(.author.login) \(.headRefName) \(.isCrossRepository) \(.title)"')
  [ "$fork" = true ] || die "#$n is not from a fork"
  w=$(mktemp -d); trap 'rm -rf "$w"' EXIT
  git -C "$w" init -q --bare
  git -C "$w" fetch -q "https://github.com/$R.git" main "pull/$n/head:refs/pr"
  echo "== #$n by $author: $(git -C "$w" rev-list --count main..refs/pr) commits"
  git -C "$w" diff --stat main...refs/pr | tail -25
  if git -C "$w" diff --name-only main...refs/pr | grep -E '^(\.github/|ci/|tools/interim/)|\.sh$|run-in-rpm-builder'; then
    echo "luma-pr: the change touches CI or build scripts (listed above): read those before adopting"
  fi
  [ "${LUMA_PR_ADOPT_YES:-}" = 1 ] || die "read the diff (gh pr diff $n -R $R), then rerun with LUMA_PR_ADOPT_YES=1"
  dest="contrib/$author/$ref"
  git -C "$w" push -q "git@github.com:$R.git" "refs/pr:refs/heads/$dest"
  printf 'Adopted from #%s by @%s; the commits are unchanged.\n\nluma-build checks and merges this branch; a fork gets no build until a maintainer has read it.\n' "$n" "$author" > "$w/body"
  url=$(gh pr create -R "$R" --base main --head "$dest" --title "$title" --body-file "$w/body")
  gh pr comment "$n" -R "$R" --body "Thanks! Checks and the merge continue in $url, from a branch of this repository with your commits unchanged."
  echo "$url" ;;
*) sed -n '2,16p' "$0"; exit 2 ;;
esac
