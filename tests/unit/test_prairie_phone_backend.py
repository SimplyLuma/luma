#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src/prairie-core"))

from prairie_apps.phone_backend import (  # noqa: E402
    CallPhase,
    CallRecord,
    CallSession,
    CallStore,
    FavouriteStore,
    ImsVoiceTransport,
    IncomingCallMonitor,
    ModemCallMonitor,
    ModemVoiceTransport,
    audio_input_muted,
    audio_output_route,
    classify_call_outcome,
    format_call_duration,
    format_phone_number,
    group_recent_calls,
    inspect_phone_capability,
    set_audio_input_muted,
    set_audio_output_route,
)


class PhoneCapabilityTests(unittest.TestCase):
    def test_connected_timer_starts_only_on_native_active_state(self):
        session = CallSession.preparing("913-555-0100", now=100).with_call_id("call-1")
        self.assertEqual(session.phase, CallPhase.DIALLING)
        self.assertEqual(session.elapsed(now=120), 0)
        session = session.native_state("ringing", now=121)
        self.assertEqual(session.phase, CallPhase.RINGING_OUTGOING)
        self.assertEqual(session.elapsed(now=140), 0)
        session = session.native_state("active", "accepted", now=150)
        self.assertEqual(session.phase, CallPhase.ACTIVE)
        self.assertEqual(session.elapsed(now=172), 22)

    def test_repeated_end_is_idempotent(self):
        session = CallSession.preparing("9135550100", now=100).with_call_id("call-1")
        ending = session.ending()
        self.assertIs(ending.ending(), ending)
        self.assertTrue(ending.input_locked)

    def test_local_outgoing_hangup_is_not_a_network_failure(self):
        self.assertEqual(
            classify_call_outcome(
                direction="outgoing",
                connected_at=0,
                reason="local-hangup",
            ),
            "cancelled",
        )
        self.assertEqual(
            classify_call_outcome(
                direction="outgoing",
                connected_at=150,
                reason="local-hangup",
            ),
            "completed",
        )

    def test_real_outgoing_network_failure_remains_failed(self):
        self.assertEqual(
            classify_call_outcome(
                direction="outgoing",
                connected_at=0,
                reason="error",
            ),
            "failed",
        )

    def test_recents_group_only_nearby_missed_calls_from_same_number(self):
        records = (
            CallRecord("a", "+19135550100", "incoming", 5000, 0, "missed"),
            CallRecord("b", "+19135550100", "incoming", 4900, 0, "missed"),
            CallRecord("c", "+19135550101", "incoming", 4800, 0, "missed"),
            CallRecord("d", "+19135550100", "outgoing", 4700, 30, "completed"),
        )
        groups = group_recent_calls(records)
        self.assertEqual(tuple(group.count for group in groups), (2, 1, 1))
        self.assertEqual(groups[0].outcome, "missed")
        self.assertEqual(groups[-1].duration, 30)

    def test_display_formatting_is_conservative(self):
        self.assertEqual(format_phone_number("9135550100"), "(913) 555-0100")
        self.assertEqual(format_phone_number("+19135550100"), "+1 913 555 0100")
        self.assertEqual(format_phone_number("*123#"), "*123#")
        self.assertEqual(format_call_duration(3723), "1:02:03")

    def test_call_logged_at_start_is_settled_by_finish(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = CallStore(Path(temporary) / "calls.db")
            store.add("+19135550100", direction="incoming", started=100,
                      outcome="missed", uid="mm-call-1@100")
            self.assertTrue(store.finish("mm-call-1@100", duration=54, outcome="completed"))
            self.assertFalse(store.finish("mm-call-1@200", duration=1, outcome="completed"))
            (record,) = store.list()
            self.assertEqual((record.duration, record.outcome), (54, "completed"))
            store.add("+19135550100", direction="incoming", started=200,
                      outcome="missed", uid="mm-call-1@200")
            self.assertEqual(len(store.list()), 2)

    def test_call_history_is_idempotent_by_native_call_id(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = CallStore(Path(temporary) / "calls.db")
            first = store.add(
                "+19135550100",
                direction="outgoing",
                started=100,
                duration=20,
                outcome="completed",
                uid="native-call-1",
            )
            second = store.add(
                "+19135550100",
                direction="outgoing",
                started=100,
                duration=20,
                outcome="completed",
                uid="native-call-1",
            )
            self.assertEqual(first.uid, second.uid)
            self.assertEqual(len(store.list()), 1)
            store.close()

    def test_pipewire_mute_state_is_read_and_written_authoritatively(self):
        calls = []
        self.assertTrue(audio_input_muted(lambda arguments: "Volume: 0.50 [MUTED]"))
        self.assertFalse(audio_input_muted(lambda arguments: "Volume: 0.50"))
        set_audio_input_muted(True, lambda arguments: calls.append(arguments) or "")
        set_audio_input_muted(False, lambda arguments: calls.append(arguments) or "")
        self.assertEqual(
            calls,
            [
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1"],
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "0"],
            ],
        )

    def test_native_audio_output_route_is_read_and_written(self):
        calls = []
        self.assertEqual(
            audio_output_route(lambda arguments: 's "speaker"\n'), "speaker"
        )
        self.assertEqual(
            audio_output_route(lambda arguments: 's "earpiece"\n'), "earpiece"
        )
        self.assertEqual(
            audio_output_route(lambda arguments: 's "unexpected"\n'), "unknown"
        )
        set_audio_output_route(
            "speaker", lambda arguments: calls.append(arguments) or ""
        )
        self.assertEqual(calls[-1][-3:], ["SetRoute", "s", "speaker"])
        with self.assertRaises(ValueError):
            set_audio_output_route("arbitrary", lambda _arguments: "")

    def test_favourite_order_persists_without_duplicates(self):
        with tempfile.TemporaryDirectory() as root:
            store = FavouriteStore(Path(root) / "favourites.json")
            store.set(("one", "two", "one"))
            self.assertEqual(store.list(), ("one", "two"))
            self.assertFalse(store.toggle("one"))
            self.assertEqual(store.list(), ("two",))

    def test_ims_transport_normalizes_and_uses_dbus_methods(self):
        class FakeIms(ImsVoiceTransport):
            def __init__(self):
                self.calls = []
            def _call(self, method, signature, values):
                self.calls.append((method, signature, values))
                return ("call-7",) if method == "Dial" else ()

        transport = FakeIms()
        call_id = transport.dial("+1 312 555 0102")
        transport.hangup(call_id)
        transport.accept(call_id)
        transport.send_dtmf(call_id, "12#")
        self.assertEqual(call_id, "call-7")
        self.assertEqual(
            transport.calls,
            [
                ("Dial", "(s)", ("+13125550102",)),
                ("HangUp", "(s)", ("call-7",)),
                ("Accept", "(s)", ("call-7",)),
                ("SendDtmf", "(ss)", ("call-7", "12#")),
            ],
        )

    def test_monitor_reports_all_calls_but_presents_only_incoming(self):
        added = []
        incoming = []
        monitor = IncomingCallMonitor(
            on_added=lambda *values: added.append(values),
            on_incoming=lambda *values: incoming.append(values),
        )

        class Parameters:
            def __init__(self, direction):
                self.direction = direction

            def unpack(self):
                return "call-" + self.direction, {"direction": self.direction, "number": "+15550101010"}

        monitor._handle_added(None, None, None, None, None, Parameters("outgoing"))
        monitor._handle_added(None, None, None, None, None, Parameters("incoming"))
        self.assertEqual(len(added), 2)
        self.assertEqual(incoming, [("call-incoming", "+15550101010")])
        # The owner monitor deduplicates repeated signals for one call;
        # two independent calls above must therefore have distinct IDs.
        monitor._handle_added(None, None, None, None, None, Parameters("incoming"))
        self.assertEqual(len(added), 2)
        self.assertEqual(incoming, [("call-incoming", "+15550101010")])

    @staticmethod
    def _modem_monitor(state, direction, events):
        """A ModemCallMonitor over a fake bus holding one call with these properties."""
        properties = {"State": state, "Direction": direction, "Number": "+15550101010"}

        class Reply:
            def unpack(self):
                return (properties,)

        class Bus:
            def call_sync(self, *_arguments):
                return Reply()

        return ModemCallMonitor(
            on_added=lambda *values: events.append(("added",) + values),
            on_incoming=lambda *values: events.append(("incoming",) + values),
            on_state=lambda *values: events.append(("state",) + values),
            on_ended=lambda *values: events.append(("ended",) + values),
            connection=Bus(),
        )

    @staticmethod
    def _signal(*values):
        class Parameters:
            def unpack(self):
                return values

        return Parameters()

    MODEM_CALL = "/org/freedesktop/ModemManager1/Call/4"

    def test_modem_monitor_presents_a_ringing_incoming_call(self):
        events = []
        monitor = self._modem_monitor(state=3, direction=1, events=events)

        monitor._handle_added(None, None, None, None, None, self._signal(self.MODEM_CALL))

        self.assertIn(("incoming", self.MODEM_CALL, "+15550101010"), events)

    def test_modem_monitor_does_not_present_an_outgoing_call(self):
        events = []
        monitor = self._modem_monitor(state=1, direction=2, events=events)

        monitor._handle_added(None, None, None, None, None, self._signal(self.MODEM_CALL))

        self.assertEqual(events, [("added", self.MODEM_CALL, "outgoing", "+15550101010")])

    def test_modem_monitor_ends_a_call_the_remote_side_hangs_up_once(self):
        events = []
        monitor = self._modem_monitor(state=3, direction=1, events=events)
        monitor._handle_added(None, None, None, None, None, self._signal(self.MODEM_CALL))
        events.clear()
        terminated, remote_hangup = 7, 4

        monitor._handle_state(None, None, self.MODEM_CALL, None, None, self._signal(3, terminated, remote_hangup))
        monitor._handle_deleted(None, None, None, None, None, self._signal(self.MODEM_CALL))

        self.assertEqual(events, [("state", self.MODEM_CALL, "terminated", "remote-hangup"),
                                  ("ended", self.MODEM_CALL)])

    def test_private_call_history(self):
        with tempfile.TemporaryDirectory() as root:
            store=CallStore(Path(root)/"calls.db"); record=store.add("+1 312 555 0102",direction="outgoing",started=10,duration=22)
            self.assertEqual(store.list()[0],record); self.assertEqual(store.list()[0].address,"+13125550102"); store.close()

    MODEM = "/org/freedesktop/ModemManager1/Modem/0"
    MM = "org.freedesktop.ModemManager1.Modem"

    def _modem(self, state=8, failed=0, registration=1):
        """GetManagedObjects for one modem, as ModemManager reports it."""
        return {self.MODEM: {self.MM: {"State": state, "StateFailedReason": failed},
                             self.MM + ".Modem3gpp": {"RegistrationState": registration},
                             self.MM + ".Voice": {}}}

    @mock.patch("prairie_apps.phone_backend.inspect_phone_capability")
    def test_voice_adapter_creates_and_starts_call_over_dbus(self, inspect: mock.Mock):
        from prairie_apps.phone_backend import PhoneCapability
        inspect.return_value = PhoneCapability(True, "Ready", 1, True)
        calls = []
        def bus(path, interface, method, parameters=None, reply="()"):
            calls.append((path, interface.rsplit(".", 1)[1], method,
                          parameters.unpack() if parameters is not None else None))
            return ("/org/freedesktop/ModemManager1/Call/4",) if method == "CreateCall" else ()

        with mock.patch("prairie_apps.phone_backend._modem_objects", return_value=self._modem()):
            path = ModemVoiceTransport(bus).dial("+1 312 555 0102")

        self.assertEqual(path, "/org/freedesktop/ModemManager1/Call/4")
        self.assertEqual(calls, [
            (self.MODEM, "Voice", "CreateCall", ({"number": "+13125550102"},)),
            ("/org/freedesktop/ModemManager1/Call/4", "Call", "Start", None)])

    def test_declining_a_modemmanager_call_hangs_it_up(self):
        calls = []
        def bus(path, interface, method, parameters=None, reply="()"):
            calls.append((path, method))
            return ()

        ModemVoiceTransport(bus).decline("/org/freedesktop/ModemManager1/Call/9")

        self.assertEqual(calls, [("/org/freedesktop/ModemManager1/Call/9", "Hangup")])

    @mock.patch("prairie_apps.phone_backend._modem_objects", return_value={})
    def test_no_modemmanager_is_unavailable(self, _objects: mock.Mock) -> None:
        result = inspect_phone_capability()
        self.assertFalse(result.available)
        self.assertTrue(result.no_modem)
        self.assertNotIn("ModemManager", result.reason)
        self.assertIn("Connect", result.reason)

    def test_a_data_only_modem_is_not_a_phone(self):
        objects = self._modem()
        del objects[self.MODEM][self.MM + ".Voice"]
        with mock.patch("prairie_apps.phone_backend._modem_objects", return_value=objects):
            result = inspect_phone_capability()
        self.assertFalse(result.available)
        self.assertTrue(result.no_modem)

    def test_sim_missing_disables_call(self) -> None:
        with mock.patch("prairie_apps.phone_backend._modem_objects",
                        return_value=self._modem(state=-1, failed=2, registration=0)):
            result = inspect_phone_capability()
        self.assertFalse(result.available)
        self.assertIn("SIM", result.reason)

    @mock.patch("prairie_apps.phone_backend.shutil.which", return_value=None)
    def test_unregistered_modem_is_not_ready(self, _which: mock.Mock) -> None:
        with mock.patch("prairie_apps.phone_backend._modem_objects",
                        return_value=self._modem(state=7, registration=2)):
            result = inspect_phone_capability()
        self.assertFalse(result.available)
        self.assertIn("not ready", result.reason)

    @mock.patch("prairie_apps.phone_backend.shutil.which", return_value="/usr/bin/wpctl")
    @mock.patch("prairie_apps.phone_backend._run")
    def test_audio_route_is_required(self, run: mock.Mock, _which: mock.Mock) -> None:
        run.return_value = "Audio\nSinks:\n │  \nSources:\n │  \n"
        with mock.patch("prairie_apps.phone_backend._modem_objects", return_value=self._modem()):
            result = inspect_phone_capability()
        self.assertFalse(result.available)
        self.assertIn("audio", result.reason)

    @mock.patch("prairie_apps.phone_backend.shutil.which", return_value="/usr/bin/wpctl")
    @mock.patch("prairie_apps.phone_backend._run")
    def test_bidirectional_audio_completes_gate(self, run: mock.Mock, _which: mock.Mock) -> None:
        run.return_value = "Audio\nSinks:\n │  * 42. Speaker\nSources:\n │  * 43. Microphone\nFilters:"
        with mock.patch("prairie_apps.phone_backend._modem_objects", return_value=self._modem(state=11)):
            result = inspect_phone_capability()
        self.assertTrue(result.available)
        self.assertTrue(result.has_audio_route)

    @mock.patch("prairie_apps.phone_backend.shutil.which", return_value=None)
    def test_registered_modem_is_ready_in_the_sandbox_without_wpctl(self, _which: mock.Mock) -> None:
        with mock.patch("prairie_apps.phone_backend._modem_objects", return_value=self._modem()):
            result = inspect_phone_capability()
        self.assertTrue(result.available)


def _load_phone_daemon():
    """The call surface daemon with its GTK/LumaUI imports stubbed out."""
    import importlib.machinery
    import importlib.util
    import types
    stubs = {name: types.ModuleType(name) for name in ("luma_appkit", "prairie_ui", "prairie_apps.phone",
                                                         "prairie_apps.phone_system", "prairie_apps.eds_backend")}
    for module in stubs.values():
        module.__getattr__ = lambda name: mock.MagicMock()
    path = REPO_ROOT / "src/prairie-core/bin/prairie-phone-daemon"
    loader = importlib.machinery.SourceFileLoader("prairie_phone_daemon_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        loader.exec_module(module)
    return module


class PhoneDaemonCallLogTests(unittest.TestCase):
    def test_declined_call_settles_the_row_logged_when_it_began(self):
        daemon = _load_phone_daemon()
        call = "/org/freedesktop/ModemManager1/Call/7"
        with tempfile.TemporaryDirectory() as root:
            store = CallStore(Path(root) / "calls.db")
            store.add("+15550100", direction="incoming", started=100, outcome="missed", uid=f"{call}@100")
            surface = mock.MagicMock(_store=store, _call_id=call, _number="+15550100", _started_at=100,
                                     _connected_at=0, _window=None, _indicator_call_id="",
                                     _calls={call: {"uid": f"{call}@100"}})

            daemon.PhoneDaemon._teardown(surface, "rejected")

            self.assertEqual([(r.uid, r.outcome) for r in store.list()], [(f"{call}@100", "rejected")])
            store.close()

class CallAudiodTests(unittest.TestCase):
    """Mute and speaker go to callaudiod when it is on the session bus (the Flatpak has no wpctl or busctl)."""

    def _callaudio(self, replies):
        calls = []

        def fake(method, parameters=None, reply="(b)"):
            calls.append((method, parameters.unpack() if hasattr(parameters, "unpack") else parameters))
            return replies.get((method, calls[-1][1]))

        return calls, mock.patch("prairie_apps.phone_backend._callaudio", fake)

    def test_mic_state_off_means_muted(self):
        for state, muted in ((0, True), (1, False)):
            with self.subTest(state=state):
                _, patch = self._callaudio({("Get", "MicState"): (state,)})
                with patch, mock.patch("prairie_apps.phone_backend._run_checked", side_effect=AssertionError("wpctl used")):
                    self.assertEqual(audio_input_muted(), muted)

    def test_mute_and_speaker_are_sent_to_callaudiod_not_a_shell(self):
        calls, patch = self._callaudio({("MuteMic", (True,)): (True,), ("EnableSpeaker", (False,)): (True,)})
        with patch, mock.patch("prairie_apps.phone_backend._run_checked", side_effect=AssertionError("shell used")):
            set_audio_input_muted(True)
            set_audio_output_route("earpiece")
        self.assertEqual(calls, [("MuteMic", (True,)), ("EnableSpeaker", (False,))])

    def test_speaker_state_is_read_from_callaudiod(self):
        for state, route in ((1, "speaker"), (0, "earpiece")):
            with self.subTest(state=state):
                _, patch = self._callaudio({("Get", "SpeakerState"): (state,)})
                with patch:
                    self.assertEqual(audio_output_route(), route)

    def test_without_callaudiod_the_old_wpctl_and_busctl_path_runs(self):
        _, patch = self._callaudio({})
        ran = []
        with patch, mock.patch("prairie_apps.phone_backend._run_checked", side_effect=lambda a: ran.append(a) or "Volume: 1.0 [MUTED]"):
            self.assertTrue(audio_input_muted())
            set_audio_output_route("speaker")
        self.assertEqual([a[0] for a in ran], ["wpctl", "busctl"])


if __name__ == "__main__":
    unittest.main()
