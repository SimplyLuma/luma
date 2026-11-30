#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Live test of the remote view against gnome-remote-desktop. Runs in a Fedora container as root:
#   run-grd.sh <test-live binary> [headless|mirror]
# headless: grd --headless on mutter --headless (screen-share-mode extend: display control on)
# mirror:   grd user daemon on mutter --headless, screen-share-mode mirror-primary (display control off)
# Exits 77 (skip) when grd, mutter or Xvfb are missing.
set -eu
BIN=$1
MODE=${2:-headless}
for t in gnome-remote-desktop-daemon grdctl mutter pipewire wireplumber Xvfb socat openssl dbus-run-session; do
  command -v $t >/dev/null 2>&1 || [ -x /usr/libexec/$t ] || { echo "skip: no $t"; exit 77; }
done
HERE=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d /tmp/lhrv-live.XXXXXX)
trap '[ -n "${LHRV_KEEP_LOGS:-}" ] && cp $W/*.log $LHRV_KEEP_LOGS/ 2>/dev/null; kill $(cat $W/pids 2>/dev/null) 2>/dev/null || true; sleep 0.3; rm -rf $W' EXIT
mkdir -p $W/home $W/run $W/host
chmod 700 $W/run
export HOME=$W/home XDG_RUNTIME_DIR=$W/run XDG_CONFIG_HOME=$W/home/.config XDG_DATA_HOME=$W/home/.local/share
PORT=$((33000 + $$ % 2000))

openssl req -x509 -newkey rsa:2048 -nodes -keyout $W/tls.key -out $W/tls.crt -days 2 -subj /CN=lhrv-test \
  >/dev/null 2>&1
CERT=$(openssl x509 -in $W/tls.crt -noout -fingerprint -sha256 | sed 's/.*=//; s/://g')
openssl req -x509 -newkey rsa:2048 -nodes -keyout $W/other.key -out $W/other.crt -days 2 -subj /CN=other \
  >/dev/null 2>&1
WRONG=$(openssl x509 -in $W/other.crt -noout -fingerprint -sha256 | sed 's/.*=//; s/://g')

export W PORT CERT WRONG MODE HERE BIN
dbus-run-session -- sh -eu -c '
  GRD=/usr/libexec/gnome-remote-desktop-daemon
  if [ "$MODE" = headless ]; then
    G="grdctl --headless"
    GS="env GSETTINGS_BACKEND=keyfile"
    SCHEMA=org.gnome.desktop.remote-desktop.rdp.headless
  else
    GS=env
    SCHEMA=org.gnome.desktop.remote-desktop.rdp
    G="grdctl"
    # user mode keeps credentials in the Secret Service: an unencrypted login keyring (no prompt), and the daemon
    # without capabilities (as root with full ones it aborts trying to drop them)
    mkdir -p $HOME/.cache $XDG_DATA_HOME/keyrings
    printf "[keyring]\ndisplay-name=login\nctime=0\nmtime=0\nlock-on-idle=false\nlock-after=false\n" \
      > $XDG_DATA_HOME/keyrings/login.keyring
    printf login > $XDG_DATA_HOME/keyrings/default
    setpriv --inh-caps=-all --bounding-set=-all gnome-keyring-daemon --start --components=secrets >/dev/null
    gsettings set org.gnome.desktop.remote-desktop.rdp screen-share-mode mirror-primary
  fi
  $G rdp set-tls-cert $W/tls.crt || { echo "set-tls-cert failed"; openssl x509 -in $W/tls.crt -noout -subject; }
  $G rdp set-tls-key $W/tls.key
  $G rdp set-port $PORT
  $G rdp disable-port-negotiation
  $G rdp disable-view-only
  $G rdp set-credentials hopper "s3cret pass"
  # grdctl enables the systemd unit before it sets the key, and there is no systemd here: set the key directly,
  # through the backend the daemon reads (headless grd forces the keyfile backend).
  $GS gsettings set $SCHEMA enable true
  # mutter streams the screen to grd through PipeWire
  pipewire >$W/pipewire.log 2>&1 &
  echo $! >> $W/pids
  for i in $(seq 50); do [ -S $XDG_RUNTIME_DIR/pipewire-0 ] && break; sleep 0.1; done
  # the session manager links the grd stream to the mutter screencast node
  wireplumber >$W/wireplumber.log 2>&1 &
  echo $! >> $W/pids
  # headless: grd adds the session monitor itself (extend), so the host starts with none and the helper window is
  # opened by the test once that monitor exists; mirror: grd mirrors a monitor mutter already has.
  if [ "$MODE" = headless ]; then VMON=; else VMON="--virtual-monitor 1280x800"; fi
  mutter --headless --no-x11 --wayland-display=wl-host $VMON >$W/mutter.log 2>&1 &
  echo $! >> $W/pids
  for i in $(seq 100); do [ -S $XDG_RUNTIME_DIR/wl-host ] && break; sleep 0.1; done
  if [ "$MODE" = headless ]; then G_MESSAGES_DEBUG=all $GRD --headless >$W/grd.log 2>&1 & else G_MESSAGES_DEBUG=all $GRD >$W/grd.log 2>&1 & fi
  echo $! >> $W/pids
  HELPER="env WAYLAND_DISPLAY=wl-host GDK_BACKEND=wayland python3 $HERE/host-helper.py $W/host"
  if [ "$MODE" = mirror ]; then
    $HELPER >$W/helper.log 2>&1 &
    echo $! >> $W/pids
    for i in $(seq 100); do [ -f $W/host/ready ] && break; sleep 0.1; done
    [ -f $W/host/ready ] || { echo "helper not ready"; tail -5 $W/helper.log; exit 1; }
    HELPER=
  fi
  for i in $(seq 100); do ss -ltn | grep -q ":$PORT " && break; sleep 0.1; done
  ss -ltn | grep -q ":$PORT " || { echo "grd not listening"; cat $XDG_CONFIG_HOME/glib-2.0/settings/keyfile; grep -v "^$" $W/grd.log | tail -20; exit 1; }
  socat UNIX-LISTEN:$W/rdp.sock,fork TCP:127.0.0.1:$PORT >$W/socat.log 2>&1 &
  SOCAT=$!
  echo $SOCAT >> $W/pids
  Xvfb :$((90 + $$ % 9)) -screen 0 2400x1600x24 -nolisten tcp >$W/xvfb.log 2>&1 &
  echo $! >> $W/pids
  export DISPLAY=:$((90 + $$ % 9))
  sleep 0.5
  LHRV_TCP=127.0.0.1:$PORT LHRV_SOCK=$W/rdp.sock LHRV_USER=hopper LHRV_PASS="s3cret pass" LHRV_CERT=$CERT \
  LHRV_WRONG_CERT=$WRONG LHRV_HOST=$W/host LHRV_SOCAT=$SOCAT LHRV_MODE=$MODE \
  LHRV_HELPER="$HELPER" LHRV_HELPER_LOG=$W/helper.log \
  GDK_BACKEND=x11 GSK_RENDERER=${GSK_RENDERER:-ngl} $BIN
' || { rc=$?; echo "--- grd log"; tail -15 $W/grd.log; echo "--- mutter log"; tail -5 $W/mutter.log; exit $rc; }
