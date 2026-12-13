#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Root entry point for GitHub pull requests of SimplyLuma/luma on luma-build (no GitHub Actions).
#   github-pr-job.sh checks PR BRANCH SHA   merge-branch.sh --checks-only (luma-github-prs.timer runs this)
#   github-pr-job.sh merge  PR BRANCH SHA   merge-branch.sh --arm-later: release, builds, moves main; the
#                                           post-receive hook pushes main to GitHub and the GitLab mirror
#   github-pr-job.sh result PR BRANCH SHA   pass|fail|pending|running|none for SHA (read-only)
set -euo pipefail
mode=${1:?} pr=${2:?} branch=${3:?} sha=${4:?}
case "$mode" in checks|merge|result) ;; *) echo "bad mode" >&2; exit 2 ;; esac
[[ "$pr" =~ ^[0-9]+$ ]] || { echo "bad pull request number" >&2; exit 2; }
[[ "$branch" =~ ^[A-Za-z0-9._/-]+$ && "$branch" != main && "$branch" != -* ]] || { echo "bad branch" >&2; exit 2; }
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "bad sha" >&2; exit 2; }
D=/srv/dev-storage/projects/luma-interim G=/srv/dev-storage/git/luma.git
if [ "$mode" = result ]; then
  prev=$(git -C $G rev-parse -q --verify "refs/interim/merge/$branch" || true)
  if [ -n "$prev" ] && git -C $G merge-base --is-ancestor "$sha" "$prev" && [ -f "$D/artifacts/$prev/ci.json" ]; then
    python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); s=r.get("status"); x=[j["name"] for j in r["jobs"] if j.get("result",{}).get("status")=="pending" and not j["name"].endswith("/aarch64")]; print("pass" if s=="pass" or (s=="pending" and not x) else s or "running")' "$D/artifacts/$prev/ci.json"
  elif [ -e "$D/github-prs/$pr-$sha" ]; then
    # A check refused before its first job (merge conflict, release rules) writes no ci.json; its log says so.
    log=$(grep -oE '/[^ ]+\.log' "$D/github-prs/$pr-$sha" | tail -1 || true)
    if [ -n "$log" ] && grep -qE '^[0-9T:-]+Z REFUSED: |^Failed to start transient scope unit: ' "$log" 2>/dev/null; then echo fail; else echo running; fi
  else echo none; fi
  exit 0
fi
if [ -e "$D/PAUSED" ]; then
  echo "REFUSED: luma-build is not taking new checks or merges right now ($(head -n1 "$D/PAUSED"))." >&2
  exit 75
fi
# The pull request head, even when github-sync.sh has not fetched it yet: fetch the one branch directly.
fetch_tip() {
  local got
  got=$(git -C $G rev-parse -q --verify "refs/heads/$branch" || true); [ "$got" = "$sha" ] && return 0
  git -C $G fetch -q https://github.com/SimplyLuma/luma.git "+refs/heads/$branch:refs/github/heads/$branch" || return 0
  got=$(git -C $G rev-parse -q --verify "refs/github/heads/$branch" || true); [ "$got" = "$sha" ] || return 0
  GIT_DIR=$G $G/hooks/strip-ai-check "$sha" || exit 1
  git -C $G update-ref "refs/heads/$branch" "$sha"
}
fetch_tip
tip=$(git -C $G rev-parse -q --verify "refs/heads/$branch" || true)
if [ "$tip" != "$sha" ]; then
  echo "branch $branch is ${tip:-missing} in the merge repo, not $sha. The pull request has a newer head (the next run checks it), or the branch is gone." >&2
  exit 1
fi
flags=(--pr "$pr"); [ "$mode" = checks ] && flags+=(--checks-only --detach) || flags+=(--arm-later)  # aarch64 jobs run on the Mac (ci-arm.sh)
LUMA_MERGE_VIA=github exec $D/tools/tools/interim/merge-branch.sh "${flags[@]}" "$branch"
