#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Two computers of one account with a line between them, in two containers. Everything both of them run is ours.
#   rig.sh test [clean|bad]   a window crosses, is typed in, the line drops and returns, the viewer locks, it comes back
#   rig.sh up [clean|bad]     only start them; rig.sh do pc|surface CMD…; rig.sh line clean|bad|cut; rig.sh down
# Needs podman, the image $IMAGE (Fedora with GNOME Shell and GTK 4), and in $W: bin/luma-borrowd, bin/liblbp.so and
# mutter/ (files of the patched Mutter, laid over /). VIEW: another luma-borrow-view than the rig's own (path in $W as /w/…).
set -u
W=${W:-/srv/ssd-build/borrow-c/rig} IMAGE=${IMAGE:-localhost/borrow-rig:1} P=${P:-borrow-c}
here=$(cd "$(dirname "$0")" && pwd)
pod() { timeout "${T:-60}" podman "$@" </dev/null; }

line() {
  for m in pc surface; do
    pod exec $P-$m tc qdisc del dev eth0 root 2>/dev/null
    case $1 in
      bad) pod exec $P-$m tc qdisc add dev eth0 root netem delay 40ms loss 2% rate 5mbit limit 200 ;;
      cut) pod exec $P-$m tc qdisc add dev eth0 root netem loss 100% ;;
      clean) ;;
      *) echo "line clean|bad|cut"; return 2 ;;
    esac || return 1
  done
}

down() { pod rm -f -t 1 $P-pc $P-surface >/dev/null 2>&1; }

up() {
  down
  mkdir -p "$W/out"; rm -rf "$W/out/"*; install -m755 "$here"/{machine.sh,account.py,view.py,run.py} "$W/" || return 1
  for m in pc surface; do
    pod run -d --name $P-$m --hostname $m --cap-add NET_ADMIN --security-opt label=disable --shm-size 1g -v "$W:/w" "$IMAGE" sleep infinity >/dev/null || return 1
  done
  for m in pc surface; do pod inspect $P-$m --format '{{.NetworkSettings.IPAddress}}' > "$W/out/$m.ip" || return 1; [ -s "$W/out/$m.ip" ] || return 1; done
  for m in pc surface; do timeout 60 podman exec -d -e VIEW="${VIEW:-}" $P-$m bash /w/machine.sh $m </dev/null; done
  for m in pc surface; do
    for _ in $(seq 60); do [ -e "$W/out/$m.ready" ] && break; sleep .5; done
    [ -e "$W/out/$m.ready" ] || { echo "$m did not start:"; tail -5 "$W/out/$m.log"; return 1; }
  done
  line "$1"
}

run() { m=$1; shift; T=${T:-300} pod exec -e XDG_RUNTIME_DIR=/tmp/run -e DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/run/bus -e WAYLAND_DISPLAY=wayland-0 $P-$m "$@"; }

case "${1:-}" in
  up) up "${2:-clean}" ;;
  down) down ;;
  line) line "${2:-}" ;;
  do) shift; run "$@" ;;
  test)
    up "${2:-clean}" || exit 1
    # The steps run here, because they cut the line and look at both sides.
    timeout 280 python3 "$here/run.py" "$W" "$P" "$here/rig.sh" "${2:-clean}" </dev/null; rc=$?
    [ $rc = 0 ] || for m in pc surface; do echo "--- $m"; grep -v "^$" "$W/out/$m-borrowd.log" | tail -12 | cut -c1-220; done
    [ -n "${KEEP:-}" ] || down
    exit $rc ;;
  *) sed -n 3,9p "$0"; exit 2 ;;
esac
