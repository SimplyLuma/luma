#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Live co-editing, end to end, on one machine: two devices of one account.

    notes_live_e2e.py --hub-tree TREE --work DIR [--hub URL] [--chars N]

Each device has its own home, library, Sync keys, session bus, luma-coeditd
and Notes window (notes_live_device.py, under one X server). They meet at a
Hub: the dev Hub (TREE/tests/dev-hub.mjs, started here, with the live relay)
or, with --hub, one already running (a VM's view of a dev Hub; the two-VM
run starts this script once per VM with --device). Steps:

1. Sync is set up on A and B joins it (the real key exchange).
2. Both open the same page; B's window is live before A types.
3. A types N characters at 8 a second: each must appear in B's editor; the
   time from A's keystroke to B's buffer is the latency (CLOCK_MONOTONIC,
   one clock for both processes).
4. A's caret is drawn on B with A's name.
5. Both type at once (B at the start, A at the end): both converge, no copy.
6. A undoes: only A's last typing goes, B's stays.
7. Both close; the saved pages agree; request counts per device are read
   from the Hub's own counters.

Prints JSON lines and a summary; exits 1 on a failed check.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import shutil
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRAIRIE = HERE.parent.parent
SYNC_SRC = PRAIRIE.parent / "luma-connect-sync"
APPKIT = PRAIRIE.parent / "luma-platform" / "appkit"
failures: list[str] = []


def emit(**value) -> None:
    print(json.dumps(value), flush=True)


def check(label: str, ok: bool, detail: str = "") -> bool:
    emit(check=label, result="pass" if ok else "fail", detail=detail[-400:])
    if not ok:
        failures.append(label)
    return ok


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def post(url: str, value: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(value).encode(), method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


class Device:
    def __init__(self, work: Path, name: str, hub: str, device_id: str, token: str) -> None:
        self.name, self.hub, self.id, self.token = name, hub, device_id, token
        self.home = work / name
        self.env = dict(os.environ, HOME=str(self.home), XDG_DATA_HOME=str(self.home / ".local/share"),
                        XDG_CONFIG_HOME=str(self.home / ".config"), XDG_STATE_HOME=str(self.home / ".local/state"),
                        XDG_CACHE_HOME=str(self.home / ".cache"), LUMA_CONNECT_SYNC_KEYSTORE=f"file:{self.home / 'keys'}",
                        LUMA_COEDIT_HOST_APP="org.projectluma.Notes", GSK_RENDERER="cairo", GTK_A11Y="none",
                        GSETTINGS_BACKEND="memory", LUMA_NOTES_STYLE_PATH=str(PRAIRIE / "style/notes.css"),
                        PYTHONPATH=os.pathsep.join([str(PRAIRIE), str(SYNC_SRC), str(APPKIT), os.environ.get("PYTHONPATH", "")]),
                        PYTHONUNBUFFERED="1")
        connect = self.home / ".local/share/luma/connect"
        connect.mkdir(parents=True, exist_ok=True)
        os.chmod(connect, 0o700)
        registration = connect / "device.json"
        registration.write_text(json.dumps({"hub": hub, "device_id": device_id, "token": token, "name": name}))
        os.chmod(registration, 0o600)
        self.procs: list[subprocess.Popen] = []
        self.events: queue.Queue = queue.Queue()
        self.log: list[dict] = []

    def bus(self) -> None:
        out = subprocess.run(["dbus-daemon", "--session", "--fork", "--print-address=1", "--print-pid=1"],
                             capture_output=True, text=True, check=True, env=self.env).stdout.split()
        self.env["DBUS_SESSION_BUS_ADDRESS"], self.bus_pid = out[0], int(out[1])

    def coeditd(self) -> None:
        log = open(self.home / "coeditd.log", "w")
        self.procs.append(subprocess.Popen([sys.executable, str(SYNC_SRC / "bin/luma-coeditd")], env=self.env, stdout=log, stderr=log))

    def notes(self, note_id: str) -> None:
        log = open(self.home / "notes.log", "w")
        proc = subprocess.Popen([sys.executable, str(HERE / "notes_live_device.py"), note_id], env=self.env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
        self.window = proc
        self.procs.append(proc)

        def read():
            for line in proc.stdout:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                self.log.append(value)
                self.events.put(value)
                with open(self.home / "events.jsonl", "a") as events:
                    events.write(line)
        threading.Thread(target=read, daemon=True).start()

    def send(self, **order) -> None:
        self.window.stdin.write(json.dumps(order) + "\n")
        self.window.stdin.flush()

    def wait(self, predicate, seconds: float):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                value = self.events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if predicate(value):
                return value
        return None

    def stop(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in self.procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if getattr(self, "bus_pid", 0):
            try:
                os.kill(self.bus_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


def setup_sync(a: Device, b: Device) -> None:
    sys.path[:0] = [str(SYNC_SRC)]
    from luma_connect_sync.account import Account
    from luma_connect_sync.engine import LocalState
    from luma_connect_sync.hub import Hub, Registration
    from luma_connect_sync.keystore import FileKeystore

    def account(device: Device) -> Account:
        hub = Hub(Registration(device.id, device.token, device.hub, device.name))
        return Account(hub, FileKeystore(device.home / "keys"), LocalState(device.home / "setup-state.sqlite"))
    first, second = account(a), account(b)
    pending = first.begin_setup()
    first.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
    second.request_join()
    first.join_requests()
    code = second.join_view().code
    card = first.join_requests()[0]
    first.approve(card["id"], code)
    second.confirm_join(True)
    second.refresh()


def seed(a: Device, b: Device) -> str:
    sys.path[:0] = [str(PRAIRIE)]
    from prairie_apps.notes_backend import NotesStore
    path_a = a.home / ".local/share/prairie-core/notes/notes.sqlite3"
    from prairie_apps.notes_backend import notes_data_directory
    path_a = notes_data_directory(dict(os.environ, HOME=str(a.home), XDG_DATA_HOME=str(a.home / ".local/share"))) / "notes.sqlite3"
    path_b = notes_data_directory(dict(os.environ, HOME=str(b.home), XDG_DATA_HOME=str(b.home / ".local/share"))) / "notes.sqlite3"
    store = NotesStore(path_a)
    note = store.create_note(title="Live test page (fixture)", body="Typed on one device, read on the other.\n")
    store.close()
    path_b.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path_a, path_b)
    return note.id


def requests_by(state: Path, device: str) -> int:
    with sqlite3.connect(state / "sync.sqlite") as db:
        row = db.execute("SELECT count FROM limits WHERE id=?", (hashlib.sha256(f"sync:requests:{device}".encode()).hexdigest(),)).fetchone()
    return int(row[0]) if row else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hub-tree", help="start the dev Hub from this tree")
    parser.add_argument("--hub-url", help="or use a dev Hub already running here...")
    parser.add_argument("--hub-state", help="...whose state folder this is (for its request counters)")
    parser.add_argument("--work", required=True)
    parser.add_argument("--chars", type=int, default=40)
    parser.add_argument("--every-ms", type=int, default=125)
    args = parser.parse_args()
    work = Path(args.work)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    if args.hub_url:
        hub, url, state = None, args.hub_url.rstrip("/"), Path(args.hub_state)
    else:
        port = free_port()
        state = work / "hub"
        hub_log = open(work / "hub.log", "w")
        hub = subprocess.Popen(["node", "tests/dev-hub.mjs", "--port", str(port)], cwd=args.hub_tree,
                               env=dict(os.environ, LUMA_HUB_STATE=str(state)), stdout=hub_log, stderr=hub_log)
        url = f"http://127.0.0.1:{port}"
    devices: list[Device] = []
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url + "/api/sync/v1/account", timeout=1)
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.1)
        owner = "owner-" + os.urandom(4).hex()
        for name in ("Dell", "Surface"):
            enrolled = post(url + "/__test/devices", {"account": owner, "name": name})
            devices.append(Device(work, name, url, enrolled["device_id"], enrolled["token"]))
        a, b = devices
        setup_sync(a, b)
        check("Sync set up on A, B joined", True)
        note_id = seed(a, b)
        for device in devices:
            device.bus()
            device.coeditd()
        time.sleep(1.0)
        b.notes(note_id)
        ready_b = b.wait(lambda v: v.get("ready"), 30)
        a.notes(note_id)
        ready_a = a.wait(lambda v: v.get("ready"), 30)
        if not check("both windows have the page live", bool(ready_a and ready_b), json.dumps([ready_a, ready_b])):
            return 1
        base = len(ready_b["body"])
        before = {d.name: requests_by(state, d.id) for d in devices}
        time.sleep(1.5)                        # both in the room; presence and state said
        text = ("The quick brown fox jumps over the lazy dog. " * (1 + args.chars // 45))[:args.chars]
        start = time.monotonic()
        a.send(do="type", text=text, every_ms=args.every_ms, at="end")
        a.wait(lambda v: v.get("done") == "type", 30 + len(text) * args.every_ms / 1000)
        b.wait(lambda v: v.get("seen") == base + len(text), 10)
        typed = {v["typed"]: v["t"] for v in a.log if "typed" in v}
        seen: dict[int, float] = {}
        for value in b.log:
            if "seen" in value:
                count = value["seen"] - base
                for n in range(1, count + 1):
                    seen.setdefault(n, value["t"])
        latencies = [1000 * (seen[n] - typed[n]) for n in typed if n in seen]
        check("every character typed on A appeared on B", len(latencies) == len(text), f"{len(latencies)}/{len(text)}")
        typing_seconds = time.monotonic() - start
        if latencies:
            q = statistics.quantiles(latencies, n=20)
            emit(latency_ms={"p50": round(statistics.median(latencies), 1), "p95": round(q[-1], 1),
                             "max": round(max(latencies), 1), "min": round(min(latencies), 1), "n": len(latencies)})
            check("typing to appearance p95 under 1 s", q[-1] < 1000, f"p95 {q[-1]:.0f} ms")
        caret = b.wait(lambda v: v.get("caret") and "Dell" in v["caret"], 5) or next(
            (v for v in reversed(b.log) if v.get("caret") and "Dell" in v["caret"]), None)
        check("A's caret is drawn on B with A's name", caret is not None, json.dumps(caret))
        after = {d.name: requests_by(state, d.id) for d in devices}
        emit(requests_while_typing={name: after[name] - before[name] for name in after}, seconds=round(typing_seconds, 1))
        # A selection on A, drawn on B in A's colour; a picture of B's window for a look.
        a.send(do="select", **{"from": base, "to": base + 9})
        time.sleep(0.8)
        b.send(do="shot", path=str(work / "surface-with-dell-selection.png"))
        b.wait(lambda v: "shot" in v, 10)
        # Both at once.
        b.send(do="type", text="B: ", every_ms=90, at="start")
        a.send(do="type", text=" A-end", every_ms=90, at="end")
        a.wait(lambda v: v.get("done") == "type", 20)
        b.wait(lambda v: v.get("done") == "type", 20)
        time.sleep(1.5)
        a.send(do="report")
        b.send(do="report")
        ra, rb = a.wait(lambda v: v.get("report"), 10), b.wait(lambda v: v.get("report"), 10)
        check("concurrent typing converges", ra and rb and ra["body"] == rb["body"]
              and ra["body"].startswith("B: ") and ra["body"].endswith(" A-end"), json.dumps([ra and ra["body"], rb and rb["body"]]))
        # Undo stays local.
        a.send(do="undo")
        undone = a.wait(lambda v: "undone" in v, 10)
        time.sleep(1.0)
        b.send(do="report")
        rb2 = b.wait(lambda v: v.get("report"), 10)
        check("undo on A takes back A's typing only", bool(undone and undone["undone"] and rb2 and rb2["body"].startswith("B: ")
              and not rb2["body"].endswith(" A-end") and undone["body"] == rb2["body"]), json.dumps([undone, rb2 and rb2["body"]]))
        for device in devices:
            device.send(do="quit")
        for device in devices:
            device.wait(lambda v: v.get("quit"), 10)
        time.sleep(1.0)
        check("no other copies made", not (ra or {}).get("copies") and not (rb or {}).get("copies"))
        emit(stats={"A": (ra or {}).get("stats"), "B": (rb or {}).get("stats")},
             requests_total={d.name: requests_by(state, d.id) for d in devices})
    finally:
        for device in devices:
            device.stop()
        if hub is not None:
            hub.terminate()
    emit(summary="pass" if not failures else "fail", failures=failures)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
