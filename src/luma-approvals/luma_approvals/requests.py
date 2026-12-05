# SPDX-License-Identifier: Apache-2.0
"""What asks for an approval, and how an answer goes back.

The same requests the GNOME Shell session shows as Shell cards, read and answered through the same methods with the
same arguments:

* a device asking to join the account (org.projectluma.ConnectSync1: ListJoinRequests, JoinRequested,
  JoinCleared; ApproveJoin(id, code), DenyJoin(id); gnome-shell 0404);
* a Beam to this screen (org.projectluma.Beam1.Receiver: GetPendingRequests, ApprovalRequested,
  ApprovalCancelled; Respond(id, "allow"|"deny", {}); gnome-shell 0417);
* things sent over Nearby (org.projectluma.Nearby1.Hand: OfferReceived, Finished; Answer(id, "accept"|"decline");
  gnome-shell 0418);
* a pairing this device shows the code for (org.projectluma.Nearby1: PairingCodeShown, PairingFinished;
  CancelPairing(id)).

Nothing here knows GTK or GLib: a Bus (bus.py on a real session bus, a fake in the tests) carries calls and
signals as plain Python values, so request handling is tested without a display.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

CONNECT_SYNC = ("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1")
BEAM = ("org.projectluma.Beam1", "/org/projectluma/Beam1", "org.projectluma.Beam1.Receiver")
HAND = ("org.projectluma.Nearby1.Hand", "/org/projectluma/Nearby1", "org.projectluma.Nearby1.Hand")
NEARBY = ("org.projectluma.Nearby1", "/org/projectluma/Nearby1", "org.projectluma.Nearby1")

# The Shell's join card re-reads the list every 2 s while a card waits for its code, and every 20 s while one is
# up (a request answered on another device leaves even if its JoinCleared was missed).
EARLY_RECHECK_S = 2
CARD_RECHECK_S = 20
# ApproveJoin asks for the person's password (polkit) before it answers.
APPROVE_TIMEOUT_MS = 180_000
CALL_TIMEOUT_MS = 25_000


class Bus(Protocol):
    def call(self, service: tuple[str, str, str], method: str, signature: str | None, args: tuple,
             on_done: Callable[[Any, Exception | None], None], timeout_ms: int = CALL_TIMEOUT_MS) -> None:
        """Call asynchronously; on_done(unpacked reply tuple or None, error or None) on the main loop."""

    def subscribe(self, service: tuple[str, str, str], signal: str, handler: Callable[[tuple], None]) -> None:
        """handler(unpacked args) for each signal from the service's current owner."""

    def watch(self, name: str, appeared: Callable[[], None], vanished: Callable[[], None]) -> None:
        """appeared() whenever the name gets an owner (also at once when it has one), vanished() when it loses it."""

    def timeout(self, seconds: int, callback: Callable[[], bool]) -> int: ...

    def cancel(self, source: int) -> None: ...


@dataclass
class Request:
    source: str            # join | beam | offer | pairing
    id: str
    kicker: str            # the source line: LUMA CONNECT, BEAM, NEARBY
    title: str
    line: str = ""
    body: str = ""
    code: str = ""         # shown large: "418 207"
    accept: str = ""       # "" = no accept button
    decline: str = ""
    waiting: str = ""      # the accept button waits, saying this (a join before its code)
    reply_code: str = ""   # what ApproveJoin gets back: the code exactly as the service listed it
    created: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


# -- joins (gnome-shell 0404 lumaConnectSync.js card/cards) -------------------------------------------------------
CLASS_WORD = {"computer": "Computer", "handheld": "Handheld", "tv": "TV"}


def code_groups(code: Any) -> str:
    """Two groups of three: "418207" -> "418 207"; "" until the code exists."""
    digits = "".join(ch for ch in _text(code) if ch.isdigit())
    return f"{digits[:3]} {digits[3:]}" if len(digits) == 6 else ""


def join_request(row: dict) -> Request | None:
    """A ListJoinRequests row as a card; None for rows the Shell shows no card for (tampered or held)."""
    if not isinstance(row, dict) or not _text(row.get("id")) or row.get("tampered") or row.get("held"):
        return None
    name = _text(row.get("name")) or "device"
    code = code_groups(row.get("code"))
    created = row.get("created_at")
    return Request(
        source="join", id=row["id"], kicker="LUMA CONNECT",
        title=f"Approve {name}?",
        line=f"{CLASS_WORD.get(_text(row.get('class')), 'Computer')} · wants to sync with your devices",
        body=(f"Only approve if the {name} shows this code. It will get your passwords, apps and settings." if code
              else f"Its code appears here in a moment. Only approve if the {name} shows the same code."),
        code=code, accept="Approve", decline="Not me", waiting="" if code else "Waiting for its code",
        reply_code=_text(row.get("code")),
        created=float(created) if isinstance(created, (int, float)) else time.time())


# -- Beam (gnome-shell 0417 lumaBeamApproval.js) ------------------------------------------------------------------
MODE_SAY = {
    "mirror": "Wants to mirror its screen.",
    "extend": "Wants to use this screen as a second screen.",
    "window": "Wants to show one app.",
    "stage": "Wants to present.",
    "media": "Wants to play a video.",
}


def beam_request(request_id: str, request: dict) -> Request | None:
    request_id = _text(request_id) or _text(request.get("request_id")) or _text(request.get("id"))
    if not request_id:
        return None
    name = _text(request.get("sender_name")) or "A device"
    verified = bool(request.get("verified"))
    person = _text(request.get("person"))
    return Request(
        source="beam", id=request_id, kicker="BEAM", title=f"Beam from {name}?",
        line=(f"{person} · verified" if person else "Verified") if verified else "Not verified",
        body=MODE_SAY.get(_text(request.get("mode")), MODE_SAY["mirror"]),
        accept="Accept", decline="Decline")


# -- Nearby offers (gnome-shell 0418 lumaNearby.js offerWhat) ----------------------------------------------------
def offer_what(offer: dict) -> str:
    items = [item for item in offer.get("items") or [] if isinstance(item, dict)]
    count = offer.get("count") or len(items) or 1
    mimes = [_text(item.get("mime")) for item in items]

    def every(prefix: str) -> bool:
        return bool(mimes) and all(mime.startswith(prefix) for mime in mimes)
    if every("image/"):
        return "a photo" if count == 1 else f"{count} photos"
    if every("video/"):
        return "a video" if count == 1 else f"{count} videos"
    if len(items) == 1 and items[0].get("kind") == "link":
        return "a link"
    if items and all(item.get("kind") == "text" or _text(item.get("mime")).startswith("text/plain") for item in items) \
            and not items[0].get("name"):
        return "some text"
    return "a file" if count == 1 else f"{count} files"


def offer_request(offer: dict) -> Request | None:
    """An OfferReceived offer as a card; None once it is already accepted (progress follows, no card)."""
    if not isinstance(offer, dict) or not _text(offer.get("id")) or offer.get("accepted"):
        return None
    peer = offer.get("peer") if isinstance(offer.get("peer"), dict) else {}
    name = _text(peer.get("name")) or "Someone"
    return Request(
        source="offer", id=offer["id"], kicker="NEARBY", title=f"{name} wants to send {offer_what(offer)}",
        line="Verified" if peer.get("verified") else "Not verified",
        accept="Accept", decline="Decline")


# -- pairing (org.projectluma.Nearby1, the side that shows the code) ---------------------------------------------
def pairing_request(pairing_id: str, peer: dict, code: str) -> Request | None:
    if not _text(pairing_id):
        return None
    name = _text((peer or {}).get("name")) or "a device"
    return Request(
        source="pairing", id=pairing_id, kicker="NEARBY", title=f"Pair with {name}?",
        body=f"Type this code on {name} to pair. Cancel if you didn't start this.",
        code=_text(code), decline="Cancel")


class Approvals:
    """Every pending request, oldest first, from the four services; answers go back through the same methods the
    Shell calls. ``changed()`` runs after every change; the window shows ``pending[0]``."""

    def __init__(self, bus: Bus, changed: Callable[[], None] = lambda: None,
                 log: Callable[[str], None] = lambda _m: None) -> None:
        self.bus = bus
        self.changed = changed
        self.log = log
        self._requests: dict[str, Request] = {}
        self._recheck = 0
        self._recheck_seconds = 0
        self.busy: set[str] = set()

    # -- reading ----------------------------------------------------------------------------------------------
    @property
    def pending(self) -> list[Request]:
        return sorted(self._requests.values(), key=lambda request: request.created)

    def start(self) -> None:
        bus = self.bus
        bus.subscribe(CONNECT_SYNC, "JoinRequested", lambda _args: self.read_joins())
        bus.subscribe(CONNECT_SYNC, "JoinCleared", lambda args: self._drop("join", args[0]))
        bus.watch(CONNECT_SYNC[0], self.read_joins, lambda: self._drop_source("join"))
        bus.subscribe(BEAM, "ApprovalRequested", lambda args: self._put(beam_request(args[0], args[1])))
        bus.subscribe(BEAM, "ApprovalCancelled", lambda args: self._drop("beam", args[0]))
        bus.watch(BEAM[0], self.read_beam, lambda: self._drop_source("beam"))
        bus.subscribe(HAND, "OfferReceived", lambda args: self._put(offer_request(args[0])))
        bus.subscribe(HAND, "Finished", lambda args: self._drop("offer", args[0]))
        bus.watch(HAND[0], lambda: None, lambda: self._drop_source("offer"))
        bus.subscribe(NEARBY, "PairingCodeShown", lambda args: self._put(pairing_request(*args)))
        bus.subscribe(NEARBY, "PairingFinished", lambda args: self._drop("pairing", args[0]))
        bus.watch(NEARBY[0], lambda: None, lambda: self._drop_source("pairing"))

    def read_joins(self) -> None:
        def done(reply, error):
            if error is not None:
                self.log(f"ListJoinRequests: {error}")
                return
            try:
                rows = json.loads(reply[0])
            except (TypeError, ValueError, IndexError):
                rows = []
            self._replace("join", [join_request(row) for row in (rows if isinstance(rows, list) else [])])
        self.bus.call(CONNECT_SYNC, "ListJoinRequests", None, (), done)

    def read_beam(self) -> None:
        def done(reply, error):
            if error is not None:
                self.log(f"GetPendingRequests: {error}")
                return
            self._replace("beam", [beam_request("", request) for request in (reply[0] if reply else [])])
        self.bus.call(BEAM, "GetPendingRequests", None, (), done)

    # -- answering --------------------------------------------------------------------------------------------
    def answer(self, request: Request, accept: bool) -> None:
        """Send the person's answer; the card stays (not busy) if the service refuses, to be answered again."""
        if request.key in self.busy or (accept and (not request.accept or request.waiting)):
            return
        if not accept and not request.decline:
            return
        if request.source == "join":
            call = (CONNECT_SYNC, "ApproveJoin", "(ss)", (request.id, request.reply_code), APPROVE_TIMEOUT_MS) \
                if accept else (CONNECT_SYNC, "DenyJoin", "(s)", (request.id,), CALL_TIMEOUT_MS)
        elif request.source == "beam":
            call = (BEAM, "Respond", "(ssa{sv})", (request.id, "allow" if accept else "deny", {}), CALL_TIMEOUT_MS)
        elif request.source == "offer":
            call = (HAND, "Answer", "(ss)", (request.id, "accept" if accept else "decline"), CALL_TIMEOUT_MS)
        elif request.source == "pairing":
            call = (NEARBY, "CancelPairing", "(s)", (request.id,), CALL_TIMEOUT_MS)
        else:
            return
        service, method, signature, args, timeout = call
        self.busy.add(request.key)
        self.changed()

        def done(_reply, error):
            self.busy.discard(request.key)
            if error is not None:
                # Not authorised (the password prompt was cancelled) or the service refused: the card stays.
                self.log(f"{method}: {error}")
            else:
                self._requests.pop(request.key, None)
            if request.source == "join":
                self.read_joins()
            self._settle()
        self.bus.call(service, method, signature, args, done, timeout)

    # -- bookkeeping ------------------------------------------------------------------------------------------
    def _put(self, request: Request | None) -> None:
        if request is None:
            return
        old = self._requests.get(request.key)
        if old is not None:
            request.created = old.created
        self._requests[request.key] = request
        self._settle()

    def _drop(self, source: str, request_id: Any) -> None:
        if self._requests.pop(f"{source}:{request_id}", None) is not None:
            self._settle()

    def _drop_source(self, source: str) -> None:
        for key in [key for key, request in self._requests.items() if request.source == source]:
            del self._requests[key]
        self._settle()

    def _replace(self, source: str, requests: list[Request | None]) -> None:
        fresh = {request.key: request for request in requests if request is not None}
        for key, request in fresh.items():
            old = self._requests.get(key)
            if old is not None and source != "join":
                request.created = old.created
        for key in [key for key, request in self._requests.items() if request.source == source]:
            if key not in fresh:
                del self._requests[key]
        self._requests.update(fresh)
        self._settle()

    def _settle(self) -> None:
        """Re-read joins every 2 s while one waits for its code, every 20 s while one is shown, never otherwise."""
        joins = [request for request in self._requests.values() if request.source == "join"]
        seconds = EARLY_RECHECK_S if any(request.waiting for request in joins) else CARD_RECHECK_S if joins else 0
        if seconds != self._recheck_seconds:
            if self._recheck:
                self.bus.cancel(self._recheck)
                self._recheck = 0
            if seconds:
                def tick() -> bool:
                    self.read_joins()
                    return True
                self._recheck = self.bus.timeout(seconds, tick)
            self._recheck_seconds = seconds
        self.changed()
