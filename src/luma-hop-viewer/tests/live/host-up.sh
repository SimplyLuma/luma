#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The RDP host for app-live.py, run under its own `dbus-run-session`: gnome-remote-desktop on mutter --headless,
#   host-up.sh <work dir> extend|mirror
# extend: grd --headless (screen-share-mode extend, display control on); mirror: the grd user daemon mirroring a
# 1280x800 monitor (mirror-primary, display control off). Writes <w>/cert (sha256, hex), serves <w>/rdp.sock
# (socat to grd's TCP port; its pid in <w>/socat.pid), pids in <w>/pids, logs in <w>/*.log, then waits. The host
# helper (remote-view/tests/live/host-helper.py, files in <w>/host) starts once <w>/start-helper exists.
set -eu
W=$1
MODE=$2
HERE=$(cd "$(dirname "$0")" && pwd)
HELPER_PY=$HERE/../../remote-view/tests/live/host-helper.py
mkdir -p $W/hhome $W/hrun $W/host
chmod 700 $W/hrun
export HOME=$W/hhome XDG_RUNTIME_DIR=$W/hrun XDG_CONFIG_HOME=$W/hhome/.config XDG_DATA_HOME=$W/hhome/.local/share
PORT=$((33000 + $$ % 2000))
openssl req -x509 -newkey rsa:2048 -nodes -keyout $W/tls.key -out $W/tls.crt -days 2 -subj /CN=hop-live \
  >/dev/null 2>&1
openssl x509 -in $W/tls.crt -noout -fingerprint -sha256 | sed 's/.*=//; s/://g' > $W/cert
GRD=/usr/libexec/gnome-remote-desktop-daemon
if [ "$MODE" = extend ]; then
  G="grdctl --headless"; GS="env GSETTINGS_BACKEND=keyfile"; SCHEMA=org.gnome.desktop.remote-desktop.rdp.headless
else
  GS=env; SCHEMA=org.gnome.desktop.remote-desktop.rdp; G=grdctl
  # user mode keeps credentials in the Secret Service: an unencrypted login keyring, the daemon without capabilities
  mkdir -p $HOME/.cache $XDG_DATA_HOME/keyrings
  printf "[keyring]\ndisplay-name=login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n" \
    > $XDG_DATA_HOME/keyrings/login.keyring
  printf login > $XDG_DATA_HOME/keyrings/default
  setpriv --inh-caps=-all --bounding-set=-all gnome-keyring-daemon --start --components=secrets >/dev/null
  gsettings set org.gnome.desktop.remote-desktop.rdp screen-share-mode mirror-primary
fi
$G rdp set-tls-cert $W/tls.crt
$G rdp set-tls-key $W/tls.key
$G rdp set-port $PORT
$G rdp disable-port-negotiation
$G rdp disable-view-only
$G rdp set-credentials hopper "s3cret pass"
$GS gsettings set $SCHEMA enable true
pipewire >$W/h-pipewire.log 2>&1 &
echo $! >> $W/pids
for i in $(seq 50); do [ -S $XDG_RUNTIME_DIR/pipewire-0 ] && break; sleep 0.1; done
wireplumber >$W/h-wireplumber.log 2>&1 &
echo $! >> $W/pids
if [ "$MODE" = extend ]; then VMON=; else VMON="--virtual-monitor 1280x800"; fi
mutter --headless --no-x11 --wayland-display=wl-host $VMON >$W/h-mutter.log 2>&1 &
echo $! >> $W/pids
for i in $(seq 100); do [ -S $XDG_RUNTIME_DIR/wl-host ] && break; sleep 0.1; done
if [ "$MODE" = extend ]; then G_MESSAGES_DEBUG=all $GRD --headless >$W/grd.log 2>&1 &
else G_MESSAGES_DEBUG=all $GRD >$W/grd.log 2>&1 & fi
echo $! > $W/grd.pid
echo $! >> $W/pids
HELPER="env WAYLAND_DISPLAY=wl-host GDK_BACKEND=wayland python3 $HELPER_PY $W/host"
if [ "$MODE" = mirror ]; then
  $HELPER >$W/h-helper.log 2>&1 &
  echo $! >> $W/pids
fi
for i in $(seq 100); do ss -ltn | grep -q ":$PORT " && break; sleep 0.1; done
ss -ltn | grep -q ":$PORT " || { echo "grd not listening" > $W/host-failed; exit 1; }
socat UNIX-LISTEN:$W/rdp.sock,fork TCP:127.0.0.1:$PORT >$W/socat.log 2>&1 &
echo $! > $W/socat.pid
echo $! >> $W/pids
echo $PORT > $W/port
if [ "$MODE" = extend ]; then
  while [ ! -f $W/start-helper ]; do sleep 0.1; done
  $HELPER >$W/h-helper.log 2>&1 &
  echo $! >> $W/pids
fi
touch $W/host-up
wait
