#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Runs inside the e2e container with the source tree at /src (src/luma-beam-web).
# Usage: run.sh [SECONDS] [EXTRA luma-beam-web serve ARGS...]
set -euo pipefail
seconds=${1:-20}; shift || true
log=$(mktemp)
code=482913
PYTHONPATH=/src python3 /src/bin/luma-beam-web serve --source probe --approve auto --code "$code" \
  --port 0 --no-advertise --allow-input --host 127.0.0.1 "$@" </dev/null >"$log" 2>&1 &
sender=$!
trap 'kill $sender 2>/dev/null || true' EXIT
for _ in $(seq 50); do grep -q '"event": "room"' "$log" && break; sleep 0.2; done
url=$(python3 -c 'import json,sys; print(next(json.loads(l)["url"] for l in open(sys.argv[1]) if "\"room\"" in l))' "$log")
cd /opt/e2e
cp /src/tests/e2e/receive.mjs .
status=0
node receive.mjs "$url" "$code" "$seconds" || status=$?
hls=$(python3 -c 'import json,sys; print(next((json.loads(l).get("hls", "") for l in open(sys.argv[1]) if "\"room\"" in l), ""))' "$log")
if [ -n "$hls" ]; then
  echo "--- hls"
  python3 /src/tests/e2e/hls_check.py "$hls" 8 || status=$?
  bad=${hls%/index.m3u8}x/index.m3u8
  [ "$(curl -s -o /dev/null -w '%{http_code}' "$bad")" = 404 ] || { echo "HLS without the token was served"; status=1; }
fi
echo "--- sender"
cat "$log"
python3 - "$log" <<'PY'
import json, sys
events = [json.loads(l) for l in open(sys.argv[1]) if l.startswith("{")]
kinds = [e["event"] for e in events]
inputs = [e for e in events if e["event"] == "input"]
assert "receiver-joined" in kinds, kinds
assert any(e["k"] == "pointer" and e["e"] == "down" for e in inputs), inputs
assert any(e["k"] == "key" and e["code"] == "KeyA" for e in inputs), inputs
assert "error" not in kinds, [e for e in events if e["event"] == "error"]
print("sender checks: ok")
PY
exit $status
