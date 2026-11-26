#!/bin/bash
# lumaui-conform, VM route: measure a pixel-mode scenario (a "vm" section, no "gtk") against
# the app running in a Luma test VM at scale 2.
#   tools/lumaui-conform/vm-capture.sh <app> [--variants "dark light dark-phone light-phone"] [--keep-vm]
# 1. The reference per variant: run.sh <app> --theme T [--phone] --spec-only (the usual route).
# 2. Stage scenario, fixtures ("vm.fixtures", plus each state's "derive") and references on the VM
#    host, then harness/vm_capture.py there: boot (or reuse) the VM, each state shot at scale 2,
#    cropped to its reference (see that file for the "vm" section and the VM settings).
# 3. run.sh <app> --theme T [--phone] --pixel <crops>, one variant at a time.
# Phone variants run only when the scenario has phone states. Output (references, shots, crops,
# reports, vm.log) under $LUMAUI_CONFORM_OUT/<app>/vm-<stamp>/. Exits 0 when every variant
# PASSes, 1 on any FAIL, 2+ when something could not run.
# LUMAUI_CONFORM_VM_HOST (ssh host, default luma-build) and LUMAUI_CONFORM_VM_RIG (the rig
# directory there, default /srv/ssd-build/app-model-appdir); LUMAUI_CONFORM_VM_RPMS (a directory
# of RPMs on the host, put over the guest's /usr; default: the newest Settings, Shell, Mutter,
# developer platform, shell state and installer builds in the nightly pool).
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
[ $# -ge 1 ] || { sed -n '2,16p' "$0" >&2; exit 2; }
app=$1; shift
variants="dark light dark-phone light-phone" keep=
while [ $# -gt 0 ]; do
  case "$1" in
    --variants) variants=$2; shift ;;
    --keep-vm) keep=--keep ;;
    *) echo "vm-capture: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
scenario=$here/scenarios/$app.json
[ -f "$scenario" ] || { echo "vm-capture: no scenario $scenario" >&2; exit 2; }
python3 -c 'import json, sys; sys.exit(0 if "vm" in json.load(open(sys.argv[1])) else 1)' "$scenario" ||
  { echo "vm-capture: $app has no vm section" >&2; exit 2; }
if ! python3 -c 'import json, sys; s = json.load(open(sys.argv[1])); sys.exit(0 if s.get("phone_states") or s["spec"].get("phone_url") else 1)' "$scenario"; then
  variants=$(printf '%s\n' $variants | grep -v -- -phone | tr '\n' ' ')
fi
host=${LUMAUI_CONFORM_VM_HOST:-luma-build}
rig=${LUMAUI_CONFORM_VM_RIG:-/srv/ssd-build/app-model-appdir}
pool=/srv/luma-build/nightly-20261031/pipeline/rpms/pool
stamp=$(date +%Y%m%d-%H%M%S)
out=${LUMAUI_CONFORM_OUT:-$HOME/Luma/handoffs/lumaui-port/conform}/$app/vm-$stamp
remote=$rig/conform/$app-$stamp
mkdir -p "$out/stage/fixtures" "$out/stage/spec" "$out/refs" "$out/reports"
log=$out/vm.log
flag() { case "$1" in *-phone) echo "--theme ${1%-phone} --phone" ;; *) echo "--theme $1" ;; esac; }

# 1. References.
for v in $variants; do
  # shellcheck disable=SC2046
  LUMAUI_CONFORM_OUT=$out/refs "$here/run.sh" "$app" $(flag "$v") --spec-only >> "$log" 2>&1 ||
    { echo "vm-capture: the $v reference failed (see $log)" >&2; exit 3; }
  d=$(ls -d "$out/refs/$app/"*-"$v" | tail -1)
  mkdir -p "$out/stage/spec/$v"; cp "$d"/spec-*.png "$d"/spec-*.json "$out/stage/spec/$v/"
done

# 2. Stage and capture.
cp "$scenario" "$out/stage/scenario.json"
python3 - "$scenario" "$repo" "$out/stage/fixtures" <<'EOF'
import json, os, shutil, sys
s, repo, dst = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
for f in s["vm"].get("fixtures", []):
    src = os.path.join(repo, f)
    (shutil.copytree if os.path.isdir(src) else shutil.copy)(src, os.path.join(dst, os.path.basename(f)))
for st in s["vm"].get("states", {}).values():
    d = st.get("derive")
    if not d:
        continue
    data = json.load(open(os.path.join(dst, d["from"])))
    for path, value in d["set"].items():
        *parents, leaf = path.split("/")
        node = data
        for p in parents:
            node = node[p]
        node[leaf] = value
    json.dump(data, open(os.path.join(dst, d["to"]), "w"), indent=1)
EOF
rpms=${LUMAUI_CONFORM_VM_RPMS:-}
ssh "$host" "mkdir -p $remote"
rsync -a "$out/stage/" "$host:$remote/"
scp -q "$here/harness/vm_capture.py" "$host:$remote/vm_capture.py"
if [ -z "$rpms" ]; then
  ssh "$host" "mkdir -p $remote/rpms && cd $pool && for p in gnome-control-center gnome-control-center-filesystem gnome-shell gnome-shell-common mutter mutter-common luma-developer-platform luma-developer-platform-sdk luma-shell-state luma-application-installer; do ls -t \$p-[0-9]*.x86_64.rpm \$p-[0-9]*.noarch.rpm 2>/dev/null | head -1; done | xargs -I{} cp {} $remote/rpms/ && ls $remote/rpms" >> "$log" 2>&1
else
  ssh "$host" "mkdir -p $remote/rpms && cp $rpms/*.rpm $remote/rpms/"
fi
# shellcheck disable=SC2086
ssh "$host" "cd $remote && LUMAUI_CONFORM_VM_RIG=$rig LUMAUI_CONFORM_VM_RPMS=$remote/rpms nice -n 10 python3 -E -P vm_capture.py $remote $variants $keep" >> "$log" 2>&1 ||
  { echo "vm-capture: the VM capture failed (see $log)" >&2; rsync -a "$host:$remote/shots" "$out/" 2>/dev/null || :; exit 3; }
rsync -a "$host:$remote/shots" "$host:$remote/pngs" "$out/"
ssh "$host" "rm -rf $remote"

# 3. Measure.
status=0
for v in $variants; do
  # shellcheck disable=SC2046
  LUMAUI_CONFORM_OUT=$out/reports "$here/run.sh" "$app" $(flag "$v") --pixel "$out/pngs" >> "$log" 2>&1 || status=1
done
grep -E "^\[.*\] (PASS|FAIL) \(pixel\)|vm: .*crop at" "$log" || :
echo "vm-capture $app: $out"
exit $status
