#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# GitLab (gitlab.com/simplyluma) is a read-only mirror of GitHub. Every run fetches each repo's
# branches and tags from GitHub and pushes them to GitLab. Fast-forward only: a push GitLab
# refuses (history rewritten on one side) is logged as MIRROR-REFUSED and never forced.
# Branches deleted on GitHub are listed as STALE, not deleted on GitLab.
# Private repos are listed in forge-mirror.private next to the installed script (same columns, not in
# this repository) and read through per-repo read-only deploy keys (Host github-<name> in
# /root/.ssh/config). State: /srv/ssd-build/forge-mirror/<name>.git
set -uo pipefail
M=/srv/ssd-build/forge-mirror; mkdir -p $M
PRIVATE=/srv/dev-storage/projects/luma-interim/forge-mirror.private
exec 9>/run/lock/luma-forge-mirror.lock; flock -n 9 || exit 0
log() { echo "$(date -u +%FT%TZ) $*"; }
# name  github-source  gitlab-path  [alternates]
while read -r name src dst alt; do
  [ -z "$name" ] || [ "${name:0:1}" = "#" ] && continue
  d=$M/$name.git
  [ -d $d ] || { git init -q --bare $d; [ -n "${alt:-}" ] && echo "$alt" > $d/objects/info/alternates; }
  cd $d
  git fetch -q --prune "$src" "+refs/heads/*:refs/heads/*" "+refs/tags/*:refs/tags/*" 2>/tmp/forge-mirror-$name.err \
    || { log "$name FETCH-FAILED $(tail -1 /tmp/forge-mirror-$name.err)"; continue; }
  out=$(git push --porcelain "git@gitlab.com:simplyluma/$dst.git" "refs/heads/*:refs/heads/*" "refs/tags/*:refs/tags/*" 2>&1)
  echo "$out" | grep -E "^!" | grep -v "\[up to date\]" | sed "s/^/$(date -u +%FT%TZ) $name MIRROR-REFUSED /"
  n=$(echo "$out" | grep -cE "^[ *+]	" || true); [ "$n" -gt 0 ] && log "$name pushed $n ref(s)"
  stale=$(git ls-remote --heads "git@gitlab.com:simplyluma/$dst.git" 2>/dev/null | awk '{print $2}' | while read r; do git rev-parse -q --verify "$r" >/dev/null || echo "${r#refs/heads/}"; done | grep -v "^github/fork/" | wc -l)
  [ "$stale" -gt 0 ] && log "$name STALE $stale GitLab branch(es) not on GitHub"
done < <(cat - "$PRIVATE" 2>/dev/null <<'LIST'
luma            https://github.com/SimplyLuma/luma.git          luma
linux           https://github.com/SimplyLuma/linux.git         linux   /srv/dev-storage/projects/luma-kernel/linux/.git/objects
write           https://github.com/SimplyLuma/Write.git         apps/write
focus           https://github.com/SimplyLuma/Focus.git         apps/focus
canvas          https://github.com/SimplyLuma/Canvas.git        apps/canvas
aura            https://github.com/nmcmil/Aura.git              apps/aura
try             https://github.com/SimplyLuma/try.git           tools/try
playground      https://github.com/SimplyLuma/Playground.git    tools/playground
LIST
)
exit 0   # FETCH-FAILED and MIRROR-REFUSED are reported in the log
