#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# merge-branch.sh [--pr N] [--arm-later] [--checks-only] [--full] [--detach] [--resume MERGE] BRANCH
#
# Interim merge on luma-build while GitHub is unavailable. Merges BRANCH of the
# interim repo (/srv/dev-storage/git/luma.git) into its main with a merge commit
# (never a squash, so toolkit pins stay ancestors) and the rules GitHub enforced:
#   1. release bumps: scripts/os/source-release-bump.py check --base main --head MERGE
#   2. tests/smoke/package-release-contract.sh (pins, specs, fragments, and
#      scripts/os/lib/release_notes.py validate)
#   3. toolkit admission: when the change touches scripts/os/admit-desktop-toolkit.py
#      or the toolkit cohort's inputs, the cohort must still admit on both CPUs
#   4. tools/interim/ci.py on the merge commit: Source checks plus the package
#      builds the change selects. x86_64 runs here; aarch64 jobs run in the Mac's
#      ARM VM (ci-arm.sh MERGE). Without --arm-later every aarch64 job must have
#      passed before main moves; with it the merge lands and the ARM jobs stay
#      listed as owed in merged.tsv until ci-arm.sh records them.
# Refuses on any failure, on conflicts, and on branches in deny-branches.
# The merge commit waits at refs/interim/merge/BRANCH until main is moved.
set -euo pipefail
unset XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=${LUMA_INTERIM_REPO:-/srv/dev-storage/git/luma.git}
ROOT=/srv/dev-storage/projects/luma-interim
WORK=${LUMA_INTERIM_WORK:-/srv/ssd-build/interim-ci}
ART=${LUMA_INTERIM_ARTIFACTS:-$ROOT/artifacts}
NAME="Nick McMillen" EMAIL=153555205+nmcmil@users.noreply.github.com  # the identity agents commit with
pr= arm_later=0 checks_only=0 detach=0 resume= full=0
args=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    --pr) pr=$2; shift 2 ;;
    --arm-later) arm_later=1; shift ;;
    --checks-only) checks_only=1; shift ;;
    --full) full=1; shift ;;          # GitHub's complete build selection (see ci.py)
    --detach) detach=1; shift ;;
    --resume) resume=$2; shift 2 ;;   # reuse an already built merge commit (after ci-arm.sh)
    -*) echo "unknown option $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
branch=${1:?usage: merge-branch.sh [--pr N] [--arm-later] [--checks-only] [--detach] BRANCH}
say() { echo "$(date -u +%FT%TZ) $*"; }
die() { say "REFUSED: $*"; exit 1; }
[ -d "$REPO" ] && mountpoint -q /srv/dev-storage || die "run on luma-build (no $REPO)"
grep -qxF "$branch" "$HERE/deny-branches" 2>/dev/null && die "$branch is on tools/interim/deny-branches"
[ -e "$ROOT/FROZEN" ] && die "interim merges are frozen ($ROOT/FROZEN: GitHub re-sync)"

if [ $detach = 1 ]; then
  log=$ROOT/logs/merge-$(printf '%s' "$branch" | tr '/' '_')-$(date -u +%Y%m%dT%H%M%SZ).log
  rest=(); for a in "${args[@]}"; do [ "$a" = --detach ] || rest+=("$a"); done
  (systemd-run --scope --quiet --unit="luma-interim-merge-$(date +%s)" \
     setsid nohup "$0" "${rest[@]}" > "$log" 2>&1 < /dev/null &) > /dev/null 2>&1
  echo "$log"; exit 0
fi

exec 8> "$ROOT/locks/merge.lock"
flock -n 8 || die "another merge-branch.sh is running"
umask 022
W=$WORK/merge-$$; rm -rf "$W"; mkdir -p "$W"; trap 'rm -rf "$W"' EXIT
git clone -q --no-checkout "$REPO" "$W/src"; cd "$W/src"
git -c advice.detachedHead=false checkout -q -B main origin/main
main=$(git rev-parse HEAD)
head=$(git rev-parse --verify -q "origin/$branch^{commit}") || die "no branch $branch in $REPO (push it: git push interim $branch)"
say "main ${main:0:8}, $branch ${head:0:8}"
git merge-base --is-ancestor "$head" "$main" && die "$branch (${head:0:8}) is already in main"

if [ -n "$resume" ]; then
  git fetch -q origin "refs/interim/merge/$branch"
  merge=$(git rev-parse FETCH_HEAD)
  [ "${merge:0:${#resume}}" = "$resume" ] || die "refs/interim/merge/$branch is ${merge:0:8}, not $resume"
  [ "$(git rev-parse "$merge^1")" = "$main" ] && [ "$(git rev-parse "$merge^2")" = "$head" ] \
    || die "main or $branch moved since ${merge:0:8} was built; merge again"
  git checkout -q --detach "$merge"
else
  title="Merge branch '$branch'"; [ -n "$pr" ] && title="Merge pull request #$pr from SimplyLuma/$branch"
  export GIT_AUTHOR_NAME="$NAME" GIT_COMMITTER_NAME="$NAME" GIT_AUTHOR_EMAIL="$EMAIL" GIT_COMMITTER_EMAIL="$EMAIL"
  git merge -q --no-ff --no-edit -m "$title" -m "Interim merge on luma-build while GitHub is unavailable (branch head ${head:0:12})." "$head" \
    || { git merge --abort || true; die "merge conflict with main ${main:0:8}: rebase $branch onto interim main"; }
  merge=$(git rev-parse HEAD)
fi
say "merge commit ${merge:0:8} ($(git diff --name-only "$main" "$merge" | wc -l) files)"

# Rules 1-3, in the same pinned Fedora image the Source checks use.
changed=$(git diff --name-only "$main" "$merge")
toolkit=0
grep -qE '^(scripts/os/admit-desktop-toolkit.py|config/os/desktop-toolkit-provider-driver-equivalence.json|scripts/os/build-desktop-toolkit.sh|scripts/packages/build-(gtk4|libadwaita|luma-developer-platform|figtree-fonts).sh|patches/(gtk4|libadwaita)/|src/luma-platform/|packaging/rpm/(luma-developer-platform|google-figtree-fonts).spec)' <<< "$changed" && toolkit=1
grep -qE '^(GTK4|LIBADWAITA|FIGTREE|LUMA_DEVELOPER_PLATFORM)_' <(git diff "$main" "$merge" -- config/desktop/inputs.env | sed -n 's/^[-+]//p') && toolkit=1
podman image exists localhost/luma-interim-ci:2 || nice -n 10 ionice -c3 podman build -q -t localhost/luma-interim-ci:2 -f "$HERE/Containerfile" "$HERE"
rules() {
  podman run --rm --security-opt label=disable --pull=never -v "$W:$W" -w "$W/src" \
    -v "$HERE/gh:/opt/interim-gh/gh:ro" -v "$HERE/sync-noop:/opt/interim-gh/sync:ro" -v "$ROOT/cache/gh:/opt/interim-gh/cache:ro" \
    -e LUMA_INTERIM_GH_CACHE=/opt/interim-gh/cache -e PATH=/opt/interim-gh:/usr/bin:/bin -e TOOLKIT=$toolkit \
    -e BASE="$main" -e HEAD_REV="$merge" localhost/luma-interim-ci:2 bash -c '
      set -uo pipefail; git config --global --add safe.directory "*"; fail=0
      step() { echo "== $1"; shift; if "$@"; then echo "PASS rule"; else echo "FAIL rule"; fail=1; fi; }
      step "release bumps (source-release-bump.py)" python3 -B scripts/os/source-release-bump.py check --base "$BASE" --head "$HEAD_REV"
      step "package release contract + release notes validate" bash tests/smoke/package-release-contract.sh
      step "release notes validate" python3 scripts/os/lib/release_notes.py validate --repo .
      if [ "$TOOLKIT" = 1 ]; then
        for arch in x86_64 aarch64; do
          step "toolkit admission ($arch)" python3 scripts/os/admit-desktop-toolkit.py --architecture $arch --output /tmp/toolkit-$arch
        done
      fi
      exit $fail'
}
rules 2>&1 | tee "$W/rules.log" | grep -E '^(==|PASS|FAIL)' || true
grep -q '^FAIL' "$W/rules.log" && { tail -40 "$W/rules.log"; die "merge rules failed (see above)"; }
say "merge rules pass (toolkit admission: $([ $toolkit = 1 ] && echo checked || echo 'not touched'))"

# Rule 4: CI on the merge commit. Publish it first so ci.py and ci-arm.sh can fetch it.
LUMA_INTERIM_MERGE= git push -q origin "$merge:refs/interim/merge/$branch" -f
ciargs=(--commit "$merge" --base "$main"); [ $checks_only = 1 ] && ciargs+=(--only-checks); [ $full = 1 ] && ciargs+=(--full)
if [ -n "$resume" ] && [ -f "$ART/$merge/ci.json" ]; then
  say "reusing CI record $ART/$merge/ci.json"
  python3 -I "$HERE/ci.py" show --commit "$merge" || true
else
  python3 -I "$HERE/ci.py" run "${ciargs[@]}" || true
fi
status=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("status","?"))' "$ART/$merge/ci.json")
owed=$(python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(",".join(j["name"] for j in r["jobs"] if j.get("result",{}).get("status")=="pending"))' "$ART/$merge/ci.json")
x86_owed=$(tr ',' '\n' <<< "$owed" | grep -v '/aarch64$' | grep -c . || true)
case "$status" in
  pass) ;;
  pending)
    [ $checks_only = 1 ] && { say "CHECKS-ONLY: ${merge:0:8} source checks pass, builds not run; main not moved"; exit 0; }
    [ "$x86_owed" = 0 ] || die "CI pending on luma-build jobs: $owed"
    [ $arm_later = 1 ] || die "aarch64 jobs owed ($owed). Run tools/interim/ci-arm.sh ${merge:0:12} on the Mac, then merge-branch.sh --resume ${merge:0:12} $branch; or pass --arm-later" ;;
  *) die "CI $status for ${merge:0:8} (record: $ART/$merge/ci.json)" ;;
esac
[ $checks_only = 1 ] && { say "CHECKS-ONLY: ${merge:0:8} passed; main not moved"; exit 0; }

# Move main (the repo's hook accepts only this path, and only fast-forward).
LUMA_INTERIM_MERGE=1 git push -q origin "$merge:refs/heads/main" || die "main moved meanwhile; run again"
printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$merge" "$branch" "$head" "${pr:--}" "${owed:-none}" >> "$ROOT/merged.tsv"
# Keep the server tools checkout on main.
[ -d "$ROOT/tools/.git" ] && git -C "$ROOT/tools" pull -q --ff-only origin main || true
say "MERGED $branch as ${merge:0:8} on interim main${owed:+ (ARM owed: $owed)}"
