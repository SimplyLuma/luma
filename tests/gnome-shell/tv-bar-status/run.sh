#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One headless Shell at 3840x2160 with the device class tv, recorded by probe.js (status.json,
# bar-rest.png, bar-focus-sync.png). Inside a Luma OS tree container (privileged: the PNG
# encoder runs in bwrap) with this directory at /oracle/t and overlay/ui loaded over the
# Shell's; dbus-run-session and dbus-daemon on PATH (or in /oracle/t/bin).
set -u; export PATH=/oracle/t/bin:$PATH
T=/oracle/t; OUT=$T/out; rm -rf $OUT; mkdir -p $OUT
echo tv > /etc/luma-device-class
export XDG_RUNTIME_DIR=/tmp/s-run; rm -rf $XDG_RUNTIME_DIR; mkdir -m 700 -p $XDG_RUNTIME_DIR
export HOME=/tmp/s-home; rm -rf $HOME; mkdir -p $HOME
export GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1 XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=GNOME ORACLE_OUT=$OUT
export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$T/overlay/ui"
mkdir -p /run/dbus; [ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null
rm -rf /run/systemd/seats
timeout 60 dbus-run-session -- gnome-shell --headless --no-x11 --virtual-monitor 3840x2160 \
  --automation-script=$T/probe.js > $OUT/shell.log 2>&1
cat $OUT/status.json 2>/dev/null || echo "no result"
