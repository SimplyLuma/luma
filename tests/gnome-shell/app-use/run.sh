#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Which app was used (patch 0439) in a real headless Shell, with Sync's own code on the other end of the bus.
# In the presentation rig's container, Shell installed: run.sh OUTDIR MODE [SCENARIO.js]
#   MODE desktop | mobile | tv. Env: SOURCE (the repo), LATE=1 (no driver at the start), RUNS=2 (the Shell is
#   started again, Sync keeps running), LIMIT (seconds), GNOME_SHELL (the binary).
# Prints PASS/FAIL per step. Results in OUTDIR: results.json, driver.log (what Sync recorded), shell.log.
set -u
here=$(cd "$(dirname "$0")" && pwd)
export SOURCE=${SOURCE:-$(cd "$here/../../.." && pwd)} PRESENTATION_OUT=$1 USE_MODE=$2
export SCENARIO=${3:-$here/scenario.js} USE_HERE=$here PRESENTATION_SOURCE=$SOURCE PRESENTATION_AUTOMATION=/dev/null
case $2 in mobile) export PRESENTATION_INITIAL_MODE=mobile MONITOR=${MONITOR:-390x844} ;; tv) MONITOR=${MONITOR:-1920x1080} ;; esac
export MONITOR=${MONITOR:-1280x800} LIMIT=${LIMIT:-600} RUNS=${RUNS:-1}
rm -rf "$1" /tmp/presentation-*; mkdir -p "$1" /run/systemd/seats
pkill -f presentation-system-bus 2>/dev/null
# The presentation rig's own session setup, up to where it starts the Shell.
sed '/^timeout 120 dbus-run-session/,$d; /^gjs -m /d' "$SOURCE/tests/gnome-shell/presentation/run.sh" > /tmp/app-use-setup.sh
set --; . /tmp/app-use-setup.sh > "$PRESENTATION_OUT/setup.log" 2>&1
set +e
python3 "$here/system.py" > "$PRESENTATION_OUT/system.log" 2>&1 & system=$!
sleep 1
timeout "$LIMIT" dbus-run-session -- bash -c '
  [ "$USE_MODE" != tv ] || gsettings set org.project_luma.shell-state posture tv
  python3 "$SOURCE/src/luma-shell-state/luma-shell-state-service" > "$PRESENTATION_OUT/state.log" 2>&1 & state=$!
  [ -n "${LATE:-}" ] || { python3 "$USE_HERE/driver.py" >> "$PRESENTATION_OUT/driver.log" 2>&1 & }
  for run in $(seq "$RUNS"); do
    echo "shell run $run" >> "$PRESENTATION_OUT/driver.log"
    USE_RUN=$run "${GNOME_SHELL:-gnome-shell}" --headless --no-x11 --virtual-monitor "$MONITOR" --automation-script="$SCENARIO" \
      >> "$PRESENTATION_OUT/shell.log" 2>&1; echo "shell run $run ended $?" | tee -a "$PRESENTATION_OUT/driver.log"
  done
  kill $state; pkill -f "$USE_HERE/driver.py"
'
kill $system 2>/dev/null
python3 - "$PRESENTATION_OUT" <<'PY'
import json, pathlib, sys
checks = [c for f in sorted(pathlib.Path(sys.argv[1]).glob("results*.json")) for c in json.loads(f.read_text())]
for c in checks:
    print("PASS" if c["ok"] else "FAIL", c["name"], "" if c["ok"] else json.dumps(c["detail"]))
sys.exit(not checks or not all(c["ok"] for c in checks))
PY
