#!/bin/bash
# Inside a test container: a session bus, a headless GNOME Shell, and luma-glide restarted whenever it exits.
export XDG_RUNTIME_DIR=/tmp/rt HOME=/root; mkdir -p -m 700 $XDG_RUNTIME_DIR
dbus-daemon --session --fork --print-address=1 > /tmp/bus.addr
echo "export DBUS_SESSION_BUS_ADDRESS=$(cat /tmp/bus.addr) XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" > /tmp/bus.env
. /tmp/bus.env
${COMPOSITOR:-mutter} --headless --virtual-monitor 1920x1080 --wayland --no-x11 > /tmp/shell.log 2>&1 &
sleep 6
while [ ! -s /root/.config/luma-glide/peers.json ]; do sleep 0.5; done
while true; do luma-glide daemon >> /tmp/glide.log 2>&1; sleep 1; done
