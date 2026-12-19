#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Session test of patches/mutter 0063, 0064 and 0068: the scale of a display follows
# the display, keeping a preview saves it whatever window has the focus, and the
# primary display stays the one chosen after unplugging and plugging in again.
# GNOME Shell runs headless on virtual monitors, one session after the other
# with the same monitors.xml; the second display is an org.gnome.Mutter.ScreenCast
# RecordVirtual monitor plugged in while the session runs, then one that is
# there from the start. Needs Fedora 44 with gnome-shell and the Mutter under
# test, python3-gobject, pipewire, wireplumber, pipewire-gstreamer,
# gstreamer1-plugins-base, dbus-daemon and mesa-dri-drivers; no GPU, display
# server or logind session.
#
#   run.sh OUTDIR
#
# Screenshots and session logs go to OUTDIR; the exit status is the number of
# failures. The cases without a session (docks, lid, mirroring, identical
# displays) are in Mutter's own monitor-display-settings-tests.
set -euo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
rm -rf "$out"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings" "$out/data"
chmod 0700 "$out/runtime"

cat >"$out/config/glib-2.0/settings/keyfile" <<'KEYFILE'
[org/gnome/shell]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
enable-animations=false
KEYFILE

# The Shell builds only with a system bus; it may be an empty one.
if ! dbus-send --system --print-reply --dest=org.freedesktop.DBus / \
    org.freedesktop.DBus.GetId >/dev/null 2>&1; then
  mkdir -p /run/dbus
  rm -f /run/dbus/system_bus_socket /run/dbus/pid
  dbus-daemon --system --fork
fi

exec env -u DISPLAY -u WAYLAND_DISPLAY \
  XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" \
  XDG_DATA_HOME="$out/data" GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 \
  GTK_A11Y=none NO_AT_BRIDGE=1 \
  dbus-run-session -- python3 "$here/session.py" "$out"
