# SPDX-License-Identifier: Apache-2.0
"""Emergency calls: which numbers they are, and a call that does not give up.

An emergency number is never refused because of the state of the line. Without a SIM, with a
refused or locked one, in airplane mode or with mobile switched off, the radio is powered up and
the call is offered to each route in turn: Luma's IMS service when it is registered, then every
modem through ModemManager, again and again until one answers or the caller ends it. A route that
takes the call and then drops it before it is answered counts as failed, and the next one gets it.

Nothing here writes a number to the journal or into process arguments.
"""
from __future__ import annotations

import os
import re
import threading
import time
import unicodedata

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


class _ImsRoute:
    """Luma's IMS service. Its emergency methods work without a session and check the number."""
    patience = 15  # seconds without ringing before the modem gets the call

    def __init__(self, transport) -> None:
        self.transport, self._restricted, self._before = transport, set(), set()

    def registered(self) -> bool:
        try:
            return self.transport._call("GetStatus", "()", ())[0].get("registered") is True
        except Exception:
            return False

    def place(self, number: str) -> str:
        from gi.repository import GLib
        self._before = {call.call_id for call in self.transport.calls()}
        try:
            call_id = str(self.transport._call("DialEmergency", "(s)", (number,))[0])
        except GLib.Error as error:
            remote = str(error)
            if "NotEmergencyNumber" not in remote and "UnknownMethod" not in remote:
                raise
            return self.transport.dial(number)  # a national number; the network redirects it
        if not call_id:
            raise RuntimeError("The IMS service did not return a call identifier.")
        self._restricted.add(call_id)
        return call_id

    def clear(self) -> None:
        """End a call that a failed place() may have left behind (its answer was lost, not the call)."""
        for call in self.transport.calls():
            if call.call_id not in self._before and call.direction == "outgoing":
                self.transport.hangup(call.call_id)

    def state(self, call_id: str) -> str:
        if call_id in self._restricted:
            return str(self.transport._call("GetEmergencyCallState", "(s)", (call_id,))[0])
        return next((call.phase.value for call in self.transport.calls() if call.call_id == call_id), "terminated")

    def hangup(self, call_id: str) -> None:
        if call_id in self._restricted:
            self.transport._call("HangUpEmergency", "(s)", (call_id,))
        else:
            self.transport.hangup(call_id)


class _ModemRoute:
    """One ModemManager modem, whatever its state."""
    patience = 60
    STATES = {1: "dialing", 2: "ringing", 4: "active", 5: "active", 7: "terminated"}

    def __init__(self, transport, modem: str, interfaces: dict, hung_up=lambda: False) -> None:
        self.transport, self.modem, self.hung_up = transport, modem, hung_up
        self.calls = interfaces.get(backend.MM_VOICE, {}).get("Calls") or ()

    def _start(self, number: str) -> str:
        from gi.repository import Gio, GLib
        if self.hung_up():
            raise HungUp
        path = self.transport.create(self.modem, number)
        if self.hung_up():
            raise HungUp  # created is not dialled: nothing has gone out
        try:
            self.transport.start(path)
        except GLib.Error as error:
            if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.TIMED_OUT):
                EmergencyCall._end(self, path)
                raise
        return path  # after a timeout the call may well be under way: its state decides

    def place(self, number: str) -> str:
        from gi.repository import GLib
        for path in self.calls:  # an emergency call takes the line from any other call
            try:
                if self.state(path) != "terminated":
                    self.hangup(path)
            except (GLib.Error, ValueError):
                pass
        try:
            return self._start(number)
        except GLib.Error as error:
            # Without service ModemManager takes only 112, 911 and the SIM's own numbers, so a
            # national number goes out as 112, which every network connects to the same place.
            if number in ALWAYS or "Unauthorized" not in str(error):
                raise
            return self._start("112")

    def clear(self) -> None:
        pass  # place() returns the call as soon as one may be under way

    def state(self, call_id: str) -> str:
        from gi.repository import GLib
        value = self.transport.bus(self.transport._call(call_id), "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (backend.MM_CALL, "State")), "(v)")[0]
        return self.STATES.get(value, "dialing")

    def hangup(self, call_id: str) -> None:
        self.transport.hangup(call_id)


class EmergencyCall:
    """One emergency call, from the radio to the moment it is answered. run() blocks its thread."""

    LIMIT = 300  # seconds of trying

    def __init__(self, number: str, *, on_status=lambda key: None, radio_wait: float = 60,
                 modem_transport=None, ims_transport=None, clock=time.monotonic, pause=None) -> None:
        self.number, self.on_status, self.radio_wait = number, on_status, radio_wait
        self.modem_transport = modem_transport or backend.ModemVoiceTransport()
        self._ims_transport = ims_transport or self._find_ims
        self.clock = clock
        self._ended = threading.Event()
        self.pause = pause or self._ended.wait
        self._raising: dict[str, threading.Thread] = {}
        self._last_attempt = False

    @staticmethod
    def _find_ims():
        """The transport of a running IMS service, else None. Over D-Bus: Phone's Flatpak has no busctl."""
        from gi.repository import Gio, GLib
        from .background_agent import name_has_owner
        try:
            if name_has_owner(Gio.bus_get_sync(Gio.BusType.SYSTEM, None), backend.ImsVoiceTransport.BUS_NAME):
                return backend.ImsVoiceTransport()
        except GLib.Error:
            pass
        return None

    def cancel(self) -> None:
        """The caller hung up."""
        self._ended.set()

    def finish_attempt(self) -> None:
        """Nobody is watching any more: keep the attempt under way, start no other."""
        self._last_attempt = True

    @property
    def cancelled(self) -> bool:
        return self._ended.is_set()

    def _stopped(self) -> bool:
        return self.cancelled or self._last_attempt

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

    def _supervise(self, route, call_id: str) -> bool:
        """True once the call is answered, False when it is over without that. It is always ended here
        before another one may start, so that two never run at once."""
        begun, shown, unreadable, ended = self.clock(), "", 0, None
        while True:
            try:
                state, unreadable = route.state(call_id), 0
            except Exception:
                # Gone from the bus, or a service that restarts: one failed read is no verdict.
                unreadable += 1
                state = "terminated" if unreadable >= 3 else shown
            if state in {"terminated", "ended", "failed"}:
                if unreadable:
                    self._end(route, call_id)
                return False
            if state == "active" and not self.cancelled and ended is None:
                return True
            if state.startswith("ringing") and shown != "ringing" and ended is None:
                shown = "ringing"
                self.on_status("ringing")
            if ended is None:
                if self.cancelled or (not shown and self.clock() - begun >= route.patience):
                    ended = self.clock()
                    self._end(route, call_id)
            elif self.clock() - ended >= 5:
                return False  # told to end and still there: help matters more than a clean line
            (time.sleep if self.cancelled else self.pause)(.1 if ended is not None else .5)

    @staticmethod
    def _end(route, call_id: str) -> None:
        try:
            route.hangup(call_id)
        except Exception:
            pass

    def run(self):
        """(transport, call id) of the answered call, or None when the caller hung up."""
        begun, seen_radio, tried, attempt = self.clock(), False, False, 0
        # Keeps luma-modem-rest from putting the modem to rest under the call.
        threading.Thread(target=backend.wake_modem, args=("emergency",), daemon=True,
                         name="phone-emergency-wake").start()
        _airplane_off()
        self.on_status("radio" if self.raise_radio() else "calling")
        while not self._stopped() and self.clock() - begun < self.LIMIT:
            for route in self._routes(attempt):
                if self._stopped():
                    return None
                try:
                    call_id = route.place(self.number)
                except HungUp:
                    return None
                except Exception:
                    try:
                        route.clear()
                    except Exception:
                        pass
                    continue
                self.on_status("retry" if tried else "calling")
                tried = True
                if self._supervise(route, call_id):
                    return route.transport, call_id
            seen_radio = seen_radio or self.has_radio
            if self._stopped():
                return None
            if not seen_radio and self.clock() - begun >= self.radio_wait:
                raise NoRadio(text("no-radio"))
            attempt += 1
            if attempt == 3:  # a modem may still come back, but nobody should wait for it
                self.on_status("search" if seen_radio else "missing")
            self.pause(min(attempt, 5))
            self.raise_radio()
        if self._stopped():
            return None
        raise RuntimeError(text("failed"))
