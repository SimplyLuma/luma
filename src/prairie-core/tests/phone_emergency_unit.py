#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""An emergency number is always dialled: every state of the line, against a simulated ModemManager
and IMS service on a private bus. Nothing here can reach a modem or place a call: it runs on a bus of its
own, and does not start at all on a machine with a modem (see refuse_real_modem)."""
import glob
import os
import shutil
import sys
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

if os.environ.get("LUMA_EMERGENCY_TEST_BUS") != "1":
    os.environ["LUMA_EMERGENCY_TEST_BUS"] = "1"
    os.execvp(shutil.which("dbus-run-session") or "dbus-run-session",
              ["dbus-run-session", "--", sys.executable, *sys.argv])
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
os.environ.update(LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8", XDG_DATA_HOME="/tmp/luma-emergency-test")
os.environ.pop("LANGUAGE", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gi  # noqa: E402
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402
MM = "org.freedesktop.ModemManager1"
ROOT = "/org/freedesktop/ModemManager1"


def refuse_real_modem(devices=("/sys/class/wwan/*", "/dev/cdc-wdm*", "/dev/wwan*"),
                      system_bus="unix:path=/run/dbus/system_bus_socket"):
    """Leave before anything is imported that could dial, if this machine has a modem."""
    if any(glob.glob(pattern) for pattern in devices):
        raise SystemExit("REFUSED: this machine has a modem; the emergency call tests never run beside one")
    try:
        bus = Gio.DBusConnection.new_for_address_sync(
            system_bus, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        modems = bus.call_sync(MM, ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None, None,
                               Gio.DBusCallFlags.NO_AUTO_START, 5000, None).unpack()[0]
    except GLib.Error:
        return  # no system bus or no ModemManager on it
    if modems:
        raise SystemExit("REFUSED: a real ModemManager has a modem here; the emergency call tests never run beside one")


refuse_real_modem()
from prairie_apps import phone_backend, phone_control, phone_emergency  # noqa: E402
from prairie_apps.phone_backend import CallPhase  # noqa: E402
from prairie_apps.phone_emergency import State  # noqa: E402

IMS = "net.catcrafts.IMS1"
XML = f"""<node>
<interface name="org.freedesktop.DBus.ObjectManager">
 <method name="GetManagedObjects"><arg type="a{{oa{{sa{{sv}}}}}}" direction="out"/></method></interface>
<interface name="{MM}.Modem">
 <method name="Enable"><arg type="b" direction="in"/></method>
 <method name="SetPowerState"><arg type="u" direction="in"/></method></interface>
<interface name="{MM}.Modem.Voice">
 <method name="CreateCall"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method></interface>
<interface name="{MM}.Sim"><property name="EmergencyNumbers" type="as" access="read"/>
 <property name="OperatorIdentifier" type="s" access="read"/></interface>
<interface name="{MM}.Call"><method name="Start"/><method name="Hangup"/>
 <property name="State" type="i" access="read"/>
 <signal name="StateChanged"><arg type="i"/><arg type="i"/><arg type="u"/></signal></interface>
<interface name="{IMS}">
 <method name="GetStatus"><arg type="a{{sv}}" direction="out"/></method>
 <method name="Dial"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
 <method name="DialEmergency"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
 <method name="GetEmergencyCallState"><arg type="s" direction="in"/><arg type="s" direction="out"/><arg type="s" direction="out"/></method>
 <method name="HangUpEmergency"><arg type="s" direction="in"/></method>
 <method name="HangUp"><arg type="s" direction="in"/></method>
 <method name="GetCalls"><arg type="aa{{sv}}" direction="out"/></method>
 <signal name="CallAdded"><arg type="s"/><arg type="a{{sv}}"/></signal>
 <signal name="CallStateChanged"><arg type="s"/><arg type="s"/><arg type="s"/></signal>
 <signal name="CallDeleted"><arg type="s"/></signal></interface>
<interface name="org.gnome.SettingsDaemon.Rfkill"><property name="AirplaneMode" type="b" access="readwrite"/></interface>
</node>"""


class Phone:
    """The bus side of a phone. It refuses what ModemManager 1.24 refuses."""

    def __init__(self):
        self.serial = 0
        self.reset()
        self.context = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.context, False)
        ready = threading.Event()
        threading.Thread(target=self._serve, args=(ready,), daemon=True).start()
        ready.wait(10)

    def reset(self, **values):
        self.state, self.power, self.registration, self.sim = 8, 3, 1, True
        self.sim_numbers, self.mcc, self.airplane, self.modem, self.voice = [], "310260", False, True, True
        self.ims = None            # None: no service, else {"registered": bool}
        self.outcomes = []         # how modem calls go: "answer" (when empty), "drop", "ring-drop"
        self.ims_outcomes = []     # the same, and "hang": taken, then nothing
        self.calls, self.ims_calls, self.dialled, self.log = {}, {}, [], []
        self.together = 0          # the most calls that were ever live at once
        self.stuck = 0             # hang-ups that change nothing
        self.unreadable = False    # nobody can read or end a call
        self.appears, self.create_delay, self.numbers = 0.0, 0, {}
        self.__dict__.update(values)

    def _serve(self, ready):
        self.context.push_thread_default()
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.bus = Gio.DBusConnection.new_for_address_sync(os.environ["DBUS_SESSION_BUS_ADDRESS"], flags, None, None)
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self.interfaces = {i.name: i for i in node.interfaces}
        for path, name in ((ROOT, "org.freedesktop.DBus.ObjectManager"), (ROOT + "/Modem/0", MM + ".Modem"),
                           (ROOT + "/Modem/0", MM + ".Modem.Voice"), (ROOT + "/SIM/0", MM + ".Sim"),
                           ("/net/catcrafts/IMS1", IMS),
                           ("/org/gnome/SettingsDaemon/Rfkill", "org.gnome.SettingsDaemon.Rfkill")):
            self._register(path, name)
        for name in (MM, "org.gnome.SettingsDaemon.Rfkill"):
            self._name("RequestName", name)
        ready.set()
        self.loop.run()

    def _name(self, method, name):
        arguments = GLib.Variant("(su)", (name, 0)) if method == "RequestName" else GLib.Variant("(s)", (name,))
        answer = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", method,
                                    arguments, None, 0, 5000, None).unpack()[0]
        if method == "RequestName" and answer not in {1, 4}:  # ours now, or ours already
            os.write(2, f"REFUSED: {name} belongs to somebody else on this bus\n".encode())
            os._exit(1)

    def forget(self):
        """The calls are gone from the bus, as after a restart of the service."""
        self.calls.clear()

    def ims_service(self, present):
        self._name("RequestName" if present else "ReleaseName", IMS)

    def _register(self, path, name):
        self.bus.register_object(path, self.interfaces[name], self._method, self._get, self._set)

    def _count(self):
        live = sum(s in {1, 2, 4} for s in self.calls.values()) + sum(s != "terminated" for s in self.ims_calls.values())
        self.together = max(self.together, live)

    def _emit(self, path, interface, signal, value):
        self.bus.emit_signal(None, path, interface, signal, value)

    def _get(self, _bus, _sender, path, _interface, name):
        if name == "State":
            if self.unreadable:
                return None
            if path not in self.calls:
                return None  # GDBus answers with an error
            return GLib.Variant("i", self.calls[path])
        return {"AirplaneMode": GLib.Variant("b", self.airplane), "EmergencyNumbers": GLib.Variant("as", self.sim_numbers),
                "OperatorIdentifier": GLib.Variant("s", self.mcc)}[name]

    def _set(self, _bus, _sender, _path, _interface, _name, value):
        self.airplane = value.unpack()
        self.log.append("airplane off")
        return True

    def _call_state(self, path, state):
        if path not in self.calls:
            return  # of the test before
        old, self.calls[path] = self.calls[path], state
        self._count()
        self._emit(path, MM + ".Call", "StateChanged", GLib.Variant("(iiu)", (old, state, 0)))

    def _method(self, _bus, _sender, path, interface, method, arguments, invocation):
        def answer(signature=None, *values):
            invocation.return_value(GLib.Variant(signature, values) if signature else None)
        def refuse(name, message="refused"):
            invocation.return_dbus_error(name, message)
        a = arguments.unpack()
        if interface == IMS:
            return self._ims_method(method, a, answer, refuse)
        if method == "GetManagedObjects":
            if not self.modem or time.monotonic() < self.appears:
                return answer("(a{oa{sa{sv}}})", {})
            interfaces = {MM + ".Modem": {"State": GLib.Variant("i", self.state), "PowerState": GLib.Variant("u", self.power),
                                          "StateFailedReason": GLib.Variant("u", 0 if self.sim else 2),
                                          "Sim": GLib.Variant("o", ROOT + "/SIM/0" if self.sim else "/")},
                          MM + ".Modem.Modem3gpp": {"RegistrationState": GLib.Variant("u", self.registration),
                                                    "OperatorCode": GLib.Variant("s", self.mcc if self.state >= 8 else "")}}
            if self.voice:
                live = [p for p, s in self.calls.items()]
                interfaces[MM + ".Modem.Voice"] = {"Calls": GLib.Variant("ao", live)}
            return answer("(a{oa{sa{sv}}})", {ROOT + "/Modem/0": interfaces})
        if method == "SetPowerState":
            self.power = 3 if not self.airplane else self.power
            self.log.append("power")
            return answer()
        if method == "Enable":
            self.log.append("enable")
            if self.state <= 2 or self.airplane:
                return refuse(MM + ".Error.Core.WrongState")
            self.state = max(self.state, 7)
            return answer()
        if method == "CreateCall":
            number = a[0]["number"]
            allowed = ({"112", "911"} | set(self.sim_numbers) |
                       (set() if self.sim else {"000", "08", "110", "999", "118", "119"}))
            if self.state < 8 and number not in allowed:
                return refuse(MM + ".Error.Core.Unauthorized", "only emergency calls allowed")
            self.serial += 1  # like ModemManager, never one twice
            new = f"{ROOT}/Call/{self.serial}"
            self.calls[new], self.numbers[new] = 0, number
            self._register(new, MM + ".Call")
            if self.create_delay:
                time.sleep(self.create_delay)
            return answer("(o)", new)
        if method == "Start":
            self.dialled.append(("modem", self.numbers[path]))
            answer()
            self._call_state(path, 1)
            outcome = "drop" if self.power != 3 or self.airplane else self.outcomes.pop(0) if self.outcomes else "answer"
            for state in {"drop": (7,), "answer": (2, 4), "ring-drop": (2, 7), "ring": (2,), "silent": ()}[outcome]:
                self._later(.7 if outcome == "ring-drop" and state == 7 else .05, self._call_state, path, state)
            return None
        if method == "Hangup":
            self.log.append("hangup " + path.rsplit("/", 1)[1])
            if self.unreadable:
                return refuse("org.freedesktop.DBus.Error.Failed")
            answer()
            if self.stuck:
                self.stuck -= 1
                return None
            return self._call_state(path, 7)
        return refuse("org.freedesktop.DBus.Error.UnknownMethod")

    def _later(self, seconds, function, *arguments):
        source = GLib.timeout_source_new(int(seconds * 1000))
        source.set_callback(lambda *_: function(*arguments) and False)
        source.attach(self.context)

    def _ims_method(self, method, a, answer, refuse):
        if method == "GetStatus":
            return answer("(a{sv})", {"registered": GLib.Variant("b", self.ims["registered"])})
        if method in {"Dial", "DialEmergency"}:
            if method == "DialEmergency" and a[0] not in {"112", "911"}:
                return refuse(IMS + ".Error.NotEmergencyNumber")
            call = f"ims-call-{len(self.ims_calls)}"
            self.dialled.append(("ims", a[0]))
            self.ims_calls[call] = "dialing"
            self._count()
            if self.ims_outcomes[:1] == ["lost"]:  # the call is under way, its answer never comes
                self.ims_outcomes.pop(0)
                return refuse("org.freedesktop.DBus.Error.NoReply")
            answer("(s)", call)
            self._emit("/net/catcrafts/IMS1", IMS, "CallAdded", GLib.Variant("(sa{sv})", (call, {
                "number": GLib.Variant("s", a[0]), "direction": GLib.Variant("s", "outgoing")})))
            outcome = self.ims_outcomes.pop(0) if self.ims_outcomes else "answer"
            if not self.ims["registered"]:
                outcome = "drop"
            for state in {"drop": ("terminated",), "answer": ("ringing", "active"), "hang": (),
                          "ring-drop": ("ringing", "terminated")}[outcome]:
                self._later(.7 if outcome == "ring-drop" and state == "terminated" else .05, self._ims_state, call, state)
            return None
        if method == "GetEmergencyCallState":
            return answer("(ss)", self.ims_calls[a[0]], "")
        if method in {"HangUp", "HangUpEmergency"}:
            self.log.append("ims hangup")
            answer()
            return self._ims_state(a[0], "terminated")
        return answer("(aa{sv})", [{"uni": GLib.Variant("s", c), "state": GLib.Variant("s", s),
                                    "direction": GLib.Variant("s", "outgoing")}
                                   for c, s in self.ims_calls.items() if s != "terminated"])

    def _ims_state(self, call, state):
        self.ims_calls[call] = state
        self._emit("/net/catcrafts/IMS1", IMS, "CallStateChanged", GLib.Variant("(sss)", (call, state, "")))
        if state == "terminated":
            self._emit("/net/catcrafts/IMS1", IMS, "CallDeleted", GLib.Variant("(s)", (call,)))


phone = Phone()


class Route:
    """One way to call, for the table: it does what the test says and counts what it dialled."""
    patience, transport = 15, "transport"

    def __init__(self, *script):
        self.script = list(script)     # what each place() does: "refuse", "hung-up" or how the call goes
        self.calls, self.told = {}, []
        self.obeys, self.unreadable, self.pressed = True, False, []

    def place(self, number, pressed=True):
        step = self.script.pop(0) if self.script else "dialing"
        if step == "refuse":
            raise RuntimeError("refused")
        if step == "hung-up":
            raise phone_emergency.HungUp
        self.pressed.append(pressed)
        self.calls[f"call-{len(self.calls)}"] = step
        return f"call-{len(self.calls) - 1}"

    def name(self, call_id):
        return call_id

    def state(self, call_id):
        if self.unreadable:
            raise RuntimeError("no answer")
        return self.calls[call_id]

    def hangup(self, call_id):
        self.told.append(call_id)
        if self.obeys:
            self.calls[call_id] = "terminated"


class Table(unittest.TestCase):
    """Every row of the table in EmergencyCall, by its number. Time is made up here."""

    def machine(self, route, at=(), **options):
        """Run one call; `at` is what happens when: ((seconds, function), ...). It ends after 400 s."""
        self.now, self.states, self.said, self.outcome = 0.0, [], [], None
        events = sorted([*at, (400, self.stop)], key=lambda event: event[0])
        def pause(seconds):
            self.now += seconds
            while events and events[0][0] <= self.now:
                events.pop(0)[1]()
        call = self.call = phone_emergency.EmergencyCall(
            "112", on_status=self.said.append, clock=lambda: self.now, pause=pause, **options)
        call._routes = lambda attempt: [route] if isinstance(route, Route) else route
        call.has_radio = True
        self.states.append(call.state)
        enter = call._enter
        def entered(state):
            enter(state)
            self.states.append(state)
        call._enter = entered
        try:
            self.outcome = call.run()
        except RuntimeError as error:
            self.outcome = str(error)
        return self.outcome

    def stop(self):
        self.call.cancel()
        self.call.finish_attempt()

    def turn(self, route, call="call-0", state="terminated"):
        return lambda: route.calls.__setitem__(call, state)

    def went(self, *names):
        """These states, one right after the other, somewhere along the way."""
        want = [State[name] for name in names]
        self.assertTrue(any(self.states[i:i + len(want)] == want for i in range(len(self.states))), self.states)

    def test_1_and_7_over_is_followed_by_another_attempt(self):
        route = Route("terminated", "active")
        self.assertEqual(self.machine(route), ("transport", "call-1"))
        self.went("READY", "PLACING", "CALLING", "READY", "PLACING", "CALLING")
        self.assertEqual(route.pressed, [True, False])  # the second one only because nothing is out

    def test_2_hung_up_or_closed_between_attempts(self):
        for end in ("cancel", "finish_attempt"):
            route = Route(*["terminated"] * 90)
            self.assertIsNone(self.machine(route, [(20, lambda: getattr(self.call, end)())]))
            self.assertLess(self.now, 26)
            self.assertIs(self.call.state, State.OVER)

    def test_3_refused_goes_to_the_next_route(self):
        first, second = Route("refuse"), Route("active")
        self.assertEqual(self.machine([first, second]), ("transport", "call-0"))
        self.went("PLACING", "READY", "PLACING", "CALLING")
        self.assertEqual((first.calls, second.pressed), ({}, [True]))

    def test_4_and_6_answered(self):
        route = Route("dialing")
        self.assertEqual(self.machine(route, [(3, self.turn(route, state="ringing")), (9, self.turn(route, state="active"))]),
                         ("transport", "call-0"))
        self.assertIn("ringing", self.said)

    def test_5_hung_up_before_it_was_started(self):
        route = Route("hung-up")
        place = route.place
        route.place = lambda *a: self.call.cancel() or place(*a)
        self.assertIsNone(self.machine(route))
        self.assertEqual(route.calls, {})

    def test_8_and_11_a_silent_call_is_ended_and_another_follows(self):
        route = Route("dialing", "active")
        self.assertEqual(self.machine(route), ("transport", "call-1"))
        self.went("CALLING", "STOPPING", "READY", "PLACING")
        self.assertEqual(route.told, ["call-0"])

    def test_9_13_16_a_call_that_cannot_be_read_is_never_followed(self):
        route = Route("dialing")
        route.unreadable = True
        self.assertIsNone(self.machine(route))  # after 400 s
        self.went("CALLING", "UNSURE")
        self.assertEqual(len(route.calls), 1)
        self.assertNotIn(State.STOPPING, self.states)
        self.assertIn("unsure", self.said)

    def test_9_one_failed_reading_is_no_verdict(self):
        route = Route("dialing")
        def unreadable(value):
            return lambda: setattr(route, "unreadable", value)
        self.assertEqual(self.machine(route, [(2, unreadable(True)), (3, unreadable(False)),
                                              (8, self.turn(route, state="active"))]), ("transport", "call-0"))
        self.assertNotIn(State.UNSURE, self.states)

    def test_10_answered_after_it_was_told_to_end(self):
        route = Route("dialing")
        route.obeys = False
        self.assertEqual(self.machine(route, [(17, self.turn(route, state="active"))]), ("transport", "call-0"))
        self.went("CALLING", "STOPPING")
        self.assertNotIn(State.UNSURE, self.states)

    def test_12_13_a_call_that_does_not_end_is_left_alone(self):
        route = Route("dialing")
        route.obeys = False
        told = []
        self.assertIsNone(self.machine(route, [(30, lambda: told.append(len(route.told))),
                                               (390, lambda: told.append(len(route.told)))]))
        self.went("CALLING", "STOPPING", "UNSURE")
        self.assertEqual(len(route.calls), 1)
        self.assertEqual(told[0], told[1], "somebody may be talking on it")

    def test_14_answered_while_unsure(self):
        route = Route("dialing")
        route.obeys = False
        self.assertEqual(self.machine(route, [(200, self.turn(route, state="active"))]), ("transport", "call-0"))
        self.went("STOPPING", "UNSURE")

    def test_15_over_while_unsure_calls_nobody(self):
        route = Route("dialing")
        route.obeys = False
        self.assertEqual(self.machine(route, [(100, self.turn(route))]), phone_emergency.text("over"))
        self.assertLess(self.now, 101)
        self.assertEqual(len(route.calls), 1)
        self.assertFalse(self.call.again("112"))

    def test_16_17_the_call_key_ends_the_old_one_and_calls_once(self):
        route = Route("dialing", "terminated", "active")
        route.obeys = False
        def press():
            route.obeys = True
            self.answers = [self.call.again("112") for _ in range(3)]
            self.told = len(route.told)
        self.assertEqual(self.machine(route, [(60, press)]), ("transport", "call-2"))
        self.went("UNSURE", "CLEARING", "READY", "PLACING", "CALLING")
        self.assertEqual(self.answers, [True, False, False])
        self.assertEqual(route.calls["call-0"], "terminated")
        self.assertEqual(route.pressed, [True, True, False])

    def test_17_one_call_beside_an_old_one_that_does_not_end_and_no_second(self):
        route = Route("dialing", "dialing")
        route.obeys = False
        self.assertIsNone(self.machine(route, [(60, lambda: self.call.again("112")),
                                               (80, self.turn(route, "call-1"))]))
        self.went("UNSURE", "CLEARING", "READY", "PLACING", "CALLING")
        self.assertEqual(len(route.calls), 2)  # the new one is over, the old one may be up: nobody dials
        self.assertGreater(len(route.told), 2)

    def test_18_hung_up_while_the_old_one_is_ended(self):
        route = Route("dialing")
        route.obeys = False
        self.assertIsNone(self.machine(route, [(60, lambda: self.call.again("112")), (62, lambda: self.call.cancel()),
                                               (90, self.turn(route))]))
        self.went("CLEARING", "ENDING")
        self.assertTrue(90 <= self.now < 92, self.now)
        self.assertEqual(len(route.calls), 1)

    def test_19_20_hung_up_is_over_when_the_modem_says_so(self):
        for when in (5, 16, 60):  # calling, stopping, unsure
            route = Route("dialing")
            route.obeys = False
            self.assertIsNone(self.machine(route, [(when, lambda: self.call.cancel()), (120, self.turn(route))]))
            self.assertTrue(120 <= self.now < 122, self.now)
            self.assertEqual(len(route.calls), 1)
            self.assertEqual(self.said[-2:], ["ending", "unsure"])

    def test_21_hung_up_and_answered_is_still_ended(self):
        route = Route("dialing")
        route.obeys = False
        self.assertIsNone(self.machine(route, [(5, lambda: self.call.cancel()), (6, self.turn(route, state="active")),
                                               (40, lambda: setattr(route, "obeys", True))]))
        self.assertTrue(40 <= self.now < 43, self.now)

    def test_22_the_call_key_after_hanging_up(self):
        route = Route("dialing", "active")
        route.obeys = False
        self.assertEqual(self.machine(route, [(5, lambda: self.call.cancel()), (9, lambda: self.call.again("112"))]),
                         ("transport", "call-1"))
        self.went("ENDING", "CLEARING", "READY", "PLACING")

    def test_23_the_call_key_while_a_call_is_made(self):
        route = Route("dialing")
        answers = []
        self.machine(route, [(when, lambda: answers.append(self.call.again("112"))) for when in (1, 2, 3)]
                     + [(4, self.turn(route, state="active"))])
        self.assertEqual((answers, len(route.calls)), ([False] * 3, 1))

    def test_24_closed(self):
        for hang_up, limit in ((False, 30), (True, 100)):
            route = Route("dialing", "dialing")
            route.obeys = False
            def close():
                if hang_up:
                    self.call.cancel()
                self.call.finish_attempt()
            self.assertIsNone(self.machine(route, [(20, close)]))
            self.assertLess(self.now, limit)
            self.assertEqual(len(route.calls), 1)

    def test_an_answered_call_that_was_hung_up_is_only_ended(self):
        route = Route()
        route.calls["old"], route.obeys = "active", False
        self.assertIsNone(self.machine(route, [(50, self.turn(route, "old"))], out=lambda: (route, "old"), hung_up=True))
        self.assertEqual((list(route.calls), self.said), (["old"], ["ending", "unsure"]))


class EmergencyDial(unittest.TestCase):
    def setUp(self):
        phone.reset()
        self.errors, self.phases, self.statuses = [], [], []
        self.voice = phone_control.VoiceController(dispatch=GLib.idle_add, on_state=self._state,
                                                   on_capability=lambda _: None, on_error=self.errors.append)

    def tearDown(self):
        self.assertLessEqual(phone.together, 1, "two calls at once")
        self.voice.close()
        if phone.ims is not None:
            phone.ims_service(False)

    def _state(self, session):
        self.phases.append(session.phase)
        self.statuses.append(getattr(self.voice, "status", ""))

    def line(self, **values):
        phone.reset(**values)
        if phone.ims is not None:
            phone.ims_service(True)

    def until(self, check, seconds):
        limit = time.monotonic() + seconds
        while not check() and time.monotonic() < limit:
            GLib.MainContext.default().iteration(False)
            time.sleep(.01)
        return check()

    def answered(self, number="911", seconds=12):
        self.voice.dial(number)
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ACTIVE, seconds),
                        f"{number} was not connected: {self.voice.session.phase}, {self.errors}, {phone.dialled}")

    # -- the line ---------------------------------------------------------------------
    def test_working_line(self):
        self.answered()
        self.assertEqual(phone.log, [])  # a radio that is up is left alone
        self.assertEqual(phone.dialled, [("modem", "911")])

    def test_registration_refused(self):
        self.line(state=7, registration=3)
        self.answered("112")

    def test_no_sim(self):
        self.line(state=-1, sim=False, registration=0)
        self.answered("911")

    def test_locked_sim(self):
        self.line(state=2, registration=0)
        self.answered("112")

    def test_esim_profile_off(self):
        self.line(state=-1, sim=False, registration=0, power=2)
        self.answered("112")
        self.assertIn("power", phone.log)

    def test_mobile_switched_off(self):
        self.line(state=3, power=1, registration=0)
        self.answered("911")
        self.assertEqual(phone.log[:2], ["power", "enable"])

    def test_modem_in_low_power(self):
        self.line(state=3, power=2, registration=0)
        self.answered("911")

    def test_airplane_mode(self):
        self.line(state=3, power=1, registration=0, airplane=True)
        self.answered("911")
        self.assertIn("airplane off", phone.log)

    def test_modem_still_starting(self):
        self.line(appears=time.monotonic() + 3)
        self.answered("911")

    def test_modem_without_voice_yet(self):
        self.line(state=1, voice=False)
        phone._later(2, lambda: phone.__dict__.update(voice=True, state=8))
        self.answered("911")

    def test_no_modem_at_all(self):
        self.line(modem=False)
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: any("another phone" in status for status in self.statuses), 8))
        self.voice.control("hangup")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))

    def test_calls_off_in_mobile_data_mode(self):
        path = Path("/tmp/luma-emergency-mode.json")
        path.write_text('{"calls": false}')
        os.environ["LUMA_MOBILE_MODE_STATUS"] = str(path)
        self.addCleanup(os.environ.pop, "LUMA_MOBILE_MODE_STATUS")
        self.answered("911")

    # -- numbers ------------------------------------------------------------------------
    def test_typed_with_separators_and_country_code(self):
        for typed, dialled in (("9-1-1", "911"), (" 1 1 2 ", "112"), ("+48 112", "112"), ("+1 911", "911"),
                               ("tel:112", "112"), ("#31#112", "112"), ("٩١١", "911")):
            with self.subTest(typed):
                self.line(state=7, registration=3)
                self.answered(typed)
                self.assertEqual(phone.dialled[-1], ("modem", dialled))
                self.voice.control("hangup")
                self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5)

    def test_two_digit_number_without_sim(self):
        self.line(state=-1, sim=False, registration=0)
        phone_backend.inspect_phone_capability()
        self.answered("08")

    def test_sim_taken_out_while_phone_is_open(self):
        from prairie_apps import phone_emergency
        phone_backend.inspect_phone_capability()
        self.assertFalse(phone_emergency.is_emergency("08"))
        self.line(state=-1, sim=False, registration=0)
        phone_emergency._learned_at -= 60
        self.assertTrue(self.until(lambda: phone_emergency.is_emergency("08"), 5))

    def test_national_number_the_modem_refuses_goes_out_as_112(self):
        self.line(state=7, registration=3, mcc="234150")
        phone_backend.inspect_phone_capability()
        self.answered("999")
        self.assertEqual(phone.dialled, [("modem", "112")])

    def test_which_numbers(self):
        from prairie_apps.phone_emergency import is_emergency
        self.line(sim_numbers=["1234"], mcc="260020")
        phone_backend.inspect_phone_capability()
        for number in ("112", "911", "997", "998", "999", "1234", "0048 112"):
            self.assertTrue(is_emergency(number), number)
        for number in ("", "11", "1120", "0112", "+48 601 112 112", "9112", "110", "*911#", "+1 212 555 0911", "2911"):
            self.assertFalse(is_emergency(number), number)
        phone.reset(modem=False)
        phone_backend.inspect_phone_capability()
        for number in ("112", "911", "000", "08", "110", "118", "119", "999"):
            self.assertTrue(is_emergency(number), number)

    # -- routes ---------------------------------------------------------------------------
    def test_ims_takes_the_call(self):
        self.line(ims={"registered": True})
        self.answered("911")
        self.assertEqual(phone.dialled, [("ims", "911")])

    def test_ims_takes_the_call_and_fails(self):
        for outcome in ("drop", "ring-drop"):
            with self.subTest(outcome):
                self.line(ims={"registered": True}, ims_outcomes=[outcome])
                self.answered("911")
                self.assertEqual(phone.dialled, [("ims", "911"), ("modem", "911")])
                self.voice.control("hangup")
                self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5)
                phone.ims_service(False)

    def test_ims_takes_the_call_and_nothing_happens(self):
        self.line(ims={"registered": True}, ims_outcomes=["hang"])
        self.answered("911", 25)
        self.assertEqual(phone.dialled, [("ims", "911"), ("modem", "911")])
        self.assertIn("ims hangup", phone.log)

    def test_ims_without_a_line(self):
        self.line(ims={"registered": False}, state=7, registration=3)
        self.answered("911")
        self.assertEqual(phone.dialled, [("modem", "911")])

    def test_network_drops_the_call_several_times(self):
        self.line(state=7, registration=3, outcomes=["drop", "ring-drop", "drop"])
        self.answered("112", 25)
        self.assertEqual(len(phone.dialled), 4)
        self.assertTrue(any("again" in status for status in self.statuses), self.statuses)
        self.assertNotIn(CallPhase.ENDED, self.phases)
        self.assertEqual(self.errors, [])

    # -- other calls and the way out --------------------------------------------------------
    def test_during_another_call(self):
        self.enterContext(mock.patch.object(phone_backend.shutil, "which", return_value=None))  # as in the Flatpak
        self.voice.start(None)
        self.voice._watch_native()
        self.answered("+1 212 555 0100")
        self.answered("911")
        self.assertEqual(phone.dialled, [("modem", "+12125550100"), ("modem", "911")])
        self.assertEqual([entry.split()[0] for entry in phone.log], ["hangup"])

    def test_hang_up_while_trying(self):
        self.line(state=7, registration=3, outcomes=["ring"])
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: "Ringing…" in self.statuses, 5))
        self.voice.control("hangup")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.until(lambda: False, 2)
        self.assertEqual(len(phone.dialled), 1)
        self.assertEqual(self.errors, [])

    def test_the_other_side_ends_an_answered_call(self):
        self.answered("911")
        phone._later(0, phone._call_state, list(phone.calls)[-1], 7)
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.until(lambda: False, 1.5)
        self.assertEqual(len(phone.dialled), 1)

    # -- nothing goes out by itself ------------------------------------------------------------
    def quiet(self, seconds=4):
        before = list(phone.dialled)
        self.until(lambda: False, seconds)
        self.assertEqual(phone.dialled, before)

    def test_hanging_up_between_attempts_ends_the_retries(self):
        self.line(state=7, registration=3, outcomes=["drop"] * 50)
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: len(phone.dialled) == 2, 10))
        self.voice.control("hangup")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.quiet(6)

    def test_hanging_up_before_it_was_dialled(self):
        self.line(create_delay=1)
        self.voice.dial("911")
        self.until(lambda: phone.calls, 5)
        self.voice.control("hangup")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.quiet()
        self.assertEqual(phone.dialled, [])

    def test_hanging_up_while_ims_is_silent(self):
        self.line(ims={"registered": True}, ims_outcomes=["hang"])
        self.voice.dial("911")
        self.until(lambda: phone.ims_calls, 5)
        self.voice.control("hangup")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.assertEqual(set(phone.ims_calls.values()), {"terminated"})
        self.quiet()

    def test_closing_phone_ends_the_retries(self):
        self.line(state=7, registration=3, outcomes=["drop"] * 50)
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: len(phone.dialled) == 2, 10))
        self.voice.close()
        self.until(lambda: False, 1)
        self.quiet(6)

    def test_giving_up_is_final(self):
        from prairie_apps.phone_emergency import EmergencyCall
        self.enterContext(mock.patch.object(EmergencyCall, "LIMIT", 3))
        self.line(state=7, registration=3, outcomes=["drop"] * 50)
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.FAILED, 15))
        self.quiet(6)

    def test_pressing_call_twice_is_one_call(self):
        self.line(state=7, registration=3, outcomes=["ring"])
        for _ in range(3):
            self.voice.dial("911")
        self.until(lambda: phone.dialled, 5)
        self.voice.dial("112")
        self.quiet(2)
        self.assertEqual(len(phone.dialled), 1)
        phone._later(0, phone._call_state, list(phone.calls)[-1], 4)
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ACTIVE, 5))
        self.voice.dial("911")
        self.quiet(2)

    def test_calling_again_right_after_hanging_up(self):
        self.answered("911")
        self.voice.session = self.voice.session.ending()  # the end was not reported yet
        self.answered("911")
        self.assertEqual(len(phone.dialled), 2)

    def test_ims_call_whose_answer_was_lost_is_ended_first(self):
        self.line(ims={"registered": True}, ims_outcomes=["lost"])
        self.answered("911", 30)
        self.assertEqual(phone.dialled, [("ims", "911"), ("modem", "911")])
        self.assertIn("ims hangup", phone.log)

    def unsure(self, seconds=15):
        self.assertTrue(self.until(lambda: self.voice.unsure, seconds), self.voice.status)
        self.assertIn("The call may still be connected.", self.statuses)

    def test_a_call_that_does_not_end_waits_for_the_caller(self):
        self.enterContext(mock.patch.object(phone_emergency._ModemRoute, "patience", 1))
        self.line(state=7, registration=3, outcomes=["silent"], stuck=999)
        self.voice.dial("911")
        self.unsure()
        self.quiet(35)
        self.assertEqual(len(phone.dialled), 1)
        phone.stuck = 0
        for _ in range(3):
            self.voice.dial("911")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ACTIVE, 12))
        self.quiet(3)
        self.assertEqual(len(phone.dialled), 2)  # tearDown: never two at once

    def test_hanging_up_is_over_when_the_modem_says_so(self):
        self.line(state=7, registration=3, outcomes=["ring"], stuck=999)
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: "Ringing…" in self.statuses, 5))
        self.voice.control("hangup")
        self.unsure(8)
        self.assertNotIn(CallPhase.ENDED, self.phases)
        phone.stuck = 0
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.assertEqual(set(phone.calls.values()), {7})
        self.quiet(2)
        self.assertEqual(self.phases.count(CallPhase.ENDED), 1)

    def test_hanging_up_an_answered_call_is_over_when_the_modem_says_so(self):
        self.line(stuck=999)
        self.answered("911")
        self.voice.control("hangup")
        self.unsure(8)
        self.assertNotIn(CallPhase.ENDED, self.phases)
        phone.stuck = 0
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))
        self.quiet(2)
        self.assertEqual(self.phases.count(CallPhase.ENDED), 1)

    def test_a_call_nobody_can_read_or_end(self):
        self.line(state=7, registration=3, outcomes=["ring"])
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: "Ringing…" in self.statuses, 5))
        phone.unreadable = True
        self.unsure()
        self.quiet(4)
        phone.unreadable = False
        phone._later(0, phone._call_state, list(phone.calls)[-1], 4)
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ACTIVE, 5))
        self.assertEqual((len(phone.dialled), self.voice.unsure), (1, False))

    def test_modemmanager_started_anew_knows_nothing_of_the_call(self):
        self.line(state=7, registration=3, outcomes=["ring"])
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: "Ringing…" in self.statuses, 5))
        with mock.patch.object(phone_emergency, "_owner", return_value=":1.999"):
            phone.forget()
            self.unsure()
            self.quiet(4)
            self.voice.control("hangup")
            self.quiet(8)
            self.assertNotIn(CallPhase.ENDED, self.phases)

    def test_a_call_the_modem_no_longer_lists_is_over(self):
        self.line(state=7, registration=3, outcomes=["ring"])
        self.voice.dial("911")
        self.assertTrue(self.until(lambda: "Ringing…" in self.statuses, 5))
        self.voice.control("hangup")
        phone.forget()
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.ENDED, 5))

    # -- the call key before Phone is ready ----------------------------------------------------
    def test_the_call_key_before_the_line_was_read(self):
        for presses in (1, 3):
            with self.subTest(presses=presses):
                self.voice.close()
                self.setUp()
                phone.outcomes = ["ring"]
                for _ in range(presses):
                    self.voice.dial("911")
                self.assertEqual(self.phases[0], CallPhase.PREPARING)
                self.voice.start(None)
                self.assertTrue(self.until(lambda: phone.dialled, 8))
                self.quiet(2)
                self.assertEqual(len(phone.dialled), 1)

    def test_hanging_up_or_leaving_before_the_line_was_read(self):
        self.enterContext(mock.patch.object(phone_emergency, "_airplane_off", lambda: time.sleep(1)))
        for leave in (lambda: self.voice.control("hangup"), lambda: self.voice.close()):
            with self.subTest():
                self.voice.close()
                self.setUp()
                self.voice.dial("911")
                leave()
                self.voice.start(None)
                self.quiet(4)
                self.assertEqual(phone.dialled, [])

    def test_starting_phone_dials_nothing(self):
        self.line(ims={"registered": True})
        phone.ims_calls["ims-call-9"] = "active"
        self.voice.start(None)
        self.voice._watch_native()
        self.quiet(3)
        self.assertEqual(phone.dialled, [])

    def test_these_tests_refuse_a_real_modem(self):
        with self.assertRaises(SystemExit):
            refuse_real_modem(devices=("/dev/null",))
        with self.assertRaises(SystemExit):
            refuse_real_modem(devices=(), system_bus=os.environ["DBUS_SESSION_BUS_ADDRESS"])

    # -- ordinary calls stay as they were ------------------------------------------------------
    def test_ordinary_call_on_a_refused_line(self):
        self.line(state=7, registration=3)
        self.voice.dial("+1 212 555 0100")
        self.assertTrue(self.until(lambda: self.voice.session.phase is CallPhase.FAILED, 5))
        self.assertEqual((phone.dialled, phone.log), ([], []))


if __name__ == "__main__":
    unittest.main()
