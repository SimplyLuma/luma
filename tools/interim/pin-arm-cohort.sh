#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# pin-arm-cohort.sh COHORT: once ci-arm.sh has built the aarch64 half of interim toolkit cohort
# COHORT, add its aarch64 record to the pin on main (config/os/desktop-toolkit-cohort.json).
# Toolkit merges pin the x86_64 record alone (--arm-later); until this lands, every aarch64
# desktop build fails admission. Runs on luma-build (ci-arm.sh calls it over SSH): holds the main
# lock, commits the pin as the interim release identity, runs CI on it (only aarch64 builds and the
# checks: ci.py selects nothing else for a records-only change), moves main, and the repo hook
# pushes it to GitLab. Prints, last: "PIN <commit>" (new or already on main) or "NONE <reason>".
set -euo pipefail
cohort=${1:?usage: pin-arm-cohort.sh COHORT}
ROOT=${LUMA_INTERIM_ROOT:-/srv/dev-storage/projects/luma-interim}
REPO=${LUMA_INTERIM_REPO:-/srv/dev-storage/git/luma.git}
ART=${LUMA_INTERIM_ARTIFACTS:-$ROOT/artifacts}
WORK=${LUMA_INTERIM_WORK:-/srv/ssd-build/interim-ci}
HERE=$(cd "$(dirname "$0")" && pwd)
CFG=config/os/desktop-toolkit-cohort.json
say() { echo "$(date -u +%FT%TZ) $*" >&2; }
cohort=$(git -C "$REPO" rev-parse --verify "$cohort^{commit}")
c12=${cohort:0:12}

exec 8> "$ROOT/locks/merge.lock"
flock -w 7200 8 || { echo "NONE main lock busy for 2 h"; exit 1; }
[ -e "$ROOT/FROZEN" ] && { echo "NONE interim merges are frozen"; exit 1; }
main=$(git -C "$REPO" rev-parse refs/heads/main)

# Where main stands: the main commit (first parent: CI records are per main commit) that pinned this
# cohort's aarch64 record, or why there is none.
state=$(python3 -I - "$REPO" "$main" "$cohort" "$CFG" <<'PY'
import json, subprocess, sys
repo, main, cohort, cfg = sys.argv[1:]
def pin(commit):
    done = subprocess.run(['git', '-C', repo, 'show', f'{commit}:{cfg}'], text=True, capture_output=True)
    return (json.loads(done.stdout).get('interim') or {}) if done.returncode == 0 else {}
now = pin(main)
if now.get('commit') != cohort:
    print(f'NONE main pins cohort {(now.get("commit") or "none")[:12]}, not {cohort[:12]}')
elif 'aarch64' not in now.get('records', {}):
    print('OWED')
else:
    found = main
    for commit in subprocess.run(['git', '-C', repo, 'rev-list', '--first-parent', main], text=True, capture_output=True, check=True).stdout.split():
        p = pin(commit)
        if p.get('commit') != cohort or 'aarch64' not in p.get('records', {}):
            break
        found = commit
    print(f'PIN {found}')
PY
)
[ "$state" = OWED ] || { echo "$state"; exit 0; }

python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); j=[j for j in r["jobs"] if j["arch"]=="aarch64"]
sys.exit(0 if r.get("kind")=="toolkit" and j and all(x.get("result",{}).get("status")=="pass" and x["result"].get("cohort_record_sha256") for x in j) else 1)' \
  "$ART/$cohort/ci.json" || { echo "NONE the aarch64 build of cohort $c12 has not passed (tools/interim/ci-arm.sh $c12)"; exit 1; }

mkdir -p "$WORK"; W=$(mktemp -d "$WORK/arm-pin-XXXXXX"); trap 'rm -rf "$W"' EXIT
git clone -q --no-checkout "$REPO" "$W/src"; cd "$W/src"
git -c advice.detachedHead=false checkout -q --detach "$main"
python3 -I "$HERE/ci.py" cohort-pin --commit "$cohort" --write "$CFG" >&2
GIT_AUTHOR_NAME="Luma interim release" GIT_AUTHOR_EMAIL=interim-release@luma-build.invalid \
GIT_COMMITTER_NAME="Luma interim release" GIT_COMMITTER_EMAIL=interim-release@luma-build.invalid \
  git commit -q -a -m "ci: pin the interim aarch64 toolkit cohort ($c12)" \
    -m "The aarch64 half of the cohort passed on the ARM VM (ci-arm.sh); toolkit merges pin x86_64 alone."
pin=$(git rev-parse HEAD)
LUMA_INTERIM_MERGE= git push -q -f origin "$pin:refs/interim/arm-pin/$c12"
say "pin commit ${pin:0:8} on main ${main:0:8}; CI (checks, aarch64 builds owed)"
python3 -I "$HERE/ci.py" run --commit "$pin" --base "$main" > "$W/ci.log" 2>&1 || true
python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1]))
bad=[j["name"] for j in r["jobs"] if j.get("result",{}).get("status") not in ("pass","skip") and not (j["arch"]=="aarch64" and j["result"].get("status")=="pending")]
sys.exit(1 if bad or r.get("reason") else 0)' "$ART/$pin/ci.json" \
  || { tail -25 "$W/ci.log" >&2; echo "NONE CI failed on pin commit ${pin:0:8} (record: $ART/$pin/ci.json)"; exit 1; }
LUMA_INTERIM_MERGE=1 git push -q origin "$pin:refs/heads/main" || { echo "NONE main push refused"; exit 1; }
owed=$(python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); print(",".join(j["name"] for j in r["jobs"] if j.get("result",{}).get("status")=="pending") or "none")' "$ART/$pin/ci.json")
printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$pin" "ci/arm-pin-$c12" "$pin" - "$owed" >> "$ROOT/merged.tsv"
[ -d "$ROOT/tools/.git" ] && git -C "$ROOT/tools" pull -q --ff-only origin main || true
say "main moved to ${pin:0:8} (aarch64 cohort $c12 pinned; ARM owed: $owed)"
echo "PIN $pin"
