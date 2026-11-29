#!/bin/bash
# Two headless GNOME Shells (stock Fedora 44 Shell/Mutter) in two containers on one podman network, each with
# luma-glide. Shell A arms its right edge to B, a RemoteDesktop virtual pointer pushes into the capture barrier
# (the same path the Shell's nudge takes), then moves, clicks and types; B's log must show the injection.
# Run on luma-build from the project dir: tests/two-shells.sh BINARY
set -euo pipefail
bin=$(realpath "$1"); here=$(cd "$(dirname "$0")" && pwd)
img=${IMG:-localhost/luma-clipboard-shell:f44}
podman network exists glide-net || podman network create --subnet 10.89.47.0/24 glide-net >/dev/null
for n in a b; do podman rm -f glide-$n >/dev/null 2>&1 || true; done
ip() { [ "$1" = a ] && echo 10.89.47.10 || echo 10.89.47.11; }
for n in a b; do
  podman run -d --name glide-$n --network glide-net --ip "$(ip $n)" -v "$bin":/usr/local/bin/luma-glide:ro,z \
    -v "$here":/t:ro,z -e LUMA_GLIDE_DEBUG=1 "$img" bash /t/shell-session.sh >/dev/null
done
sleep 8
for n in a b; do podman exec glide-$n luma-glide pubkey > /tmp/glide-key-$n; done
for n in a b; do
  o=$([ $n = a ] && echo b || echo a)
  podman exec -i glide-$n sh -c 'mkdir -p /root/.config/luma-glide && cat > /root/.config/luma-glide/peers.json' <<J
{"me":{"device":"$n","name":"Shell $n"},"peers":[{"device":"$o","name":"Shell $o","class":"computer","addr":"$(ip $o):47120","pubkey":"$(cat /tmp/glide-key-$o)"}]}
J
done
sleep 3
for n in a b; do  # the Shell's Crossed signals: halo at both ends of each crossing
  podman exec -d glide-$n sh -c ". /tmp/bus.env; exec dbus-monitor --session \"type='signal',interface='org.projectluma.Glide1',member='Crossed'\" > /tmp/crossed.log"
done
podman exec glide-a sh -c '. /tmp/bus.env; timeout 20 luma-glide start b right && echo START-OK'
podman exec glide-a sh -c '. /tmp/bus.env; python3 /t/push.py'
sleep 1
podman exec glide-a sh -c '. /tmp/bus.env; luma-glide status; luma-glide stats'
echo "--- A"; podman exec glide-a cat /tmp/glide.log | tail -15
echo "--- B"; podman exec glide-b cat /tmp/glide.log | grep -v "inject event" | tail -15
podman exec glide-b sh -c 'grep -c "inject key\|inject button" /tmp/glide.log || true'
crossed() { podman exec glide-$1 sh -c "grep -A1 'member=Crossed' /tmp/crossed.log | sed -n 's/^ *string \"\(.*\)\"/\1/p' | xargs"; }
ca=$(crossed a); cb=$(crossed b)
echo "Crossed A: $ca / B: $cb"
[ "$ca" = "out home" ] && [ "$cb" = "in out" ] && echo CROSSED-OK || echo CROSSED-FAIL
podman exec glide-a grep -q "target silent" /tmp/glide.log && echo SILENCE-FAIL || echo SILENCE-OK
[ -n "${KEEP:-}" ] || for n in a b; do podman rm -f glide-$n >/dev/null; done
