#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Headless test of monitor hotplug (patches/gnome-shell 0415, patches/mutter
# 0050). The installed GNOME Shell runs with no virtual monitor of its own;
# monitors come from ScreenCast RecordVirtual sessions (vmon.py), so removing
# one is the same monitors-changed path as unplugging the last display. With
# three GTK 4 windows open, probe.js removes every monitor and adds one back
# CYCLES times (sizes and scales vary), takes the session snapshot while no
# monitor exists, waits past the periodic snapshot, and checks that the
# Shell, the windows and the posture come back. Needs Fedora 44 with
# gnome-shell and the Mutter under test, gtk4, python3-gobject, pipewire,
# mesa-dri-drivers and dbus-daemon, run as root in a container (it writes
# /run/dbus and /run/systemd/seats); no GPU, display server or logind.
#
#   run.sh OUTDIR [OVERLAY] [POSTURE] [INITIAL]
#
# OVERLAY is a directory with ui/ and theme/ for G_RESOURCE_OVERLAYS (a Shell
# tree's js/ui plus src/luma-shell-presentation); POSTURE desktop (default),
# tv, tablet or phone; INITIAL 1 (default) starts with a monitor, 0 without
# (a TV that is off at boot). Exit status: 0 when every cycle restored with
# no JS error and no abort.
set -uo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$(realpath -m "$1"); overlay=${2:-}; posture=${3:-desktop}; initial=${4:-1}
rm -rf "$out"; mkdir -p "$out"
export XDG_RUNTIME_DIR=$out/runtime HOME=$out/home OUT=$out TAG=hotplug POSTURE=$posture INITIAL=$initial
export CYCLES=${CYCLES:-5} PROBE_DIR=$here
mkdir -p -m 700 "$XDG_RUNTIME_DIR"; mkdir -p "$HOME"
export LIBGL_ALWAYS_SOFTWARE=1 XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland GDK_BACKEND=wayland
[ -n "$overlay" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$overlay/ui:/org/gnome/shell/theme=$overlay/theme"
# A system bus with a display manager, so the Shell builds its screen shield
# (LoginManager.canLock()) as in a real session.
mkdir -p /run/dbus /run/systemd/seats; rm -f /run/dbus/system_bus_socket
dbus-daemon --config-file="$here/sysbus.conf" --fork
python3 "$here/fakegdm.py" > "$out/fakegdm.log" 2>&1 &
sleep 0.5
timeout "${TIMEOUT:-300}" dbus-run-session -- bash -c '
  pipewire > "$OUT/pipewire.log" 2>&1 &
  sleep 1
  if [ "$INITIAL" = 1 ]; then
    ( gdbus wait --session --timeout 60 org.gnome.Mutter.ScreenCast && exec python3 "$PROBE_DIR/vmon.py" 1920x1080 ) > "$OUT/vmon0.log" 2>&1 &
  fi
  gnome-shell --headless --no-x11 --automation-script="$PROBE_DIR/probe.js"' > "$out/shell.log" 2>&1
log=$out/shell.log
errors=$(grep -c 'JS ERROR' "$log"); aborts=$(grep -cE 'assertion failed|Bail out|core dumped' "$log")
result=$(grep -o 'RESULT cycles=[0-9]* restored=[0-9]*' "$log" | head -1)
grep HOTPROBE "$log" | sed 's/.*HOTPROBE //'
echo "posture=$posture initial=$initial ${result:-RESULT missing} js_errors=$errors aborts=$aborts"
cycles=$(sed -n 's/.*cycles=\([0-9]*\).*/\1/p' <<<"$result"); restored=$(sed -n 's/.*restored=\([0-9]*\).*/\1/p' <<<"$result")
[ -n "$result" ] && [ "$cycles" = "$restored" ] && [ "$errors" = 0 ] && [ "$aborts" = 0 ]
