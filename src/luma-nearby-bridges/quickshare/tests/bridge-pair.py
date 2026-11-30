#!/usr/bin/env python3
"""Two bridges on one LAN: B discovers A, sends a file, A's host accepts, checks bytes. Usage: bridge-pair.py <binary>

Quick Share ignores peers on its own IP, so each bridge needs its own address: set BRIDGE_WRAP to a command
prefix that starts it in its own network namespace (e.g. a podman run), with TMPDIR visible at the same path."""
import json, os, shlex, subprocess, sys, tempfile, threading, queue, time, hashlib

binary = sys.argv[1]
root = tempfile.mkdtemp()

def bridge(tag, name):
    staging = os.path.join(root, tag); os.mkdir(staging, 0o700)
    p = subprocess.Popen(shlex.split(os.environ.get("BRIDGE_WRAP", "")) + [binary, "--staging", staging], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=open(os.path.join(root, tag + ".log"), "w"), text=True, bufsize=1)
    q = queue.Queue()
    threading.Thread(target=lambda: [q.put(json.loads(l)) for l in p.stdout], daemon=True).start()
    send = lambda m: (p.stdin.write(json.dumps(m) + "\n"), p.stdin.flush())
    return p, q, send, staging

def wait(q, pred, what, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            ev = q.get(timeout=end - time.time())
        except queue.Empty:
            break
        print("  <-", json.dumps(ev)[:200])
        if pred(ev):
            return ev
    sys.exit(f"FAIL: no {what} within {timeout}s (logs in {root})")

pa, qa, sa, sta = bridge("a", "Pair A")
pb, qb, sb, stb = bridge("b", "Pair B")
sa({"op": "start", "v": 1, "name": "Pair A", "kind": "computer", "receive": True})
sb({"op": "start", "v": 1, "name": "Pair B", "kind": "phone", "receive": False})
wait(qa, lambda e: e.get("ev") == "ready", "ready A", 180); wait(qb, lambda e: e.get("ev") == "ready", "ready B", 180)
sb({"op": "discover", "on": True})
peer = wait(qb, lambda e: e.get("ev") == "peer" and e["peer"]["name"] == "Pair A", "peer Pair A")["peer"]
payload = os.urandom(3 * 1024 * 1024 + 17)
src = os.path.join(root, "payload.bin"); open(src, "wb").write(payload)
sb({"op": "send", "id": "t1", "peer": peer["id"],
    "items": [{"path": src, "name": "payload.bin", "mime": "application/octet-stream", "size": len(payload)}]})
offer = wait(qa, lambda e: e.get("ev") == "offer", "offer at A")
assert offer["peer"]["name"] == "Pair B" and offer["peer"]["kind"] == "phone", offer
assert offer["items"][0]["name"] == "payload.bin", offer
sa({"op": "answer", "id": offer["id"], "decision": "accept"})
rec = wait(qa, lambda e: e.get("ev") == "received", "received at A")
got = open(os.path.join(sta, rec["files"][0]["path"]), "rb").read()
assert hashlib.sha256(got).digest() == hashlib.sha256(payload).digest(), "payload differs"
wait(qb, lambda e: e.get("ev") == "done" and e["id"] == "t1", "done at B")
# Decline path.
sb({"op": "send", "id": "t2", "peer": peer["id"], "items": [{"path": src, "name": "payload.bin"}]})
offer = wait(qa, lambda e: e.get("ev") == "offer", "second offer")
sa({"op": "answer", "id": offer["id"], "decision": "decline"})
d = wait(qb, lambda e: e.get("ev") == "done" and e["id"] == "t2", "done t2")
assert d["outcome"] == "declined", d
for p in (pa, pb):
    p.stdin.close(); p.wait(timeout=15)
print("PASS: discover, send 3 MiB, accept, bytes match; decline reported as declined; clean exit on EOF")
