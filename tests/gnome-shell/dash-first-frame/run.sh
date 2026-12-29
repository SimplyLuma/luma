#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# The Dash in the first frame, where it stays (probe.js), for several screens,
# edges and numbers of apps, one headless Shell each. Runs in a container with
# Luma's Shell installed, or on a Luma computer as any user. DASH_OVERLAY: a
# directory whose js/ui is loaded over the Shell's. The exit status is the
# number of failed checks. Needs patch 0495: without it the Shell can be up before
# it has the probe, which then never answers.
set -u
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export DASH_OUT=${DASH_OUT:-$(mktemp -d)} PROBE=$here/probe.js LIBGL_ALWAYS_SOFTWARE=1
export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland GSETTINGS_BACKEND=keyfile
[ -n "${DASH_OVERLAY:-}" ] && export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$DASH_OVERLAY/js/ui"
if [ ! -S /run/dbus/system_bus_socket ]; then
  mkdir -p /run/dbus /run/systemd/seats
  dbus-daemon --config-file="$here/../monitor-hotplug/sysbus.conf" --fork
  python3 "$here/../monitor-hotplug/fakegdm.py" >"$DASH_OUT/fakegdm.log" 2>&1 &
  trap 'kill %1' EXIT
fi
apps=$(grep -LE '^(NoDisplay|Hidden|Terminal)=true|^(Only|Not)ShowIn' /usr/share/applications/*.desktop | sed "s|.*/|'|; s|$|'|" | sort)
some() { head -n "$1" <<<"$apps" | paste -sd, | sed 's/.*/[&]/'; }

one() { # one NAME +WxH[+WxH..] SHELL-STATE-LINES FAVORITES
  local run; run=$(mktemp -d); mkdir -p "$run/home/.config/glib-2.0/settings" "$run/run"; chmod 700 "$run/run"
  printf '[org/project-luma/shell-state]\n%b\n[org/gnome/shell]\n%b\n[org/gnome/desktop/interface]\n%b\n' \
    "$3" "${4:+favorite-apps=$4}" "${5:-}" >"$run/home/.config/glib-2.0/settings/keyfile"
  # What this user's last session had: no network, sound or battery, as a container.
  mkdir -p "$run/home/.local/share/gnome-shell"; : >"$run/home/.local/share/gnome-shell/luma-status-slots"
  DASH_CASE=$1 HOME=$run/home XDG_RUNTIME_DIR=$run/run timeout 60 dbus-run-session -- \
    gnome-shell --headless --no-x11 ${2//+/ --virtual-monitor } --automation-script="$PROBE" >"$DASH_OUT/$1.log" 2>&1
  cat "$DASH_OUT/$1" 2>/dev/null || echo "$1: FAILED no answer"
  rm -rf "$run"
}
rm -f "$DASH_OUT"/*
{
  one default +1920x1080 ''
  one small-screen +1280x800 ''
  one large-screen +3840x2160 ''
  one two-screens +1920x1080+3840x2160 ''
  one three-apps +1920x1080 '' "$(some 3)"
  one sixty-apps +1920x1080 '' "$(some 60)"
  one left +1920x1080 "shelf-edge='left'"
  one top +1920x1080 "shelf-edge='top'"
  one connected +1920x1080 "shelf-surface-mode='connected'"
  one no-folders +1920x1080 'dock-folders-visible=false'
  one large-text +1920x1080 '' '' 'text-scaling-factor=1.5'
} | tee "$DASH_OUT/all"
exit "$(grep -c FAILED "$DASH_OUT/all")"
