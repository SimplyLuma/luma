#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Live check of Hop's screen-share mode against mutter and gnome-remote-desktop, in a Fedora container as root
# (src/luma-hop-viewer/remote-view/tests/live/run-grd.sh's image: grd, mutter, pipewire, wireplumber, xfreerdp, Xvfb):
#   live-share-mode.sh LUMA_HOP_BINARY none|screen [MODE]
# none: mutter --headless with no monitor (a TV box with the TV off); screen: one monitor. MODE forces the setting
# instead of the one `luma-hop share-mode` picks. Prints "screens mode verdict"; verdict is "frames" when grd
# streamed to the client, "unknown-monitor" when it could not record. Exits 77 when a tool is missing.
# Podman needs --device /dev/fuse --cap-add SYS_ADMIN (grd's FUSE clipboard). HOP_KEEP_LOGS=DIR keeps the logs.
set -eu
HOP=$1
SCREEN=$2
FORCE=${3:-}
for t in gnome-remote-desktop-daemon grdctl mutter pipewire wireplumber Xvfb xfreerdp dbus-run-session; do
  command -v $t >/dev/null 2>&1 || [ -x /usr/libexec/$t ] || { echo "skip: no $t"; exit 77; }
done
W=$(mktemp -d /tmp/hop-share.XXXXXX)
trap 'kill $(cat $W/pids 2>/dev/null) 2>/dev/null || true; sleep 0.3; rm -rf $W' EXIT
mkdir -p $W/home $W/run
chmod 700 $W/run
export HOME=$W/home XDG_RUNTIME_DIR=$W/run XDG_CONFIG_HOME=$W/home/.config XDG_DATA_HOME=$W/home/.local/share
PORT=$((34000 + $$ % 2000))
openssl req -x509 -newkey rsa:2048 -nodes -keyout $W/tls.key -out $W/tls.crt -days 2 -subj /CN=hop-share >/dev/null 2>&1
export W PORT HOP SCREEN FORCE
dbus-run-session -- sh -eu -c '
  mkdir -p $HOME/.cache $XDG_DATA_HOME/keyrings
  printf "[keyring]\ndisplay-name=login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n" > $XDG_DATA_HOME/keyrings/login.keyring
  printf login > $XDG_DATA_HOME/keyrings/default
  setpriv --inh-caps=-all --bounding-set=-all gnome-keyring-daemon --start --components=secrets >/dev/null
  grdctl rdp set-tls-cert $W/tls.crt; grdctl rdp set-tls-key $W/tls.key; grdctl rdp set-port $PORT
  grdctl rdp disable-port-negotiation; grdctl rdp disable-view-only; grdctl rdp set-credentials hopper "s3cret pass"
  gsettings set org.gnome.desktop.remote-desktop.rdp enable true
  pipewire >$W/pipewire.log 2>&1 & echo $! >> $W/pids
  for i in $(seq 50); do [ -S $XDG_RUNTIME_DIR/pipewire-0 ] && break; sleep 0.1; done
  wireplumber >$W/wireplumber.log 2>&1 & echo $! >> $W/pids
  if [ "$SCREEN" = screen ]; then VMON="--virtual-monitor 1280x800"; else VMON=; fi
  mutter --headless --no-x11 --wayland-display=wl-host $VMON >$W/mutter.log 2>&1 & echo $! >> $W/pids
  for i in $(seq 100); do [ -S $XDG_RUNTIME_DIR/wl-host ] && break; sleep 0.1; done
  sleep 1
  picked=$($HOP share-mode)
  mode=${FORCE:-$(printf "%s" "$picked" | cut -f2)}
  gsettings set org.gnome.desktop.remote-desktop.rdp screen-share-mode $mode
  G_MESSAGES_DEBUG=all /usr/libexec/gnome-remote-desktop-daemon >$W/grd.log 2>&1 & echo $! >> $W/pids
  for i in $(seq 100); do ss -ltn | grep -q ":$PORT " && break; sleep 0.1; done
  Xvfb :$((80 + $$ % 9)) -screen 0 1600x1000x24 -nolisten tcp >$W/xvfb.log 2>&1 & echo $! >> $W/pids
  sleep 0.5
  DISPLAY=:$((80 + $$ % 9)) timeout 12 xfreerdp /v:127.0.0.1:$PORT /u:hopper "/p:s3cret pass" /cert:ignore /size:1440x900 \
    +dynamic-resolution >$W/client.log 2>&1 || true
  if grep -q "Unknown monitor" $W/grd.log; then verdict=unknown-monitor
  elif grep -q "stream state changed from .* to streaming" $W/grd.log; then verdict=frames
  else verdict=none; fi
  printf "%s\t%s\t%s\n" "$(printf "%s" "$picked" | cut -f1)" "$mode" "$verdict"
  [ -n "${HOP_KEEP_LOGS:-}" ] && cp $W/*.log $HOP_KEEP_LOGS/
  true
'
