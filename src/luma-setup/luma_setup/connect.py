# SPDX-License-Identifier: Apache-2.0
"""Luma Connect from the setup sheet: the OAuth 2.0 device authorization grant (RFC 8628).

The setup session has no browser, so the person approves the sign-in on their
phone or another device: the sheet shows the verification address and the
code the identity provider issued. Only when the device's Connect client
configuration exists (/etc/luma-connect/client.json) and the provider
advertises a device_authorization_endpoint is it offered; otherwise the page
records "sign me in later". The token is held in memory and handed to the
root helper at Finish, which seals it for the new account (luma-keyring's
systemd-creds path); it is never written in plain text.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from gi.repository import GLib
from .i18n import _

__all__ = ("ConnectFlow", "show_code", "qr_modules")

log = logging.getLogger("luma-setup")
CLIENT = Path("/etc/luma-connect/client.json")


class ConnectFlow:
    def __init__(self, changed: Callable[[], None]) -> None:
        self._changed = changed
        self.code = ""
        self.url = ""
        self.url_short = ""
        self.qr = None
        self.token: str | None = None
        self.account = ""
        self.done = False
        self.later = False
        self.started = False
        self.why = ""
        self._stop = threading.Event()
        self.config = self._config()
        self.available = self.config is not None

    @staticmethod
    def _config() -> dict | None:
        try:
            data = json.loads(CLIENT.read_text(encoding="utf-8"))
            return data if data.get("issuer") and data.get("client_id") else None
        except (OSError, ValueError):
            return None

    def _tell(self) -> None:
        GLib.idle_add(lambda: (self._changed(), False)[1])

    def start(self) -> None:
        if self.started or not self.available:
            return
        self.started = True
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _post(self, url: str, fields: dict) -> dict:
        body = urllib.parse.urlencode(fields).encode()
        request = urllib.request.Request(url, data=body, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.loads(response.read(65536))
        except urllib.error.HTTPError as error:
            return json.loads(error.read(65536) or b"{}")

    def _run(self) -> None:
        cfg = self.config
        try:
            with urllib.request.urlopen(cfg["issuer"] + "/.well-known/openid-configuration", timeout=15) as r:
                meta = json.loads(r.read(262144))
            endpoint = meta.get("device_authorization_endpoint")
            if not endpoint:
                self.why = _("Sign in to Luma Connect from your desktop once Luma starts.")
                self.available = False
                self._tell()
                return
            grant = self._post(endpoint, {"client_id": cfg["client_id"],
                                          "scope": cfg.get("scope", "openid profile email offline_access")})
            self.code = show_code(grant["user_code"])
            self.url = grant.get("verification_uri_complete") or grant["verification_uri"]
            self.url_short = urllib.parse.urlsplit(grant["verification_uri"]).netloc + \
                urllib.parse.urlsplit(grant["verification_uri"]).path
            self._tell()
            interval = max(5, int(grant.get("interval", 5)))
            deadline = time.monotonic() + int(grant.get("expires_in", 600))
            while not self._stop.wait(interval) and time.monotonic() < deadline:
                answer = self._post(meta["token_endpoint"], {
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": grant["device_code"], "client_id": cfg["client_id"]})
                if "access_token" in answer:
                    self.token = json.dumps(answer)
                    self.account = _account(answer.get("id_token", ""))
                    self.done = True
                    self._tell()
                    return
                if answer.get("error") == "slow_down":
                    interval += 5
                elif answer.get("error") not in ("authorization_pending", None):
                    break
            self.code = ""
            self.why = _("That code has run out. Sign in from your desktop once Luma starts.")
            self._tell()
        except (OSError, ValueError, KeyError) as error:
            log.info("Connect sign-in unavailable: %s", error)
            self.why = _("Sign in to Luma Connect from your desktop once Luma starts.")
            self._tell()


def show_code(code: str) -> str:
    """The user code as the sheet shows it: upper case, in groups of four (ABCD-EFGH)."""
    bare = "".join(ch for ch in code.upper() if ch.isalnum())
    return "-".join(bare[i:i + 4] for i in range(0, len(bare), 4))


def _account(id_token: str) -> str:
    """The account's name from the ID token, for the sheet only (the token itself is verified by Connect)."""
    import base64
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(claims.get("preferred_username") or "")[:64]
    except (IndexError, ValueError):
        return ""


def qr_modules(text: str) -> list[list[bool]] | None:
    """The QR code of text (libqrencode, level M), as rows of dark modules; None without the library."""
    import ctypes
    import ctypes.util

    class QRcode(ctypes.Structure):
        _fields_ = [("version", ctypes.c_int), ("width", ctypes.c_int), ("data", ctypes.POINTER(ctypes.c_ubyte))]
    try:
        lib = ctypes.CDLL(ctypes.util.find_library("qrencode") or "libqrencode.so.4")
    except OSError:
        return None
    lib.QRcode_encodeString.restype = ctypes.POINTER(QRcode)
    lib.QRcode_encodeString.argtypes = (ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
    code = lib.QRcode_encodeString(text.encode(), 0, 1, 2, 1)   # any version, level M, 8-bit, case-sensitive
    if not code:
        return None
    try:
        width = code.contents.width
        data = code.contents.data
        return [[bool(data[y * width + x] & 1) for x in range(width)] for y in range(width)]
    finally:
        lib.QRcode_free(code)
