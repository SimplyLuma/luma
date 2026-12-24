# SPDX-License-Identifier: Apache-2.0
"""The policy alone, then the service and Phone's emergency call against a simulated
ModemManager on a private bus. No modem and no network is touched.

Run: dbus-run-session -- python3 -m unittest discover -s src/luma-modem-rest/tests
"""
import os
import sys
import threading
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "luma-modem-rest"), str(ROOT / "prairie-core")]
from luma_modem_rest import MM, MM_ROOT, NM, NM_ROOT, PAUSES, TRY, Modem, Policy  # noqa: E402

DENIED, HOME, SEARCHING = Modem(3), Modem(1), Modem(2)


class PolicyTests(unittest.TestCase):
    def rest(self, policy, now):
        self.assertEqual(policy.tick(DENIED, now), "rest")
        return now

    def test_pauses_grow_and_stay_at_the_last(self):
        policy, now, seen = Policy(0), TRY, []
        for _ in range(6):
            self.rest(policy, now)
            seen.append(policy.due - now)
            self.assertEqual(policy.tick(DENIED, policy.due - 1), "")
            self.assertEqual(policy.tick(DENIED, policy.due), "wake")
            now = policy.due + TRY
        self.assertEqual(seen, [*PAUSES, PAUSES[-1], PAUSES[-1]])

    def test_a_search_without_refusal_never_rests(self):
        policy = Policy(0)
        self.assertEqual([policy.tick(SEARCHING, t) for t in range(0, 9000, 15)], [""] * 600)

    def test_a_refusal_counts_while_the_modem_searches_on(self):
        policy = Policy(0)
        self.assertEqual(policy.tick(DENIED, 10), "")
        self.assertEqual(policy.tick(SEARCHING, TRY), "rest")

    def test_registered_starts_over(self):
        policy = Policy(0)
        self.rest(policy, TRY)
        policy.tick(DENIED, policy.due)
        policy.tick(HOME, 200)
        policy.tick(HOME, 300)
        self.assertEqual(policy.step, 0)

    def test_sim_toggle_dialer_and_call_try_at_once(self):
        for event in (lambda p: p.tick(Modem(3, sim="2"), TRY + 1),
                      lambda p: p.set_mobile(False, TRY + 1) or p.set_mobile(True, TRY + 2),
                      lambda p: p.wake("dialer", TRY + 1), lambda p: p.wake("call", TRY + 1)):
            policy = Policy(0)
            self.rest(policy, TRY)
            self.assertEqual(event(policy), "wake")
            self.assertEqual(policy.step, 0)

    def test_no_rest_during_a_call_or_right_after_an_emergency(self):
        policy = Policy(0)
        self.assertEqual(policy.tick(Modem(3, calls=True), TRY + 5), "")
        self.assertEqual(policy.wake("emergency", 1000), "wake")
        self.assertEqual(policy.tick(DENIED, 1000 + 899), "")
        self.assertEqual(policy.tick(DENIED, 1000 + 901), "rest")

    def test_emergency_wakes_even_with_mobile_off(self):
        policy = Policy(0)
        self.rest(policy, TRY)
        policy.set_mobile(False, TRY + 1)
        self.assertEqual(policy.wake("dialer", TRY + 2), "")
        self.assertEqual(policy.wake("emergency", TRY + 3), "wake")


XML = f"""<node><interface name="{MM}.Modem"><method name="Enable"><arg type="b" direction="in"/></method>
<method name="SetPowerState"><arg type="u" direction="in"/></method></interface>
<interface name="{MM}.Modem.Voice"><method name="CreateCall"><arg type="a{{sv}}" direction="in"/>
<arg type="o" direction="out"/></method></interface>
<interface name="{MM}.Call"><method name="Start"/></interface>
<interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects">
<arg type="a{{oa{{sa{{sv}}}}}}" direction="out"/></method></interface></node>"""
MODEM, CALL = MM_ROOT + "/Modem/0", MM_ROOT + "/Call/1"


class FakeModemManager:
    """Refuses what the real one refuses: low power while enabled, a call without the radio."""

    def __init__(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.power, self.enabled, self.registration, self.log = 3, True, 3, []
        ready = threading.Event()
        self.context = GLib.MainContext()
        self.loop = GLib.MainLoop(self.context)

        def run():
            self.context.push_thread_default()
            self.bus = Gio.DBusConnection.new_for_address_sync(
                os.environ["DBUS_SYSTEM_BUS_ADDRESS"], Gio.DBusConnectionFlags(1 | 8), None, None)
            info = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(XML).interfaces}
            for path, name in ((MODEM, MM + ".Modem"), (MODEM, MM + ".Modem.Voice"), (CALL, MM + ".Call"),
                               (MM_ROOT, "org.freedesktop.DBus.ObjectManager")):
                self.bus.register_object(path, info[name], self.method, None, None)
            self.bus.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "RequestName",
                               GLib.Variant("(su)", (MM, 0)), None, 0, -1, None)
            ready.set()
            self.loop.run()
        threading.Thread(target=run, daemon=True).start()
        ready.wait(5)

    def method(self, _bus, _sender, path, _interface, name, parameters, invocation):
        v, value = self.GLib.Variant, (parameters.unpack() or (None,))[0]
        reply, error = None, None
        if name == "GetManagedObjects":
            state = 7 if self.enabled else 3
            invocation.return_value(v("(a{oa{sa{sv}}})", ({MODEM: {
                MM + ".Modem": {"State": v("i", state), "PowerState": v("u", self.power)},
                MM + ".Modem.Modem3gpp": {"RegistrationState": v("u", self.registration)},
                MM + ".Modem.Voice": {"Calls": v("ao", [])}}},)))
            return
        self.log.append((name, "" if name == "CreateCall" else value))
        if name == "Enable":
            self.enabled = value
        elif name == "SetPowerState":
            if value == 2 and self.enabled:
                error = "not in disabled state"
            else:
                self.power = value
        elif self.power != 3 or not self.enabled:
            error = "the radio is off"
        elif name == "CreateCall":
            reply = v("(o)", (CALL,))
        if error:
            invocation.return_dbus_error(MM + ".Error.Core.WrongState", error)
        else:
            invocation.return_value(reply)


@unittest.skipUnless(os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "needs dbus-run-session")
class BusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        try:
            from gi.repository import Gio, GLib
        except ImportError as error:
            raise unittest.SkipTest(str(error))
        cls.Gio, cls.GLib = Gio, GLib
        cls.mm = FakeModemManager()

    def setUp(self):
        self.mm.power, self.mm.enabled, self.mm.registration = 3, True, 3
        self.mm.log.clear()

    def service(self):
        import luma_modem_rest
        service = luma_modem_rest.Service(self.GLib.MainLoop())
        self.addCleanup(service.bus.unregister_object, service.object)
        return service

    def test_rest_then_emergency_powers_up_first(self):
        service = self.service()
        service.policies[MODEM].woken -= TRY
        service.tick()
        self.assertEqual((self.mm.power, self.mm.enabled), (2, False))
        self.assertEqual(self.mm.log, [("Enable", False), ("SetPowerState", 2)])
        self.mm.log.clear()
        self.assertTrue(service.wake("emergency"))
        self.assertEqual(self.mm.log, [("SetPowerState", 3), ("Enable", True)])
        service.tick()
        self.assertEqual(self.mm.power, 3)

    def test_stopping_the_service_leaves_no_modem_resting(self):
        service = self.service()
        service.policies[MODEM].woken -= TRY
        service.tick()
        service.stop()
        self.assertEqual((self.mm.power, self.mm.enabled), (3, True))

    def test_phone_places_an_emergency_call_on_a_rested_refused_line_without_the_service(self):
        from prairie_apps import phone_backend
        self.mm.power, self.mm.enabled = 2, False
        with unittest.mock.patch.object(phone_backend, "preferred_voice_transport",
                                        side_effect=RuntimeError("no IMS")):
            _transport, call = phone_backend.dial_emergency("112")
        self.assertEqual(call, CALL)
        self.assertEqual([name for name, _ in self.mm.log[:2]], ["SetPowerState", "Enable"])
        self.assertEqual([name for name, _ in self.mm.log[-2:]], ["CreateCall", "Start"])

    def test_phone_retries_until_the_radio_is_up(self):
        from prairie_apps import phone_backend
        self.mm.power, self.mm.enabled = 2, False
        waits = []

        def bus(path, interface, method, parameters=None, reply="()"):
            if method in ("SetPowerState", "Enable") and len(waits) < 5:
                raise self.GLib.Error("busy")
            return phone_backend._mm_call(path, interface, method, parameters, reply)
        call = phone_backend.ModemVoiceTransport(bus)._dial_emergency("911", pause=waits.append)
        self.assertEqual((call, len(waits)), (CALL, 5))


if __name__ == "__main__":
    unittest.main()
