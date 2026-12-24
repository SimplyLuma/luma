#!/usr/bin/python3 -s
# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.EmergencyCall1: the emergency call of the lock screen, the login screen and setup.

Nobody has signed in there, or the session is locked, so Phone cannot be shown. The Shell draws a
keypad and this service, in the same session, places the call: phone_emergency decides which numbers
are emergency numbers and how one is dialled, exactly as in Phone. Everything else is refused here,
whatever the keypad sent. Only the Shell may ask.

Installed as /usr/libexec/luma-emergency-call by prairie-core-apps, whose prairie_apps it uses.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

from gi.repository import Gio, GLib

from prairie_apps import phone_backend as backend
from prairie_apps.phone_emergency import EmergencyCall, NoRadio, emergency_number, text

NAME = "org.projectluma.EmergencyCall1"
PATH = "/org/projectluma/EmergencyCall1"
IDLE_EXIT = 60  # seconds without a call or a question
XML = f"""<node><interface name="{NAME}">
  <method name="Open"><arg name="state" type="a{{sv}}" direction="out"/></method>
  <method name="Dial"><arg name="number" type="s" direction="in"/></method>
  <method name="HangUp"/>
  <method name="Speaker"><arg name="on" type="b" direction="in"/></method>
  <signal name="Changed"><arg name="state" type="a{{sv}}"/></signal>
</interface></node>"""

# state: idle, calling, active, ending, ended, failed
LIVE = frozenset({"calling", "active", "ending"})


class Line:
    """A call that is under way, whoever started it."""

    def __init__(self, transport, call_id: str) -> None:
        self.transport, self.call_id = transport, call_id

    def over(self) -> bool:
        """Only a clear answer counts: the call has ended, or the modem no longer knows it."""
        try:
            return self._state() in {"terminated", "ended", "failed"}
        except GLib.Error as error:
            return "UnknownObject" in str(error) or "UnknownMethod" in str(error) or "NotFound" in str(error)
        except Exception:
            return False

    def active(self) -> bool:
        try:
            return self._state() == "active"
        except Exception:
            return False

    def _state(self) -> str:
        if backend.is_modem_call(self.call_id):
            value = self.transport.bus(self.call_id, "org.freedesktop.DBus.Properties", "Get",
                                       GLib.Variant("(ss)", (backend.MM_CALL, "State")), "(v)")[0]
            return {4: "active", 5: "active", 7: "terminated"}.get(value, "dialing")
        for call in self.transport.calls():
            if call.call_id == self.call_id:
                return call.phase.value
        # A call the IMS service took through its emergency method is not in its list.
        return str(self.transport._call("GetEmergencyCallState", "(s)", (self.call_id,))[0])

    def hang_up(self) -> None:
        methods = [lambda: self.transport.hangup(self.call_id)]
        if not backend.is_modem_call(self.call_id):
            methods.insert(0, lambda: self.transport._call("HangUpEmergency", "(s)", (self.call_id,)))
        for method in methods:
            try:
                method()
                return
            except Exception:
                pass


def running_call():
    """(number, Line) of an emergency call that is already under way, else None. Without it a service
    that starts again in the middle of a call would offer to dial a second one."""
    try:
        transport = backend.ModemVoiceTransport()
        for interfaces in backend._modem_objects().values():
            for path in interfaces.get(backend.MM_VOICE, {}).get("Calls") or ():
                values = transport.bus(path, "org.freedesktop.DBus.Properties", "GetAll",
                                       GLib.Variant("(s)", (backend.MM_CALL,)), "(a{sv})")[0]
                number = emergency_number(str(values.get("Number") or ""))
                if number and values.get("Direction") == 2 and values.get("State") in {1, 2, 4, 5}:
                    return number, Line(transport, path)
        transport = EmergencyCall._find_ims()
        for call in transport.calls() if transport is not None else ():
            number = emergency_number(call.address)
            if number and call.direction == "outgoing" and call.phase.value not in {"ended", "failed"}:
                return number, Line(transport, call.call_id)
    except Exception:
        pass
    return None


def _soon(work, seconds: float = 3):
    """What work() returns, or None when it takes longer: a stuck modem service must not hold up a call."""
    answer = []
    thread = threading.Thread(target=lambda: answer.append(work()), daemon=True, name="emergency-look")
    thread.start()
    thread.join(seconds)
    return answer[0] if answer else None


def _stay_awake():
    """Keeps the device from suspending until the returned descriptor is closed; None when it can't."""
    try:
        reply, descriptors = Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_with_unix_fd_list_sync(
            "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "Inhibit",
            GLib.Variant("(ssss)", ("sleep:idle", "Luma", "Emergency call", "block")), GLib.VariantType("(h)"),
            0, 3000, None, None)
        return descriptors.get(reply.unpack()[0])
    except GLib.Error:
        return None


class EmergencyService:
    def __init__(self, bus: Gio.DBusConnection, quit=lambda: None, *, new_call=EmergencyCall) -> None:
        self.bus, self.quit, self.new_call = bus, quit, new_call
        self.state = {"state": "idle", "number": "", "text": "", "since": 0}
        self._call = None        # the EmergencyCall while it is being placed
        self._hang_up = threading.Event()
        self._timer = 0
        interface = Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0]
        self._object = bus.register_object(PATH, interface, self._method)
        self._follow(self._adopt)
        self._idle()

    # -- the bus ---------------------------------------------------------------
    def _is_shell(self, sender: str) -> bool:
        try:
            owner = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                       "GetNameOwner", GLib.Variant("(s)", ("org.gnome.Shell",)),
                                       GLib.VariantType("(s)"), 0, 3000, None).unpack()[0]
        except GLib.Error:
            return False
        return owner == sender

    def _method(self, _bus, sender, _path, _interface, method, parameters, invocation) -> None:
        if not self._is_shell(sender):
            invocation.return_dbus_error(NAME + ".Error.NotAllowed", "Only the Shell may ask.")
            return
        self._idle()
        answer = None
        if method == "Open":
            if self.state["state"] not in LIVE:  # how the last call went is over and done
                self.state.update(state="idle", number="", text="")
            answer = GLib.Variant("(a{sv})", (self._values(),))
        elif method == "Dial":
            number = emergency_number(parameters.unpack()[0])
            if not number:
                invocation.return_dbus_error(NAME + ".Error.NotEmergency", "This is not an emergency number.")
                return
            self._dial(number)
        elif method == "HangUp":
            self._end()
        elif method == "Speaker":
            route = "speaker" if parameters.unpack()[0] else "earpiece"
            try:
                backend.set_audio_output_route(route)
            except Exception as error:
                invocation.return_dbus_error(NAME + ".Error.Audio", type(error).__name__)
                return
        invocation.return_value(answer)

    def _values(self) -> dict:
        state = self.state
        seconds = int(time.monotonic() - state["since"]) if state["state"] == "active" else 0
        return {"state": GLib.Variant("s", state["state"]), "number": GLib.Variant("s", state["number"]),
                "text": GLib.Variant("s", state["text"]), "seconds": GLib.Variant("i", seconds)}

    def _show(self, state: str, message: str = "") -> bool:
        if state == "active" and self.state["state"] != "active":
            self.state["since"] = time.monotonic()
        self.state.update(state=state, text=message)
        self.bus.emit_signal(None, PATH, NAME, "Changed", GLib.Variant("(a{sv})", (self._values(),)))
        self._idle()
        return False

    def _later(self, *arguments) -> None:
        GLib.idle_add(self._show, *arguments)

    def _idle(self) -> None:
        """Leave when nothing was asked for a while; never during a call."""
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add_seconds(IDLE_EXIT, self._leave)

    def _leave(self) -> bool:
        if self.state["state"] in LIVE:
            return True
        self._timer = 0
        self.quit()
        return False

    # -- the call --------------------------------------------------------------
    def _dial(self, number: str) -> None:
        if self.state["state"] in LIVE:
            return  # one call at a time, however often the key is pressed
        self._hang_up.clear()
        self.state["number"] = number
        self._show("calling", text("calling"))
        call = self._call = self.new_call(number, on_status=lambda key: self._status(call, key))
        self._follow(self._place, call)

    @staticmethod
    def _follow(work, *arguments) -> None:
        threading.Thread(target=work, args=arguments, daemon=True, name="emergency-call").start()

    def _status(self, call, key: str) -> None:
        def show() -> bool:
            if self._call is call and self.state["state"] == "calling":
                self._show("calling", text(key))
            return False
        GLib.idle_add(show)

    def _adopt(self) -> None:
        found = running_call()

        def show() -> bool:
            if found and self.state["state"] not in LIVE:
                self.state["number"], line = found
                self._hang_up.clear()
                self._show("calling", text("ringing"))
                self._follow(self._watch, line)
            return False
        if found:
            GLib.idle_add(show)

    def _place(self, call) -> None:
        awake = _soon(_stay_awake)
        try:
            found = _soon(running_call)  # started before this service was, or by Phone
            result = (found[1].transport, found[1].call_id) if found else call.run()
        except NoRadio as error:
            self._later("failed", str(error))
        except Exception as error:
            frame = traceback.extract_tb(error.__traceback__)[-1]  # where, never which number
            print(f"emergency call: {type(error).__name__} in {frame.name}, line {frame.lineno}", file=sys.stderr)
            self._later("failed", text("failed"))
        else:
            if result is None:
                self._later("ended")
            else:
                self._watch(Line(*result))
        finally:
            if self._call is call:
                self._call = None
            if awake is not None:
                os.close(awake)

    def _watch(self, line: Line) -> None:
        """Follow the call to its end. It has ended when the modem says so, never before."""
        shown, asked = "", 0.0
        while not line.over():
            if self._hang_up.is_set():
                if time.monotonic() - asked >= 2:
                    asked = time.monotonic()
                    line.hang_up()
                    continue
            elif shown != "active" and line.active():
                shown = "active"
                self._later("active")
            self._hang_up.wait(.3) if not self._hang_up.is_set() else time.sleep(.2)
        self._later("ended")

    def _end(self) -> None:
        if self.state["state"] not in LIVE:
            return
        self._hang_up.set()
        if self._call is not None:
            self._call.cancel()
        self._show("ending")

    def close(self) -> None:
        """The session goes: a call goes on, no other is started."""
        if self._call is not None:
            self._call.finish_attempt()


def main() -> int:
    loop = GLib.MainLoop()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    service = EmergencyService(bus, loop.quit)
    Gio.bus_own_name_on_connection(bus, NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, None, lambda *_a: loop.quit())
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, 15, lambda: (service.close(), loop.quit())[0])
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
