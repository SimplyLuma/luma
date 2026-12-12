#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# GitHub (github.com/SimplyLuma/luma) is the source of truth. Pull its branches into the
# interim repo so merge-branch.sh can merge them. main is never taken from GitHub (it moves
# only through merge-branch.sh, whose post-receive hook pushes it to GitHub and the GitLab
# mirror). Branch tips that fail strip-ai-check are skipped.
set -uo pipefail
R=/srv/dev-storage/git/luma.git
exec 9>/run/lock/luma-github-sync.lock; flock -n 9 || exit 0
cd $R
git fetch -q --prune https://github.com/SimplyLuma/luma.git "+refs/heads/*:refs/github/heads/*" || exit 1
git for-each-ref --format="%(refname) %(objectname)" refs/github/heads | while read ref sha; do
  b=${ref#refs/github/heads/}; [ "$b" = main ] && continue
  cur=$(git rev-parse -q --verify "refs/heads/$b" || true); [ "$cur" = "$sha" ] && continue
  if hooks/strip-ai-check "$sha" >/dev/null 2>&1; then git update-ref "refs/heads/$b" "$sha"; echo "synced $b ${sha:0:8}"
  else echo "skipped $b ${sha:0:8}: strip-ai-check"; fi
done
