#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Owner-run AirPlay receiver probe.

Answers one question for counsel: after proper pairing, will this receiver
open a screen-mirroring (type 110) stream without a FairPlay key, or does it
expect FairPlay?

In order, reporting every step:

1. connect to the receiver's control port and read ``/info``;
2. pair: pair-verify with a pairing saved by an earlier run; otherwise
   transient pairing; if the receiver wants a code, ask it to show one, prompt
   for the code on the terminal, run HomeKit pair-setup (SRP-6a, 3072-bit) and
   pair-verify, and save the pairing under
   ``$XDG_STATE_HOME/luma-cast/airplay/pairings`` (mode 0600);
3. switch the control channel to ChaCha20-Poly1305 and check it with ``/info``;
4. send the session SETUP over the encrypted channel (retried once);
5. send a type-110 stream SETUP with **no** ``ekey``/``eiv``, then TEARDOWN.

It sends no video or audio, contains no FairPlay or Apple code and never calls
``/fp-setup``. It never crashes: failures are recorded and explained, and a
JSON result and a final ``VERDICT:`` line are always printed.

Usage:
    airplay_probe.py <receiver-ip> [--port 7000] [--json out.json]
                     [-v [--log FILE]] [--pin-pairing] [--forget] [--no-save]
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import logging
import os
import plistlib
import secrets
import struct
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

IMPORT_ERROR: Optional[BaseException] = None
try:
    from luma_cast_airplay.features import feature_names, flag_names, parse_features
    from luma_cast_airplay.pairing import (
        HapPairSetup,
        HapPairVerify,
        PairingError,
        TransientPairing,
    )
    from luma_cast_airplay.rtsp import REDACTED_PLIST_KEYS, ReceiverClosed, RtspConnection
    from luma_cast_airplay.statestore import PairingStore, StoreError, receiver_key, state_dir
except Exception as _exc:  # noqa: BLE001  (for example python3-cryptography missing)
    IMPORT_ERROR = _exc

LOG = logging.getLogger("luma-cast-airplay.probe")
PROBE_VERSION = 2
PIN_ATTEMPTS = 3

PinProvider = Callable[[int], Optional[str]]

HTTP_EXPLAIN = {
    400: "bad request: the receiver could not parse what we sent",
    401: "unauthorized",
    403: "forbidden: the receiver only admits paired or allowed devices",
    404: "the receiver does not implement this endpoint",
    421: "misdirected request",
    453: "not enough bandwidth",
    455: "method not valid in this state",
    470: "connection authorization required: pair first",
    500: "internal error in the receiver",
    501: "not implemented by the receiver",
    503: "the receiver is busy",
}


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


class HttpStatus(Exception):
    def __init__(self, request: str, code: int, message: str) -> None:
        self.request, self.code, self.message = request, code, message
        super().__init__(f"{request} -> {code} {message} ({HTTP_EXPLAIN.get(code, 'unexpected status')})")


def explain_closed(exc: "ReceiverClosed", step: str, *, base_setup_ok: bool = False,
                   channel_verified: bool = False, last_status: Optional[str] = None) -> str:
    """Say, in plain words, what the receiver most likely expected."""
    req = exc.request_line
    closed = exc.kind in ("reset", "closed", "closed-before-send")
    if exc.kind == "plaintext-reply":
        return (f"The receiver replied in plain text ({exc.detail!r}) after we switched to the "
                "encrypted channel, so it did not take our pairing as a session: it expected "
                "pair-verify on this connection, or different keys.")
    if exc.kind == "decrypt":
        return ("The receiver's encrypted reply failed authentication: our control-channel keys "
                "differ from the receiver's.")
    if not exc.encrypted and step.startswith("setup"):
        return ("The receiver dropped the connection after a plaintext SETUP. AirPlay 2 receivers "
                "need a completed pairing and the ChaCha20-Poly1305 encrypted control channel "
                "before SETUP; this is what crashed the previous probe (ConnectionResetError on "
                "the second SETUP).")
    if exc.kind == "timeout":
        return (f"The receiver stopped answering '{req}' ({exc.detail}); it was waiting for "
                "something the probe did not send.")
    if closed and step == "setup-mirror" and base_setup_ok:
        return ("The receiver accepted the session SETUP but closed the connection on the "
                "type-110 mirroring stream request, which carried no FairPlay key (ekey/eiv): "
                "it expected a FairPlay-keyed mirroring stream.")
    if closed and exc.encrypted and exc.received_bytes == 0 and exc.phase != "send":
        if channel_verified:
            return (f"The receiver closed the connection on the encrypted '{req}' without "
                    "replying. The encrypted channel itself works (GET /info succeeded), so it "
                    "rejected the request contents: most likely it expected a field the probe "
                    "does not send (FairPlay ekey/eiv, or a different timing setup).")
        return (f"The receiver closed the connection without replying to the first encrypted "
                f"request ('{req}'): it could not decrypt it, so it expected different "
                "control-channel keys or pair-verify first.")
    if exc.kind == "closed-before-send":
        prev = f" after answering {last_status}" if last_status else ""
        return f"The receiver had already closed the connection{prev}, before we sent '{req}'."
    return f"The connection ended: {exc}."


def _json_safe(value, depth: int = 0):
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        return {str(k): ("<redacted>" if k in REDACTED_PLIST_KEYS else _json_safe(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v, depth + 1) for v in value[:32]]
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# --- NTP-style timing peer ------------------------------------------------

NTP_EPOCH_OFFSET = 2208988800


def ntp_now() -> bytes:
    t = time.time() + NTP_EPOCH_OFFSET
    sec = int(t)
    return struct.pack(">II", sec & 0xFFFFFFFF, int((t - sec) * (1 << 32)) & 0xFFFFFFFF)


class TimingResponder(asyncio.DatagramProtocol):
    """Answers AirPlay NTP timing requests (0xD2) with timing replies (0xD3)."""

    def __init__(self) -> None:
        self.transport = None
        self.requests = 0

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self.requests += 1
        if len(data) < 32 or self.transport is None:
            return
        received = ntp_now()
        reply = bytearray(32)
        reply[0], reply[1] = 0x80, 0xD3
        reply[2:4] = data[2:4]
        reply[8:16] = data[24:32]
        reply[16:24] = received
        reply[24:32] = ntp_now()
        try:
            self.transport.sendto(bytes(reply), addr)
        except Exception:  # noqa: BLE001
            pass


# --- PIN entry --------------------------------------------------------------

def terminal_pin(attempt: int) -> Optional[str]:
    prompt = ("\n>>> The TV now shows a code. Type it here and press Enter (Enter alone cancels): "
              if attempt == 1 else
              "\n>>> Type the NEW code shown on the TV and press Enter: ")
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            sys.stdout.write(prompt)
            sys.stdout.flush()
            line = sys.stdin.readline()
        else:
            with open("/dev/tty", "r+", encoding="utf-8") as tty:
                tty.write(prompt)
                tty.flush()
                line = tty.readline()
    except OSError:
        return None
    return "".join(line.split()) or None


def fixed_pin(pin: str) -> PinProvider:
    return lambda attempt: pin if attempt == 1 else terminal_pin(attempt)


async def ask_pin(provider: PinProvider, attempt: int) -> Optional[str]:
    """Run the (blocking) provider in a daemon thread so Ctrl-C still works."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def deliver(value) -> None:
        if not future.done():
            future.set_result(value)

    def worker() -> None:
        try:
            value = provider(attempt)
        except BaseException:  # noqa: BLE001
            value = None
        try:
            loop.call_soon_threadsafe(deliver, value)
        except RuntimeError:
            pass

    threading.Thread(target=worker, name="airplay-pin-prompt", daemon=True).start()
    return await future


# --- the probe ----------------------------------------------------------------

class Probe:
    def __init__(self, host: str, port: int = 7000, *, pin_provider: PinProvider,
                 store: Optional["PairingStore"] = None, save_pairing: bool = True,
                 force_pin: bool = False, forget: bool = False, timeout: float = 15.0,
                 out: Optional[Callable[[str], None]] = None) -> None:
        self.host, self.port = host, port
        self.pin_provider = pin_provider
        self.store = store if store is not None else PairingStore()
        self.save_pairing = save_pairing
        self.force_pin = force_pin
        self.forget = forget
        self.timeout = timeout
        self._out = out or (lambda text: print(text, flush=True))
        self.conn: Optional[RtspConnection] = None
        self.key = host
        self.credentials = None
        self.pairing_mode: Optional[str] = None
        self.channel_verified = False
        self._timing = None
        self._timing_proto: Optional[TimingResponder] = None
        self._t0 = time.monotonic()
        self._device_id = ":".join(f"{b:02X}" for b in bytes([0x02]) + secrets.token_bytes(5))
        self._session_uuid = str(uuid.uuid4()).upper()
        self._rtsp_session = secrets.randbits(32)
        self._dacp = secrets.token_hex(8).upper()
        self._active_remote = secrets.randbits(32)
        self.result: dict = {
            "tool": "airplay_probe",
            "version": PROBE_VERSION,
            "started": now_iso(),
            "host": host,
            "port": port,
            "receiver": {},
            "pairing": None,
            "steps": [],
            "diagnosis": [],
            "verdict_code": None,
            "verdict": None,
        }

    # reporting
    def say(self, text: str) -> None:
        self._out(text)
        LOG.info("%s", text.strip())

    def record(self, step: str, status, **fields) -> dict:
        entry = {"step": step, "status": status,
                 "t_ms": round((time.monotonic() - self._t0) * 1000)}
        entry.update({k: v for k, v in fields.items() if v is not None})
        self.result["steps"].append(entry)
        LOG.info("step %s", json.dumps(entry, default=str))
        return entry

    def diagnose(self, text: str) -> None:
        if text not in self.result["diagnosis"]:
            self.result["diagnosis"].append(text)
            self.say(f"      why: {text}")

    def verdict(self, code: str, text: str) -> None:
        self.result["verdict_code"] = code
        self.result["verdict"] = text
        LOG.info("verdict %s: %s", code, text)

    # lifecycle
    async def run(self) -> dict:
        try:
            await self._run()
        except (asyncio.CancelledError, KeyboardInterrupt):
            self.verdict("INTERRUPTED", "Stopped with Ctrl-C before the probe finished; partial results are above.")
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("unexpected probe failure")
            self.record("internal-error", "error", detail=f"{type(exc).__name__}: {exc}",
                        traceback=traceback.format_exc(limit=8))
            self.verdict("PROBE-ERROR", f"The probe hit an internal error ({type(exc).__name__}: {exc}). "
                         "This is a probe bug, not a receiver answer; please send the log.")
        finally:
            self._close()
            if self._timing_proto is not None:
                self.result["timing_requests_answered"] = self._timing_proto.requests
            self.result["finished"] = now_iso()
        if self.result["verdict_code"] is None:
            self.verdict("PROBE-ERROR", "The probe ended without reaching a conclusion; see steps.")
        return self.result

    async def _run(self) -> None:
        self.say(f"[1/5] Connecting to {self.host}:{self.port} …")
        if not await self._connect("connect") or not await self._read_info():
            return
        self.say("[2/5] Pairing …")
        if not await self._establish_pairing():
            return
        self.say("[3/5] Checking the encrypted control channel …")
        if not await self._check_encrypted_channel():
            return
        self.say("[4/5] Sending the session SETUP (encrypted) …")
        if not await self._setup_base():
            return
        self.say("[5/5] Asking for a screen-mirroring stream without a FairPlay key …")
        await self._setup_mirror()
        await self._teardown()

    def _close(self) -> None:
        if self.conn is not None:
            self.conn.close()
        if self._timing is not None:
            self._timing.close()
            self._timing = None

    async def _connect(self, step: str) -> bool:
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        try:
            self.conn = await RtspConnection.connect(self.host, self.port, timeout=10.0,
                                                     request_timeout=self.timeout)
        except asyncio.TimeoutError:
            self.record(step, "timeout", detail="no TCP answer within 10 s")
            self.verdict("UNREACHABLE", f"{self.host}:{self.port} did not answer. Check that the TV is "
                         "on and on this network (run airplay-test to list receivers).")
            return False
        except OSError as exc:
            self.record(step, "failed", detail=f"{type(exc).__name__}: {exc}")
            self.verdict("UNREACHABLE", f"Could not connect to {self.host}:{self.port} "
                         f"({exc.strerror or exc}).")
            return False
        self.record(step, "ok", local_ip=self.conn.local_ip)
        return True

    def _alive(self) -> bool:
        return self.conn is not None and not self.conn.closed and not self.conn.reader.at_eof()

    async def _post(self, path: str, body: bytes, headers: dict) -> bytes:
        resp = await self.conn.post(path, body=body, headers=headers, protocol="HTTP/1.1")
        if resp.code != 200:
            raise HttpStatus(f"POST {path}", resp.code, resp.message)
        return resp.body

    # step 1: /info
    async def _read_info(self) -> bool:
        try:
            resp = await self.conn.get("/info", headers={"Content-Type": "application/x-apple-binary-plist"})
        except ReceiverClosed as exc:
            self.record("info", exc.kind, **exc.as_dict())
            self.diagnose("The receiver would not answer GET /info before pairing; continuing without it.")
            return await self._connect("reconnect")
        info: dict = {}
        if resp.code == 200 and resp.body:
            try:
                parsed = plistlib.loads(resp.body)
                info = parsed if isinstance(parsed, dict) else {}
            except Exception as exc:  # noqa: BLE001
                self.record("info-parse", "error", detail=f"{type(exc).__name__}: {exc}")
        try:
            raw = info.get("features", 0)
            features = raw if isinstance(raw, int) else parse_features(str(raw)) if raw else 0
            raw_flags = info.get("statusFlags", info.get("flags", 0))
            flags = raw_flags if isinstance(raw_flags, int) else int(str(raw_flags), 0)
        except (TypeError, ValueError):
            features, flags = 0, 0
        fn, fl = feature_names(features), flag_names(flags)
        receiver = {
            "name": info.get("name"),
            "model": info.get("model"),
            "deviceID": info.get("deviceID") or info.get("deviceid"),
            "pi": info.get("pi"),
            "srcvers": info.get("srcvers") or info.get("sourceVersion"),
            "features": hex(features),
            "statusFlags": hex(flags),
            "advertises": {
                "screen_mirroring": fn["screen"],
                "transient_pairing": fn["coreutils_pairing_encryption"],
                "system_pairing": fn["system_pairing"],
                "homekit_access_control": fn["hk_pairing_access_control"],
                "fairplay_authentication": fn["authentication_4"],
                "legacy_pairing": fn["legacy_pairing"],
                "ptp": fn["ptp"],
            },
            "status": {k: fl[k] for k in ("pin_required", "password_required",
                                          "one_time_pairing_required", "setup_for_hk_access_control")},
        }
        self.result["receiver"] = receiver
        self.record("info", resp.code, message=resp.message)
        self.say(f"      {receiver['name'] or 'receiver'} ({receiver['model'] or 'unknown model'}), "
                 f"AirPlay {receiver['srcvers'] or '?'}")
        return True

    # step 2: pairing
    async def _establish_pairing(self) -> bool:
        r = self.result["receiver"]
        self.key = receiver_key(r.get("deviceID"), r.get("pi"), self.host)
        if self.forget:
            removed = self.store.forget(self.key)
            self.record("forget-pairing", "removed" if removed else "none-saved")
        creds = None
        if not self.forget:
            try:
                creds = self.store.load(self.key)
            except StoreError as exc:
                self.record("saved-pairing", "unreadable", detail=str(exc))
        if creds is not None:
            self.say("      Using the pairing saved by an earlier run (no code needed).")
            if await self._verify(creds, "saved"):
                return True
            self.diagnose("The receiver no longer accepts the saved pairing (the TV was reset or "
                          "removed it). Pairing again with a code.")
            if not await self._connect("reconnect"):
                return False
        elif not self.force_pin:
            if await self._transient():
                return True
            if not await self._connect("reconnect"):
                return False
        return await self._pin_pairing()

    async def _transient(self) -> bool:
        self.say("      Trying transient pairing (no code) …")
        try:
            tp = TransientPairing(self._post)
            await tp.run()
        except PairingError as exc:
            self.record("pair-transient", "refused", error_code=exc.code, detail=str(exc))
            if exc.wrong_code:
                self.diagnose("The receiver refused transient pairing: it requires PIN pairing "
                              "(a code on the TV) even though it advertises transient pairing.")
            else:
                self.diagnose(f"Transient pairing was refused ({exc}).")
            return False
        except HttpStatus as exc:
            self.record("pair-transient", exc.code, detail=str(exc))
            self.diagnose(f"Transient pairing was refused: {exc}.")
            return False
        except ReceiverClosed as exc:
            self.record("pair-transient", exc.kind, **exc.as_dict())
            self.diagnose(f"The receiver dropped the connection during transient pairing ({exc.kind}); "
                          "it most likely requires PIN pairing.")
            return False
        self.conn.enable_encryption(tp.control())
        self.pairing_mode = "transient"
        self.result["pairing"] = {"mode": "transient"}
        self.record("pair-transient", "ok")
        self.say("      Paired (transient, no code).")
        return True

    async def _pin_pairing(self) -> bool:
        for attempt in range(1, PIN_ATTEMPTS + 1):
            if attempt > 1 and not await self._connect("reconnect"):
                return False
            setup = HapPairSetup(self._post)
            try:
                await setup.start()
            except (HttpStatus, ReceiverClosed) as exc:
                status = exc.code if isinstance(exc, HttpStatus) else exc.kind
                self.record("pair-pin-start", status, attempt=attempt, detail=str(exc))
                self.verdict("PAIRING-FAILED", f"The receiver would not start PIN pairing ({exc}).")
                return False
            self.record("pair-pin-start", "ok", attempt=attempt)
            self.say("      Asked the TV to show a pairing code.")
            pin = await ask_pin(self.pin_provider, attempt)
            if not pin:
                self.record("pin-entry", "cancelled", attempt=attempt)
                self.verdict("PAIRING-CANCELLED", "No code was entered, so the probe stopped before "
                             "pairing. Run it again and type the code the TV shows.")
                return False
            self.record("pin-entry", "entered", attempt=attempt, digits=len(pin))
            try:
                creds = await setup.finish(pin)
            except PairingError as exc:
                self.record("pair-setup", "refused", attempt=attempt, error_code=exc.code, detail=str(exc))
                if exc.wrong_code and attempt < PIN_ATTEMPTS:
                    self.say("      The TV did not accept that code. It will show a new one.")
                    continue
                self.verdict("PAIRING-FAILED", f"PIN pairing failed: {exc}.")
                return False
            except HttpStatus as exc:
                self.record("pair-setup", exc.code, attempt=attempt, detail=str(exc))
                self.verdict("PAIRING-FAILED", f"PIN pairing failed: {exc}.")
                return False
            except ReceiverClosed as exc:
                self.record("pair-setup", exc.kind, attempt=attempt, **exc.as_dict())
                if attempt < PIN_ATTEMPTS:
                    self.say("      The TV closed the pairing (it may have timed out). Trying again.")
                    continue
                self.verdict("PAIRING-FAILED", f"The receiver kept dropping PIN pairing ({exc.kind}).")
                return False
            self.record("pair-setup", "ok", attempt=attempt)
            self.say("      Code accepted.")
            self.credentials = creds
            self._save(creds)
            if await self._verify(creds, "new"):
                return True
            if await self._connect("reconnect") and await self._verify(creds, "new"):
                return True
            self.verdict("PAIRING-FAILED", "Pair-setup succeeded but pair-verify did not; see steps.")
            return False
        self.verdict("PAIRING-FAILED", "PIN pairing did not succeed.")
        return False

    def _save(self, creds) -> None:
        if not self.save_pairing:
            self.record("pairing-saved", "skipped", detail="--no-save")
            return
        r = self.result["receiver"]
        try:
            path = self.store.save(self.key, creds, {"name": r.get("name"), "model": r.get("model"),
                                                     "deviceID": r.get("deviceID"), "host": self.host})
            self.record("pairing-saved", "ok", path=str(path), mode="0600")
        except Exception as exc:  # noqa: BLE001
            self.record("pairing-saved", "failed", detail=f"{type(exc).__name__}: {exc}")

    async def _verify(self, creds, which: str) -> bool:
        try:
            verifier = HapPairVerify(self._post, creds)
            await verifier.run()
        except PairingError as exc:
            self.record("pair-verify", "refused", credential=which, error_code=exc.code, detail=str(exc))
            return False
        except HttpStatus as exc:
            self.record("pair-verify", exc.code, credential=which, detail=str(exc))
            return False
        except ReceiverClosed as exc:
            self.record("pair-verify", exc.kind, credential=which, **exc.as_dict())
            return False
        self.conn.enable_encryption(verifier.control())
        self.credentials = creds
        self.pairing_mode = "pin"
        self.result["pairing"] = {"mode": "homekit-pin", "credential": which}
        self.record("pair-verify", "ok", credential=which)
        self.say("      Pair-verify OK.")
        return True

    async def _repair(self) -> bool:
        """Re-establish the encrypted channel on a fresh connection, without prompting."""
        if self.credentials is not None:
            return await self._verify(self.credentials, "retry")
        if self.pairing_mode == "transient":
            return await self._transient()
        return False

    # step 3
    async def _check_encrypted_channel(self) -> bool:
        for attempt in (1, 2):
            try:
                resp = await self.conn.get("/info")
            except ReceiverClosed as exc:
                text = explain_closed(exc, "encrypted-info")
                self.record("encrypted-info", exc.kind, attempt=attempt, **exc.as_dict())
                self.diagnose(text)
                if attempt == 1 and await self._connect("reconnect") and await self._repair():
                    continue
                self.verdict("ENCRYPTED-CHANNEL-FAILED",
                             "Pairing completed, but the receiver would not talk over the encrypted channel. " + text)
                return False
            self.record("encrypted-info", resp.code, attempt=attempt, message=resp.message)
            self.channel_verified = True
            if resp.code == 200:
                self.say("      Encrypted channel works.")
            else:
                self.diagnose(f"GET /info on the encrypted channel answered {resp.code} {resp.message}; "
                              "the channel itself works.")
            return True
        return False

    # steps 4-5
    def _setup_headers(self) -> dict:
        return {
            "Content-Type": "application/x-apple-binary-plist",
            "DACP-ID": self._dacp,
            "Active-Remote": str(self._active_remote),
            "Client-Instance": self._dacp,
        }

    async def _ensure_timing(self) -> int:
        if self._timing is None:
            loop = asyncio.get_running_loop()
            self._timing, self._timing_proto = await loop.create_datagram_endpoint(
                TimingResponder, local_addr=("0.0.0.0", 0))
        return self._timing.get_extra_info("sockname")[1]

    def _base_body(self, timing: str, port: int) -> dict:
        body = {
            "deviceID": self._device_id,
            "macAddress": self._device_id,
            "sessionUUID": self._session_uuid,
            "name": "Luma AirPlay probe",
            "model": "LumaCast1,1",
            "osName": "Luma",
            "sourceVersion": "690.7.1",
            "isScreenMirroringSession": True,
            "timingProtocol": timing,
        }
        if timing == "PTP":
            body["timingPeerInfo"] = {"Addresses": [self.conn.local_ip], "ID": self.conn.local_ip}
        else:
            body["timingPort"] = port
        return body

    async def _send_setup(self, step: str, body: dict, *, base_setup_ok: bool) -> str:
        uri = f"rtsp://{self.conn.local_ip}/{self._rtsp_session}"
        try:
            resp = await self.conn.request("SETUP", uri, body=plistlib.dumps(body, fmt=plistlib.FMT_BINARY),
                                           headers=self._setup_headers())
        except ReceiverClosed as exc:
            last = self.conn.last_response
            text = explain_closed(exc, step, base_setup_ok=base_setup_ok,
                                  channel_verified=self.channel_verified,
                                  last_status=f"{last.code} {last.message}" if last else None)
            self.record(step, exc.kind, **exc.as_dict())
            self.diagnose(text)
            return text
        reply, keys = None, None
        if resp.body:
            try:
                parsed = plistlib.loads(resp.body)
                keys = sorted(parsed) if isinstance(parsed, dict) else None
                reply = _json_safe(parsed)
            except Exception:  # noqa: BLE001
                reply = f"<{len(resp.body)} bytes, not a plist>"
        self.record(step, resp.code, message=resp.message, reply_keys=keys, reply=reply)
        if 200 <= resp.code < 300:
            self.say(f"      {resp.code} {resp.message}")
            return "ok"
        text = f"{resp.code} {resp.message} ({HTTP_EXPLAIN.get(resp.code, 'unexpected status')})"
        self.diagnose(f"{step}: the receiver answered {text}.")
        return text

    async def _setup_base(self) -> bool:
        port = await self._ensure_timing()
        ptp = bool(self.result["receiver"].get("advertises", {}).get("ptp"))
        problem = ""
        for step, timing in (("setup-base", "NTP"), ("setup-base-retry", "PTP" if ptp else "NTP")):
            if step == "setup-base-retry":
                self.say(f"      Retrying the session SETUP{' with PTP timing' if timing == 'PTP' else ''} …")
                if not self._alive() and not (await self._connect("reconnect") and await self._repair()):
                    break
            outcome = await self._send_setup(step, self._base_body(timing, port), base_setup_ok=False)
            if outcome == "ok":
                self.result["timing_protocol"] = timing
                return True
            problem = outcome
        self.verdict("SETUP-REJECTED", "Pairing and the encrypted channel worked, but the receiver "
                     f"refused the session SETUP. {problem}")
        return False

    async def _setup_mirror(self) -> None:
        body = {"streams": [{"type": 110, "streamConnectionID": secrets.randbits(63)}]}
        outcome = await self._send_setup("setup-mirror", body, base_setup_ok=True)
        mode = "transient" if self.pairing_mode == "transient" else "PIN (HomeKit)"
        if outcome == "ok":
            self.verdict("MIRROR-SETUP-ACCEPTED-WITHOUT-FAIRPLAY",
                         f"After {mode} pairing the receiver accepted a screen-mirroring (type 110) stream "
                         "SETUP with no FairPlay key. A pairing-keyed mirror path may exist on this model; it "
                         "still needs a real streaming spike and counsel before anything ships.")
        else:
            self.verdict("MIRROR-SETUP-REFUSED-WITHOUT-FAIRPLAY",
                         f"After {mode} pairing the receiver accepted the session but refused a type-110 "
                         f"mirroring stream without a FairPlay key. {outcome} Full mirroring stays gated; "
                         "this TV gets the buffered /play presentation path.")

    async def _teardown(self) -> None:
        if not self._alive():
            self.record("teardown", "skipped", detail="connection already closed by the receiver")
            return
        try:
            resp = await self.conn.request("TEARDOWN", f"rtsp://{self.conn.local_ip}/{self._rtsp_session}",
                                           headers=self._setup_headers(), timeout=5.0)
            self.record("teardown", resp.code)
        except ReceiverClosed as exc:
            self.record("teardown", exc.kind)


# --- command line -----------------------------------------------------------

class _IsoFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):  # noqa: N802
        return _dt.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds")


_LOG_HANDLER: Optional[logging.Handler] = None


def _default_log_dir() -> Path:
    if IMPORT_ERROR is None:
        return state_dir() / "logs"
    base = os.environ.get("XDG_STATE_HOME", "")
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".local" / "state"
    return root / "luma-cast" / "airplay" / "logs"


def setup_logging(verbose: bool, log_arg: Optional[str], json_arg: Optional[str]) -> Optional[Path]:
    global _LOG_HANDLER
    root = logging.getLogger("luma-cast-airplay")
    if _LOG_HANDLER is not None:
        root.removeHandler(_LOG_HANDLER)
        _LOG_HANDLER.close()
        _LOG_HANDLER = None
    if not verbose:
        return None
    if log_arg:
        path = Path(log_arg).expanduser()
    elif json_arg:
        path = Path(json_arg).expanduser().with_suffix(".log")
    else:
        path = _default_log_dir() / f"airplay-probe-{_dt.datetime.now():%Y%m%d-%H%M%S}.log"
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(fd, 0o600)
    handler = logging.StreamHandler(os.fdopen(fd, "a", encoding="utf-8", buffering=1))
    handler.setFormatter(_IsoFormatter("%(asctime)s %(levelname)-5s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    root.propagate = False
    _LOG_HANDLER = handler
    return path


def emit(result: dict, json_path: Optional[str], log_path: Optional[Path]) -> None:
    if log_path:
        result["log"] = str(log_path)
    try:
        text = json.dumps(result, indent=2, default=str, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        text = json.dumps({"verdict_code": result.get("verdict_code"), "verdict": result.get("verdict"),
                           "json_error": repr(exc)}, indent=2)
    print("\n==== JSON result ====", flush=True)
    print(text, flush=True)
    if json_path:
        try:
            Path(json_path).expanduser().write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"(could not write {json_path}: {exc})", flush=True)
    code = result.get("verdict_code") or "PROBE-ERROR"
    print(f"\nVERDICT: {code} — {result.get('verdict') or 'no verdict was reached'}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Probe one AirPlay receiver: pair, open the encrypted channel, try SETUP. "
                    "Sends no media and no FairPlay.")
    ap.add_argument("host", help="receiver IP address")
    ap.add_argument("--port", type=int, default=7000)
    ap.add_argument("--json", help="also write the JSON result to this file")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="write a timestamped wire log (no keys, no code) next to --json, or to --log")
    ap.add_argument("--log", help="verbose log path (default: next to --json, else XDG state logs)")
    ap.add_argument("--pin-pairing", action="store_true", help="skip transient pairing; pair with a code")
    ap.add_argument("--pin", help="code for the first attempt (testing only; normally you are prompted)")
    ap.add_argument("--forget", action="store_true", help="delete the saved pairing for this receiver first")
    ap.add_argument("--no-save", action="store_true", help="do not save a new pairing")
    ap.add_argument("--timeout", type=float, default=15.0, help="seconds to wait for each reply")
    return ap


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:  # noqa: BLE001
            pass
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):
            return 0
        emit({"tool": "airplay_probe", "version": PROBE_VERSION, "verdict_code": "USAGE",
              "verdict": "Bad command line; see the usage message above."}, None, None)
        return 2

    log_path, log_problem = None, None
    try:
        log_path = setup_logging(args.verbose, args.log, args.json)
    except Exception as exc:  # noqa: BLE001
        log_problem = f"{type(exc).__name__}: {exc}"

    result: dict = {"tool": "airplay_probe", "version": PROBE_VERSION, "host": args.host,
                    "port": args.port, "steps": [], "diagnosis": []}
    probe = None
    try:
        if IMPORT_ERROR is not None:
            result.update(verdict_code="PROBE-ERROR",
                          verdict=f"The probe could not load its modules ({type(IMPORT_ERROR).__name__}: "
                                  f"{IMPORT_ERROR}). The pairing crypto needs python3-cryptography.")
        else:
            LOG.info("airplay_probe v%s: host=%s port=%s pin_pairing=%s forget=%s save=%s code_given=%s",
                     PROBE_VERSION, args.host, args.port, args.pin_pairing, args.forget,
                     not args.no_save, bool(args.pin))
            probe = Probe(args.host, args.port,
                          pin_provider=fixed_pin(args.pin) if args.pin else terminal_pin,
                          save_pairing=not args.no_save, force_pin=args.pin_pairing,
                          forget=args.forget, timeout=args.timeout)
            result = asyncio.run(probe.run())
    except KeyboardInterrupt:
        if probe is not None:
            result = probe.result
        result["verdict_code"] = "INTERRUPTED"
        result["verdict"] = "Stopped with Ctrl-C before the probe finished; partial results are above."
    except BaseException as exc:  # noqa: BLE001
        LOG.exception("probe crashed")
        if probe is not None:
            result = probe.result
        result["verdict_code"] = "PROBE-ERROR"
        result["verdict"] = (f"The probe failed internally ({type(exc).__name__}: {exc}); "
                             "this is a probe bug, not a receiver answer.")
        result["traceback"] = traceback.format_exc(limit=8)
    if log_problem:
        result["log_error"] = log_problem
    emit(result, args.json, log_path)
    setup_logging(False, None, None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
