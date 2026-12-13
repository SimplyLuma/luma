#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# luma-github-prs.timer (every 5 min): checks for open pull requests of SimplyLuma/luma, run here.
# One unauthenticated GitHub API read per run (the open pull request list); branches come over git.
# Only pull requests from branches of SimplyLuma/luma are built: a fork's commits are built after a
# maintainer adopts them into contrib/<user>/<branch> (luma-pr.sh adopt). Each head is checked once
# (state: github-prs/<PR>-<SHA>); at most 2 new checks start per run. No GitHub writes: the result
# is read with luma-pr.sh status|check (github-pr-job.sh result).
set -uo pipefail
D=/srv/dev-storage/projects/luma-interim S=$D/github-prs
mkdir -p $S
exec 9>/run/lock/luma-github-prs.lock; flock -n 9 || exit 0
[ -e "$D/PAUSED" ] && exit 0
$D/github-sync.sh > /dev/null || exit 1
curl -fsS --max-time 30 -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/SimplyLuma/luma/pulls?state=open&base=main&per_page=100" > $S/.open.json || exit 1
python3 -c '
import json, sys
for p in json.load(open(sys.argv[1])):
    if p["draft"] or not p["head"]["repo"] or p["head"]["repo"]["full_name"] != "SimplyLuma/luma":
        continue
    print(p["number"], p["head"]["ref"], p["head"]["sha"])' $S/.open.json | {
  started=0
  while read -r pr branch sha; do
    [ -e "$S/$pr-$sha" ] && continue
    # contrib/* is outside code: a maintainer reads that head first, then: touch github-prs/reviewed-<PR>-<SHA>
    [[ "$branch" == contrib/* && ! -e "$S/reviewed-$pr-$sha" ]] && continue
    [ $started -ge 2 ] && break
    # One check per branch at a time (merge-branch.sh's lock): a newer head waits for the next run instead of being refused.
    flock -n "$D/locks/branch-${branch//\//_}.lock" true || { echo "waiting #$pr $branch ${sha:0:8}: an older head is being checked"; continue; }
    if out=$($D/github-pr-job.sh checks "$pr" "$branch" "$sha" 2>&1 9>&-); then  # a detached check must not keep the lock
      echo "$(date -u +%FT%TZ) #$pr $branch ${sha:0:8} $out" > "$S/$pr-$sha"; started=$((started+1))
      echo "checks #$pr $branch ${sha:0:8}: $out"
    else echo "not started #$pr $branch ${sha:0:8}: $(echo "$out" | tail -1)"; fi
  done; }
