# SPDX-License-Identifier: Apache-2.0
"""Universal Clipboard (ADR-054 §3 "Clipboard and Handoff", ADR-062): the latest copy on one
device pastes on the account's other computers and handhelds for two minutes.

The shell reads the clipboard (only it can, on Wayland) and hands a copy here; this
module seals it for the other devices and reads theirs. Each device keeps one record,
named by its device ID, in the ``clipboard`` zone. Besides the zone key, the copy is
sealed again under a fresh content key HPKE-wrapped to each eligible member's X25519
key (Computers and Handhelds; never a TV or a removed device), as Continue does.

Record (JSON, in the zone):
    {"v": 1, "device": ID, "copied": unix ms, "expires": unix s, "nonce": b64,
     "sealed": b64 | null, "pieces": [blob id, ...] | null, "size": n,
     "keys": {device: b64(HPKE(content key))}}

Payload (sealed): u32 header length ‖ header JSON ‖ the bytes the header lists:
    {"format": 1, "copied": ms, "items": [[mime, n], ...], "files": [[name, n], ...]}

A copy lives for TTL seconds: its writer deletes the record and its pieces then, and
readers ignore it after ``expires``. Content marked secret (password-manager hints) or
copied from a password app never gets here: the shell drops it, and this module drops
it again.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from . import sodium
from .crypto import SUITE, CryptoError, b64, lp, unb64
from .engine import MAX_BLOB
from .hub import Offline

log = logging.getLogger(__name__)

ZONE = "clipboard"
FORMAT = 1
TTL = 120                       # seconds a copy can be pasted elsewhere
MAX_TOTAL = 16 * 1024 * 1024    # everything one copy carries: text, image or files
MAX_FILES = 64
INLINE_MAX = 128 * 1024         # a sealed copy up to this size sits in the record
PIECE = MAX_BLOB - 4096         # sealed bytes per Hub piece, under its limit after the piece's own framing
ELIGIBLE = {"computer", "handheld"}
READERS_FOR = 600               # seconds the member list is reused between full cycles
KEEP_RECEIVED = 3600            # received files stay this long, for a paste that opens them later

#: Formats that are carried. Others (app-private formats, rich editors' internal ones) stay on the device.
TEXT = ("text/plain;charset=utf-8", "text/plain", "text/html", "text/rtf", "text/markdown")
IMAGES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml")
FILES = ("text/uri-list", "x-special/gnome-copied-files", "application/vnd.portal.files")
CARRIED = set(TEXT) | set(IMAGES)

#: Content an app marked secret or transient: KDE/KeePassXC's password-manager hint, GTK and GNOME
#: "sensitive" hints, the macOS (nspasteboard.org) and Windows cloud-clipboard opt-outs.
SECRET = re.compile(r"x-kde-passwordmanagerhint|sensitive|concealed|org\.nspasteboard\.(concealedtype|transienttype)"
                    r"|excludeclipboardcontentfrommonitorprocessing|canuploadtocloudclipboard|canincludeinclipboardhistory"
                    r"|application/x-copyq-hidden", re.I)
#: Password managers and one-time-code apps: whatever they copy stays on the device.
PASSWORD_APPS = frozenset({
    "org.keepassxc.keepassxc", "keepassxc", "com.bitwarden.desktop", "bitwarden", "1password", "com.onepassword.onepassword",
    "org.gnome.world.secrets", "org.gnome.passwordsafe", "org.gnome.seahorse.application", "seahorse",
    "com.belmoussaoui.authenticator", "org.kde.keepassxc", "org.kde.kwalletmanager5", "org.kde.kwalletmanager",
    "me.proton.pass", "proton-pass", "com.enpass.enpass", "enpass", "io.github.seadve.kooha.secrets",
    "org.projectluma.keychain", "org.projectluma.passwords", "com.github.ztefn.haguichi.secrets",
    "dev.geopjr.collision.secrets", "com.github.alainm23.keyrings", "org.gnome.keyring",
})


def secret_types(mimetypes) -> bool:
    return any(isinstance(m, str) and SECRET.search(m) for m in mimetypes or ())


def password_app(app: str | None) -> bool:
    name = (app or "").strip().lower().removesuffix(".desktop")
    return bool(name) and (name in PASSWORD_APPS or name.rsplit(".", 1)[-1] in {"keepassxc", "bitwarden", "1password", "secrets"})


def _info(account: str, writer: str, reader: str, copied: int) -> bytes:
    return lp("luma-clipboard-key-v1", account, writer, reader, copied)


def _aad(account: str, writer: str, copied: int) -> bytes:
    return lp("luma-clipboard-v1", account, writer, copied)


def received_dir() -> Path:
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "luma" / "clipboard"


def file_paths(uri_list: bytes) -> list[Path]:
    """Local files named by a text/uri-list or x-special/gnome-copied-files body."""
    out = []
    for line in uri_list.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line in ("copy", "cut"):
            continue
        url = urlparse(line)
        if url.scheme != "file" or url.netloc not in ("", "localhost"):
            return []           # a remote URI: the list travels as text instead
        out.append(Path(unquote(url.path)))
    return out


def pack(copied: int, items: dict[str, bytes], files: list[tuple[str, bytes]]) -> bytes:
    header = {"format": FORMAT, "copied": copied, "items": [[m, len(d)] for m, d in items.items()],
              "files": [[n, len(d)] for n, d in files]}
    head = json.dumps(header, separators=(",", ":")).encode()
    return len(head).to_bytes(4, "big") + head + b"".join(items.values()) + b"".join(d for _n, d in files)


def unpack(payload: bytes) -> dict:
    size = int.from_bytes(payload[:4], "big")
    header = json.loads(payload[4:4 + size])
    if header.get("format") != FORMAT:
        raise CryptoError("a clipboard copy of an unknown format")
    at = 4 + size
    items, files = {}, []
    for mime, length in header.get("items", []):
        items[str(mime)] = payload[at:at + int(length)]
        at += int(length)
    for name, length in header.get("files", []):
        files.append((str(name), payload[at:at + int(length)]))
        at += int(length)
    if at != len(payload):
        raise CryptoError("a clipboard copy does not match its header")
    return {"copied": int(header["copied"]), "items": items, "files": files}


def safe_name(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/")).strip().lstrip(".")
    name = re.sub(r"[\x00-\x1f\x7f/]", "", name)[:200]
    return name or "file"


class TooLarge(ValueError):
    pass


class Clipboard:
    def __init__(self, engine, account, local, device: str, devices, enabled=lambda: True) -> None:
        self.engine = engine
        self.account = account
        self.local = local
        self.device = device
        self.devices = devices          # callable: the Hub's device list (name, class, state)
        self.enabled = enabled          # callable: Sync on and the Clipboard category on, on this device
        self.lock = threading.RLock()
        self._readers: tuple[float, dict[str, bytes]] = (0.0, {})
        self._names: dict[str, str] = {}
        self._timer: threading.Timer | None = None
        self.announced = ""             # the last copy told to the shell (device:copied)

    # ------------------------------------------------------------ writing
    def _members(self, fresh: bool = False) -> dict[str, bytes]:
        at, readers = self._readers
        if not fresh and readers and time.monotonic() - at < READERS_FOR:
            return readers
        devices = self.devices()
        classes = {d["device"]: d.get("class", "computer") for d in devices if d.get("state") == "member"}
        self._names = {d["device"]: d.get("name", "") for d in devices}
        readers = {device: unb64(keys["box"]) for device, keys in self.account.members(cached=True).items()
                   if device != self.device and classes.get(device) in ELIGIBLE}
        self._readers = (time.monotonic(), readers)
        return readers

    def collect(self, items: dict[str, bytes], mimetypes=(), app: str = "") -> tuple[dict[str, bytes], list[tuple[str, bytes]]]:
        """What of a shell copy travels: carried formats and the files a file copy names. Raises TooLarge."""
        if secret_types(list(mimetypes) + list(items)) or password_app(app):
            return {}, []
        files: list[tuple[str, bytes]] = []
        listing = items.get("x-special/gnome-copied-files") or items.get("text/uri-list")
        if listing:
            total = 0
            for path in file_paths(listing)[:MAX_FILES + 1]:
                if len(files) >= MAX_FILES:
                    raise TooLarge("too many files")
                try:
                    st = os.stat(path, follow_symlinks=True)
                except OSError:
                    continue
                if not os.path.isfile(path):
                    continue        # folders stay on this device
                total += st.st_size
                if total > MAX_TOTAL:
                    raise TooLarge("files")
                with open(path, "rb") as handle:
                    files.append((safe_name(path.name), handle.read(MAX_TOTAL + 1)))
        carried = {m: bytes(d) for m, d in items.items() if m in CARRIED and d}
        if files:
            carried = {m: d for m, d in carried.items() if m in TEXT}   # the files' names as text, for text fields
        if sum(map(len, carried.values())) + sum(len(d) for _n, d in files) > MAX_TOTAL:
            raise TooLarge("copy")
        return carried, files

    def publish(self, items: dict[str, bytes], mimetypes=(), app: str = "", copied: int | None = None) -> str:
        """Seal this device's newest copy for the others. Returns what happened."""
        copied = int(copied or time.time() * 1000)
        with self.lock:
            self.local.put("clipboard_local", copied)
            if not self.enabled():
                return "off"
            if getattr(self.account, "device_class", "computer") not in ELIGIBLE:
                return "off"
            try:
                carried, files = self.collect(items, mimetypes, app)
            except TooLarge:
                log.info("clipboard: a copy larger than %d MB stays on this device", MAX_TOTAL >> 20)
                self.withdraw()
                return "too_large"
            if not carried and not files:
                # A secret or an unknown format: an older copy must not outlive it elsewhere.
                self.withdraw()
                return "kept"
            readers = self._members()
            if not readers:
                return "no_readers"
            account = self.account.account
            key, nonce = os.urandom(32), os.urandom(24)
            sealed = sodium.encrypt(key, nonce, pack(copied, carried, files), _aad(account, self.device, copied))
            record = {"v": FORMAT, "device": self.device, "copied": copied, "expires": copied // 1000 + TTL,
                      "nonce": b64(nonce), "sealed": None, "pieces": None, "size": len(sealed),
                      "keys": {d: b64(SUITE.encrypt(key, X25519PublicKey.from_public_bytes(pub), _info(account, self.device, d, copied)))
                               for d, pub in sorted(readers.items())}}
            zone = self.engine.zone(ZONE)["zone"]
            old = self._own_pieces()
            if len(sealed) <= INLINE_MAX:
                record["sealed"] = b64(sealed)
            else:
                record["pieces"] = [self.engine.put_blob(zone, sealed[at:at + PIECE])[0] for at in range(0, len(sealed), PIECE)]
            saved, _now = self.engine.save(ZONE, self.device, record)
            if not saved:
                saved, _now = self.engine.save(ZONE, self.device, record)
            self._drop_pieces(zone, [p for p in old if p not in (record["pieces"] or [])])
            self._expire_at(copied)
            log.info("clipboard: shared a copy (%d bytes, %d files) with %d devices", len(sealed), len(files), len(readers))
            return "published" if saved else "conflict"

    def _own_pieces(self) -> list[str]:
        _version, value = self.engine.get(ZONE, self.device)
        return list(value.get("pieces") or []) if isinstance(value, dict) else []

    def _drop_pieces(self, zone: str, pieces: list[str]) -> None:
        if pieces:
            try:
                self.engine.delete_blobs(zone, pieces)
            except Exception as error:  # noqa: BLE001 - the next withdraw or tidy deletes them
                log.info("clipboard: old pieces stay for now: %s", error)

    def _expire_at(self, copied: int) -> None:
        if self._timer is not None:
            self._timer.cancel()
        delay = max(1.0, copied / 1000 + TTL - time.time())
        self._timer = threading.Timer(delay, self._expired, args=(copied,))
        self._timer.daemon = True
        self._timer.start()

    def _expired(self, copied: int) -> None:
        try:
            with self.lock:
                _version, value = self.engine.get(ZONE, self.device)
                if isinstance(value, dict) and int(value.get("copied", 0)) == copied:
                    self.withdraw()
        except Exception as error:  # noqa: BLE001 - tidy() at the next cycle deletes it
            log.info("clipboard: the expired copy stays until the next cycle: %s", error)

    def withdraw(self) -> str:
        """Delete this device's copy from the Hub (it expired, or a newer copy stays here)."""
        with self.lock:
            _version, value = self.engine.get(ZONE, self.device)
            if not value:
                return "none"
            info = self.engine.zone(ZONE, create=False)
            self.engine.save(ZONE, self.device, None)
            if info:
                self._drop_pieces(info["zone"], list(value.get("pieces") or []) if isinstance(value, dict) else [])
            return "withdrawn"

    def tidy(self) -> None:
        """At each full cycle: an expired copy of this device's leaves the Hub; the member list is read again."""
        with self.lock:
            if self.engine.zone(ZONE, create=False) is None:
                return
            self.fetch()
            _version, value = self.engine.get(ZONE, self.device)
            if isinstance(value, dict) and int(value.get("expires", 0)) <= time.time():
                self.withdraw()
            self._readers = (0.0, {})

    def _member_ids(self) -> set[str]:
        """The account's members, read at most every READERS_FOR seconds (each read asks the Hub for the log)."""
        at, ids = getattr(self, "_ids", (0.0, set()))
        if not ids or time.monotonic() - at >= READERS_FOR:
            ids = set(self.account.members(cached=True))
            self._ids = (time.monotonic(), ids)
        return ids

    # ------------------------------------------------------------ reading
    def fetch(self, listed: bool = False) -> bool:
        """Bring the zone's changes here. True when another device's copy changed. ``listed``: the zones were just
        listed for the Hub's current sequence (Sync.list_zones): no request when the clipboard zone shows nothing new."""
        with self.lock:
            known = getattr(self.engine, "known", None)
            info = known(ZONE) if listed and known is not None else None
            if info is not None and isinstance(info.get("seq"), int) and self.engine.local.token(info["zone"]) >= info["seq"]:
                return False
            return any(name != self.device for name, _value, _writer in self.engine.fetch(ZONE))

    def _newest(self) -> dict | None:
        now = time.time()
        members = self._member_ids()
        best = None
        for name, (_version, value, _writer) in self.engine.all(ZONE).items():
            if not isinstance(value, dict) or value.get("v") != FORMAT or name == self.device:
                continue
            if value.get("device") != name or name not in members:
                continue
            if int(value.get("expires", 0)) <= now or self.device not in value.get("keys", {}):
                continue
            if best is None or int(value["copied"]) > int(best["copied"]):
                best = value
        return best

    def offer(self) -> dict | None:
        """The newest other device's copy that this device hasn't copied over since, without its content."""
        with self.lock:
            if not self.enabled():
                return None
            record = self._newest()
            if record is None or int(record["copied"]) <= int(self.local.get("clipboard_local", 0)):
                return None
            if not self._names:
                try:
                    self._names = {d["device"]: d.get("name", "") for d in self.devices()}
                except Offline:
                    pass
            return {"id": f"{record['device']}:{record['copied']}", "device": record["device"],
                    "name": self._names.get(record["device"], ""), "copied": int(record["copied"]),
                    "expires": int(record["expires"]), "size": int(record.get("size", 0))}

    def refresh(self, listed: bool = False) -> dict | None:
        """After a Hub wake: the offer if it is new since the last one announced, else None."""
        with self.lock:
            if not self.enabled() or self.engine.zone(ZONE, create=False) is None:
                return None
            if not self.fetch(listed) and self.announced:
                return None                 # nothing new from another device since the last offer
            offer = self.offer()
            if offer is None or offer["id"] == self.announced:
                return None
            self.announced = offer["id"]
            return offer

    def take(self, offer_id: str) -> dict:
        """An offer's content for the shell to put on the clipboard: {copied, device, name, items}.
        Files are written under the cache and named by text/uri-list and x-special/gnome-copied-files."""
        device, _, copied = offer_id.partition(":")
        with self.lock:
            record = self._newest()
            if record is None or record["device"] != device or str(record["copied"]) != copied:
                raise KeyError(offer_id)
            zone = self.engine.zone(ZONE, create=False)["zone"]
            if record.get("sealed"):
                sealed = unb64(record["sealed"])
            else:
                sealed = b"".join(self.engine.get_blob(zone, piece) for piece in record.get("pieces") or [])
            if len(sealed) != int(record.get("size", -1)) or len(sealed) > MAX_TOTAL + 64 * 1024:
                raise CryptoError("a clipboard copy has the wrong size")
            account = self.account.account
            key = SUITE.decrypt(unb64(record["keys"][self.device]), self.account.keys().box,
                                _info(account, device, self.device, int(copied)))
            content = unpack(sodium.decrypt(key, unb64(record["nonce"]), sealed, _aad(account, device, int(copied))))
            if content["copied"] != int(copied):
                raise CryptoError("a clipboard copy does not match its record")
            items = {m: d for m, d in content["items"].items() if m in CARRIED}
            if content["files"]:
                paths = self._write_files(offer_id, content["files"])
                uris = [p.as_uri() for p in paths]
                items["text/uri-list"] = ("\r\n".join(uris) + "\r\n").encode()
                items["x-special/gnome-copied-files"] = ("copy\n" + "\n".join(uris)).encode()
                items.setdefault("text/plain;charset=utf-8", "\n".join(str(p) for p in paths).encode())
            return {"copied": int(copied), "device": device, "name": self._names.get(device, ""), "items": items}

    def _write_files(self, offer_id: str, files: list[tuple[str, bytes]]) -> list[Path]:
        root = received_dir()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        now = time.time()
        for old in root.iterdir():
            try:
                if now - old.stat().st_mtime > KEEP_RECEIVED:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        folder = root / re.sub(r"[^0-9A-Za-z_-]", "-", offer_id)
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(mode=0o700)
        out, used = [], set()
        for name, data in files:
            name = safe_name(name)
            stem, dot, ext = name.partition(".")
            n = 2
            while name in used:
                name = f"{stem} ({n}){dot}{ext}"
                n += 1
            used.add(name)
            path = folder / name
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            out.append(path)
        return out

    def copied_here(self, copied: int | None = None) -> None:
        """The shell copied something it doesn't share (a secret): older copies elsewhere stop winning here."""
        with self.lock:
            self.local.put("clipboard_local", int(copied or time.time() * 1000))
