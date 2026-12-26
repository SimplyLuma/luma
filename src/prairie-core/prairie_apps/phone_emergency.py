# SPDX-License-Identifier: Apache-2.0
"""Emergency calls: which numbers they are, and a call that does not give up.

An emergency number is never refused because of the state of the line. Without a SIM, with a
refused or locked one, in airplane mode or with mobile switched off, the radio is powered up and
the call is offered to each route in turn: Luma's IMS service when it is registered, then every
modem through ModemManager, again and again until one answers or the caller ends it. A route that
takes the call and then drops it before it is answered counts as failed, and the next one gets it.
A call that may still be connected is never followed by another one that nobody asked for: the
table in EmergencyCall says what may dial, and when.

Nothing here writes a number to the journal or into process arguments.
"""
from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from enum import Enum

from . import phone_backend as backend

# 3GPP TS 22.101, 10.1: always, and those every phone knows while it has no SIM.
ALWAYS = frozenset({"112", "911"})
WITHOUT_SIM = frozenset({"000", "08", "110", "118", "119", "999"})

# Territory: (mobile country codes, its numbers besides 112 and 911).
_TERRITORIES = {
    "AE": ("424 430 431", "997 998 999"), "AR": ("722", "100 101 107"), "AT": ("232", "122 133 144"),
    "AU": ("505", "000"), "BA": ("218", "122 123 124"), "BE": ("206", "100 101"), "BG": ("284", "150 160 166"),
    "BR": ("724", "190 192 193"), "BY": ("257", "101 102 103"), "CH": ("228", "117 118 144"),
    "CL": ("730", "131 132 133"), "CN": ("460", "110 119 120 122"), "CO": ("732", "123"),
    "CZ": ("230", "150 155 158"), "DE": ("262", "110"), "EE": ("248", "110"), "EG": ("602", "122 123 180"),
    "ES": ("214", "061 062 080 085 091 092"), "FR": ("208", "15 17 18 196"), "GB": ("234 235", "999"),
    "GR": ("202", "100 166 199"), "HK": ("454", "999"), "HR": ("219", "192 193 194"), "HU": ("216", "104 105 107"),
    "ID": ("510", "110 113 118 119"), "IE": ("272", "999"), "IL": ("425", "100 101 102"),
    "IN": ("404 405 406", "100 101 102 108"), "IT": ("222", "113 115 118"), "JP": ("440 441", "110 118 119"),
    "KE": ("639", "999"), "KR": ("450", "119"), "LV": ("247", "110 113"), "MO": ("455", "999"),
    "MY": ("502", "999"), "NG": ("621", "199"), "NO": ("242", "110 113"), "NZ": ("530", "111"),
    "PL": ("260", "997 998 999"), "RS": ("220", "192 193 194"), "RU": ("250", "101 102 103 104"),
    "SA": ("420", "997 998 999"), "SG": ("525", "995 999"), "SI": ("293", "113"), "SK": ("231", "150 155 158"),
    "TH": ("520", "191 199 1669"), "TR": ("286", "110 155 156"), "TW": ("466", "110 119"),
    "UA": ("255", "101 102 103 104"), "VN": ("452", "113 114 115"), "ZA": ("655", "10111 10177"),
}
_BY_MCC = {code: frozenset(numbers.split()) for codes, numbers in _TERRITORIES.values() for code in codes.split()}

_learned: frozenset | None = None  # from the network, the SIM and the modem; None until a modem was read
_learned_at = 0.0


def _language_numbers() -> frozenset:
    """The numbers of the region the device is set to: all there is before a network was seen."""
    for name in ("LC_ALL", "LC_TELEPHONE", "LANG"):
        match = re.match(r"[a-z]{2,3}_([A-Z]{2})", os.environ.get(name, ""))
        if match:
            return frozenset(_TERRITORIES.get(match[1], ("", ""))[1].split())
    return frozenset()


def learn(objects: dict, bus=None) -> None:
    """Take the emergency numbers of the serving country and of the SIMs from ModemManager."""
    global _learned, _learned_at
    _learned_at = time.monotonic()
    from gi.repository import GLib
    bus = bus or backend._mm_call
    found, countries, sims = set(), False, 0
    for interfaces in objects.values():
        codes = [str(interfaces.get(backend.MM_MODEM + ".Modem3gpp", {}).get("OperatorCode") or "")]
        sim = str(interfaces[backend.MM_MODEM].get("Sim") or "/")
        if sim != "/":
            sims += 1
            try:
                values = bus(sim, "org.freedesktop.DBus.Properties", "GetAll",
                             GLib.Variant("(s)", ("org.freedesktop.ModemManager1.Sim",)), "(a{sv})")[0]
            except (GLib.Error, KeyError):
                values = {}
            found.update(filter(None, (_plain(str(number)) for number in values.get("EmergencyNumbers") or ())))
            codes.append(str(values.get("OperatorIdentifier") or values.get("Imsi") or ""))
        for code in codes:
            if code[:3] in _BY_MCC:
                countries = True
                found |= _BY_MCC[code[:3]]
            elif len(code) >= 3:
                countries = True
    if not countries:
        found |= _language_numbers()
    if not sims:
        found |= WITHOUT_SIM
    _learned = frozenset(found)


def known_numbers() -> frozenset:
    """Never waits. What is older than a few seconds is read again beside this, as digits are typed:
    the SIM and the country can change while Phone is open."""
    global _learned_at
    if _learned is not None and time.monotonic() - _learned_at > 5:
        _learned_at = time.monotonic()
        threading.Thread(target=lambda: learn(backend._modem_objects()), daemon=True,
                         name="phone-emergency-numbers").start()
    if _learned is None:
        return ALWAYS | WITHOUT_SIM | _language_numbers()
    return ALWAYS | _learned


def _plain(address: str) -> str:
    """The number without what people and links put around it; digits of any script become 0-9."""
    text = "".join(str(unicodedata.decimal(c, c)) for c in address.strip().removeprefix("tel:").split("?", 1)[0])
    text = re.sub(r"[^0-9+*#]", "", text)
    return re.sub(r"^[*#]31#", "", text)  # hide or show my number: allowed before an emergency number


def emergency_number(address: str) -> str:
    """The emergency number to dial for what was typed, or "" when it is not one.

    112 typed as "1-1-2", "+112" or with a country code in front (+48 112) is still 112.
    """
    text, numbers = _plain(address), known_numbers()
    if text.removeprefix("+") in numbers:
        return text.removeprefix("+")
    prefix = re.match(r"\+|00", text)
    if prefix:
        rest = text[prefix.end():]
        for length in (1, 2, 3):  # no subscriber number is this short behind a country code
            if len(rest[length:]) >= 3 and rest[length:] in numbers:
                return rest[length:]
    return ""


def is_emergency(address: str) -> bool:
    return bool(emergency_number(address))


_TEXT = {
    "radio": ("Turning on the mobile radio…", "Włączanie sieci komórkowej…"),
    "calling": ("Calling…", "Łączenie…"),
    "ringing": ("Ringing…", "Dzwoni…"),
    "retry": ("The call did not go through. Trying again…", "Nie udało się połączyć. Próbuję ponownie…"),
    "search": ("No network has taken the call yet. Still trying…", "Brak odpowiedzi sieci. Próbuję dalej…"),
    "ending": ("Ending the call…", "Kończenie połączenia…"),
    "unsure": ("The call may still be connected.", "Połączenie może nadal trwać."),
    "again": ("Call again", "Zadzwoń ponownie"),
    "over": ("The call has ended. Press the call key to call again.",
             "Połączenie zakończone. Naciśnij słuchawkę, aby zadzwonić ponownie."),
    "missing": ("No mobile radio found. Use another phone.", "Nie znaleziono modemu. Użyj innego telefonu."),
    "failed": ("The emergency call could not be placed. Use another phone or ask someone nearby to call.",
               "Nie udało się nawiązać połączenia alarmowego. Użyj innego telefonu lub poproś kogoś obok."),
    "no-radio": ("This device has no mobile radio for an emergency call. Use another phone.",
                 "To urządzenie nie ma modemu do połączeń alarmowych. Użyj innego telefonu."),
}


def text(key: str) -> str:
    language = next((os.environ[name] for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")
                     if os.environ.get(name)), "")
    return _TEXT[key][language.startswith("pl")]


class HungUp(Exception):
    """The caller ended the call before it was started."""


class NoRadio(RuntimeError):
    """There is no modem and no IMS service to call through."""


def _airplane_off() -> None:
    """Airplane mode off, when it is on; Settings keeps NetworkManager's mobile switch in step."""
    from gi.repository import Gio, GLib
    name, path = "org.gnome.SettingsDaemon.Rfkill", "/org/gnome/SettingsDaemon/Rfkill"
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        def call(method, arguments, reply):
            return bus.call_sync(name, path, "org.freedesktop.DBus.Properties", method, arguments,
                                 GLib.VariantType(reply), Gio.DBusCallFlags.NO_AUTO_START, 3000, None)
        if call("Get", GLib.Variant("(ss)", (name, "AirplaneMode")), "(v)").unpack()[0]:
            call("Set", GLib.Variant("(ssv)", (name, "AirplaneMode", GLib.Variant("b", False))), "()")
    except GLib.Error:
        pass


def _owner(name: str) -> str:
    """Which process has this name on the system bus; "" for none. A service that was started anew
    knows nothing of the calls of the one before it."""
    from gi.repository import Gio, GLib
    try:
        return Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
            GLib.Variant("(s)", (name,)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
    except GLib.Error:
        return ""


def _refused(error: Exception) -> bool:
    """The service answered no. Anything else (no answer, connection gone) leaves open what it did."""
    name = re.search(r"GDBus\.Error:([\w.]+)", str(error))
    return bool(name) and name[1].rpartition(".")[2] not in {"NoReply", "Timeout", "TimedOut", "Disconnected"}


# A route places a call, reads it and ends it. place() raises when for certain nothing went out, and
# returns the call otherwise. state() is "terminated" only when the service that placed the call says
# so, and raises when that can't be told.

class _ImsRoute:
    """Luma's IMS service. Its emergency methods work without a session and check the number."""
    patience = 15  # seconds without ringing before the modem gets the call

    def __init__(self, transport) -> None:
        self.transport, self._restricted, self._before = transport, set(), set()
        self._service = _owner(backend.ImsVoiceTransport.BUS_NAME)

    def registered(self) -> bool:
        try:
            return self.transport._call("GetStatus", "()", ())[0].get("registered") is True
        except Exception:
            return False

    def place(self, number: str, pressed: bool = True) -> str:
        self._before = {call.call_id for call in self.transport.calls()}
        try:
            call_id = str(self.transport._call("DialEmergency", "(s)", (number,))[0])
        except Exception as error:
            if not _refused(error):
                return ""  # it may be under way without a name: _find looks for it
            if "NotEmergencyNumber" not in str(error) and "UnknownMethod" not in str(error):
                raise
            try:
                return self.transport.dial(number)  # a national number; the network redirects it
            except Exception as error:
                if _refused(error):
                    raise
                return ""
        if call_id:
            self._restricted.add(call_id)
        return call_id

    def _find(self, call_id: str):
        for call in self.transport.calls():
            if call.call_id == call_id or (not call_id and call.direction == "outgoing"
                                           and call.call_id not in self._before):
                return call
        if _owner(backend.ImsVoiceTransport.BUS_NAME) != self._service:
            raise RuntimeError("The IMS service was started anew.")
        return None

    def name(self, call_id: str) -> str:
        return call_id or self._find("").call_id

    def state(self, call_id: str) -> str:
        if call_id in self._restricted:
            return str(self.transport._call("GetEmergencyCallState", "(s)", (call_id,))[0])
        call = self._find(call_id)
        return call.phase.value if call else "terminated"

    def hangup(self, call_id: str) -> None:
        if call_id in self._restricted:
            self.transport._call("HangUpEmergency", "(s)", (call_id,))
        elif (call := self._find(call_id)) is not None:
            self.transport.hangup(call.call_id)


class _ModemRoute:
    """One ModemManager modem, whatever its state."""
    patience = 60
    STATES = {0: "created", 1: "dialing", 2: "ringing", 4: "active", 5: "active", 7: "terminated"}

    def __init__(self, transport, modem: str = "", interfaces: dict = {}, hung_up=lambda: False) -> None:
        self.transport, self.modem, self.hung_up = transport, modem, hung_up
        self.calls = interfaces.get(backend.MM_VOICE, {}).get("Calls") or ()
        self._service = _owner(backend.MM_BUS)

    def _start(self, number: str) -> str:
        if self.hung_up():
            raise HungUp
        path = self.transport.create(self.modem, number)
        if self.hung_up():
            raise HungUp  # created is not dialled: nothing has gone out
        try:
            self.transport.start(path)
        except Exception as error:
            if _refused(error) and self._quietly(path) in {"created", "terminated"}:
                raise
        return path

    def _quietly(self, path: str) -> str:
        try:
            return self.state(path)
        except Exception:
            return ""

    def place(self, number: str, pressed: bool = True) -> str:
        """A press takes the line from any other call. A repeated attempt leaves one that is
        connected alone: somebody may have answered the emergency service calling back."""
        others = [path for path in self.calls if self._quietly(path) not in {"created", "terminated"}]
        if not pressed and any(self._quietly(path) == "active" for path in others):
            raise RuntimeError("Another call is connected.")
        for path in others:
            try:
                self.hangup(path)
            except Exception:
                continue
            for _ in range(30):
                if self.hung_up() or self._quietly(path) == "terminated":
                    break
                time.sleep(.1)
        try:
            return self._start(number)
        except HungUp:
            raise
        except Exception as error:
            # Without service ModemManager takes only 112, 911 and the SIM's own numbers, so a
            # national number goes out as 112, which every network connects to the same place.
            if number in ALWAYS or "Unauthorized" not in str(error):
                raise
            return self._start("112")

    def name(self, call_id: str) -> str:
        return call_id

    def state(self, call_id: str) -> str:
        from gi.repository import GLib
        try:
            value = self.transport.bus(self.transport._call(call_id), "org.freedesktop.DBus.Properties", "Get",
                                       GLib.Variant("(ss)", (backend.MM_CALL, "State")), "(v)")[0]
        except GLib.Error:
            # A modem that is still there and no longer lists the call is done with it.
            modems = {path: values[backend.MM_VOICE].get("Calls") or () for path, values
                      in backend._modem_objects().items() if backend.MM_VOICE in values}
            if (self.modem in modems if self.modem else modems) and self._service == _owner(backend.MM_BUS) and not any(
                    call_id in calls for calls in modems.values()):
                return "terminated"
            raise
        return self.STATES.get(value, "dialing")

    def hangup(self, call_id: str) -> None:
        self.transport.hangup(call_id)


class State(Enum):
    READY = "ready"            # no call is out: before the first attempt and between attempts
    PLACING = "placing"        # a route was asked to dial
    CALLING = "calling"        # one call is out
    STOPPING = "stopping"      # Phone told it to end, because nothing came of it
    UNSURE = "unsure"          # it may be connected: shown as such, left alone
    ENDING = "ending"          # the caller hung up; told to end until the modem says it is over
    CLEARING = "clearing"      # the caller pressed call again; the old one is told to end first
    OVER = "over"              # done; nothing dials any more


class EmergencyCall:
    """One emergency call, from the press of the call key to an answer or the end.

    What is out there and not confirmed over is kept in `_out`. One rule decides about dialling
    (`_may_dial`): Phone dials by itself only while `_out` is empty, and a press of the call key is
    good for exactly one call beside it.

        state      event                                       becomes     dials
     1  READY      an attempt is due                           PLACING     yes: the press, or _out is empty
     2  READY      hung up, or Phone closed                    over        no
     3  PLACING    the route refuses, nothing went out         READY       next route or attempt
     4  PLACING    a call is out, or may be                    CALLING     -
     5  PLACING    hung up before it was started               over        no
     6  CALLING    answered                                    connected   -
     7  CALLING    the modem says it is over                   READY       next route or attempt
     8  CALLING    no ringing within the route's patience      STOPPING    no
     9  CALLING    can't be read, three times                  UNSURE      no
    10  STOPPING   answered after all                          connected   -
    11  STOPPING   the modem says it is over                   READY       next route or attempt
    12  STOPPING   still there after GRACE, or can't be read   UNSURE      no
    13  UNSURE     time passes                                 UNSURE      never
    14  UNSURE     answered                                    connected   -
    15  UNSURE     the modem says it is over                   over        no: Phone says so and stops
    16  UNSURE     call key                                    CLEARING    not yet
    17  CLEARING   over, or GRACE has passed                   READY       one call
    18  CLEARING   hung up                                     ENDING      no
    19  CALLING, STOPPING, UNSURE   hung up                    ENDING      no
    20  ENDING     the modem says it is over                   over        no
    21  ENDING     answered, can't be read, or doesn't end     ENDING      no: "may still be connected"
    22  ENDING     call key                                    CLEARING    not yet
    23  READY, PLACING, CALLING, STOPPING, CLEARING  call key  same        no: a call is being made
    24  any        Phone closed                                a call that is out is left or ended as
                                                               asked; no other is started
    """

    LIMIT = 300  # seconds of trying
    GRACE = 5  # seconds a call has to end once it was told to
    CLOSED = 60  # seconds a closed Phone keeps telling a call to end

    def __init__(self, number: str, *, on_status=lambda key: None, radio_wait=lambda: 60, out=None,
                 hung_up: bool = False, modem_transport=None, ims_transport=None, clock=time.monotonic,
                 pause=None) -> None:
        """`out` gives (route, call id) of a call that is up already; it is ended first. With `hung_up`
        that is all there is to do."""
        self.number, self.on_status, self.radio_wait = number, on_status, radio_wait
        self.modem_transport = modem_transport or backend.ModemVoiceTransport()
        self._ims_transport = ims_transport or self._find_ims
        self.clock, self._wake = clock, threading.Event()
        self.pause = pause or self._pause
        self._raising: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()
        self._out, self._up = [], out
        self._pressed, self.cancelled, self.closing = not hung_up, hung_up, False
        self.has_radio = False
        self._enter(State.ENDING if hung_up else State.CLEARING if out else State.READY)

    @staticmethod
    def _find_ims():
        """The transport of a running IMS service, else None. Over D-Bus: Phone's Flatpak has no busctl."""
        return backend.ImsVoiceTransport() if _owner(backend.ImsVoiceTransport.BUS_NAME) else None

    # -- the caller: from any thread ---------------------------------------------------------
    def cancel(self) -> None:
        """The caller hung up."""
        with self._lock:
            self.cancelled = True
        self._wake.set()

    def again(self, number: str) -> bool:
        """The call key while this one is not over; True when it starts a new call."""
        with self._lock:
            if self.state not in {State.UNSURE, State.ENDING}:
                return False
            self.number, self.cancelled, self._pressed = number, False, True
            self._enter(State.CLEARING)
        self._wake.set()
        return True

    def finish_attempt(self) -> None:
        """Nobody is watching any more: keep the attempt under way, start no other."""
        self.closing = True
        self._wake.set()

    # -- the machine: one thread --------------------------------------------------------------
    def _pause(self, seconds: float) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def _enter(self, state: State) -> None:
        self.state, self._since, self._told, self._warned = state, self.clock(), None, False

    def _move(self, before: State, after: State) -> bool:
        with self._lock:
            if self.state is not before:
                return False  # the caller did something in the meantime
            self._enter(after)
            return True

    def _stopped(self) -> bool:
        return self.cancelled or self.closing

    def _may_dial(self) -> bool:
        return not self._stopped() and (self._pressed or not self._out)

    def _place(self, route) -> bool:
        """Ask one route for one call; True when a call is, or may be, out."""
        with self._lock:
            if not self._may_dial():
                return False
            self._enter(State.PLACING)
        try:
            call_id = route.place(self.number, self._pressed)
        except Exception:  # HungUp included
            self._move(State.PLACING, State.READY)
            return False
        self._pressed = False
        self._out.append((route, call_id))
        self._move(State.PLACING, State.CALLING)
        return True

    def _read(self):
        """Forget the calls that are over; the newest one: (its answer, ringing, unreadable)."""
        result = None, False, False
        for call in list(self._out):
            route, call_id = call
            try:
                state = route.state(call_id)
                if state in {"terminated", "ended", "failed"}:
                    self._out.remove(call)
                    continue
                result = ((route.transport, route.name(call_id)) if state == "active" else None,
                          state.startswith("ringing"), False)
            except Exception:
                result = None, False, True
        return result

    def _watch(self):
        """Follow what is out until it is answered (returned), over, or a press has waited GRACE."""
        failures, rang, patience = 0, False, self._out[-1][0].patience
        while True:
            with self._lock:
                if self.cancelled and self.state is not State.ENDING:
                    self._enter(State.ENDING)
                    self.on_status("ending")
            answered, ringing, unreadable = self._read()
            state, waited = self.state, self.clock() - self._since
            if answered and state in {State.CALLING, State.STOPPING, State.UNSURE} and not self.cancelled:
                return answered
            if not self._out:
                return None
            failures = failures + 1 if unreadable else 0
            if state is State.CALLING:
                if ringing and not rang:
                    rang = True
                    self.on_status("ringing")
                if failures >= 3:
                    self._move(state, State.UNSURE) and self.on_status("unsure")
                elif not rang and waited >= patience:
                    self._move(state, State.STOPPING)
            elif state is State.STOPPING and (waited >= self.GRACE or failures >= 3):
                self._move(state, State.UNSURE) and self.on_status("unsure")
            elif state is State.CLEARING and waited >= self.GRACE:
                return None
            elif state is State.ENDING and waited >= self.GRACE and not self._warned:
                self._warned = True
                self.on_status("unsure")
            if self.closing and (state is State.UNSURE or (state is State.ENDING and waited >= self.CLOSED)):
                return None
            if self.state in {State.STOPPING, State.CLEARING, State.ENDING} and (
                    self._told is None or self.clock() - self._told >= 2):
                self._told = self.clock()
                for route, call_id in self._out:
                    try:
                        route.hangup(call_id)
                    except Exception:
                        pass  # reading it says whether it is over
            self.pause(.1 if self.state in {State.ENDING, State.CLEARING} and not self._warned else .5)

    def raise_radio(self) -> bool:
        """Power up every modem that is not on. Never waits: a slow modem must not hold up the call."""
        raising = False
        for modem, interfaces in backend._modem_objects().items():
            values = interfaces[backend.MM_MODEM]
            up, enabled = values.get("PowerState", 3) == 3, values.get("State", 0) >= 5
            if (up and enabled) or (modem in self._raising and self._raising[modem].is_alive()):
                continue
            raising = True
            self._raising[modem] = threading.Thread(target=self._raise, args=(modem, up), daemon=True,
                                                    name="phone-emergency-radio")
            self._raising[modem].start()
        return raising

    def _raise(self, modem: str, up: bool) -> None:
        from gi.repository import GLib
        steps = [("Enable", GLib.Variant("(b)", (True,)))]
        if not up:
            steps.insert(0, ("SetPowerState", GLib.Variant("(u)", (3,))))
        for method, value in steps:
            try:
                self.modem_transport.bus(modem, backend.MM_MODEM, method, value)
            except GLib.Error:
                pass  # a modem without a SIM can't be enabled, yet takes an emergency call

    def _routes(self, attempt: int) -> list:
        modems = sorted(backend._modem_objects().items(),
                        key=lambda item: -item[1][backend.MM_MODEM].get("State", 0))
        routes = [_ModemRoute(self.modem_transport, path, interfaces, self._stopped) for path, interfaces in modems
                  if backend.MM_VOICE in interfaces]
        self.has_radio = bool(modems)
        transport = self._ims_transport()
        if transport is not None:
            self.has_radio = True
            ims = _ImsRoute(transport)
            # First when it has a line; after it failed once, the modem goes first.
            routes.insert(0 if attempt == 0 and ims.registered() else len(routes), ims)
        return routes

    def run(self):
        """(transport, call id) of the answered call, or None when the caller hung up. Blocks its thread."""
        while self._up:
            try:
                self._out, self._up = [self._up()], None
            except Exception:  # not even the bus is there
                if self.closing or not self.cancelled:
                    self._up = None
                    break
                self.on_status("unsure")
                self.pause(2)
        while True:
            try:
                result, failure = self._attempts(), None
            except RuntimeError as error:
                result, failure = None, error
            if result:
                return result
            with self._lock:  # a press of the call key at this very moment is not lost: see `again`
                if self.closing or not (self._out or self.state is State.CLEARING and not self.cancelled):
                    self.state = State.OVER
                    if failure and not self._stopped():
                        raise failure
                    return None

    def _attempts(self):
        """What one press of the call key is worth: the answered call, or None."""
        if self._out:
            self.on_status("ending" if self.cancelled else "calling")
            self._watch()
        if self._stopped():
            return None
        begun, seen_radio, tried, attempt = self.clock(), False, False, 0
        self._move(self.state, State.READY)
        # Keeps luma-modem-rest from putting the modem to rest under the call.
        threading.Thread(target=backend.wake_modem, args=("emergency",), daemon=True,
                         name="phone-emergency-wake").start()
        _airplane_off()
        self.on_status("radio" if self.raise_radio() else "calling")
        while self.clock() - begun < self.LIMIT:
            for route in self._routes(attempt):
                if not self._place(route):
                    continue
                self.on_status("retry" if tried else "calling")
                tried = True
                answered = self._watch()
                if answered or self._stopped():
                    return answered
                if not self._move(State.CALLING, State.READY) and not self._move(State.STOPPING, State.READY):
                    raise RuntimeError(text("over"))  # it was UNSURE: only a press of the call key calls again
            seen_radio = seen_radio or self.has_radio
            if self._stopped():
                return None
            if not seen_radio and self.clock() - begun >= self.radio_wait():
                raise NoRadio(text("no-radio"))
            attempt += 1
            if attempt == 3:  # a modem may still come back, but nobody should wait for it
                self.on_status("search" if seen_radio else "missing")
            self.pause(min(attempt, 5))
            if self._stopped():
                return None
            self.raise_radio()
        raise RuntimeError(text("failed"))
