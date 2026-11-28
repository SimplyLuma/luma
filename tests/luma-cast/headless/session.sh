#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Run a command inside a headless GNOME Shell session with PipeWire, the loopback
# backend and luma-cast, all on a private session bus. Used by run-scenarios.sh.
#   session.sh <out-dir> <command...>
# Env: CAST_SRC (repository root, default /work/repo), SHELL_W/SHELL_H (virtual monitor),
#      LUMA_CAST_LOOPBACK_* (see backends/loopback).
set -u
OUT=$1; shift
SRC=${CAST_SRC:-/work/repo}
mkdir -p "$OUT"
export XDG_RUNTIME_DIR=$(mktemp -d /tmp/cast-run.XXXX); chmod 700 "$XDG_RUNTIME_DIR"
export HOME=$(mktemp -d /tmp/cast-home.XXXX)
export XDG_STATE_HOME=$HOME/.local/state XDG_CONFIG_HOME=$HOME/.config XDG_DATA_HOME=$HOME/.local/share
export GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 NO_AT_BRIDGE=1 GTK_A11Y=none
export PYTHONUNBUFFERED=1
if [ "${CAST_INSTALLED:-0}" = 1 ]; then
  # Installed RPMs: D-Bus activation starts luma-cast and the loopback backend.
  export LUMA_CAST_BACKEND_DIRS=/usr/share/luma-cast/test-backends
else
  # Keep what the caller put on the path (googlecast.sh adds the shared backend helper): overwriting it
  # made the backend under test fail to import, and D-Bus activation then started an installed copy instead.
  export PYTHONPATH=$SRC/src/luma-cast${PYTHONPATH:+:$PYTHONPATH}
  # A caller testing another backend (googlecast.sh) sets its own descriptor directory.
  export LUMA_CAST_BACKEND_DIRS=${LUMA_CAST_BACKEND_DIRS:-$SRC/src/luma-cast/backends/loopback/data}
fi
export LUMA_CAST_LOOPBACK_OUT=$OUT/receiver LUMA_CAST_NO_IDLE_EXIT=1
mkdir -p $HOME/.local/share/glib-2.0/schemas
cp $SRC/src/luma-cast/data/glib-2.0/*.gschema.xml $HOME/.local/share/glib-2.0/schemas/
glib-compile-schemas $HOME/.local/share/glib-2.0/schemas
export GSETTINGS_SCHEMA_DIR=$HOME/.local/share/glib-2.0/schemas:/usr/share/glib-2.0/schemas
mkdir -p /run/dbus
if ! dbus-send --system --print-reply --dest=org.freedesktop.DBus / org.freedesktop.DBus.GetId >/dev/null 2>&1; then
  rm -f /run/dbus/system_bus_socket /run/dbus/pid; dbus-daemon --system --fork 2>/dev/null
fi
# Without logind seats the Shell uses its non-systemd login manager (no logind in a container).
rm -rf /run/systemd/seats
export CAST_OUT=$OUT
# A known wallpaper (solid teal) so compositions can be checked by pixel.
python3 -c "
import gi; gi.require_version('GdkPixbuf','2.0')
from gi.repository import GdkPixbuf
p=GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 640, 400); p.fill(0x288090ff); p.savev('$HOME/wall.png','png',[],[])"
mkdir -p $HOME/.config/glib-2.0/settings $HOME/.local/share/applications
cat > $HOME/.config/glib-2.0/settings/keyfile <<KEYS
[org/gnome/desktop/background]
picture-uri='file://$HOME/wall.png'
picture-uri-dark='file://$HOME/wall.png'
picture-options='zoom'
[org/gnome/desktop/interface]
color-scheme='default'
enable-animations=false
KEYS
printf '[Desktop Entry]\nType=Application\nName=Cast Test\nExec=python3 %s/tests/luma-cast/headless/testwindow.py\nIcon=applications-graphics\n' "$SRC" > $HOME/.local/share/applications/org.projectluma.CastTest.desktop
exec dbus-run-session -- bash -c '
  pipewire > "$CAST_OUT/pipewire.log" 2>&1 &
  sleep 0.5
  wireplumber > "$CAST_OUT/wireplumber.log" 2>&1 &
  gnome-shell --headless --no-x11 --unsafe-mode --virtual-monitor ${SHELL_W:-1920}x${SHELL_H:-1200} > "$CAST_OUT/shell.log" 2>&1 &
  echo $! > "$CAST_OUT/shell.pid"
  for i in $(seq 1 100); do
    gdbus call --session -d org.gnome.Mutter.DisplayConfig -o /org/gnome/Mutter/DisplayConfig \
      -m org.freedesktop.DBus.Peer.Ping >/dev/null 2>&1 && break
    sleep 0.2
  done
  sleep 2
  if [ "${CAST_INSTALLED:-0}" != 1 ]; then
    python3 '"$SRC"'/src/luma-cast/backends/loopback/luma_cast_loopback.py > "$CAST_OUT/loopback.log" 2>&1 &
    python3 -m luma_cast.service > "$CAST_OUT/service.log" 2>&1 &
    echo $! > "$CAST_OUT/service.pid"
  fi
  if [ -n "${CAST_EXTRA_BACKEND:-}" ]; then
    # Another backend under test, e.g. the Google Cast backend (googlecast.sh).
    $CAST_EXTRA_BACKEND > "$CAST_OUT/googlecast.log" 2>&1 &
    echo $! > "$CAST_OUT/extra-backend.pid"
    sleep 1
  fi
  for i in $(seq 1 50); do
    gdbus call --session -d org.projectluma.Cast1 -o /org/projectluma/Cast1 -m org.freedesktop.DBus.Peer.Ping >/dev/null 2>&1 && break
    sleep 0.2
  done
  "$@"
  status=$?
  kill $(cat "$CAST_OUT/service.pid") 2>/dev/null
  [ -f "$CAST_OUT/extra-backend.pid" ] && kill $(cat "$CAST_OUT/extra-backend.pid") 2>/dev/null
  sleep 1
  kill %1 %2 %3 %4 2>/dev/null
  exit $status
' session "$@"
