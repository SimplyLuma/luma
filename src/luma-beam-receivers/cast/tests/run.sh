#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# In the luma-beam-web e2e image, with src/ mounted at /repo-src:
#   run.sh  -> starts a sender, serves the Cast receiver with the shared receiver modules,
#              and joins through the harness's stand-in for the Cast channel.
set -euo pipefail
web=/repo-src/luma-beam-web; cast=/repo-src/luma-beam-receivers/cast
site=$(mktemp -d); log=$(mktemp)
cp "$cast/cast.mjs" "$cast/cast.css" "$cast/tests/harness.html" "$web/web/receiver.mjs" "$web/web/beam-crypto.mjs" "$site/"
(cd "$site" && python3 -m http.server 47900 --bind 127.0.0.1 >/dev/null 2>&1) &
http=$!
PYTHONPATH=$web python3 "$web/bin/luma-beam-web" serve --source test --approve auto --code 135790 --port 47901 \
  --host 127.0.0.1 --no-advertise --allow-origin http://127.0.0.1:47900 </dev/null >"$log" 2>&1 &
sender=$!
trap 'kill $http $sender 2>/dev/null || true' EXIT
for _ in $(seq 50); do grep -q '"event": "room"' "$log" && break; sleep 0.2; done
cd /opt/e2e && cp "$cast/tests/cast.test.mjs" .
status=0
node cast.test.mjs "http://127.0.0.1:47900/harness.html?ws=ws://127.0.0.1:47901/beam/ws&code=135790" || status=$?
grep -v '"input"' "$log"
exit $status
