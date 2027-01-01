# SPDX-License-Identifier: Apache-2.0
"""luma-nearby-hand daemon: org.projectluma.Nearby1.Hand on the session bus.

The Hand host until luma-nearbyd serves Hand over its own sessions: Hand/1 on the stand-in transport
(protocol.md §8), Hand peer discovery, the bridge/1 supervisor (docs/nearby/bridges.md) and one merged peer list
for the Shell and the share sheet.
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import settle  # noqa: E402
from .beam import Beam, open_to_more  # noqa: E402
from .hand import REACHES, Receiver, Sender, State, safe_name, unique_path  # noqa: E402
from .i18n import _  # noqa: E402
from .transport import Identity, TlsTransport, recv_frame  # noqa: E402

BUS_NAME = "org.projectluma.Nearby1.Hand"
OBJECT_PATH = "/org/projectluma/Nearby1"
INTERFACE = "org.projectluma.Nearby1.Hand"
ERROR = "org.projectluma.Nearby1.Hand.Error."
GROUP, DPORT, PORT = "239.255.53.31", 53531, 53532
ANNOUNCE_SECONDS, PEER_SECONDS, PROBE_SECONDS = 2, 8, 300
ASK_SECONDS = 110  # the sender's control stream times out at 120 s
BRIDGES = ("quickshare", "localsend", "airdrop")
ROUTES = ("hand",) + BRIDGES
# All that an app in a sandbox may call: what the share sheet needs to send. Who can send to this device, and what it
# takes, is for the Shell, Settings and the command line.
SANDBOXED_MAY = ("StartDiscovery", "StopDiscovery", "GetPeers", "Send", "Cancel")
TRUST_ORDER = {"my-device": 0, "contact": 1, "everyone": 2}
KINDS = ("phone", "tablet", "computer", "tv", "unknown")


def log(msg: str) -> None:
    print(f"luma-nearby-hand: {msg}", file=sys.stderr, flush=True)


def sandboxed(pid: int, proc: Path = Path("/proc")) -> bool:
    """As luma-nearbyd tells (dbus.rs): Flatpak's proxy, which calls for the app, has the app's .flatpak-info."""
    try:
        if (proc / str(pid) / "root/.flatpak-info").exists():
            return True
        cgroup = (proc / str(pid) / "cgroup").read_text()
    except OSError:
        return True  # gone, or it can't be told
    return "app-flatpak-" in cgroup or "/snap." in cgroup


def interface_xml() -> str:
    for d in (Path(__file__).resolve().parents[1] / "data" / "dbus", Path("/usr/share/dbus-1/interfaces")):
        p = d / f"{INTERFACE}.xml"
        if p.exists():
            return p.read_text()
    raise FileNotFoundError(f"{INTERFACE}.xml")


def detect_form_factor() -> str:
    try:
        chassis = subprocess.run(["hostnamectl", "chassis"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        chassis = ""
    return {"handset": "phone", "watch": "phone", "tablet": "tablet"}.get(chassis, "computer")


def pretty_name() -> str:
    try:
        out = subprocess.run(["hostnamectl", "--pretty"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return out or os.uname().nodename


# ── variants ────────────────────────────────────────────────────────────────

def _s(v) -> GLib.Variant:
    return GLib.Variant("s", str(v or ""))


def v_peer(p: dict) -> dict:
    out = {"id": _s(p["id"]), "name": _s(p.get("name")), "kind": _s(p.get("kind", "unknown")),
           "trust": _s(p.get("trust", "everyone")), "verified": GLib.Variant("b", bool(p.get("verified"))),
           "route": _s(p.get("route", "hand")), "routes": GLib.Variant("as", list(p.get("routes", [])))}
    for key in ("device", "contact"):
        if p.get(key):
            out[key] = _s(p[key])
    return out


def v_offer(o: dict) -> GLib.Variant:
    items = []
    for it in o.get("items", []):
        d = {"name": _s(it.get("name")), "mime": _s(it.get("mime") or "application/octet-stream"),
             "size": GLib.Variant("t", int(it.get("size") or 0))}
        if it.get("kind"):
            d["kind"] = _s(it["kind"])
        items.append(d)
    out = {"id": _s(o["id"]), "peer": GLib.Variant("a{sv}", v_peer(o["peer"])), "items": GLib.Variant("aa{sv}", items),
           "total": GLib.Variant("t", int(o.get("total") or 0)), "preview": _s(o.get("preview")),
           "count": GLib.Variant("u", len(items))}
    if o.get("accepted"):
        out["accepted"] = GLib.Variant("b", True)
    return GLib.Variant("a{sv}", out)


def v_receipt(r: dict) -> GLib.Variant:
    out = {}
    if r.get("paths"):
        out["paths"] = GLib.Variant("as", [str(p) for p in r["paths"]])
    if r.get("texts"):
        out["texts"] = GLib.Variant("as", [str(t) for t in r["texts"]])
    for key in ("landed", "reason"):
        if r.get(key):
            out[key] = _s(r[key])
    return GLib.Variant("a{sv}", out)


def finished(id_, outcome, receipt: GLib.Variant) -> GLib.Variant:
    return GLib.Variant.new_tuple(_s(id_), _s(outcome), receipt)


# ── Hand peer discovery (stand-in, protocol.md §8) ──────────────────────────

class Discovery:
    """Announces while reach admits anyone (or a code is shown); listens while someone holds discovery.

    LUMA_NEARBY_HAND_DISCOVERY=dir:<path> swaps multicast for announce files (tests)."""

    def __init__(self, host: "Host"):
        self.host = host
        mode = os.environ.get("LUMA_NEARBY_HAND_DISCOVERY", "multicast")
        self.dir = Path(mode[4:]) if mode.startswith("dir:") else None
        self.peers: dict[tuple, dict] = {}  # (host, port) -> {"id","name","kind","seen"}
        self.probed: dict[tuple, tuple] = {}  # (host, port) -> (id | None, at)
        self.lock = threading.Lock()
        self.listen_stop: threading.Event | None = None
        threading.Thread(target=self._announce_loop, daemon=True).start()

    def announce_msg(self) -> dict | None:
        h = self.host
        public = h.state.reach == "everyone" or h.code_shown()
        if h.state.reach == "nobody" and not h.code_shown():
            return None
        msg = {"luma-hand": 1, "port": h.transport.port}
        if public:
            msg.update(id=h.ident.id, name=h.state.d["name"], kind=h.state.d["kind"])
        key = h.state.d.get("account_key")
        if key:
            import hashlib
            import hmac
            msg["token"] = hmac.new(bytes.fromhex(key), str(int(time.time() // 900)).encode(),
                                    hashlib.sha256).hexdigest()[:32]
        return msg

    def _announce_loop(self):
        sock = None
        if not self.dir:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        mine = self.dir / f"{os.getpid()}.json" if self.dir else None
        while True:
            msg = self.announce_msg()
            try:
                if self.dir:
                    if msg:
                        tmp = mine.with_suffix(".tmp")
                        tmp.write_text(json.dumps({**msg, "host": "127.0.0.1", "at": time.time()}))
                        os.replace(tmp, mine)
                    else:
                        mine.unlink(missing_ok=True)
                elif msg:
                    sock.sendto(json.dumps(msg).encode(), (GROUP, DPORT))
            except OSError:
                pass
            time.sleep(ANNOUNCE_SECONDS)

    def set_listening(self, on: bool):
        if on and not self.listen_stop:
            self.listen_stop = threading.Event()
            threading.Thread(target=self._listen_loop, args=(self.listen_stop,), daemon=True).start()
        elif not on and self.listen_stop:
            self.listen_stop.set()
            self.listen_stop = None
            with self.lock:
                self.peers.clear()
            self.host.peers_maybe_changed()

    def _listen_loop(self, stop: threading.Event):
        sock = None
        if not self.dir:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", DPORT))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                            struct.pack("4sl", socket.inet_aton(GROUP), socket.INADDR_ANY))
            sock.settimeout(1)
        try:
            while not stop.is_set():
                if self.dir:
                    for f in self.dir.glob("*.json"):
                        try:
                            msg = json.loads(f.read_text())
                        except (OSError, ValueError):
                            continue
                        if time.time() - msg.get("at", 0) < PEER_SECONDS:
                            self._seen(msg.get("host", "127.0.0.1"), msg)
                    stop.wait(1)
                else:
                    try:
                        data, addr = sock.recvfrom(4096)
                        self._seen(addr[0], json.loads(data))
                    except (socket.timeout, ValueError):
                        pass
                self._expire()
        finally:
            if sock:
                sock.close()

    def _probe(self, addr) -> str | None:
        """The id of a device that announced without one: its certificate names it."""
        cached = self.probed.get(addr)
        if cached and time.time() - cached[1] < PROBE_SECONDS:
            return cached[0]
        pid = None
        try:
            with socket.create_connection(addr, timeout=3) as raw:
                with self.host.transport.cli_ctx.wrap_socket(raw) as tls:
                    pid = TlsTransport._peer_cert_id(tls)
        except (OSError, ssl.SSLError, ValueError):
            pass
        self.probed[addr] = (pid, time.time())
        return pid

    def _seen(self, host: str, msg: dict):
        if not isinstance(msg, dict) or msg.get("luma-hand") != 1 or not isinstance(msg.get("port"), int):
            return
        addr = (host, msg["port"])
        pid = msg.get("id") if isinstance(msg.get("id"), str) else None
        named = pid is not None
        if not pid:
            pid = self._probe(addr)
        if not pid or pid == self.host.ident.id:
            return
        # Without a name the device admits only those it knows; list it only when we know it too.
        if not named and self.host.state.trust(pid) == "everyone":
            return
        kind = msg.get("kind") if msg.get("kind") in KINDS else "unknown"
        rec = {"id": pid, "name": str(msg.get("name", ""))[:64], "kind": kind, "seen": time.time()}
        with self.lock:
            old = self.peers.get(addr)
            self.peers[addr] = rec
        if not old or (old["id"], old["name"], old["kind"]) != (rec["id"], rec["name"], rec["kind"]):
            self.host.peers_maybe_changed()

    def _expire(self):
        now, gone = time.time(), False
        with self.lock:
            for addr in [a for a, p in self.peers.items() if now - p["seen"] > PEER_SECONDS]:
                del self.peers[addr]
                gone = True
        if gone:
            self.host.peers_maybe_changed()

    def snapshot(self) -> list[tuple]:
        with self.lock:
            return [(addr, dict(p)) for addr, p in self.peers.items()]


# ── bridge/1 supervisor (docs/nearby/bridges.md) ────────────────────────────

class Bridge:
    def __init__(self, host: "Host", name: str, exe: str):
        self.host, self.name, self.exe = host, name, exe
        self.proc: subprocess.Popen | None = None
        self.wlock = threading.Lock()
        self.starts: list[float] = []
        self.wanted = False
        self.receive = None
        self.discover = None
        self.peers: dict[str, dict] = {}
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        self.staging = runtime / "luma-nearby" / name
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        self.outbox = cache / "luma-nearby" / name / "out"

    def argv(self) -> list[str]:
        base = [self.exe, "--staging", str(self.staging)]
        if os.environ.get("LUMA_NEARBY_BRIDGE_SANDBOX", "1") == "0" or not shutil.which("systemd-run"):
            return base
        # ProtectHome also hides /run/user: the staging directory and the executable are bound back in.
        props = ["ProtectHome=tmpfs", f"BindPaths={self.staging}", f"BindReadOnlyPaths={self.outbox} {self.exe}",
                 "PrivateTmp=yes", "NoNewPrivileges=yes",
                 "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "SystemCallFilter=@system-service",
                 f"InaccessiblePaths=-/run/user/{os.getuid()}/bus", "PartOf=luma-nearby-hand.service"]
        out = ["systemd-run", "--user", "--pipe", "--quiet", "--collect",
               f"--unit=luma-nearby-bridge-{self.name}-{os.getpid()}-{len(self.starts)}"]
        for p in props:
            out += ["-p", p]
        return out + ["--"] + base

    def apply(self, run: bool, receive: bool, discover: bool):
        self.wanted = run
        if not run:
            self.stop()
            return
        if not self.proc:
            if not self.start(receive):
                return
        if receive != self.receive:
            self.write({"op": "reach", "receive": receive})
            self.receive = receive
        if discover != self.discover:
            self.write({"op": "discover", "on": discover})
            self.discover = discover

    def start(self, receive: bool) -> bool:
        now = time.time()
        self.starts = [t for t in self.starts if now - t < 600]
        if len(self.starts) > 3:  # the first start plus at most 3 restarts per 10 minutes
            return False
        self.starts.append(now)
        self.staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.staging, 0o700)
        self.outbox.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.proc = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                         bufsize=1)
        except OSError as e:
            log(f"{self.name}: {e}")
            return False
        self.receive, self.discover = receive, None
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        h = self.host
        self.write({"op": "start", "v": 1, "name": h.state.d["name"], "kind": h.state.d["kind"], "receive": receive})
        return True

    def stop(self):
        proc, self.proc = self.proc, None
        self.receive = self.discover = None
        if proc:
            try:
                proc.stdin.close()  # bridges exit on EOF
            except OSError:
                pass
            threading.Thread(target=self._reap, args=(proc,), daemon=True).start()
        if self.peers:
            self.peers.clear()
            self.host.peers_maybe_changed()

    @staticmethod
    def _reap(proc):
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.terminate()

    def write(self, msg: dict):
        proc = self.proc
        if not proc:
            return
        with self.wlock:
            try:
                proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as e:
                log(f"{self.name}: write: {e}")

    def _read(self, proc):
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                log(f"{self.name}: bad line from bridge")
                continue
            if isinstance(ev, dict):
                GLib.idle_add(self.host.bridge_event, self, ev)
        proc.wait()
        GLib.idle_add(self._exited, proc)

    def _exited(self, proc):
        if proc is not self.proc:
            return False
        log(f"{self.name}: exited with {proc.returncode}")
        self.proc = None
        self.receive = self.discover = None
        self.peers.clear()
        self.host.bridge_gone(self)
        self.host.peers_maybe_changed()
        if self.wanted:
            GLib.timeout_add_seconds(2, self._restart)
        return False

    def _restart(self):
        if self.wanted and not self.proc:
            self.host.apply_bridges()
        return False


# ── the host ────────────────────────────────────────────────────────────────

class Host:
    def __init__(self, state_dir: Path, form_factor: str | None, port: int, dest: Path | None):
        fresh = not (state_dir / "hand.json").exists()
        self.state = State(state_dir, form_factor or detect_form_factor())
        if form_factor or fresh:
            self.state.d["kind"] = self.state.form_factor
        self._settle()  # before anybody is answered
        # Others see the computer's name of today, not the one it had when Nearby first started.
        self.state.d["name"] = os.environ.get("LUMA_NEARBY_NAME") or pretty_name()
        self.state.save()
        self.state.on_trust = lambda: GLib.idle_add(self._trusted_changed)
        self.ident = Identity(state_dir)
        self.transport = TlsTransport(self.ident, port)
        self.receiver = Receiver(self.state, self.transport, self._ask, notify=lambda t, b: None, dest=dest,
                                 on_progress=self._recv_progress, on_accepted=self._recv_accepted,
                                 on_finished=self._recv_finished)
        self.sender = Sender(self.state, self.transport)
        self.conn: Gio.DBusConnection | None = None
        self.beam: Beam | None = None
        self.code_until = 0.0
        self.session_codes: dict[str, str] = {}  # peer id -> code for the next send (EnterCode, save "")
        self.holds: dict[str, int] = {}  # D-Bus sender -> StartDiscovery count
        self.watches: dict[str, int] = {}
        self.pending: dict[str, dict] = {}  # Hand offers waiting for Answer: {"event", "decision"}
        self.sends: dict[str, dict] = {}  # transfer id -> {"route", "cancel", "bridge", "outbox"}
        self.bridge_offers: dict[str, tuple] = {}  # D-Bus offer id -> (bridge, bridge offer id)
        self.devices: list[dict] = []
        self.alias: dict[str, dict] = {}
        self.props = self._props()
        self.revert_timer = 0
        self._arm_revert()
        bdir = Path(os.environ.get("LUMA_NEARBY_BRIDGE_DIR", "/usr/libexec"))
        self.bridges = [Bridge(self, n, str(bdir / f"luma-nearby-bridge-{n}")) for n in BRIDGES
                        if os.access(bdir / f"luma-nearby-bridge-{n}", os.X_OK)]
        self.transport.serve(self.receiver.on_stream, self._answering)
        self.discovery = Discovery(self)
        GLib.idle_add(lambda: self.apply_bridges() and False)

    # ── state ──

    def _settle(self):
        """The older choices for Nearby and Beam, once (settle.py). The next save writes it down with its result."""
        d = self.state.d
        if d.get("settled"):
            return
        try:
            beam = settle.read_beam(settle.beam_settings_path())
        except (OSError, ValueError) as e:
            log(f"the choice for Beam can't be read, asked again at the next start: {e}")
            return
        settle.settle(d, beam, used=self.state.used, again="settled" in d)

    def _answering(self) -> bool:
        """At Nobody not even a handshake: it would name this device. What was accepted before still arrives."""
        return self.state.reach != "nobody" or self.code_shown() or bool(self.receiver.offers)

    def code_shown(self) -> bool:
        return time.time() < self.code_until

    def discovering(self) -> bool:
        return sum(self.holds.values()) > 0

    def _props(self) -> dict:
        return {"Version": GLib.Variant("u", 1), "Reach": _s(self.state.reach),
                "ReachRevertsAt": GLib.Variant("x", int(self.state.d["reverts_at"] or 0)),
                "AskFirst": GLib.Variant("b", self.state.ask_first),
                "DeviceName": _s(self.state.d["name"]),
                "BeamOpen": GLib.Variant("b", open_to_more(self.state.reach, self.beam.reach if self.beam else "")),
                "Saved": GLib.Variant("u", sum(t["trust"] != "blocked" for t in self.state.trusted()))}

    def sync_props(self):
        new = self._props()
        changed = {k: v for k, v in new.items() if not v.equal(self.props.get(k))}
        self.props = new
        if changed and self.conn:
            self.conn.emit_signal(None, OBJECT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  GLib.Variant("(sa{sv}as)", (INTERFACE, changed, [])))
        if "Reach" in changed:
            self.apply_bridges()
        self._arm_revert()

    def _arm_revert(self):
        """Everyone reverts after 10 minutes: look again when it does. Nothing wakes the service otherwise."""
        if self.revert_timer or not self.state.d["reverts_at"]:
            return
        left = self.state.d["reverts_at"] - time.time()
        # Not in one go: the timer stands still while the computer sleeps, the ten minutes don't.
        self.revert_timer = GLib.timeout_add_seconds(int(min(15, max(1, left + 1))), self._revert_due)

    def _revert_due(self):
        self.revert_timer = 0
        self.sync_props()
        return False

    def apply_bridges(self):
        reach, disc = self.state.reach, self.discovering()
        for b in self.bridges:
            run = reach == "everyone" or (reach == "contacts" and disc)
            b.apply(run, reach == "everyone", disc)

    def emit(self, name: str, params: GLib.Variant):
        if self.conn:
            self.conn.emit_signal(None, OBJECT_PATH, INTERFACE, name, params)

    # ── peers ──

    def peers_maybe_changed(self):
        GLib.idle_add(self._recompute)

    def _recompute(self):
        entries = []  # {"routes": {route: peer}, "host": str, "name", "kind"}
        for addr, p in self.discovery.snapshot():
            entries.append({"routes": {"hand": {**p, "addr": addr}}, "host": addr[0], "name": p["name"],
                            "kind": p["kind"]})
        for b in self.bridges:
            for p in b.peers.values():
                host = str(p.get("addr") or "")
                match = next((e for e in entries if b.name not in e["routes"] and (
                    (host and e["host"] == host) or
                    (p.get("name") and e["name"].lower() == str(p["name"]).lower() and e["kind"] == p.get("kind")))),
                    None)
                if match:
                    match["routes"][b.name] = p
                    match["name"] = match["name"] or str(p.get("name", ""))
                else:
                    entries.append({"routes": {b.name: p}, "host": host, "name": str(p.get("name", "")),
                                    "kind": p.get("kind") if p.get("kind") in KINDS else "unknown"})
        devices, alias = [], {}
        for e in entries:
            routes = [r for r in ROUTES if r in e["routes"]]
            best = e["routes"][routes[0]]
            d = {"id": best["id"], "kind": e["kind"], "route": routes[0], "routes": routes,
                 "members": {r: e["routes"][r] for r in routes}, "trust": "everyone", "verified": False,
                 "name": e["name"]}
            if "hand" in e["routes"]:
                hid = e["routes"]["hand"]["id"]
                d["trust"] = self.state.trust(hid)
                d["verified"] = d["trust"] != "everyone"
                known = self.state.d["devices"].get(hid)
                if known and known.get("name"):
                    d["name"] = known["name"]
            d["name"] = d["name"] or _("Unnamed device")
            devices.append(d)
            for p in d["members"].values():
                alias[p["id"]] = d
        devices.sort(key=lambda d: (TRUST_ORDER[d["trust"]], not d["verified"], d["name"].lower()))
        before = [v_peer(d) for d in self.devices]
        self.devices, self.alias = devices, alias
        after = [v_peer(d) for d in devices]
        if GLib.Variant("aa{sv}", before) != GLib.Variant("aa{sv}", after):
            self.emit("PeersChanged", GLib.Variant("(aa{sv})", (after,)))
        return False

    # ── receiving over Hand ──

    def _ask(self, offer: dict, peer: dict) -> str:
        oid = offer["offer"]
        wait = {"event": threading.Event(), "decision": "decline"}
        self.pending[oid] = wait
        params = GLib.Variant.new_tuple(v_offer(self._hand_offer(oid, offer, peer, False)))
        GLib.idle_add(self.emit, "OfferReceived", params)
        stream = self.receiver.asking.get(oid)
        deadline = time.time() + ASK_SECONDS
        gone = False
        try:
            while not wait["event"].wait(0.5):
                if time.time() > deadline or (stream and self._sender_gone(stream)):
                    gone = True
                    break
        finally:
            self.pending.pop(oid, None)
        return "gone" if gone else wait["decision"]

    @staticmethod
    def _sender_gone(stream) -> bool:
        """The sender waits for the answer; anything on its control stream now is a cancel or a close."""
        try:
            if stream.sock.pending() or select.select([stream.sock], [], [], 0)[0]:
                recv_frame(stream.sock)
                return True
        except (OSError, ValueError, ConnectionError, ssl.SSLError):
            return True
        except Exception:  # noqa: BLE001 - a malformed frame also ends the offer
            return True
        return False

    @staticmethod
    def _hand_offer(oid: str, offer: dict, peer: dict, accepted: bool) -> dict:
        items = [{"name": "" if it.get("kind") in ("text", "link") else it.get("name"), "mime": it.get("mime"),
                  "size": it.get("size"), "kind": it.get("kind")} for it in offer.get("items", [])]
        prev = offer.get("preview") if isinstance(offer.get("preview"), dict) else {}
        return {"id": oid, "peer": {**peer, "route": "hand", "routes": ["hand"]}, "items": items,
                "total": offer.get("total"), "preview": str(prev.get("text", ""))[:200], "accepted": accepted}

    def _recv_accepted(self, oid, offer, peer):
        params = GLib.Variant.new_tuple(v_offer(self._hand_offer(oid, offer, peer, True)))
        GLib.idle_add(self.emit, "OfferReceived", params)

    def _recv_progress(self, oid, done, total):
        GLib.idle_add(self.emit, "Progress", GLib.Variant("(stt)", (oid, int(done), int(total))))

    def _recv_finished(self, oid, outcome, receipt):
        GLib.idle_add(self.emit, "Finished", finished(oid, outcome, v_receipt(receipt)))

    # ── receiving over bridges ──

    def bridge_event(self, b: Bridge, ev: dict):
        kind = ev.get("ev")
        if kind == "ready":
            log(f"{b.name}: ready {ev.get('version', '')} {ev.get('caps', [])}")
        elif kind == "peer" and isinstance(ev.get("peer"), dict) and ev["peer"].get("id"):
            b.peers[str(ev["peer"]["id"])] = ev["peer"]
            self.peers_maybe_changed()
        elif kind == "peer-lost":
            if b.peers.pop(str(ev.get("id")), None):
                self.peers_maybe_changed()
        elif kind == "offer":
            did = f"{b.name}:{ev.get('id')}"
            self.bridge_offers[did] = (b, str(ev.get("id")))
            p = ev.get("peer") or {}
            peer = {"id": str(p.get("id", "")), "name": str(p.get("name", ""))[:64], "kind": p.get("kind", "unknown"),
                    "trust": "everyone", "verified": False, "route": b.name, "routes": [b.name]}
            items = [{"name": it.get("name"), "mime": it.get("mime"), "size": it.get("size"),
                      "kind": "file" if it.get("name") else "text"} for it in ev.get("items", [])]
            prev = ev.get("preview") if isinstance(ev.get("preview"), dict) else {}
            offer = {"id": did, "peer": peer, "items": items, "total": sum(int(i.get("size") or 0) for i in items),
                     "preview": str(prev.get("text", ""))[:200]}
            self.emit("OfferReceived", GLib.Variant.new_tuple(v_offer(offer)))
        elif kind == "progress":
            self.emit("Progress", GLib.Variant("(stt)", (self._bridge_id(b, ev), int(ev.get("done") or 0),
                                                         int(ev.get("total") or 0))))
        elif kind == "received":
            did = f"{b.name}:{ev.get('id')}"
            self.bridge_offers.pop(did, None)
            paths = self._land_bridge(b, ev.get("files") or [])
            receipt = {"paths": paths, "texts": [str(t) for t in ev.get("texts") or []],
                       "landed": "downloads" if paths else ""}
            self.emit("Finished", finished(did, "received", v_receipt(receipt)))
        elif kind == "done":
            tid = self._bridge_id(b, ev)
            self.bridge_offers.pop(tid, None)
            send = self.sends.pop(tid, None)
            if send and send.get("outbox"):
                shutil.rmtree(send["outbox"], ignore_errors=True)
            outcome = ev.get("outcome") if ev.get("outcome") in ("sent", "declined", "cancelled", "failed") else "failed"
            self.emit("Finished", finished(tid, outcome, v_receipt({"reason": ev.get("reason")})))
        elif kind == "error":
            log(f"{b.name}: {ev.get('reason', '')}")
        return False

    def _bridge_id(self, b: Bridge, ev: dict) -> str:
        bid = str(ev.get("id"))
        return bid if bid in self.sends else f"{b.name}:{bid}"

    def _land_bridge(self, b: Bridge, files: list) -> list[str]:
        out = []
        dest = self.receiver.dest
        for f in files:
            try:
                rel = safe_name(str(f.get("path", "")))
                src = b.staging / rel
                if src.is_symlink() or not src.is_file():
                    continue
                target = unique_path(dest / safe_name(str(f.get("name") or rel)))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(target))
                out.append(str(target))
            except (ValueError, OSError) as e:
                log(f"{b.name}: landing {f.get('path')!r}: {e}")
        return out

    def bridge_gone(self, b: Bridge):
        for did, (ob, _) in list(self.bridge_offers.items()):
            if ob is b:
                del self.bridge_offers[did]
                self.emit("Finished", finished(did, "failed", v_receipt({"reason": "bridge stopped"})))
        for tid, s in list(self.sends.items()):
            if s.get("bridge") is b:
                del self.sends[tid]
                self.emit("Finished", finished(tid, "failed", v_receipt({"reason": "bridge stopped"})))

    # ── D-Bus methods ──

    def m_SetReach(self, sender, reach):
        if reach not in REACHES:
            raise ValueError(f"unknown reach {reach!r}")
        self.state.set_reach(reach)
        if self.beam and reach != "everyone":
            self.beam.want(reach)
        self.sync_props()

    def m_SetAskFirst(self, sender, on):
        with self.state.lock:
            self.state.d["ask_first"] = bool(on)
            self.state.save()
        self.sync_props()

    def _keep(self, key: str, value):
        with self.state.lock:
            if value:
                self.state.d[key] = value
            elif self.state.d.pop(key, None) is None:
                return
            self.state.save()

    def _say_what_changed(self, conn, _name=None, _owner=None):
        """After the step in settle.py: said once, and only when the person would find something changed."""
        tell = self.state.d.get("tell")
        if not tell:
            return
        title = {"nobody": _("Nobody can send you anything"), "my-devices": _("Only your own devices can send you something"),
                 "contacts": _("Only devices you saved can send you something")}.get(tell.get("reach"))
        if not title:
            title = _("You’re asked before something is received") if tell.get("ask") else \
                _("Fewer devices can find this one with Beam")
        body = _("Settings and Quick Options had different choices. Now the stricter one counts everywhere. You can "
                 "change it in Settings, under Nearby.")
        hints = {"desktop-entry": _s("gnome-nearby-panel")}

        def said(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as e:
                log(f"notification: {e.message}")  # said at the next start
                return
            self._keep("tell", None)
        conn.call("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                  "Notify", GLib.Variant("(susssasa{sv}i)", (_("Nearby"), 0, "network-wireless-symbolic", title, body, [],
                                                             hints, -1)),
                  None, Gio.DBusCallFlags.NONE, 10000, None, said)

    def _trusted_changed(self):
        self.sync_props()
        self.emit("TrustedChanged", GLib.Variant.new_tuple())
        self._recompute()
        return False

    def m_GetTrusted(self, sender):
        return GLib.Variant("(aa{sv})", ([{k: _s(v) for k, v in d.items()} for d in self.state.trusted()],))

    def m_Forget(self, sender, peer_id):
        if not self.state.forget(peer_id):
            raise LookupError(f"no saved device {peer_id!r}")

    def m_Unblock(self, sender, peer_id):
        if not self.state.unblock(peer_id):
            raise LookupError(f"no blocked device {peer_id!r}")

    def m_StartDiscovery(self, sender):
        self.holds[sender] = self.holds.get(sender, 0) + 1
        if sender not in self.watches and self.conn:
            self.watches[sender] = Gio.bus_watch_name_on_connection(
                self.conn, sender, Gio.BusNameWatcherFlags.NONE, None, lambda c, n: self._drop_holds(n))
        self._discovery_changed()

    def m_StopDiscovery(self, sender):
        if self.holds.get(sender):
            self.holds[sender] -= 1
            if not self.holds[sender]:
                self._drop_holds(sender)
                return
        self._discovery_changed()

    def _drop_holds(self, sender):
        self.holds.pop(sender, None)
        w = self.watches.pop(sender, None)
        if w:
            Gio.bus_unwatch_name(w)
        self._discovery_changed()

    def _discovery_changed(self):
        self.discovery.set_listening(self.discovering())
        self.apply_bridges()

    def m_GetPeers(self, sender):
        return GLib.Variant("(aa{sv})", ([v_peer(d) for d in self.devices],))

    def m_Send(self, sender, peer_id, items):
        dev = self.alias.get(peer_id)
        if not dev:
            raise LookupError(f"no nearby device {peer_id!r}")
        if not items:
            raise ValueError("nothing to send")
        paths, texts, links = [], [], []
        for it in items:
            if "path" in it:
                p = Path(it["path"])
                if not p.is_absolute() or not p.exists():
                    raise ValueError(f"not a file: {it['path']}")
                paths.append(str(p))
            elif "text" in it:
                texts.append(str(it["text"]))
            elif "uri" in it:
                links.append(str(it["uri"]))
            else:
                raise ValueError("an item has one of path, text or uri")
        tid = secrets.token_hex(16)
        route = dev["route"]
        peer = dev["members"][route]
        if route == "hand":
            cancel = threading.Event()
            self.sends[tid] = {"route": "hand", "cancel": cancel}
            code = self.session_codes.pop(peer["id"], None)
            threading.Thread(target=self._hand_send, args=(tid, peer, paths, texts, links, cancel, code),
                             daemon=True).start()
        else:
            b = next(b for b in self.bridges if b.name == route)
            if not b.proc:
                raise LookupError(f"{route} is not running")
            out_items, outbox = self._bridge_items(b, tid, paths, texts, links)
            self.sends[tid] = {"route": route, "bridge": b, "outbox": outbox}
            b.write({"op": "send", "id": tid, "peer": peer["id"], "items": out_items})
        return GLib.Variant("(s)", (tid,))

    def _hand_send(self, tid, peer, paths, texts, links, cancel, code):
        def prog(done, total):
            GLib.idle_add(self.emit, "Progress", GLib.Variant("(stt)", (tid, int(done), int(total))))
        try:
            res = self.sender.send(peer["addr"], peer["id"], paths, texts, links, offer_id=tid, code=code,
                                   on_progress=prog, cancel=cancel)
            outcome, reason = res["outcome"], res.get("reason", "")
        except Exception as e:  # noqa: BLE001 - every send ends with one Finished
            outcome, reason = ("cancelled", "") if cancel.is_set() else ("failed", str(e) or type(e).__name__)
        if outcome not in ("sent", "declined", "cancelled", "failed"):
            outcome = "failed"
        self.sends.pop(tid, None)
        GLib.idle_add(self.emit, "Finished", finished(tid, outcome, v_receipt({"reason": reason})))

    def _bridge_items(self, b: Bridge, tid: str, paths, texts, links):
        """Files go to the bridge through its read-only outbox (hard links, copies across file systems)."""
        sandboxed = os.environ.get("LUMA_NEARBY_BRIDGE_SANDBOX", "1") != "0" and shutil.which("systemd-run")
        outbox = b.outbox / tid if sandboxed else None
        items = []
        for p in map(Path, paths):
            files = [(p, p.name)] if p.is_file() else [
                (f, f"{p.name}/{f.relative_to(p).as_posix()}") for f in sorted(p.rglob("*"))
                if f.is_file() and not f.is_symlink()]
            for f, name in files:
                src = f
                if outbox:
                    src = outbox / str(len(items)) / Path(name).name
                    src.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(f, src)
                    except OSError:
                        shutil.copyfile(f, src)
                items.append({"path": str(src), "name": name,
                              "mime": mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                              "size": f.stat().st_size})
        items += [{"text": t, "mime": "text/plain"} for t in texts]
        items += [{"text": u, "mime": "text/uri-list"} for u in links]
        return items, outbox

    def m_Cancel(self, sender, id_):
        send = self.sends.get(id_)
        if send and send["route"] == "hand":
            send["cancel"].set()
            c = self.sender.controls.get(id_)
            if c:
                try:
                    c.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            return
        if send:
            send["bridge"].write({"op": "cancel", "id": id_})
            return
        if id_ in self.bridge_offers:
            b, bid = self.bridge_offers[id_]
            b.write({"op": "cancel", "id": bid})
            return
        if id_ in self.pending:
            return self.m_Answer(sender, id_, "decline")
        if not self.receiver.cancel(id_):
            raise LookupError(f"nothing to cancel with id {id_!r}")

    def m_Answer(self, sender, offer_id, decision):
        if decision not in ("accept", "decline", "block"):
            raise ValueError(f"unknown decision {decision!r}")
        wait = self.pending.get(offer_id)
        if wait:
            wait["decision"] = decision
            wait["event"].set()
            return
        if offer_id in self.bridge_offers:
            b, bid = self.bridge_offers[offer_id]
            b.write({"op": "answer", "id": bid, "decision": decision})
            if decision != "accept":
                self.bridge_offers.pop(offer_id, None)
            return
        raise LookupError(f"no offer {offer_id!r}")

    def m_ShowCode(self, sender):
        code = self.receiver.show_code()
        self.code_until = time.time() + 120
        return GLib.Variant("(s)", (code,))

    def m_EnterCode(self, sender, peer_id, code, save, invocation):
        dev = self.alias.get(peer_id)
        peer = dev["members"].get("hand") if dev else None
        if not peer:
            raise LookupError(f"no Luma device {peer_id!r} nearby")
        if save not in ("", "device", "contact"):
            raise ValueError(f"unknown save {save!r}")
        if not (len(code) == 6 and code.isdigit()):
            raise ValueError("the code is six digits")
        if save == "":
            self.session_codes[peer["id"]] = code
            invocation.return_value(None)
            return "async"

        def pair():
            try:
                res = self.sender.send(peer["addr"], peer["id"], code=code, save=save)
            except Exception as e:  # noqa: BLE001
                res = {"outcome": "failed", "reason": str(e)}
            if res.get("outcome") == "paired":
                invocation.return_value(None)
                GLib.idle_add(self._recompute)
            else:
                invocation.return_dbus_error(ERROR + "WrongCode", res.get("reason") or "the code didn't match")
        threading.Thread(target=pair, daemon=True).start()
        return "async"

    # ── D-Bus plumbing ──

    def method_call(self, conn, sender, path, iface, method, params, invocation):
        fn = getattr(self, f"m_{method}", None)
        if not fn:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        if method not in SANDBOXED_MAY and sandboxed(self._caller_pid(conn, sender)):
            invocation.return_dbus_error(ERROR + "PermissionDenied", "not for sandboxed apps")
            return
        try:
            args = params.unpack()
            out = fn(sender, *args, invocation) if method == "EnterCode" else fn(sender, *args)
            if out == "async":
                return
            invocation.return_value(out)
        except ValueError as e:
            invocation.return_dbus_error(ERROR + "InvalidArgs", str(e))
        except LookupError as e:
            invocation.return_dbus_error(ERROR + "NotFound", str(e))
        except Exception as e:  # noqa: BLE001
            log(f"{method}: {e!r}")
            invocation.return_dbus_error(ERROR + "Failed", str(e))

    @staticmethod
    def _caller_pid(conn, sender) -> int:
        try:
            return conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                  "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)), GLib.VariantType("(u)"),
                                  Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
        except GLib.Error:
            return 0  # gone; nobody has this one, so it counts as sandboxed

    def get_property(self, conn, sender, path, iface, name):
        return self._props()[name]

    def bus_acquired(self, conn, name):
        self.conn = conn
        node = Gio.DBusNodeInfo.new_for_xml(interface_xml())
        conn.register_object(OBJECT_PATH, node.lookup_interface(INTERFACE), self.method_call, self.get_property, None)
        self.beam = Beam(conn, self.state.d.get("beam") or "", lambda reach: self._keep("beam", reach),
                         self.sync_props, log)
        if self.state.d.get("tell"):
            Gio.bus_watch_name_on_connection(conn, "org.freedesktop.Notifications", Gio.BusNameWatcherFlags.NONE,
                                             self._say_what_changed, None)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="luma-nearby-hand daemon")
    ap.add_argument("--state", type=Path)
    ap.add_argument("--form-factor", choices=["phone", "tablet", "computer", "tv"])
    ap.add_argument("--port", type=int, default=int(os.environ.get("LUMA_NEARBY_HAND_PORT", PORT)))
    ap.add_argument("--dest", type=Path)
    a = ap.parse_args(argv)
    from .hand import default_state_dir
    host = Host(a.state or default_state_dir(), a.form_factor, a.port, a.dest)
    loop = GLib.MainLoop()
    failed = []

    def lost(conn, name):
        log(f"lost or could not own {name}")
        failed.append(name)
        loop.quit()

    Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, host.bus_acquired,
                     lambda c, n: log(f"serving {n} on port {host.transport.port} as {host.ident.id[:16]}"), lost)
    for sig in (2, 15):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (loop.quit(), False)[1])
    loop.run()
    for b in host.bridges:
        b.wanted = False
        b.stop()
    return 1 if failed else 0
