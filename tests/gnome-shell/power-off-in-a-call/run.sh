#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# run.sh OUT GUARD [ENDSESSIONDIALOG.JS]: ask.js in a headless Shell. GUARD is the luma-guards program. The third
# one runs in place of the installed Shell's own dialog, a fourth in place of its systemActions.js.
# POC_PART=voicemail: the part after a call to a short number, with a guard of its own.
set -u
T=$(cd "$(dirname "$0")" && pwd)
export POC_OUT=${1:?out dir}
W=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$W"' EXIT
rm -rf "$POC_OUT"; mkdir -p "$POC_OUT"
ln -s "$(realpath "${2:?guard}")" "$W/luma-call-guard"
export XDG_RUNTIME_DIR=$W/run HOME=$W/home GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1
mkdir -m 700 -p "$XDG_RUNTIME_DIR" "$HOME"
[ -n "${3:-}" ] && export G_RESOURCE_OVERLAYS=/org/gnome/shell/ui/endSessionDialog.js=$(realpath "$3")
[ -n "${4:-}" ] && G_RESOURCE_OVERLAYS+=:/org/gnome/shell/misc/systemActions.js=$(realpath "$4")
export POC_PLAN=$W/plan LUMA_CALL_GUARD_STATE=$W/state.json DBUS_SYSTEM_BUS_ADDRESS=unix:path=$W/bus
FAKE=$T/../../luma-guards/test_call_guard.py
echo '{}' > "$POC_PLAN"
python3 -B - "$FAKE" "$W" > "$W/bus.conf" <<'P'
import importlib.machinery, sys
print(importlib.machinery.SourceFileLoader("fake", sys.argv[1]).load_module().CONF.format(sys.argv[2]))
P
dbus-daemon --nofork --config-file="$W/bus.conf" & sleep 0.5
for role in mm login upower; do python3 -B "$FAKE" --fake $role "$POC_PLAN" 2>/dev/null & done
sleep 1.5
"$W/luma-call-guard" watch 2> "$POC_OUT/guard.log" & sleep 0.5
rm -rf /run/systemd/seats
# A Shell without patch 0495 misses the start of its script now and then.
for _ in 1 2 3 4; do
  timeout 75 dbus-run-session -- gnome-shell --headless --no-x11 --virtual-monitor ${POC_MONITOR:-1280x800} \
    --automation-script="$T/ask.js" > "$POC_OUT/shell.log" 2>&1
  grep -q '\[power-off\]' "$POC_OUT/shell.log" && break
done
grep -h '\[power-off\]' "$POC_OUT/shell.log"
grep -h -A4 'JS ERROR.*endSession\|endSessionDialog.js:' "$POC_OUT/shell.log" | head -20
grep -q '\[power-off\] ALL PASS' "$POC_OUT/shell.log"
