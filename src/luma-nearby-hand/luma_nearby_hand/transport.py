# SPDX-License-Identifier: Apache-2.0
"""Session transport behind a small interface (protocol.md §1, §8).

`Transport` is what Hand needs from a session: open/accept streams to an authenticated peer_id. luma-nearbyd
provides it over QUIC; `TlsTransport` is the stand-in (TLS 1.3 over TCP, one connection per stream, Ed25519
identity proved inside the channel).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import ssl
import struct
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.x509.oid import NameOID
import datetime

MAX_FRAME = 1 << 20
AUTH_CONTEXT = b"luma-hand/1 auth"


class ProtocolError(Exception):
    pass


def send_frame(sock, obj: dict) -> None:
    data = json.dumps(obj, separators=(",", ":")).encode()
    if len(data) > MAX_FRAME:
        raise ProtocolError("frame too large")
    sock.sendall(struct.pack(">I", len(data)) + data)


def _recv_exact(sock, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("stream closed")
        buf += chunk
    return bytes(buf)


def recv_frame(sock) -> dict:
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    if n > MAX_FRAME:
        raise ProtocolError("frame too large")
    obj = json.loads(_recv_exact(sock, n))
    if not isinstance(obj, dict):
        raise ProtocolError("frame is not an object")
    return obj


def spki_id(pub: Ed25519PublicKey) -> str:
    der = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


class Identity:
    """This device's Ed25519 key and self-signed certificate; peer_id = sha256(SPKI)."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        key_path, cert_path = directory / "hand-key.pem", directory / "hand-cert.pem"
        if not key_path.exists():
            key = Ed25519PrivateKey.generate()
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "luma-hand")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=3650)).sign(key, None))
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self.key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        self.key_path, self.cert_path = key_path, cert_path
        self.id = spki_id(self.key.public_key())

    def pub_hex(self) -> str:
        return self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


class Stream:
    """One Hand stream: kind 'C' (control) or 'I' (item), to an authenticated peer."""

    def __init__(self, sock, peer_id: str, kind: str, addr):
        self.sock, self.peer_id, self.kind, self.addr = sock, peer_id, kind, addr

    def send(self, obj):
        send_frame(self.sock, obj)

    def recv(self):
        return recv_frame(self.sock)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Transport:
    """Interface Hand uses. luma-nearbyd implements this over its QUIC sessions."""

    def serve(self, on_stream, answering=lambda: True) -> None:
        """on_stream(Stream) in a new thread per stream; while answering() is false nobody gets as far as a
        handshake, which would show them this device's key."""
        raise NotImplementedError

    def open(self, addr, peer_id: str | None, kind: str) -> Stream:
        raise NotImplementedError


class TlsTransport(Transport):
    def __init__(self, ident: Identity, port: int = 53532, bind: str = "0.0.0.0"):
        self.ident, self.port, self.bind = ident, port, bind
        self.srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.srv_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self.srv_ctx.load_cert_chain(ident.cert_path, ident.key_path)
        self.cli_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.cli_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self.cli_ctx.check_hostname = False
        self.cli_ctx.verify_mode = ssl.CERT_NONE  # pinned by SPKI hash below
        self._lsock = None

    @staticmethod
    def _peer_cert_id(tls) -> str:
        der = tls.getpeercert(binary_form=True)
        return spki_id(x509.load_der_x509_certificate(der).public_key())

    def serve(self, on_stream, answering=lambda: True):
        ls = socket.create_server((self.bind, self.port), reuse_port=False)
        self._lsock = ls
        self.port = ls.getsockname()[1]

        def handle(raw, addr):
            try:
                if not answering():
                    raw.close()
                    return
                raw.settimeout(30)
                tls = self.srv_ctx.wrap_socket(raw, server_side=True)
                nonce = os.urandom(32)
                send_frame(tls, {"t": "challenge", "nonce": nonce.hex(), "id": self.ident.id})
                auth = recv_frame(tls)
                pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(auth["pub"]))
                pub.verify(bytes.fromhex(auth["sig"]), AUTH_CONTEXT + self.ident.id.encode() + nonce)
                kind = auth.get("stream")
                if kind not in ("C", "I"):
                    raise ProtocolError("bad stream kind")
                tls.settimeout(120)
                on_stream(Stream(tls, spki_id(pub), kind, addr))
            except Exception:
                raw.close()

        def loop():
            while True:
                try:
                    raw, addr = ls.accept()
                except OSError:
                    return
                threading.Thread(target=handle, args=(raw, addr), daemon=True).start()

        threading.Thread(target=loop, daemon=True).start()

    def open(self, addr, peer_id, kind):
        raw = socket.create_connection(addr, timeout=15)
        tls = self.cli_ctx.wrap_socket(raw)
        got = self._peer_cert_id(tls)
        if peer_id and not hmac.compare_digest(got, peer_id):
            tls.close()
            raise ProtocolError("peer key does not match")
        ch = recv_frame(tls)
        if ch.get("id") != got:
            tls.close()
            raise ProtocolError("challenge id mismatch")
        sig = self.ident.key.sign(AUTH_CONTEXT + got.encode() + bytes.fromhex(ch["nonce"]))
        send_frame(tls, {"t": "auth", "pub": self.ident.pub_hex(), "sig": sig.hex(), "stream": kind})
        tls.settimeout(120)
        return Stream(tls, got, kind, addr)

    def close(self):
        if self._lsock:
            self._lsock.close()
