#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# run.sh OUT [OVERLAY]: see README.md.
set -uo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$(realpath -m "${1:?out dir}"); overlay=${2:-}
rm -rf "$out"; mkdir -p "$out"
[ -n "$overlay" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$(realpath "$overlay")/ui"
export LIBGL_ALWAYS_SOFTWARE=1 XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland
# A system bus with a display manager, so that the Shell has a lock screen.
mkdir -p /run/dbus /run/systemd/seats; rm -f /run/dbus/system_bus_socket
dbus-daemon --config-file="$here/../monitor-hotplug/sysbus.conf" --fork --print-pid > "$out/bus.pid"
python3 "$here/../monitor-hotplug/fakegdm.py" > "$out/fakegdm.log" 2>&1 & gdm=$!
trap 'kill $gdm $(cat "$out/bus.pid") 2>/dev/null' EXIT
sleep 0.5
ulimit -c "${CORES:-0}"
failed=0
for state in ${STATES:-plain notification notifications options arrange search overview modal locked locked-notification phone phone-locked tv}; do
  for run in $(seq "${RUNS:-3}"); do
    export STATE=$state XDG_RUNTIME_DIR=$out/$state-$run/runtime HOME=$out/$state-$run/home
    log=$out/$state-$run.log
    mkdir -p -m 700 "$XDG_RUNTIME_DIR"; mkdir -p "$HOME"
    timeout -k 5 120 dbus-run-session -- bash -c "
      gnome-shell --headless --no-x11 --virtual-monitor 1280x800 --automation-script='$here/state.js'
      echo \"EXIT \$?\"" > "$log" 2>&1
    # Services the bus started outlive it, and a container runs out of processes.
    for p in /proc/[0-9]*; do
      grep -qzxF "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" "$p/environ" 2> /dev/null && kill -9 "${p#/proc/}" 2> /dev/null
    done
    rm -rf "${out:?}/$state-$run"
    exit=$(sed -n 's/^EXIT //p' "$log")
    reached=$(grep -c 'SHUTDOWN-TEST state=' "$log")
    sed -n '/SHUTDOWN-TEST/,$p' "$log" > "$log.end"
    disposed=$(grep -c 'already disposed' "$log.end"); errors=$(grep -c '(gnome-shell:.*JS ERROR' "$log.end")
    handlers=$(grep -c 'has no handler with id' "$log.end"); swept=$(grep -c 'sweeping phase' "$log.end")
    result=ok
    # Without the marker the Shell never got to the state: nothing was tested.
    [ "$reached" = 1 ] || { echo "$state run=$run exit=${exit:-none} NOT-REACHED"; failed=1; continue; }
    [ "${exit:-none}" = 0 ] && [ "$disposed" = 0 ] && [ "$errors" = 0 ] &&
      [ "$handlers" = 0 ] && [ "$swept" = 0 ] || { result=FAILED; failed=1; }
    echo "$state run=$run exit=${exit:-none} disposed=$disposed js_errors=$errors handlers=$handlers swept=$swept $result"
  done
done
exit $failed
