# SPDX-License-Identifier: Apache-2.0
"""Hand/1 offers, transfers, receipts, reach and trust (docs/nearby/protocol.md)."""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .settle import REACHES
from .transport import Stream, Transport

EVERYONE_SECONDS = 600
RESUME_SECONDS = 24 * 3600
CHUNK = 256 * 1024
BYE_SECONDS = 5


def default_state_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "luma" / "nearby"


def downloads_dir() -> Path:
    try:
        out = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=5).stdout.strip()
        if out and out != os.path.expanduser("~"):
            return Path(out)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Downloads"


def safe_name(name: str) -> str:
    if not name or name.startswith("/") or "\\" in name or "\0" in name:
        raise ValueError("unsafe name")
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("unsafe name")
    return name


def sha256_file(path: Path, upto: int | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        left = upto
        while True:
            chunk = f.read(CHUNK if left is None else min(CHUNK, left))
            if not chunk:
                break
            h.update(chunk)
            if left is not None:
                left -= len(chunk)
    return h.hexdigest()


class State:
    """Reach, ask-first, trust store and accepted offers. nearbyd owns these once it lands."""

    def __init__(self, directory: Path, form_factor: str = "computer"):
        self.dir = directory
        self.path = directory / "hand.json"
        self.form_factor = form_factor
        self.lock = threading.Lock()
        self.d = {"reach": "my-devices", "previous": "my-devices", "reverts_at": 0, "ask_first": True,
                  "name": os.uname().nodename, "kind": form_factor, "devices": {}, "blocked": [], "blocked_as": {}, "accepted": {}}
        self.on_trust = lambda: None  # a device was saved, forgotten, blocked or unblocked
        self.used = self.path.exists()  # there was a choice of an earlier start to go by
        if self.used:
            text = self.path.read_text()
            self.d.update(json.loads(text))
            # Versions before settle.py keep the keys they don't know, but end the file without a newline.
            if self.d.get("settled") and not text.endswith("\n"):
                self.d["settled"] = {}  # to be done again (settle.py)

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=1) + "\n")  # the newline: see __init__
        os.replace(tmp, self.path)

    @property
    def reach(self) -> str:
        with self.lock:
            if self.d["reach"] == "everyone" and self.d["reverts_at"] and time.time() >= self.d["reverts_at"]:
                self.d["reach"], self.d["reverts_at"] = self.d["previous"], 0
                self.save()
            return self.d["reach"]

    @property
    def ask_first(self) -> bool:
        """What holds, and what every switch shows: always on while everyone can send (ADR-059 §2.5)."""
        return bool(self.d["ask_first"]) or self.reach == "everyone"

    def set_reach(self, reach: str):
        if reach not in REACHES:
            raise ValueError(reach)
        with self.lock:
            if reach == "everyone":
                if self.d["reach"] != "everyone":
                    self.d["previous"] = self.d["reach"]
                # A TV in room mode keeps Everyone; phones, tablets and laptops revert after 10 minutes.
                self.d["reverts_at"] = 0 if self.form_factor == "tv" else int(time.time()) + EVERYONE_SECONDS
            else:
                self.d["reverts_at"] = 0
            self.d["reach"] = reach
            self.save()

    def trust(self, peer_id: str) -> str:
        dev = self.d["devices"].get(peer_id)
        return {"device": "my-device", "contact": "contact"}.get(dev["as"], "everyone") if dev else "everyone"

    def remember(self, peer_id: str, name: str, as_: str, kind: str = "unknown"):
        with self.lock:
            self.d["devices"][peer_id] = {"name": name, "as": as_, "kind": kind}
            self.save()
        self.on_trust()

    def forget(self, peer_id: str) -> bool:
        with self.lock:
            known = self.d["devices"].pop(peer_id, None)
            if known:
                self.save()
        if known:
            self.on_trust()
        return bool(known)

    def block(self, peer_id: str, name: str = "", kind: str = "unknown"):
        with self.lock:
            if peer_id not in self.d["blocked"]:
                self.d["blocked"].append(peer_id)
            self.d["blocked_as"][peer_id] = {"name": name, "kind": kind}
            self.save()
        self.on_trust()

    def unblock(self, peer_id: str) -> bool:
        with self.lock:
            blocked = peer_id in self.d["blocked"]
            if blocked:
                self.d["blocked"].remove(peer_id)
                self.d["blocked_as"].pop(peer_id, None)
                self.save()
        if blocked:
            self.on_trust()
        return blocked

    def trusted(self) -> list[dict]:
        """Every saved and every blocked device; one that is both is blocked."""
        with self.lock:
            devices, blocked, known = dict(self.d["devices"]), list(self.d["blocked"]), dict(self.d["blocked_as"])
        out = [{"id": i, "name": d.get("name", ""), "kind": d.get("kind", "unknown"),
                "trust": "my-device" if d.get("as") == "device" else "contact"}
               for i, d in devices.items() if i not in blocked]
        known = {**devices, **known}
        return out + [{"id": i, "name": known.get(i, {}).get("name", ""), "kind": known.get(i, {}).get("kind", "unknown"),
                       "trust": "blocked"} for i in blocked]

    def admits(self, peer_id: str) -> bool:
        if peer_id in self.d["blocked"]:
            return False
        reach, trust = self.reach, self.trust(peer_id)
        return {"nobody": False, "my-devices": trust == "my-device",
                "contacts": trust in ("my-device", "contact"), "everyone": True}[reach]

    def must_ask(self, peer_id: str) -> bool:
        trust = self.trust(peer_id)
        return trust == "everyone" or (trust == "contact" and self.ask_first)

    def was_accepted(self, peer_id: str, offer: str) -> bool:
        rec = self.d["accepted"].get(offer)
        return bool(rec and rec["peer"] == peer_id and time.time() - rec["at"] < RESUME_SECONDS)

    def mark_accepted(self, peer_id: str, offer: str):
        with self.lock:
            now = time.time()
            self.d["accepted"] = {k: v for k, v in self.d["accepted"].items() if now - v["at"] < RESUME_SECONDS}
            self.d["accepted"][offer] = {"peer": peer_id, "at": now}
            self.save()


def code_mac(code: str, initiator: str, responder: str) -> str:
    return hmac.new(code.encode(), (initiator + responder).encode(), hashlib.sha256).hexdigest()


class Receiver:
    """Serves incoming Hand sessions. ask(offer_dict, peer_dict) -> accept|decline|block."""

    def __init__(self, state: State, transport: Transport, ask, notify=None, dest: Path | None = None,
                 on_progress=None, on_accepted=None, on_finished=None):
        self.state, self.transport, self.ask = state, transport, ask
        self.notify = notify or desktop_notify
        self.dest = dest or downloads_dir()
        self.on_progress = on_progress or (lambda offer, done, total: None)
        # on_accepted(offer_id, offer, peer): accepted without asking. on_finished(offer_id, outcome, receipt).
        self.on_accepted = on_accepted or (lambda oid, offer, peer: None)
        self.on_finished = on_finished or (lambda oid, outcome, receipt: None)
        self.offers: dict[str, dict] = {}
        self.asking: dict[str, Stream] = {}  # control streams of offers waiting for ask()
        self.code: tuple[str, float] | None = None
        self.lock = threading.Lock()

    def show_code(self) -> str:
        code = f"{secrets.randbelow(10**6):06d}"
        self.code = (code, time.time() + 120)
        return code

    def partial_dir(self, peer_id: str, offer: str) -> Path:
        return self.state.dir / "partial" / hashlib.sha256((peer_id + offer).encode()).hexdigest()[:32]

    def on_stream(self, s: Stream):
        try:
            if s.kind == "C":
                self.control(s)
            else:
                self.item(s)
        except Exception as e:  # noqa: BLE001 - a broken stream never takes the service down
            print(f"hand: stream from {s.addr} ended: {e}", flush=True)
        finally:
            s.close()

    def control(self, s: Stream):
        hello = s.recv()
        if hello.get("t") != "hello":
            return
        name = str(hello.get("name", ""))[:64] or "Unknown device"
        kind = hello.get("kind") if hello.get("kind") in ("phone", "tablet", "computer", "tv") else "unknown"
        if "code" in hello:
            if not (self.code and time.time() < self.code[1]):
                return
            code = self.code[0]
            if not hmac.compare_digest(str(hello["code"]), code_mac(code, s.peer_id, self.state_id())):
                self.code = None  # one guess per code
                return
            self.code = None
            reply = self.hello()
            reply["code"] = code_mac(code, self.state_id(), s.peer_id)
            save = hello.get("save", "")
            if save in ("device", "contact"):
                self.state.remember(s.peer_id, name, save, kind)
                s.send(reply)
                return
            s.send(reply)
            return self.handle_offer(s, name, s.recv(), True, kind)
        if not self.state.admits(s.peer_id):
            return  # silent: unreachable and refusing look the same
        s.send(self.hello())
        self.handle_offer(s, name, s.recv(), False, kind)

    def state_id(self) -> str:
        return self.transport.ident.id

    def hello(self) -> dict:
        return {"t": "hello", "v": 1, "name": self.state.d["name"], "kind": self.state.d["kind"]}

    def handle_offer(self, s: Stream, name: str, offer: dict, code_trusted: bool, kind: str = "unknown"):
        if offer.get("t") != "offer" or not re.fullmatch(r"[0-9a-f]{32}", str(offer.get("offer", ""))):
            return
        oid, items = offer["offer"], offer.get("items", [])
        for it in items:
            safe_name(it["name"]) if it.get("kind") == "file" else None
        trust = self.state.trust(s.peer_id)
        peer = {"id": s.peer_id, "name": name, "kind": kind, "trust": trust, "verified": trust != "everyone"}
        resumed = self.state.was_accepted(s.peer_id, oid)
        asked = not (resumed or code_trusted or not self.state.must_ask(s.peer_id))
        if not asked:
            decision = "accept"
        else:
            self.asking[oid] = s
            try:
                decision = self.ask(offer, peer)
            finally:
                self.asking.pop(oid, None)
        if decision == "block":
            self.state.block(s.peer_id, name, kind)
        if decision != "accept":
            try:
                s.send({"t": "answer", "offer": oid, "decision": "decline"})
            except OSError:
                pass
            self.on_finished(oid, "declined" if decision in ("decline", "block") else "cancelled", {})
            return
        self.state.mark_accepted(s.peer_id, oid)
        pdir = self.partial_dir(s.peer_id, oid)
        pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        resume = {}
        for it in items:
            p = pdir / f"{int(it['i'])}.part"
            if p.exists():
                resume[str(it["i"])] = min(p.stat().st_size, int(it["size"]))
        total = int(offer.get("total") or sum(int(i["size"]) for i in items))
        st = {"items": {int(i["i"]): i for i in items}, "peer": peer, "pdir": pdir, "total": total,
              "done": sum(resume.values()), "results": {}, "event": threading.Event(), "control": s,
              "cancelled": False, "reason": "", "cancel_local": False}
        with self.lock:
            self.offers[oid] = st
        s.send({"t": "answer", "offer": oid, "decision": "accept", "resume": resume})
        if not asked:
            self.on_accepted(oid, offer, peer)
        reader = threading.Thread(target=self.read_control, args=(s, oid, st), daemon=True)
        reader.start()
        try:
            self.run_offer(s, oid, st, items, total, pdir)
        finally:
            self.stop_reader(s, reader, st)

    @staticmethod
    def stop_reader(s: Stream, reader: threading.Thread, st: dict):
        """End the control reader before the stream is closed. Closing under a blocked reader frees the fd
        number; the next open() reuses it and the reader's TLS read takes a record header from that file."""
        if st["event"].is_set() and not st["cancelled"]:
            reader.join(BYE_SECONDS)  # the sender's bye ends it
        if reader.is_alive():
            try:
                s.sock.shutdown(socket.SHUT_RDWR)  # wakes the reader; the fd stays open until it returns
            except OSError:
                pass
            reader.join()

    def run_offer(self, s: Stream, oid: str, st: dict, items: list, total: int, pdir: Path):
        last = 0.0
        while not st["event"].wait(0.25):
            if st["cancel_local"]:
                st["cancelled"], st["reason"] = True, "cancel"
                try:
                    s.send({"t": "cancel", "offer": oid, "reason": "user"})
                except OSError:
                    pass
            if st["cancelled"]:
                break
            if time.time() - last >= 0.25:
                last = time.time()
                try:
                    s.send({"t": "progress", "offer": oid, "done": st["done"], "total": total})
                except OSError:
                    st["reason"] = "peer closed"
                    break
                self.on_progress(oid, st["done"], total)
        if st["cancelled"] or len(st["results"]) < len(items):
            with self.lock:
                if self.offers.get(oid) is st:  # a resumed copy of this offer may already be running
                    del self.offers[oid]
            if st["reason"] == "cancel":
                self.on_finished(oid, "cancelled", {})
            else:
                self.on_finished(oid, "failed", {"reason": st["reason"] or "peer closed"})
            return  # partials stay for resume
        landed = self.land(oid, st)
        with self.lock:
            if self.offers.get(oid) is st:
                del self.offers[oid]
        saved = [r for r in st["results"].values() if r["status"] == "saved"]
        self.on_finished(oid, "received" if saved else "failed",
                         {"paths": [r["path"] for r in saved if "path" in r], "landed": landed,
                          "texts": st.get("texts", []), **({} if saved else {"reason": "integrity"})})
        try:
            s.send({"t": "progress", "offer": oid, "done": total, "total": total})
            s.send({"t": "receipt", "offer": oid, "landed": landed,
                    "items": [{"i": i, **r} for i, r in sorted(st["results"].items())]})
        except OSError:
            pass
        shutil.rmtree(pdir, ignore_errors=True)

    def cancel(self, oid: str) -> bool:
        """Stop an accepted incoming offer; the progress loop tells the sender."""
        st = self.offers.get(oid)
        if not st:
            return False
        st["cancel_local"] = True
        return True

    def read_control(self, s: Stream, oid: str, st: dict):
        try:
            while True:
                f = s.recv()
                if f.get("t") == "cancel" and f.get("offer") == oid:
                    st["reason"], st["cancelled"] = "cancel", True
                    return
                if f.get("t") == "bye":
                    return
        except Exception:  # noqa: BLE001
            if not st["event"].is_set():
                st["reason"] = st["reason"] or "peer closed"
                st["cancelled"] = True

    def item(self, s: Stream):
        head = s.recv()
        oid, i, offset = head.get("offer"), int(head.get("i", -1)), int(head.get("offset", 0))
        st = self.offers.get(oid)
        if not st or st["peer"]["id"] != s.peer_id or i not in st["items"]:
            return
        it = st["items"][i]
        size = int(it["size"])
        part = st["pdir"] / f"{i}.part"
        have = part.stat().st_size if part.exists() else 0
        if offset != have:
            return
        with open(part, "ab") as f:
            left = size - offset
            while left > 0:
                chunk = s.sock.recv(min(CHUNK, left))
                if not chunk:
                    return  # broken: keep partial for resume
                f.write(chunk)
                left -= len(chunk)
                with self.lock:
                    st["done"] += len(chunk)
        ok = sha256_file(part) == it["sha256"]
        if not ok:
            part.unlink(missing_ok=True)
        st["results"][i] = {"status": "saved"} if ok else {"status": "failed", "reason": "integrity"}
        if len(st["results"]) == len(st["items"]):
            st["event"].set()

    def land(self, oid: str, st: dict) -> str:
        saved, texts = [], []
        for i, r in sorted(st["results"].items()):
            if r["status"] != "saved":
                continue
            it, part = st["items"][i], st["pdir"] / f"{i}.part"
            if it.get("kind") in ("text", "link"):
                texts.append(part.read_text(errors="replace"))
                continue
            target = unique_path(self.dest / safe_name(it["name"]))
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part, target)
            r["path"] = str(target)
            saved.append(target)
        st["texts"] = texts
        who = st["peer"]["name"] + ("" if st["peer"]["verified"] else " (not verified)")
        body = (f"{len(saved)} item{'s' if len(saved) != 1 else ''} in Downloads" if saved else "") + \
            ("\n" if saved and texts else "") + "\n".join(t[:200] for t in texts)
        self.notify(f"From {who}", body or "Received")
        return "downloads"


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    stem, suf, n = p.stem, p.suffix, 2
    while (p.with_name(f"{stem} ({n}){suf}")).exists():
        n += 1
    return p.with_name(f"{stem} ({n}){suf}")


def desktop_notify(title: str, body: str):
    try:
        subprocess.run(["notify-send", "--app-name=Nearby", "--icon=folder-download-symbolic", title, body],
                       timeout=5, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
    print(f"hand: {title}: {body}", flush=True)


def build_items(paths: list[str], texts: list[str], links: list[str]):
    items, sources = [], {}
    i = 0
    for p in paths:
        root = Path(p)
        files = [root] if root.is_file() else sorted(f for f in root.rglob("*") if f.is_file() and not f.is_symlink())
        for f in files:
            name = f.name if f == root else f"{root.name}/{f.relative_to(root).as_posix()}"
            items.append({"i": i, "kind": "file", "name": name,
                          "mime": mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                          "size": f.stat().st_size, "sha256": sha256_file(f)})
            sources[i] = ("file", f)
            i += 1
    for kind, values in (("text", texts), ("link", links)):
        for v in values:
            data = v.encode()
            items.append({"i": i, "kind": kind, "name": f"{kind}.txt",
                          "mime": "text/plain" if kind == "text" else "text/uri-list",
                          "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            sources[i] = ("bytes", data)
            i += 1
    return items, sources


class Sender:
    def __init__(self, state: State, transport: Transport):
        self.state, self.transport = state, transport
        self.controls: dict[str, Stream] = {}  # offer id -> control stream while sending (cancel closes it)

    def send(self, addr, peer_id, paths=(), texts=(), links=(), offer_id=None, code=None, save="",
             on_progress=None, cancel: threading.Event | None = None, parallel=4) -> dict:
        items, sources = build_items(list(paths), list(texts), list(links))
        oid = offer_id or secrets.token_hex(16)
        total = sum(i["size"] for i in items)
        names = [i["name"] for i in items if i["kind"] == "file"]
        preview = (names[0] + (f" and {len(items) - 1} more" if len(items) > 1 else "")) if names else \
            (texts[0][:80] if texts else links[0][:80] if links else "")
        c = self.transport.open(addr, peer_id, "C")
        self.controls[oid] = c
        try:
            hello = {"t": "hello", "v": 1, "name": self.state.d["name"], "kind": self.state.d["kind"]}
            if code:
                hello["code"] = code_mac(code, self.transport.ident.id, c.peer_id)
                hello["save"] = save
            c.send(hello)
            reply = c.recv()
            if code:
                if not hmac.compare_digest(str(reply.get("code", "")), code_mac(code, c.peer_id, self.transport.ident.id)):
                    return {"outcome": "failed", "reason": "wrong-code"}
                if save:
                    self.state.remember(c.peer_id, str(reply.get("name", ""))[:64], save)
                    return {"outcome": "paired", "peer": c.peer_id}
            c.send({"t": "offer", "offer": oid, "items": items, "total": total, "preview": {"text": preview}})
            ans = c.recv()
            if ans.get("decision") != "accept":
                return {"outcome": "declined", "offer": oid}
            resume = {int(k): int(v) for k, v in (ans.get("resume") or {}).items()}

            def push(it):
                off = resume.get(it["i"], 0)
                if off >= it["size"] and it["size"] > 0:
                    off = it["size"]
                s = self.transport.open(addr, c.peer_id, "I")
                try:
                    s.send({"t": "item", "offer": oid, "i": it["i"], "offset": off})
                    kind, src = sources[it["i"]]
                    if kind == "bytes":
                        s.sock.sendall(src[off:])
                        return
                    with open(src, "rb") as f:
                        f.seek(off)
                        while chunk := f.read(CHUNK):
                            if cancel and cancel.is_set():
                                return
                            s.sock.sendall(chunk)
                finally:
                    s.close()

            pool = ThreadPoolExecutor(max_workers=parallel)
            futs = [pool.submit(push, it) for it in items]
            while True:
                if cancel and cancel.is_set():
                    c.send({"t": "cancel", "offer": oid, "reason": "user"})
                    return {"outcome": "cancelled", "offer": oid}
                f = c.recv()
                if f.get("t") == "progress" and on_progress:
                    on_progress(f["done"], f["total"])
                elif f.get("t") == "receipt":
                    for fu in futs:
                        fu.result(timeout=5)
                    c.send({"t": "bye"})
                    ok = all(r["status"] == "saved" for r in f["items"])
                    return {"outcome": "sent" if ok else "failed", "offer": oid, "receipt": f}
                elif f.get("t") == "cancel":
                    return {"outcome": "cancelled", "offer": oid}
        finally:
            self.controls.pop(oid, None)
            c.close()
