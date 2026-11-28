#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Google Cast end to end, without any real device: Open Screen's cast_receiver
# (developer credentials generated here) on this container's network, the Google
# Cast backend and luma-cast inside session.sh's headless GNOME Shell.
#
#   googlecast.sh <out-dir>
# Env: OPENSCREEN_OUT (default /build/openscreen-ws/openscreen/out/Default), CAST_SRC.
set -u
OUT=$1
SRC=${CAST_SRC:-/work/repo}
OS=${OPENSCREEN_OUT:-/build/openscreen-ws/openscreen/out/Default}
mkdir -p "$OUT"
CREDS=$(mktemp -d /tmp/cast-creds.XXXX)

IFACE=$(ls /sys/class/net | grep -v '^lo$' | head -1)
ADDR=$(python3 -c "import socket,fcntl,struct,sys
s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
print(socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack('256s', sys.argv[1][:15].encode()))[20:24]))" "$IFACE")
echo "receiver interface $IFACE $ADDR"

(cd "$CREDS" && "$OS/cast_receiver" -g >/dev/null 2>&1)
test -f "$CREDS/generated_root_cast_receiver.crt" || { echo "credential generation failed"; exit 1; }

"$OS/cast_receiver" -x -f "Luma Test Receiver" -d "$CREDS/generated_root_cast_receiver.crt" \
  -p "$CREDS/generated_root_cast_receiver.key" "$IFACE" > "$OUT/cast_receiver.log" 2>&1 &
RECEIVER=$!
trap 'kill $RECEIVER 2>/dev/null; rm -rf "$CREDS"' EXIT
for i in $(seq 1 50); do
  python3 -c "import socket; socket.create_connection(('$ADDR', 8010), 0.2)" 2>/dev/null && break
  sleep 0.2
done

export LUMA_CAST_GOOGLECAST_TESTING=1
# The backend is built on the shared helper (luma-cast-backend-common): use the source tree's copy
# and interface description unless GC_BACKEND tests an installed package.
if [ -z "${GC_BACKEND:-}" ]; then
  export PYTHONPATH=$SRC/src/luma-cast/backends/common${PYTHONPATH:+:$PYTHONPATH}
  export LUMA_CAST_BACKEND_XML=$SRC/src/luma-cast/data/dbus/org.projectluma.Cast1.Backend.xml
fi
export LUMA_CAST_GOOGLECAST_TRUST_STORE=$CREDS/generated_root_cast_receiver.crt
# GC_SENDER / GC_BACKEND test the files from an extracted RPM instead of the build tree.
export LUMA_CAST_GOOGLECAST_SENDER=${GC_SENDER:-$OS/luma-cast-googlecast-sender}
export LUMA_CAST_GOOGLECAST_ENDPOINTS="[{\"id\": \"0123456789abcdef0123456789abcdef\", \"name\": \"Luma Test Receiver\", \"address\": \"$ADDR\", \"port\": 8010}]"
export LUMA_CAST_BACKEND_DIRS=$OUT/backends
mkdir -p "$OUT/backends"
cp "$SRC/src/luma-cast/backends/googlecast/data/googlecast.backend" "$OUT/backends/"

export CAST_EXTRA_BACKEND=${GC_BACKEND:-"python3 $SRC/src/luma-cast/backends/googlecast/luma_cast_googlecast.py"}
bash "$SRC/tests/luma-cast/headless/session.sh" "$OUT" bash -c '
  luma() { python3 -m luma_cast.cli "$@"; }
  luma list --wait 3
  timeout 60 python3 -m luma_cast.cli start "Luma Test Receiver" --mode screen --audio local
  sleep 12
  luma status
  luma stop
  sleep 3
'
status=$?
# Open Screen's cast_receiver does not always exit on SIGTERM: give it 5 s, then kill it.
kill $RECEIVER 2>/dev/null
for i in $(seq 1 50); do kill -0 $RECEIVER 2>/dev/null || break; sleep 0.1; done
kill -KILL $RECEIVER 2>/dev/null
wait $RECEIVER 2>/dev/null

# The dummy player logs one line per decoded frame: "[SSRC n] [KEY ]F<id> at <us> µs, <n> bytes".
frames=$(grep -cE "\[SSRC [0-9]+\] (KEY )?F[0-9]+ at .* bytes$" "$OUT/cast_receiver.log" || true)
keyframes=$(grep -cE "\[SSRC [0-9]+\] KEY F[0-9]+ at " "$OUT/cast_receiver.log" || true)
negotiated=$(grep -c "negotiated" "$OUT/googlecast.log" || true)
python3 - "$OUT" "$frames" "$keyframes" "$negotiated" <<'PY'
import json, sys
out, frames, keys, negotiated = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
result = {"googlecast_mirror": {"pass": frames >= 100 and keys >= 1 and negotiated >= 1,
                                "frames_at_receiver": frames, "keyframes_at_receiver": keys,
                                "negotiations": negotiated}}
json.dump(result, open(f"{out}/results.json", "w"), indent=1)
print(json.dumps(result))
PY
