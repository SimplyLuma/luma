#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# ci-arm.sh COMMIT [JOB...]: run the aarch64 jobs that tools/interim/ci.py left pending
# for COMMIT, natively in the Mac's Lima VM (luma-fold-arm; never qemu on luma-build),
# and record them on luma-build. Run it on the Mac from a checkout with the `interim`
# remote. Each job: fresh checkout in the VM, the workflow's pinned aarch64 Fedora
# image, the same job script as on luma-build; artifacts stream to
# luma-build:/srv/dev-storage/projects/luma-interim/artifacts/COMMIT/ (no Mac disk).
# After a toolkit merge (its cohort pinned for x86_64 only) it also builds the cohort's aarch64
# half and has luma-build pin it on main (pin-arm-cohort.sh), then runs the jobs on that commit.
set -euo pipefail
VM=${LUMA_INTERIM_ARM_VM:-luma-fold-arm}
MIN_GIB=${LUMA_INTERIM_ARM_MIN_GIB:-6}
SSH=(ssh -i ~/.ssh/luma_lab_ed25519 -o IdentitiesOnly=yes luma-build)
ART=/srv/dev-storage/projects/luma-interim/artifacts
TOOLS=/srv/dev-storage/projects/luma-interim/tools/tools/interim
HERE=$(cd "$(dirname "$0")" && pwd)
commit=${1:?usage: ci-arm.sh COMMIT [JOB...]}; shift
commit=$("${SSH[@]}" "git -C /srv/dev-storage/git/luma.git rev-parse --verify '$commit^{commit}'")
say() { echo "$(date -u +%FT%TZ) $*"; }
vm() { limactl shell "$VM" -- "$@"; }

record=$("${SSH[@]}" "cat $ART/$commit/ci.json")
pending() { python3 -c 'import json,sys; r=json.loads(sys.stdin.read())
for j in r["jobs"]:
    if j["arch"]=="aarch64" and j.get("result",{}).get("status")=="pending": print(j["name"])'; }

# A toolkit merge pins its cohort's x86_64 record alone (--arm-later), so the commit's aarch64
# desktop builds cannot pass admission. Build the cohort's aarch64 half first, let luma-build pin
# it on main (pin-arm-cohort.sh: a commit of its own, CI, main moves, GitLab follows), and run
# these jobs on that pin commit instead; here they are recorded as skipped in its favour.
pinned=
if [ $# = 0 ] && [ "$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("kind") or "")' <<< "$record")" != toolkit ]; then
  read -r cohort arm < <("${SSH[@]}" "git -C /srv/dev-storage/git/luma.git show '$commit:config/os/desktop-toolkit-cohort.json'" 2>/dev/null \
    | python3 -c 'import json,sys; p=json.load(sys.stdin).get("interim") or {}; print(p.get("commit") or "-", "aarch64" in p.get("records", {}))' 2>/dev/null || echo "- True")
  if [ "$cohort" != - ] && [ "$arm" = False ]; then
    say "${commit:0:8} pins toolkit cohort ${cohort:0:8} without its aarch64 record"
    if "${SSH[@]}" "cat $ART/$cohort/ci.json" | pending | grep -q .; then
      "$0" "$cohort" || { say "REFUSED: the aarch64 build of toolkit cohort ${cohort:0:8} failed; its pin stays owed"; exit 1; }
    fi
    out=$("${SSH[@]}" "$TOOLS/pin-arm-cohort.sh $cohort" | tail -n1)
    say "pin-arm-cohort.sh: $out"
    case "$out" in PIN\ *) pinned=${out#PIN } ;; esac
  fi
fi

jobs=("$@")
if [ ${#jobs[@]} = 0 ]; then
  while read -r name; do [ -n "$name" ] && jobs+=("$name"); done < <(pending <<< "$record")
fi
if [ -n "$pinned" ] && [ ${#jobs[@]} -gt 0 ]; then
  names=$("${SSH[@]}" "cat $ART/$pinned/ci.json" | python3 -c 'import json,sys; print("\n".join(j["name"] for j in json.loads(sys.stdin.read())["jobs"]))') || names=
  rest=()
  for job in "${jobs[@]}"; do
    if grep -qxF "$job" <<< "$names"; then
      "${SSH[@]}" "python3 -I $TOOLS/ci.py record --commit $commit --job '$job' --status skip --reason 'runs on aarch64 cohort pin ${pinned:0:12}' --by 'ci-arm.sh ($VM)'; rc=\$?; [ \$rc = 2 ] || exit \$rc" | tail -n1
    else rest+=("$job"); fi
  done
  jobs=(${rest[@]+"${rest[@]}"})
fi
if [ ${#jobs[@]} = 0 ]; then
  say "no pending aarch64 jobs for ${commit:0:8}"
  [ -z "$pinned" ] || exec "$0" "$pinned"
  exit 0
fi
say "${#jobs[@]} aarch64 job(s) for ${commit:0:8}: ${jobs[*]}"

free=$(vm df -BG --output=avail / | tail -1 | tr -dc 0-9)
[ "$free" -ge "$MIN_GIB" ] || { say "REFUSED: $VM has ${free} GiB free, needs $MIN_GIB (free VM disk or set LUMA_INTERIM_ARM_MIN_GIB)"; exit 3; }

# One run at a time in the VM: the bare repo, tools, gh cache and check image under ~/interim are
# shared, so a run holds ~/interim/.lock (flock in the VM) from here until it exits. The holder is a
# shell in the VM reading a pipe that stays open while this script lives (bash 3.2 on macOS: no
# coproc) and that the EXIT trap closes at once; the lock ends with the holder's session. Nothing
# else gets the pipe, so a persisting ssh mux master cannot keep the lock. Nested runs ("$0" on the
# cohort pin) inherit the lock. Each run keeps work, out, ci.json and toolkit in its own
# ~/interim/runs/ID and removes only that.
holder= lockout=
cleanup() {
  [ -z "${run:-}" ] || vm bash -c "podman unshare rm -rf ~/$run" || true
  [ -z "$holder" ] || kill "$holder" 2>/dev/null || true
  [ -z "$lockout" ] || rm -f "$lockout"
}
trap cleanup EXIT
trap 'exit 143' TERM INT HUP
if [ -z "${LUMA_INTERIM_ARM_LOCKED:-}" ]; then
  lockout=$(mktemp -t ci-arm-lock)
  { while kill -0 $$ 2>/dev/null; do sleep 5; done; } | limactl shell "$VM" -- bash -c 'mkdir -p ~/interim && exec 9> ~/interim/.lock
    flock -n 9 || { echo WAIT; flock 9; }; echo LOCKED; exec cat > /dev/null' > "$lockout" 2>&1 &
  holder=$!
  waited=
  until grep -qx LOCKED "$lockout"; do
    kill -0 "$holder" 2>/dev/null || { say "REFUSED: could not lock ~/interim in $VM: $(tail -n2 "$lockout")"; exit 3; }
    if [ -z "$waited" ] && grep -qx WAIT "$lockout"; then say "waiting: another run holds ~/interim/.lock in $VM"; waited=1; fi
    sleep 1
  done
  [ -z "$waited" ] || say "lock taken"
  export LUMA_INTERIM_ARM_LOCKED=1
  # Leftovers of killed runs (and of the shared layout before per-run directories).
  vm bash -c 'podman unshare rm -rf ~/interim/runs ~/interim/work ~/interim/out ~/interim/ci.json ~/interim/toolkit'
fi
run=interim/runs/$(date -u +%Y%m%dT%H%M%SZ)-$$

# Source: push the commit into a bare repo in the VM (incremental after the first run).
git fetch -q interim "$commit"
vm bash -c "test -d ~/interim/luma.git || git init -q --bare ~/interim/luma.git; mkdir -p ~/interim/tools ~/interim/gh-cache ~/$run/work ~/$run/out ~/$run/toolkit"
GIT_SSH_COMMAND="ssh -F $HOME/.lima/$VM/ssh.config" git push -q -f "lima-$VM:interim/luma.git" "$commit:refs/heads/ci"
# Tools and the offline gh cache (the aarch64 toolkit archive, not the x86 one).
"${SSH[@]}" "tar -C $TOOLS -c ci.py gh sync-noop" | vm bash -c 'tar -C ~/interim/tools -x'
# Only what aarch64 jobs read: every snapshot except the x86_64 toolkit archives.
"${SSH[@]}" "cd /srv/dev-storage/projects/luma-interim/cache/gh/ && python3 -c 'import json,glob,os
skip=set()
for f in glob.glob(\"*_actions_artifacts_[0-9]*\"):
    if not f.endswith(\"_zip\") and json.load(open(f)).get(\"name\")==\"desktop-toolkit-x86_64\": skip.add(f+\"_zip\")
print(\"\\n\".join(sorted(set(os.listdir(\".\"))-skip)))' | tar -c -T -" | vm bash -c 'tar -C ~/interim/gh-cache -x'
printf '%s' "$record" | vm bash -c "cat > ~/$run/ci.json"
# An interim toolkit cohort the commit pins (config/os/desktop-toolkit-cohort.json "interim"): its
# aarch64 run directory, read-only in the jobs as on luma-build, for the admission to verify.
cohort=$("${SSH[@]}" "git -C /srv/dev-storage/git/luma.git show '$commit:config/os/desktop-toolkit-cohort.json'" 2>/dev/null \
  | python3 -c 'import json,sys; print((json.load(sys.stdin).get("interim") or {}).get("commit", ""))' 2>/dev/null || true)
# A toolkit run itself admits only the pinned providers (--providers-only), never an interim cohort,
# and its predecessor may lack an aarch64 half when several toolkit merges land before an ARM run.
kind=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("kind") or "")' <<< "$record")
if [ -n "$cohort" ] && [ "$kind" != toolkit ]; then
  "${SSH[@]}" "cd $ART/$cohort && tar -c ci.json toolkit-cohort-aarch64.json desktop-toolkit-aarch64" | vm bash -c "mkdir -p ~/$run/toolkit/$cohort && tar -C ~/$run/toolkit/$cohort -x"
  say "interim toolkit cohort ${cohort:0:8} (aarch64) copied to the VM"
fi

# The jobs' images (rootless podman in the VM): the workflow's pinned aarch64 Fedora for builds,
# localhost/luma-interim-ci:2 for checks, built natively from tools/interim/Containerfile.
images=()  # read first: limactl shell would swallow a loop's stdin
while read -r image; do [ -n "$image" ] && images+=("$image"); done < <(python3 -c 'import json,sys; r=json.loads(sys.argv[1]); want=set(sys.argv[2:])
print("\n".join(sorted({j["image"] for j in r["jobs"] if j["name"] in want})))' "$record" "${jobs[@]}")
for image in "${images[@]}"; do
  case "$image" in
    localhost/luma-interim-ci:*)
      # The Containerfile's base is the x86_64 builder; here it is the workflow's pinned aarch64 one,
      # so the checks run natively (an amd64 copy would run under qemu-user: rebuilt).
      [ "$(vm podman image inspect --format '{{.Architecture}}' "$image" 2>/dev/null)" = arm64 ] && continue
      base=$("${SSH[@]}" "git -C /srv/dev-storage/git/luma.git show '$commit:config/desktop/inputs.env'" | sed -n 's/^FEDORA_RPM_BUILD_CONTAINER_AARCH64=//p')
      [ -n "$base" ] || { say "REFUSED: no FEDORA_RPM_BUILD_CONTAINER_AARCH64 at ${commit:0:8}"; exit 3; }
      say "building $image in $VM on $base"
      "${SSH[@]}" "cat $TOOLS/Containerfile" | sed "s|^FROM .*|FROM $base|" \
        | vm bash -c 'rm -rf ~/interim/ci-image && mkdir -p ~/interim/ci-image && cat > ~/interim/ci-image/Containerfile'
      vm bash -c "podman build -q --platform linux/arm64 -t '$image' -f ~/interim/ci-image/Containerfile ~/interim/ci-image > /dev/null" ;;
    localhost/*) vm podman image exists "$image" || { say "REFUSED: no recipe for $image in $VM"; exit 3; } ;;
    *) vm podman image exists "$image" || vm podman pull -q "$image" > /dev/null ;;
  esac
done
rc=0
for job in "${jobs[@]}"; do
  free=$(vm df -BG --output=avail / | tail -1 | tr -dc 0-9)
  [ "$free" -ge "$MIN_GIB" ] || { say "STOPPED: $VM down to ${free} GiB free before $job"; rc=3; break; }
  say "$job ..."
  vm bash -c "podman unshare rm -rf ~/$run/out/* && cd ~ && LUMA_INTERIM_WORK=~/$run/work LUMA_INTERIM_GH_CACHE=~/interim/gh-cache LUMA_INTERIM_ARTIFACTS=~/$run/toolkit \
    python3 -I ~/interim/tools/ci.py exec-job --record ~/$run/ci.json --job '$job' \
    --origin ~/interim/luma.git --work ~/$run/work --out ~/$run/out" || rc=1
  vm bash -c "tar -C ~/$run/out -c ." |"${SSH[@]}" "mkdir -p $ART/$commit/.arm-in && tar -C $ART/$commit/.arm-in -x"
  joblog=$(printf '%s' "$job" | tr -c 'A-Za-z0-9_.-' '_').log
  # A job whose script never started (podman or VM trouble) stays pending instead of failing CI.
  "${SSH[@]}" "cd $ART/$commit && mv .arm-in/result.json .arm-result.json && cp -a .arm-in/. . && rm -rf .arm-in && \
    if grep -q '^::step' logs/$joblog; then \
      python3 -I $TOOLS/ci.py record --commit $commit --job '$job' --result .arm-result.json --by 'ci-arm.sh ($VM)' | tail -1; \
    else echo 'INFRA: job script never started; left pending'; tail -3 logs/$joblog; fi; rm -f .arm-result.json"
  vm bash -c "podman unshare rm -rf ~/$run/out/* ~/$run/work/*"
  say "$job done"
done
vm podman image prune -f > /dev/null 2>&1 || true
if [ -n "$pinned" ]; then "$0" "$pinned" || rc=1; fi
exit $rc
