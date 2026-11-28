#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One wallpaper change in a headless Shell, recorded by probe.js. Inside a
# Fedora (or Luma OS tree) container with the Shell installed; this directory
# is /oracle/t. FADE_FROM, FADE_TO (wallpaper files), ORACLE_OUT,
# ORACLE_OVERLAY (a directory with js/ui loaded over the Shell's, e.g. a
# background.js with or without 0410).
set -u
T=${FADE_HARNESS:-/oracle/t}
export XDG_RUNTIME_DIR=/tmp/fade-run; rm -rf $XDG_RUNTIME_DIR; mkdir -m 700 -p $XDG_RUNTIME_DIR
export HOME=/tmp/fade-home; rm -rf $HOME; mkdir -p $HOME/.config/glib-2.0/settings
printf '[org/gnome/desktop/interface]\nenable-animations=true\n' > $HOME/.config/glib-2.0/settings/keyfile
export GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1
export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland
export ORACLE_OUT=${ORACLE_OUT:-/oracle/out}
mkdir -p "$ORACLE_OUT"
[ -n "${ORACLE_OVERLAY:-}" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$ORACLE_OVERLAY/js/ui"
mkdir -p /run/dbus; [ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null
rm -rf /run/systemd/seats
timeout ${ORACLE_TIMEOUT:-120} dbus-run-session -- \
  gnome-shell --headless --no-x11 --force-animations --virtual-monitor ${FADE_MONITOR:-1920x1080} \
    --automation-script=$T/probe.js > "$ORACLE_OUT/shell.log" 2>&1
echo "exit $?"
