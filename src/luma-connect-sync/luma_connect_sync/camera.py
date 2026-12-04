# SPDX-License-Identifier: Apache-2.0
"""Continuity Camera (ADR-061): a handheld's camera as a camera on the account's computers.

The ``camera`` zone holds two kinds of record, each sealed again under a fresh
content key HPKE-wrapped to the readers' X25519 keys from the signed member list
(as sessions.py does) and signed with the writer's identity key:

    offer.<device>              a device that offers its cameras: the cameras, its LAN
                                addresses and its TLS certificate. Readers: every other
                                computer and handheld member. Lifetime 30 minutes,
                                renewed while the device offers.
    ask.<computer>.<device>     a computer asks that device to stream one camera:
                                the session, the computer's addresses and listening
                                port, a certificate made for this session. Readers:
                                that device and the computer. It must be answered
                                within 60 seconds; the stream runs while the record
                                exists and stops when the computer deletes it.

Record (JSON, in the zone):
    {"v": 1, "kind": "offer"|"ask", "device": writer, "to": device|null, "taken": unix,
     "expires": unix, "nonce": b64, "sealed": b64, "keys": {device: b64}, "sig": b64}

Certificates travel only inside these records, so the TLS pin is as private as the
records. The Hub sees that the zone changed, never who asked whom. Writing the ask
moves the account's change sequence, which wakes the device through its Hub
long-poll; nothing polls.

Media runs in its own process (camera_media.py); this module decides who may
stream to whom and keeps those processes.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import secrets
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from . import camera_media, sodium
from .crypto import SUITE, CryptoError, b64, canonical, lp, unb64, verify
from .hub import Offline

log = logging.getLogger(__name__)

ZONE = "camera"
FORMAT = 1
OFFER_TTL = 30 * 60
OFFER_RENEW = 10 * 60
ASK_TTL = camera_media.CONNECT_WINDOW
READERS = {"computer", "handheld"}         # never a TV
KEYSTORE_KIND = "camera-tls"
CERT_DAYS = 30
CERT_RENEW = 7 * 86400
# Links another device on the LAN can't reach this one through: loopback, containers and VMs, tunnels, USB gadget
# networking (a phone's usb0 is a point-to-point link to one computer) and cellular data (CGNAT, no inbound).
SKIP_INTERFACES = ("lo", "waydroid", "docker", "podman", "cni", "lxcbr", "lxdbr", "virbr", "vnet", "veth", "br-", "tun",
                   "tap", "wg", "tailscale", "zt", "usb", "rndis", "rmnet", "qmapmux", "wwan", "ccmni", "ppp")
# Wi-Fi and Ethernet: the links a LAN peer most likely shares; their addresses go first.
LAN_INTERFACES = ("wl", "en", "eth")
# Shared address space (carrier-grade NAT, RFC 6598) and IETF protocol assignments (464XLAT's 192.0.0.0/29 on
# cellular): never on a home or office LAN.
SKIP_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("100.64.0.0/10", "192.0.0.0/24"))


def offer_name(device: str) -> str:
    return f"offer.{device}"


def ask_name(computer: str, device: str) -> str:
    return f"ask.{computer}.{device}"


def _info(account: str, name: str, reader: str, taken: int) -> bytes:
    return lp("luma-camera-key-v1", account, name, reader, taken)


def _aad(account: str, name: str, writer: str, taken: int) -> bytes:
    return lp("luma-camera-v1", account, name, writer, taken)


def _signed(account: str, name: str, record: dict) -> bytes:
    return lp("luma-camera-sig-v1", account, name, canonical({k: v for k, v in record.items() if k != "sig"}))


def seal(payload: dict, *, kind: str, name: str, account: str, writer: str, to: str | None,
         readers: dict[str, bytes], sign, ttl: int, now: int | None = None) -> dict:
    """The record for ``payload``; readers maps device -> X25519 public key, ``sign`` is the writer's Ed25519 key."""
    taken = int(now or time.time())
    payload = {**payload, "taken": taken}
    key = os.urandom(32)
    nonce = os.urandom(24)
    sealed = sodium.encrypt(key, nonce, json.dumps(payload, separators=(",", ":")).encode(), _aad(account, name, writer, taken))
    record = {"v": FORMAT, "kind": kind, "device": writer, "to": to, "taken": taken, "expires": taken + ttl,
              "nonce": b64(nonce), "sealed": b64(sealed),
              "keys": {device: b64(SUITE.encrypt(key, X25519PublicKey.from_public_bytes(pub), _info(account, name, device, taken)))
                       for device, pub in sorted(readers.items())}}
    record["sig"] = b64(sign.sign(_signed(account, name, record)))
    return record


def unseal(record, name: str, *, account: str, reader: str, private, members: dict, now: float | None = None,
           running: bool = False) -> dict:
    """The payload of a record this device may read, or CryptoError.

    Checks, in order: the shape, that the name is the writer's own, that the writer is
    a member, the writer's signature, the lifetime (not for a stream already running),
    and that it was sealed to ``reader``.
    """
    if not isinstance(record, dict) or record.get("v") != FORMAT or record.get("kind") not in ("offer", "ask"):
        raise CryptoError("not a camera record")
    writer = record.get("device")
    expected = offer_name(writer) if record["kind"] == "offer" else ask_name(writer, record.get("to"))
    if name != expected:
        raise CryptoError("a camera record under another device's name")
    if writer not in members:
        raise CryptoError("a camera record from a device that is not a member")
    if not verify(unb64(members[writer]["sign"]), unb64(record.get("sig", "")), _signed(account, name, record)):
        raise CryptoError("a camera record with a bad signature")
    if not running and int(record.get("expires", 0)) < (time.time() if now is None else now):
        raise CryptoError("an expired camera record")
    wrapped = record.get("keys", {}).get(reader)
    if not wrapped:
        raise CryptoError("this camera record was not shared with this device")
    taken = int(record["taken"])
    key = SUITE.decrypt(unb64(wrapped), private, _info(account, name, reader, taken))
    payload = json.loads(sodium.decrypt(key, unb64(record["nonce"]), unb64(record["sealed"]), _aad(account, name, writer, taken)))
    if payload.get("taken") != taken:
        raise CryptoError("a camera record that does not match its payload")
    return payload


# ------------------------------------------------------------------ this device
def local_cameras(dump: list | None = None) -> list[dict]:
    """The cameras PipeWire lists here (libcamera or V4L2), never one of ours."""
    if dump is None:
        try:
            dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=10).stdout or "[]")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []
    out = []
    for item in dump:
        props = ((item.get("info") or {}).get("props") or {}) if isinstance(item, dict) else {}
        if props.get("media.class") != "Video/Source" or props.get("media.role") != "Camera":
            continue
        name = str(props.get("node.name") or "")
        if not name or name.startswith(camera_media.NODE_PREFIX):
            continue
        facing = props.get("api.libcamera.location")
        out.append({"id": name, "name": str(props.get("node.description") or name)[:64],
                    "facing": facing if facing in ("front", "back", "external") else None})
    # Front first: it is the one a video call wants.
    return sorted(out, key=lambda c: (c["facing"] != "front", c["facing"] != "back", c["name"]))


def local_networks(rows: list | None = None) -> list[ipaddress.IPv4Interface | ipaddress.IPv6Interface]:
    """This device's LAN addresses with their prefixes: Wi-Fi and Ethernet IPv4 first, other IPv4, then global IPv6 in
    the same order. Only addresses another device on the LAN can reach: no loopback, containers, tunnels, USB gadget
    links, cellular data or carrier-grade NAT."""
    if rows is None:
        try:
            rows = json.loads(subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, timeout=5).stdout or "[]")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            rows = []
    found = []
    for link in rows:
        name = link.get("ifname", "")
        if name.startswith(SKIP_INTERFACES) or "UP" not in link.get("flags", []):
            continue
        for info in link.get("addr_info", []):
            if info.get("scope") != "global" or not info.get("local"):
                continue
            try:
                net = ipaddress.ip_interface(f"{info['local']}/{info.get('prefixlen', 128 if ':' in info['local'] else 32)}")
            except ValueError:
                continue
            if net.version == 4 and any(net.ip in skip for skip in SKIP_NETWORKS):
                continue
            found.append((net.version, not name.startswith(LAN_INTERFACES), len(found), net))
    return [net for *_order, net in sorted(found, key=lambda f: f[:3])]


def local_addresses(rows: list | None = None) -> list[str]:
    """This device's LAN addresses (local_networks), at most six."""
    return [str(net.ip) for net in local_networks(rows)][:6]


def on_my_networks(addresses, networks) -> bool:
    """True when one of ``addresses`` is in one of this device's subnets (``networks``, from local_networks)."""
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if any(ip.version == net.version and ip in net.network for net in networks):
            return True
    return False


def runtime_directory() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    path = base / "luma-camera"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


class _Run:
    """One media process: a receiver here (we asked) or a sender here (we were asked)."""

    def __init__(self, session: str, peer: str, process: subprocess.Popen, directory: Path, **extra) -> None:
        self.session, self.peer, self.process, self.directory = session, peer, process, directory
        self.extra = extra

    def status(self) -> dict:
        try:
            return json.loads((self.directory / "status.json").read_text())
        except (OSError, ValueError):
            return {"state": "starting"}

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


class Cameras:
    def __init__(self, engine, account, local, device: str, devices, keystore=None, *, on_change=None,
                 cameras=local_cameras, addresses=local_addresses, python: str = sys.executable) -> None:
        self.engine = engine
        self.account = account
        self.local = local
        self.device = device
        self.devices = devices              # callable: the Hub's device list (device, name, class, state)
        self.keystore = keystore
        self.on_change = on_change          # called (from any thread) when the list or a stream changes
        self.cameras = cameras
        self.addresses = addresses
        self.python = python
        self.lock = threading.RLock()
        self.receivers: dict[str, _Run] = {}    # by the device we asked
        self.senders: dict[str, _Run] = {}      # by session
        self.seen_offers: tuple = ()

    # -------------------------------------------------------------- who may read
    def _classes(self) -> dict[str, str]:
        return {d["device"]: d.get("class", "computer") for d in self.devices() if d.get("state") == "member"}

    def _members(self) -> dict:
        return self.account.members(cached=True)

    def _readers(self, only: set[str] | None = None) -> dict[str, bytes]:
        classes = self._classes()
        return {device: unb64(keys["box"]) for device, keys in self._members().items()
                if device != self.device and classes.get(device) in READERS and (only is None or device in only)}

    def _open(self, name: str, record) -> dict:
        return unseal(record, name, account=self.account.account, reader=self.device,
                      private=self.account.keys().box, members=self._members())

    # -------------------------------------------------------------- offering
    def offering(self) -> bool:
        """Handhelds offer their cameras; any other device only when the person turned it on."""
        configured = self.local.get("camera_offer")
        if configured is not None:
            return bool(configured)
        return getattr(self.account, "device_class", "computer") == "handheld"

    def set_offering(self, on: bool) -> None:
        self.local.put("camera_offer", bool(on))

    def _certificate(self) -> tuple[bytes, bytes]:
        """This device's long-lived camera certificate (PEM cert, PEM key), kept in the keystore, renewed monthly."""
        raw = self.keystore.get(self.device, KEYSTORE_KIND) if self.keystore is not None else None
        if raw:
            try:
                kept = json.loads(raw)
                cert, key = kept["cert"].encode(), kept["key"].encode()
                if camera_media.not_after(cert) - time.time() > CERT_RENEW:
                    return cert, key
            except (ValueError, KeyError):
                pass
        cert, key = camera_media.make_certificate(CERT_DAYS)
        if self.keystore is not None:
            self.keystore.put(self.device, KEYSTORE_KIND, json.dumps({"cert": cert.decode(), "key": key.decode()}).encode())
        return cert, key

    def publish_offer(self, force: bool = False) -> str:
        with self.lock:
            name = offer_name(self.device)
            _version, current = self.engine.get(ZONE, name)
            if not self.offering():
                if current:
                    self.engine.save(ZONE, name, None)
                    return "withdrawn"
                return "off"
            cameras = self.cameras()
            addresses = self.addresses()
            if not cameras or not addresses:
                if current:
                    self.engine.save(ZONE, name, None)
                return "none"
            cert, _key = self._certificate()
            payload = {"device": self.device, "cameras": cameras, "addresses": addresses,
                       "cert": b64(camera_media.der_of(cert)), "codecs": ["h264"]}
            digest = camera_media.fingerprint(canonical(payload))
            fresh = isinstance(current, dict) and int(current.get("expires", 0)) - time.time() > OFFER_RENEW
            if not force and fresh and self.local.get("camera_offer_digest") == digest:
                return "current"
            readers = self._readers()
            if not readers:
                return "no_readers"
            record = seal(payload, kind="offer", name=name, account=self.account.account, writer=self.device, to=None,
                          readers=readers, sign=self.account.keys().sign, ttl=OFFER_TTL)
            saved, _now = self.engine.save(ZONE, name, record)
            if not saved:
                self.engine.save(ZONE, name, record)    # our own record moved elsewhere: the newest offer wins
            self.local.put("camera_offer_digest", digest)
            log.info("camera: offered %d cameras to %d devices", len(cameras), len(readers))
            return "published"

    # -------------------------------------------------------------- the cycle
    def cycle(self) -> bool:
        """Bring the zone here, keep this device's offer, answer asks. True when the offers or streams changed."""
        with self.lock:
            self.engine.fetch(ZONE)
            try:
                self.publish_offer()
            except camera_media.Unavailable:
                pass
            self._answer_asks()
            self._reap()
            offers = tuple(sorted((o["device"], o["taken"]) for o in self._offers(fetch=False)))
            changed, self.seen_offers = offers != self.seen_offers, offers
            return changed

    def _records(self, prefix: str) -> list[tuple[str, dict, str]]:
        return [(name, value, writer) for name, (_version, value, writer) in self.engine.all(ZONE).items()
                if name.startswith(prefix) and isinstance(value, dict)]

    def _offers(self, fetch: bool = True) -> list[dict]:
        if fetch:
            self.engine.fetch(ZONE)
        out = []
        for name, record, writer in self._records("offer."):
            if writer and writer != record.get("device"):
                continue
            if record.get("device") == self.device:
                continue
            try:
                payload = self._open(name, record)
            except (CryptoError, ValueError, KeyError):
                continue
            if payload.get("device") != record["device"]:
                continue
            out.append({**payload, "device": record["device"], "expires": record["expires"]})
        return sorted(out, key=lambda o: -o["taken"])

    # -------------------------------------------------------------- computer side
    def list(self, fetch: bool = True) -> list[dict]:
        """The cameras other devices offer, for Quick Settings and the camera picker."""
        with self.lock:
            names = {}
            try:
                names = {d["device"]: d["name"] for d in self.devices()}
            except Offline:
                if fetch:
                    raise
            out = []
            for offer in self._offers(fetch):
                run = self.receivers.get(offer["device"])
                status = run.status() if run and run.process.poll() is None else None
                peer = camera_media.fingerprint(unb64(offer["cert"]))
                out.append({"device": offer["device"], "name": names.get(offer["device"], ""),
                            "cameras": [{"id": c.get("id"), "name": c.get("name"), "facing": c.get("facing")}
                                        for c in offer.get("cameras", [])],
                            "node": camera_media.node_name(peer),
                            "state": status.get("state", "starting") if status else "idle",
                            "session": run.session if status else None})
            return out

    def use(self, device: str, camera: str | None = None) -> dict:
        """Ask ``device`` to stream ``camera`` (its first, front, camera when None) to this computer."""
        with self.lock:
            offer = next((o for o in self._offers() if o["device"] == device), None)
            if offer is None:
                raise KeyError(device)
            if camera is not None and camera not in {c.get("id") for c in offer.get("cameras", [])}:
                raise KeyError(camera)
            readers = self._readers({device})
            if device not in readers:
                raise KeyError(device)
            self._stop_receiver(device)
            session = secrets.token_urlsafe(18)
            directory = runtime_directory() / session
            directory.mkdir(mode=0o700)
            cert, key = camera_media.make_certificate(1)
            _private(directory / "cert.pem", cert)
            _private(directory / "key.pem", key)
            peer = unb64(offer["cert"])
            _private(directory / "peer.der", peer)
            names = {d["device"]: d["name"] for d in self.devices()}
            process = subprocess.Popen(
                [self.python, "-m", "luma_connect_sync.camera_media", "receive", f"--session={session}",
                 "--cert", str(directory / "cert.pem"), "--key", str(directory / "key.pem"),
                 "--peer-cert", str(directory / "peer.der"), "--status", str(directory / "status.json"),
                 f"--name={names.get(device, '')}"],
                stdout=subprocess.PIPE, text=True)
            ready = self._first_line(process)
            if "port" not in ready:
                process.kill()
                process.wait()
                shutil.rmtree(directory, ignore_errors=True)
                raise camera_media.Unavailable(ready.get("error", "receiver-failed"))
            payload = {"session": session, "from": self.device, "to": device,
                       "camera": camera or (offer.get("cameras") or [{}])[0].get("id"),
                       "addresses": self.addresses(), "port": int(ready["port"]),
                       "cert": b64(camera_media.der_of(cert))}
            me = {self.device: unb64(self._members()[self.device]["box"])}
            record = seal(payload, kind="ask", name=ask_name(self.device, device), account=self.account.account,
                          writer=self.device, to=device, readers={**readers, **me}, sign=self.account.keys().sign, ttl=ASK_TTL)
            self._save(ask_name(self.device, device), record)
            run = _Run(session, device, process, directory, node=camera_media.node_name(camera_media.fingerprint(peer)))
            self.receivers[device] = run
            threading.Thread(target=self._watch_receiver, args=(device, run), daemon=True, name="camera-receiver").start()
            log.info("camera: asked %s for its camera (%s)", device, ready.get("decoder"))
            return {"session": session, "device": device, "node": run.extra["node"], "state": "waiting"}

    @staticmethod
    def _first_line(process: subprocess.Popen, timeout: float = 10) -> dict:
        ready = select.select([process.stdout], [], [], timeout)[0]
        if not ready:
            return {}
        try:
            return json.loads(process.stdout.readline() or "{}")
        except ValueError:
            return {}

    def _save(self, name: str, value) -> None:
        saved, _current = self.engine.save(ZONE, name, value)
        if not saved:
            self.engine.save(ZONE, name, value)

    def _watch_receiver(self, device: str, run: _Run) -> None:
        run.process.wait()
        with self.lock:
            if self.receivers.get(device) is run:
                del self.receivers[device]
                try:
                    self._save(ask_name(self.device, device), None)
                except Exception as error:  # noqa: BLE001 - offline: the ask expires on its own
                    log.warning("camera: could not withdraw the ask to %s: %s", device, error)
            status = run.status()
            shutil.rmtree(run.directory, ignore_errors=True)
        log.info("camera: the stream from %s ended (%s)", device, json.dumps(status))
        if self.on_change:
            self.on_change()

    def _stop_receiver(self, device: str) -> bool:
        run = self.receivers.get(device)
        if run is None:
            return False
        run.stop()          # its watcher withdraws the ask
        return True

    def stop(self, device: str | None = None) -> int:
        """Stop using one device's camera, or every one. Returns how many streams stopped."""
        stopped = 0
        for peer in [device] if device else list(self.receivers):
            stopped += self._stop_receiver(peer)
            with self.lock:
                _version, value = self.engine.get(ZONE, ask_name(self.device, peer))
                if value:
                    self._save(ask_name(self.device, peer), None)
        return stopped

    # -------------------------------------------------------------- device side
    def _answer_asks(self) -> None:
        wanted: dict[str, tuple[str, dict]] = {}
        for name, record, writer in self._records("ask."):
            if record.get("to") != self.device or (writer and writer != record.get("device")):
                continue
            session_known = any(run.peer == record.get("device") for run in self.senders.values())
            try:
                # A running stream outlives the ask's 60-second answer window; a new one must start within it.
                payload = unseal(record, name, account=self.account.account, reader=self.device, private=self.account.keys().box,
                                 members=self._members(), running=session_known)
            except (CryptoError, ValueError, KeyError) as error:
                log.info("camera: ignored an ask: %s", error)
                continue
            if payload.get("from") != record["device"] or payload.get("to") != self.device:
                continue
            if self._classes().get(record["device"]) not in READERS:
                continue
            wanted[payload["session"]] = (record["device"], payload)
        for session, run in list(self.senders.items()):
            if session not in wanted:
                self.senders.pop(session, None)
                run.stop()
        done = set(self.local.get("camera_sessions_done", []))
        for session, (computer, payload) in wanted.items():
            if session in self.senders or session in done or not self.offering():
                continue
            self._start_sender(computer, payload)

    def _start_sender(self, computer: str, payload: dict) -> None:
        cameras = self.cameras()
        target = next((c["id"] for c in cameras if c["id"] == payload.get("camera")), None) or (cameras[0]["id"] if cameras else None)
        if target is None:
            return
        session = str(payload["session"])
        directory = runtime_directory() / ("send-" + session)
        directory.mkdir(mode=0o700, exist_ok=True)
        cert, key = self._certificate()
        _private(directory / "cert.pem", cert)
        _private(directory / "key.pem", key)
        _private(directory / "peer.der", unb64(payload["cert"]))
        names = {d["device"]: d["name"] for d in self.devices()}
        command = [self.python, "-m", "luma_connect_sync.camera_media", "send", f"--session={session}",
                   "--cert", str(directory / "cert.pem"), "--key", str(directory / "key.pem"),
                   "--peer-cert", str(directory / "peer.der"), "--status", str(directory / "status.json"),
                   f"--port={int(payload['port'])}", f"--target={target}", f"--computer={names.get(computer, '')}"]
        for address in payload.get("addresses", [])[:6]:
            command.append(f"--address={address}")
        run = _Run(session, computer, subprocess.Popen(command), directory)
        self.senders[session] = run
        done = self.local.get("camera_sessions_done", [])
        self.local.put("camera_sessions_done", (done + [session])[-50:])
        threading.Thread(target=self._watch_sender, args=(run,), daemon=True, name="camera-sender").start()
        log.info("camera: streaming %s to %s", target, computer)

    def _watch_sender(self, run: _Run) -> None:
        run.process.wait()
        with self.lock:
            if self.senders.get(run.session) is run:
                del self.senders[run.session]
            shutil.rmtree(run.directory, ignore_errors=True)
        if self.on_change:
            self.on_change()

    def _reap(self) -> None:
        for session, run in list(self.senders.items()):
            if run.process.poll() is not None:
                self.senders.pop(session, None)

    def shutdown(self) -> None:
        """The service is stopping: streams end, asks are withdrawn, the offer stays until it expires."""
        self.stop()
        for run in list(self.senders.values()):
            run.stop()


# ------------------------------------------------------------------ preview / command line
def _sync():
    from .sync import Sync
    sync = Sync(apps=(None, None))
    return sync, sync.cameras


def main(argv: list[str] | None = None) -> int:
    """``python3 -m luma_connect_sync.camera agent|list|use|stop|offer``: the same code as the service, in one process."""
    import argparse
    parser = argparse.ArgumentParser(prog="luma_connect_sync.camera")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("agent", help="offer this device's cameras and answer asks, woken by the Hub")
    commands.add_parser("list")
    use = commands.add_parser("use", help="use another device's camera until stopped (SIGTERM) or the stream ends")
    use.add_argument("device")
    use.add_argument("--camera")
    offer = commands.add_parser("offer")
    offer.add_argument("state", choices=("on", "off", "default"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sync, cameras = _sync()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if args.command == "offer":
        if args.state == "default":
            sync.local.delete("camera_offer")
        else:
            cameras.set_offering(args.state == "on")
        print(cameras.publish_offer(force=True))
        return 0
    if args.command == "list":
        print(json.dumps(cameras.list(), indent=2))
        return 0
    if args.command == "use":
        device = next((d["device"] for d in sync.devices() if args.device in (d["device"], d["name"])), args.device)
        print(json.dumps(cameras.use(device, args.camera)), flush=True)
        while not stop.wait(1):
            if device not in cameras.receivers:
                break
        cameras.stop(device)
        return 0
    # agent: one cycle, then one per change of the account (Hub long-poll), at least every four minutes.
    def rounds() -> None:
        seq = 0
        while not stop.is_set():
            try:
                cameras.cycle()
                answer = sync.hub.get(f"wait?after={seq}&timeout=240", timeout=270)
                seq = int(answer["seq"])
            except Offline:
                stop.wait(15)
            except Exception:  # noqa: BLE001 - logged; the next round starts clean
                log.exception("camera cycle failed")
                stop.wait(15)
    threading.Thread(target=rounds, daemon=True, name="camera-rounds").start()
    stop.wait()
    cameras.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
