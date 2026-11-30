#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# St box-shadow against CSS. Inside a Fedora container with the Luma
# gnome-shell and mutter RPMs: captures the cases.json scene to OUTDIR/shell.png
# and, with PERF=1, the stage update time for 48 shadowed translucent boxes
# (OUTDIR/perf.json). Render spec.html (compare.py html) in a browser at
# 960x640 and run compare.py diff to score it.
#
#   run.sh OUTDIR
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
mkdir -p "$out"
rm -rf "$out/runtime" "$out/config"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings"
chmod 0700 "$out/runtime"
printf "[org/gnome/shell]\nwelcome-dialog-last-shown-version='999'\n\n[org/gnome/desktop/interface]\nenable-animations=false\n" \
  >"$out/config/glib-2.0/settings/keyfile"
mkdir -p /run/dbus
[ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null || :
for perf in 0 ${PERF:-}; do
  rm -f "$out/done.json"
  env -u DISPLAY -u WAYLAND_DISPLAY XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" \
    GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none NO_AT_BRIDGE=1 \
    SHADOW_OUT="$out" SHADOW_PROBE="$here/probe.js" SHADOW_PERF="$perf" \
    dbus-run-session -- timeout 120 gnome-shell --headless --virtual-monitor 960x640 \
      --automation-script="$here/probe.js" >"$out/shell-$perf.log" 2>&1 || :
  cat "$out/done.json" 2>/dev/null || echo "no done.json (perf=$perf)"
done
