#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# In a container: one computer. machine.sh pc|surface
me=$1; exec > /w/out/$me.log 2>&1
cp -a /w/mutter/. / && ldconfig && glib-compile-schemas /usr/share/glib-2.0/schemas
export HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo GTK_A11Y=none GSETTINGS_BACKEND=keyfile
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
mkdir -p -m700 $HOME $XDG_RUNTIME_DIR /run/dbus /tmp/state
echo locked > /tmp/state/none; echo unlocked > /tmp/state/lock
dbus-daemon --system --fork
dbus-daemon --session --address=$DBUS_SESSION_BUS_ADDRESS --fork
python3 /w/account.py $me > /w/out/$me-account.log 2>&1 &
if [ $me = pc ]; then
  python3 -m dbusmock --system --template logind >/w/out/$me-logind.log 2>&1 & sleep 1
  gnome-shell --headless --unsafe-mode --no-x11 --virtual-monitor 1280x800@60 --wayland-display wayland-0 > /w/out/$me-shell.log 2>&1 &
else
  mutter --headless --no-x11 --virtual-monitor 1440x900@60 --wayland-display wayland-0 > /w/out/$me-shell.log 2>&1 &
fi
for _ in $(seq 100); do [ -S $XDG_RUNTIME_DIR/wayland-0 ] && break; sleep .1; done; sleep 2
export WAYLAND_DISPLAY=wayland-0
export LUMA_BORROW_FEATURE=1 LUMA_BORROW_ANY_SYNC=1 LUMA_BORROW_KEY=/tmp/state/key LUMA_BORROW_LOCK=/tmp/state/lock LUMA_BORROW_PORT=47190 \
  LUMA_BORROW_AUTH_SOCKET=/tmp/state/auth.sock LUMA_BORROW_SHELL=org.projectluma.RigShell LUMA_BORROW_VIEW=${VIEW:-/w/view.py} RUST_LOG=${RUST_LOG:-info,zbus=warn,quinn=warn} RUST_BACKTRACE=1
( while :; do /w/bin/luma-borrowd; echo "luma-borrowd ended: $?"; sleep 1; done ) > /w/out/$me-borrowd.log 2>&1 &
[ $me = pc ] && { gnome-text-editor --standalone > /w/out/$me-app.log 2>&1 & }
sleep 2; touch /w/out/$me.ready; wait
