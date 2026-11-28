#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One headless greeter, recorded by probe.js. Inside a Luma OS tree container
# with the Shell installed; this directory is /oracle/t. GREETER_CLASS is
# written to /etc/luma-device-class (tv, desktop, ...); ORACLE_OVERLAY is a
# directory with ui/ loaded over the Shell's (main.js, lumaPresentation/).
# The container needs dbus-run-session and dbus-daemon on PATH.
set -u
T=${GREETER_HARNESS:-/oracle/t}
OUT=${ORACLE_OUT:-$T/out-${GREETER_CLASS:-none}}; rm -rf "$OUT"; mkdir -p "$OUT"
if [ -n "${GREETER_CLASS:-}" ]; then echo "$GREETER_CLASS" > /etc/luma-device-class; else rm -f /etc/luma-device-class; fi
rm -f /run/luma/experience
export XDG_RUNTIME_DIR=/tmp/greeter-run; rm -rf $XDG_RUNTIME_DIR; mkdir -m 700 -p $XDG_RUNTIME_DIR
export HOME=/tmp/greeter-home; rm -rf $HOME; mkdir -p $HOME
export GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1 XDG_SESSION_TYPE=wayland ORACLE_OUT=$OUT
[ -n "${ORACLE_OVERLAY:-}" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$ORACLE_OVERLAY/ui"
mkdir -p /run/dbus; [ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null
rm -rf /run/systemd/seats
timeout ${ORACLE_TIMEOUT:-45} dbus-run-session -- gnome-shell --mode=gdm --headless --no-x11 \
  --virtual-monitor 1920x1080 --automation-script=$T/probe.js > "$OUT/shell.log" 2>&1
cat "$OUT/greeter.json" 2>/dev/null || echo "no result (see $OUT/shell.log)"
