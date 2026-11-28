# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""An in-process fake AirPlay 2 receiver for tests, bound to 127.0.0.1 only.

Implements the receiver side of transient and HomeKit PIN pairing (SRP-6a
3072/SHA-512, Ed25519, X25519), the ChaCha20-Poly1305 control channel, and
scriptable SETUP behaviour, so the probe can be exercised end to end without a
real device. It is written from the protocol description, independently of
the client classes (it only shares TLV8, HKDF and the frame cipher helpers).
"""

from __future__ import annotations

import asyncio
import os
import plistlib
import threading
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from luma_cast_airplay import tlv8
from luma_cast_airplay.features import parse_features
from luma_cast_airplay.hap_session import HapSession
from luma_cast_airplay.pairing import CONTROL_READ_INFO, CONTROL_WRITE_INFO, hkdf
from luma_cast_airplay.srp import GROUP_3072_SHA512 as G
from luma_cast_airplay.srp import H, int_to_bytes, pad

T = tlv8.Tag
PLIST = "application/x-apple-binary-plist"


def _n(label: bytes) -> bytes:
    return b"\x00" * (12 - len(label)) + label


@dataclass
class _Conn:
    plain: bytes = b""
    cipher: HapSession = None
    transient: bool = False
    salt: bytes = b""
    v: int = 0
    b: int = 0
    B: int = 0
    K: bytes = b""
    client_pub: bytes = b""
    server_pub: bytes = b""
    shared: bytes = b""
    verify_key: bytes = b""


class FakeReceiver:
    DEVICE_ID = "AA:BB:CC:00:11:22"

    def __init__(self, *, pin: str = "1234", allow_transient: bool = False,
                 mirror: str = "close", base_setup: str = "accept",
                 corrupt_keys: bool = False) -> None:
        self.pin = pin
        self.allow_transient = allow_transient
        self.mirror = mirror
        self.base_setup = base_setup
        self.corrupt_keys = corrupt_keys
        self.ltsk = Ed25519PrivateKey.generate()
        self.pairing_id = self.DEVICE_ID.encode()
        self.paired: dict = {}
        self.code_on_screen = False
        self.pin_starts = 0
        self.requests: list = []
        self.setups: list = []
        self.errors: list = []
        self.plays: list = []
        self.presentation: dict = {}
        self.stopped = 0
        self.port = 0
        self._loop = None
        self._server = None
        self._thread = None

    # lifecycle
    def start_in_thread(self) -> int:
        ready = threading.Event()

        def runner() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._server = self._loop.run_until_complete(
                asyncio.start_server(self._handle, "127.0.0.1", 0))
            self.port = self._server.sockets[0].getsockname()[1]
            ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=runner, name="fake-airplay-receiver", daemon=True)
        self._thread.start()
        if not ready.wait(5):
            raise RuntimeError("fake receiver did not start")
        return self.port

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._shutdown)
            self._thread.join(5)

    def _shutdown(self) -> None:
        self._server.close()
        self._loop.stop()

    def info(self) -> dict:
        return {
            "deviceID": self.DEVICE_ID,
            "features": parse_features("0x7F8AD0,0x38BCF46"),
            "statusFlags": 0x244,
            "model": "FakeTV1,1",
            "name": "Fake TV",
            "pi": "5B3B1B0C-0000-4000-8000-000000000001",
            "srcvers": "0.0-test",
        }

    # transport
    async def _handle(self, reader, writer) -> None:
        conn = _Conn()
        try:
            while True:
                request = await self._read_request(reader, conn)
                if request is None:
                    break
                method, uri, headers, body = request
                self.requests.append((method, uri, conn.cipher is not None))
                if not await self._dispatch(conn, writer, method, uri, headers, body):
                    break
        except Exception as exc:  # noqa: BLE001  (a real TV just drops the connection)
            self.errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            writer.close()

    async def _read_request(self, reader, conn):
        while b"\r\n\r\n" not in conn.plain:
            chunk = await reader.read(65536)
            if not chunk:
                return None
            conn.plain += conn.cipher.decrypt(chunk) if conn.cipher else chunk
        head, _, rest = conn.plain.partition(b"\r\n\r\n")
        lines = head.decode("utf-8").split("\r\n")
        method, uri, _ = lines[0].split(" ", 2)
        headers = {}
        for line in lines[1:]:
            key, _, value = line.partition(":")
            headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length", "0"))
        while len(rest) < length:
            chunk = await reader.read(65536)
            if not chunk:
                return None
            rest += conn.cipher.decrypt(chunk) if conn.cipher else chunk
        conn.plain = rest[length:]
        return method, uri, headers, rest[:length]

    async def _send(self, writer, conn, headers, code, message, body=b"", ctype="application/octet-stream"):
        head = f"RTSP/1.0 {code} {message}\r\nCSeq: {headers.get('cseq', '0')}\r\nServer: AirTunes/0.0\r\n"
        if body:
            head += f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
        raw = head.encode() + b"\r\n" + body
        writer.write(conn.cipher.encrypt(raw) if conn.cipher else raw)
        await writer.drain()

    def _enable(self, conn, secret: bytes) -> None:
        salt = "Wrong-Salt" if self.corrupt_keys else "Control-Salt"
        # The receiver writes what the sender reads, and reads what it writes.
        conn.cipher = HapSession(write_key=hkdf(salt, CONTROL_READ_INFO, secret),
                                 read_key=hkdf(salt, CONTROL_WRITE_INFO, secret))

    async def _dispatch(self, conn, writer, method, uri, headers, body) -> bool:
        async def reply(code=200, message="OK", payload=b"", ctype="application/octet-stream"):
            await self._send(writer, conn, headers, code, message, payload, ctype)

        if method == "GET" and uri == "/info":
            await reply(payload=plistlib.dumps(self.info(), fmt=plistlib.FMT_BINARY), ctype=PLIST)
            return True
        if method == "POST" and uri == "/pair-pin-start":
            self.pin_starts += 1
            self.code_on_screen = True
            await reply()
            return True
        if method == "POST" and uri == "/pair-setup":
            return await self._pair_setup(conn, reply, tlv8.decode(body))
        if method == "POST" and uri == "/pair-verify":
            return await self._pair_verify(conn, reply, tlv8.decode(body))
        if method == "SETUP":
            if conn.cipher is None:
                await reply(470, "Connection Authorization Required")
                return False
            request = plistlib.loads(body)
            self.setups.append(request)
            if "streams" in request:
                if self.mirror == "close":
                    return False
                await reply(payload=plistlib.dumps({"streams": [{"type": 110, "dataPort": 7100}]},
                                                   fmt=plistlib.FMT_BINARY), ctype=PLIST)
                return True
            if self.base_setup == "close":
                return False
            await reply(payload=plistlib.dumps({"eventPort": 0, "timingPort": 0},
                                               fmt=plistlib.FMT_BINARY), ctype=PLIST)
            return True
        if method == "TEARDOWN":
            await reply()
            return True
        if method == "POST" and uri == "/play":
            request = plistlib.loads(body) if body else {}
            self.plays.append(request)
            await reply()
            location = request.get("Content-Location", "")
            if location.startswith("http"):
                asyncio.ensure_future(self._fetch_presentation(location))
            return True
        if method == "GET" and uri.startswith("/playback-info"):
            await reply(payload=plistlib.dumps({"rate": 1.0, "readyToPlay": True}, fmt=plistlib.FMT_BINARY),
                        ctype=PLIST)
            return True
        if method == "POST" and uri == "/stop":
            self.stopped += 1
            await reply()
            return True
        await reply(404, "Not Found")
        return True

    async def _fetch_presentation(self, master_url: str) -> None:
        """Play like a receiver: master and media playlists, init segment, then parts as they appear."""
        import urllib.request
        from urllib.parse import urljoin

        loop = asyncio.get_running_loop()

        def get(url):
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.read()

        fetched = self.presentation
        fetched.update({"url": master_url, "parts": 0, "init": 0, "errors": [], "valid_parts": 0, "codecs": ""})
        try:
            master = (await loop.run_in_executor(None, get, master_url)).decode()
            fetched["codecs"] = master.split('CODECS="', 1)[1].split('"', 1)[0] if 'CODECS="' in master else ""
            media_url = urljoin(master_url, [l for l in master.splitlines() if l and not l.startswith("#")][0])
            seen = set()
            for _ in range(60):
                media = (await loop.run_in_executor(None, get, media_url)).decode()
                if not fetched["init"] and '#EXT-X-MAP:URI="' in media:
                    init = await loop.run_in_executor(
                        None, get, urljoin(media_url, media.split('#EXT-X-MAP:URI="', 1)[1].split('"', 1)[0]))
                    fetched["init"] = len(init)
                    fetched["init_ok"] = init[4:8] == b"ftyp" and b"moov" in init
                for line in media.splitlines():
                    if line.startswith("#EXT-X-PART:") and 'URI="' in line:
                        name = line.split('URI="', 1)[1].split('"', 1)[0]
                        if name in seen:
                            continue
                        seen.add(name)
                        data = await loop.run_in_executor(None, get, urljoin(media_url, name))
                        fetched["parts"] += 1
                        if b"moof" in data[:64] and b"mdat" in data:
                            fetched["valid_parts"] += 1
                if fetched["valid_parts"] >= 6 or self.stopped:
                    break
                await asyncio.sleep(0.3)
        except Exception as error:  # noqa: BLE001 - recorded for the test
            fetched["errors"].append(f"{type(error).__name__}: {error}")

    async def _pair_setup(self, conn, reply, req) -> bool:
        state = req[T.STATE][0]
        if state == 1:
            transient = T.FLAGS in req and bool(req[T.FLAGS][0] & tlv8.FLAG_TRANSIENT)
            if not transient and not self.code_on_screen:
                await reply(payload=tlv8.encode({T.STATE: b"\x02", T.ERROR: bytes([tlv8.Error.UNAVAILABLE])}))
                return True
            conn.transient = transient
            password = b"3939" if transient else self.pin.encode()
            conn.salt = os.urandom(16)
            x = int.from_bytes(H(G, conn.salt, H(G, b"Pair-Setup", b":", password)), "big")
            conn.v = pow(G.g, x, G.N)
            conn.b = int.from_bytes(os.urandom(32), "big")
            k = int.from_bytes(H(G, pad(G.N, G), pad(G.g, G)), "big")
            conn.B = (k * conn.v + pow(G.g, conn.b, G.N)) % G.N
            await reply(payload=tlv8.encode({T.STATE: b"\x02", T.SALT: conn.salt,
                                             T.PUBLIC_KEY: int_to_bytes(conn.B)}))
            return True
        if state == 3:
            A = int.from_bytes(req[T.PUBLIC_KEY], "big")
            u = int.from_bytes(H(G, pad(A, G), pad(conn.B, G)), "big")
            S = pow(A * pow(conn.v, u, G.N), conn.b, G.N)
            K = H(G, int_to_bytes(S))
            hx = bytes(p ^ q for p, q in zip(H(G, int_to_bytes(G.N)), H(G, int_to_bytes(G.g))))
            M1 = H(G, hx, H(G, b"Pair-Setup"), conn.salt, int_to_bytes(A), int_to_bytes(conn.B), K)
            if M1 != req[T.PROOF] or (conn.transient and not self.allow_transient):
                if not conn.transient:
                    self.code_on_screen = False
                await reply(payload=tlv8.encode({T.STATE: b"\x04", T.ERROR: bytes([tlv8.Error.AUTHENTICATION])}))
                return True
            conn.K = K
            await reply(payload=tlv8.encode({T.STATE: b"\x04", T.PROOF: H(G, int_to_bytes(A), M1, K)}))
            if conn.transient:
                self._enable(conn, K)
            return True
        if state == 5:
            chacha = ChaCha20Poly1305(hkdf("Pair-Setup-Encrypt-Salt", "Pair-Setup-Encrypt-Info", conn.K))
            inner = tlv8.decode(chacha.decrypt(_n(b"PS-Msg05"), req[T.ENCRYPTED_DATA], None))
            cid, ltpk, sig = inner[T.IDENTIFIER], inner[T.PUBLIC_KEY], inner[T.SIGNATURE]
            cx = hkdf("Pair-Setup-Controller-Sign-Salt", "Pair-Setup-Controller-Sign-Info", conn.K)
            Ed25519PublicKey.from_public_bytes(ltpk).verify(sig, cx + cid + ltpk)
            self.paired[cid] = ltpk
            self.code_on_screen = False
            ax = hkdf("Pair-Setup-Accessory-Sign-Salt", "Pair-Setup-Accessory-Sign-Info", conn.K)
            apk = self.ltsk.public_key().public_bytes_raw()
            sub = tlv8.encode({T.IDENTIFIER: self.pairing_id, T.PUBLIC_KEY: apk,
                               T.SIGNATURE: self.ltsk.sign(ax + self.pairing_id + apk)})
            await reply(payload=tlv8.encode({T.STATE: b"\x06",
                                             T.ENCRYPTED_DATA: chacha.encrypt(_n(b"PS-Msg06"), sub, None)}))
            return True
        return False

    async def _pair_verify(self, conn, reply, req) -> bool:
        state = req[T.STATE][0]
        if state == 1:
            conn.client_pub = req[T.PUBLIC_KEY]
            priv = X25519PrivateKey.generate()
            conn.server_pub = priv.public_key().public_bytes_raw()
            conn.shared = priv.exchange(X25519PublicKey.from_public_bytes(conn.client_pub))
            conn.verify_key = hkdf("Pair-Verify-Encrypt-Salt", "Pair-Verify-Encrypt-Info", conn.shared)
            sig = self.ltsk.sign(conn.server_pub + self.pairing_id + conn.client_pub)
            sub = tlv8.encode({T.IDENTIFIER: self.pairing_id, T.SIGNATURE: sig})
            enc = ChaCha20Poly1305(conn.verify_key).encrypt(_n(b"PV-Msg02"), sub, None)
            await reply(payload=tlv8.encode({T.STATE: b"\x02", T.PUBLIC_KEY: conn.server_pub,
                                             T.ENCRYPTED_DATA: enc}))
            return True
        if state == 3:
            inner = tlv8.decode(ChaCha20Poly1305(conn.verify_key).decrypt(
                _n(b"PV-Msg03"), req[T.ENCRYPTED_DATA], None))
            cid = inner[T.IDENTIFIER]
            ltpk = self.paired.get(cid)
            if ltpk is None:
                await reply(payload=tlv8.encode({T.STATE: b"\x04", T.ERROR: bytes([tlv8.Error.AUTHENTICATION])}))
                return True
            Ed25519PublicKey.from_public_bytes(ltpk).verify(inner[T.SIGNATURE],
                                                            conn.client_pub + cid + conn.server_pub)
            await reply(payload=tlv8.encode({T.STATE: b"\x04"}))
            self._enable(conn, conn.shared)
            return True
        return False
