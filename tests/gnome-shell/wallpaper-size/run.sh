#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# The wallpaper at the size of the monitors, in a headless Shell (probe.js),
# inside a Fedora container (or an OS tree) with the Shell and Mutter to test
# installed. SIZE_OUT: a directory for the log and size.txt. SIZE_OVERLAY: a
# directory with js/ui loaded over the Shell's. SIZE_FILES: more pictures.
# The exit status is the number of failed checks.
# The pictures are read in bubblewrap (glycin), so the container needs
# --cap-add SYS_ADMIN --security-opt seccomp=unconfined --security-opt label=disable
# It replaces /run/dbus/system_bus_socket: never on a computer or in a VM.
set -u
SIZE_HARNESS=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SIZE_OUT=${SIZE_OUT:-$(mktemp -d)}
run=$(mktemp -d); trap 'rm -rf "$run"' EXIT
export SIZE_HARNESS SIZE_OUT
mkdir -p "$SIZE_OUT" "$run/home/.config/glib-2.0/settings"; chmod 700 "$run"
rm -f "$SIZE_OUT/size.txt"
printf '[org/gnome/desktop/interface]\nenable-animations=false\n' >"$run/home/.config/glib-2.0/settings/keyfile"
export XDG_RUNTIME_DIR=$run HOME=$run/home GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1
export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland
[ -n "${SIZE_OVERLAY:-}" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$SIZE_OVERLAY/js/ui"
SIZE_FILES=${SIZE_FILES:-$(ls /usr/share/backgrounds/gnome/*.{jxl,svg} /usr/share/backgrounds/luma/*.png 2>/dev/null | head -8 | tr '\n' ' ')}
export SIZE_FILES
# The system bus, display manager and monitors of monitor-hotplug
hotplug=$SIZE_HARNESS/../monitor-hotplug
mkdir -p /run/dbus /run/systemd/seats; rm -f /run/dbus/system_bus_socket
dbus-daemon --config-file="$hotplug/sysbus.conf" --fork
python3 "$hotplug/fakegdm.py" >"$SIZE_OUT/fakegdm.log" 2>&1 &
sleep 0.5
timeout "${SIZE_TIMEOUT:-240}" dbus-run-session -- bash -c '
  pipewire >"$SIZE_OUT/pipewire.log" 2>&1 &
  exec gnome-shell --headless --no-x11 --virtual-monitor 1920x1080 \
    --automation-script="$SIZE_HARNESS/probe.js"' >"$SIZE_OUT/shell.log" 2>&1
kill %1 2>/dev/null
cat "$SIZE_OUT/size.txt"
grep -q '^ok done$' "$SIZE_OUT/size.txt" || { echo "FAILED: the probe did not end"; exit 99; }
exit "$(grep -c '^FAILED' "$SIZE_OUT/size.txt")"
