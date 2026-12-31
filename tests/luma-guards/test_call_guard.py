#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""luma-call-guard against made-up services on a private bus: an emergency call runs while each trigger fires.

No real modem is ever near this: it starts its own dbus-daemon, and it refuses to run when that isn't the bus it talks
to. No number is dialled; "112" is only a property of an object nobody can call with."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve()
ROOT = HERE.parents[2]
GUARD = os.environ.get("LUMA_CALL_GUARD", str(ROOT / "src/luma-guards/target/release/luma-guards"))
MM, IMS, LOGIN = "org.freedesktop.ModemManager1", "net.catcrafts.IMS1", "org.freedesktop.login1"
UPOWER = "org.freedesktop.UPower"
SELF = "org.projectluma.CallGuard1"


def fake(role: str, plan: str) -> None:
    """One made-up service. What it answers is in the file `plan`, read again for every question."""
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    held = []

    def state():
        return json.loads(pathlib.Path(plan).read_text())

    def objects():
        now, out = state(), {}
        if "modem" in now and now["modem"] is None:     # started anew, the modem isn't there yet
            return GLib.Variant("(a{oa{sa{sv}}})", (out,))
        out["/org/freedesktop/ModemManager1/Modem/0"] = {
            MM + ".Modem": {"State": GLib.Variant("i", now.get("modem", 8))},
            MM + ".Modem.Voice": {"EmergencyOnly": GLib.Variant("b", now.get("only_emergency", False))},
            MM + ".Modem.Modem3gpp": {"RegistrationState": GLib.Variant("u", now.get("registration", 1))}}
        for n, (value, direction, number) in enumerate(now.get("calls", [])):
            out[f"/org/freedesktop/ModemManager1/Call/{n}"] = {MM + ".Call": {
                "State": GLib.Variant("i", value), "Direction": GLib.Variant("i", direction), "Number": GLib.Variant("s", number)}}
        return GLib.Variant("(a{oa{sa{sv}}})", (out,))

    def method(_bus, _sender, _path, _interface, name, parameters, invocation):
        if state().get("mute") == role:
            return                                      # takes the question and never answers
        if name == "GetManagedObjects":
            invocation.return_value(objects())
        elif name == "GetCalls":
            invocation.return_value(GLib.Variant("(aa{sv})", ([
                {k: GLib.Variant("s", v) for k, v in call.items()} for call in state().get("ims", [])],)))
        elif name == "Inhibit":
            read, write = os.pipe()
            fds = Gio.UnixFDList.new()
            index = fds.append(write)
            os.close(write)
            pid = bus.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                                GLib.Variant("(s)", (_sender,)), None, 0, -1, None).unpack()[0]
            row = (*parameters.unpack(), 0, pid)
            held.append(row)
            log("lock " + " ".join(parameters.unpack()))

            def gone():
                held.remove(row)
                os.close(read)
                return log("unlock")
            # logind, too, takes note of a closed lock only later.
            GLib.io_add_watch(read, GLib.IO_HUP, lambda *_: GLib.timeout_add(300, gone) and False)
            invocation.return_value_with_unix_fd_list(GLib.Variant("(h)", (index,)), fds)
        elif name == "ListInhibitors":
            invocation.return_value(GLib.Variant("(a(ssssuu))", (held,)))
        elif name == "PowerOff":
            if held:
                log("refused")
                return invocation.return_dbus_error("org.freedesktop.login1.BlockedByInhibitorLock", "a lock")
            log("power off")
            invocation.return_value(None)
        elif name == "Get":
            invocation.return_value(GLib.Variant("(v)", (GLib.Variant("u", state().get("battery", 1)),)))

    def log(line):
        with open(plan + ".log", "a") as out:
            out.write(line + "\n")
        return False

    name, path, xml = {
        "mm": (MM, "/org/freedesktop/ModemManager1", '<interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method></interface>'),
        "ims": (IMS, "/net/catcrafts/IMS1", '<interface name="net.catcrafts.IMS1"><method name="GetCalls"><arg type="aa{sv}" direction="out"/></method></interface>'),
        "login": (LOGIN, "/org/freedesktop/login1", '<interface name="org.freedesktop.login1.Manager"><method name="Inhibit"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="h" direction="out"/></method><method name="ListInhibitors"><arg type="a(ssssuu)" direction="out"/></method><method name="PowerOff"><arg type="b" direction="in"/></method></interface>'),
        "upower": (UPOWER, "/org/freedesktop/UPower/devices/DisplayDevice", '<interface name="org.freedesktop.DBus.Properties"><method name="Get"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method></interface>'),
    }[role]
    bus.register_object(path, Gio.DBusNodeInfo.new_for_xml(f"<node>{xml}</node>").interfaces[0], method, None, None)
    Gio.bus_own_name_on_connection(bus, name, 0, None, None)
    # The guard hears of a change by a signal, as from the real ones.
    seen = [None]

    def tick():
        text = pathlib.Path(plan).read_text()
        if text != seen[0]:
            seen[0] = text
            interface = {"mm": MM + ".Call", "ims": IMS}.get(role)
            if interface:
                bus.emit_signal(None, path, interface, "Changed", None)
        return True
    GLib.timeout_add(50, tick)
    GLib.MainLoop().run()


CONF = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>system</type><listen>unix:path={0}/bus</listen><auth>EXTERNAL</auth>
<policy context="default"><allow user="*"/><allow own="*"/><allow send_type="method_call"/><allow send_type="signal"/>
<allow send_requested_reply="true"/><allow receive_type="method_call"/><allow receive_type="signal"/><allow eavesdrop="false"/></policy></busconfig>"""

DIALING, RINGING_IN, ACTIVE, TERMINATED, CREATED = 1, 3, 4, 7, 0
IN, OUT = 1, 2
EMERGENCY = [ACTIVE, OUT, "112"]


class CallGuard(unittest.TestCase):
    roles = ("mm", "ims", "login", "upower")

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = pathlib.Path(self.dir.name)
        (d / "bus.conf").write_text(CONF.format(d))
        self.plan_file, self.children = d / "plan", {}
        self.plan(calls=[])
        self.env = {"PATH": os.environ["PATH"], "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={d}/bus",
                    "LUMA_CALL_GUARD_STATE": str(d / "state.json")}
        self.start("bus", ["dbus-daemon", "--nofork", f"--config-file={d}/bus.conf"])
        self.until(lambda: (d / "bus").exists())
        for role in self.roles:
            self.start(role, [sys.executable, str(HERE), "--fake", role, str(self.plan_file)])
        self.until(lambda: all(self.owned(n) for n in (MM, IMS, LOGIN, UPOWER)))

    def start(self, name, command):
        child = subprocess.Popen(command, env=self.env, stderr=subprocess.DEVNULL)
        self.children[name] = child
        self.addCleanup(lambda: (child.kill(), child.wait()))

    def stop(self, name):
        self.children[name].kill()
        self.children[name].wait()

    def owned(self, name):
        done = subprocess.run(["dbus-send", f"--bus={self.env['DBUS_SYSTEM_BUS_ADDRESS']}", "--print-reply=literal", "--dest=org.freedesktop.DBus",
                               "/", "org.freedesktop.DBus.NameHasOwner", f"string:{name}"], capture_output=True, text=True, env=self.env)
        return "true" in done.stdout

    def plan(self, **what):
        new = self.plan_file.with_suffix(".new")
        new.write_text(json.dumps(what))
        new.replace(self.plan_file)

    def log(self):
        try:
            return pathlib.Path(str(self.plan_file) + ".log").read_text().splitlines()
        except FileNotFoundError:
            return []

    def until(self, true, seconds=10):
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "didn't happen in time")
            time.sleep(0.05)

    def guard(self, *words, at=None, **more):
        env = dict(self.env, **({"LUMA_CALL_GUARD_NOW": str(at)} if at is not None else {}))
        # The program under its own name, wherever it was built.
        link = pathlib.Path(self.dir.name) / "luma-call-guard"
        if not link.exists():
            link.symlink_to(GUARD)
        return subprocess.run([str(link), *words], env=env, capture_output=True, text=True, timeout=60, **more)

    def busy(self, at):
        done = self.guard("busy", at=at)
        self.assertIn(done.returncode, (0, 1), done.stderr)
        return done.returncode == 0

    # -- the answer

    def test_every_kind_of_call(self):
        self.assertFalse(self.busy(10))
        for call in ([DIALING, OUT, "5550100"], [RINGING_IN, IN, "5550100"], [ACTIVE, OUT, "5550100"], [CREATED, OUT, "5550100"]):
            self.plan(calls=[[TERMINATED, OUT, "5550100"], call])
            self.assertTrue(self.busy(20), call)
        self.plan(calls=[[TERMINATED, OUT, "5550100"]])
        self.assertTrue(self.busy(21))                              # it may only have moved to another network
        self.assertFalse(self.busy(31))
        self.plan(ims=[{"uni": "a", "state": "dialing", "direction": "outgoing", "number": "5550100"}])
        self.assertTrue(self.busy(32))
        self.plan(ims=[{"uni": "a", "state": "terminated", "direction": "outgoing", "number": "5550100"}])
        self.assertTrue(self.busy(33))
        self.assertFalse(self.busy(43))

    def test_an_emergency_call_holds_for_15_minutes(self):
        self.plan(calls=[EMERGENCY])
        self.assertTrue(self.busy(100))
        self.plan(calls=[])
        self.assertTrue(self.busy(990))
        self.assertFalse(self.busy(1001))
        # any number, when the phone has no network of its own
        for state in ({"only_emergency": True}, {"registration": 0}, {"registration": 8}):
            self.plan(calls=[[ACTIVE, OUT, "5550100"]], **state)
            self.assertTrue(self.busy(2000))
            self.plan(calls=[])
            self.assertTrue(self.busy(2100), state)
            self.assertFalse(self.busy(3000), state)

    def test_no_answer_is_a_call_but_not_for_ever(self):
        self.assertFalse(self.busy(10))
        self.plan(mute="mm")
        self.assertTrue(self.busy(20))
        self.assertTrue(self.busy(130))
        self.assertFalse(self.busy(141))

    def test_a_modem_service_that_dies_under_a_call(self):
        self.plan(calls=[EMERGENCY])
        self.assertTrue(self.busy(100))
        self.stop("mm"), self.stop("ims")
        self.until(lambda: not self.owned(MM))
        self.assertTrue(self.busy(200))
        self.assertTrue(self.busy(1000))
        self.assertFalse(self.busy(1101))

    def test_modemmanager_starts_anew_while_the_ims_service_answers(self):
        self.plan(calls=[EMERGENCY])
        self.assertTrue(self.busy(100))
        pathlib.Path(self.env["LUMA_CALL_GUARD_STATE"]).write_text(json.dumps({"had": [True, False]}))  # an ordinary call
        self.stop("mm")
        self.until(lambda: not self.owned(MM))
        self.plan(calls=[])
        self.assertTrue(self.busy(101))
        self.plan(modem=None)
        self.start("mm", [sys.executable, str(HERE), "--fake", "mm", str(self.plan_file)])
        self.until(lambda: self.owned(MM))
        self.assertTrue(self.busy(110))
        self.plan(modem=3)                                          # there, its calls not read yet
        self.assertTrue(self.busy(115))
        self.plan(calls=[[ACTIVE, OUT, "5550100"]])
        self.assertTrue(self.busy(120))
        self.plan(calls=[])
        self.busy(121)
        self.assertFalse(self.busy(132))

    def test_a_forgotten_entry_is_no_call_for_ever(self):
        self.plan(calls=[[ACTIVE, OUT, "5550100"]])
        self.assertTrue(self.busy(100))
        self.assertTrue(self.busy(80000))
        self.busy(86500)
        self.assertFalse(self.busy(86511))

    def test_whoever_locks_the_file_does_not_stop_the_guard(self):
        import fcntl
        self.busy(10)
        with open(self.env["LUMA_CALL_GUARD_STATE"]) as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            self.plan(calls=[EMERGENCY])
            self.assertTrue(self.busy(20))

    def test_no_modem_no_wait(self):
        self.stop("mm"), self.stop("ims")
        self.until(lambda: not self.owned(MM))
        self.assertFalse(self.busy(10))

    def test_wait_ends_with_the_call(self):
        self.plan(calls=[[ACTIVE, OUT, "5550100"]])
        self.assertEqual(self.guard("wait", "1").returncode, 75)
        waiting = subprocess.Popen([self.guard("busy").args[0], "wait"], env=self.env, stderr=subprocess.DEVNULL)
        time.sleep(3)
        self.assertIsNone(waiting.poll())
        self.plan(calls=[])
        self.assertEqual(waiting.wait(timeout=25), 0)

    def test_nothing_personal_is_kept(self):
        self.plan(calls=[[ACTIVE, OUT, "112"], [ACTIVE, OUT, "5550100"]])
        self.busy(10)
        self.assertNotIn("5550100", pathlib.Path(self.env["LUMA_CALL_GUARD_STATE"]).read_text())

    # -- the triggers, each during an emergency call

    def watch(self):
        self.guard("busy")
        self.start("watch", [str(pathlib.Path(self.dir.name) / "luma-call-guard"), "watch"])
        self.until(lambda: self.owned(SELF))        # a busy builder can take seconds

    def ask(self, name, to=SELF, path="/org/projectluma/CallGuard1", interface=SELF, *arguments):
        done = subprocess.run(["dbus-send", f"--bus={self.env['DBUS_SYSTEM_BUS_ADDRESS']}", "--print-reply=literal", f"--dest={to}",
                               path, f"{interface}.{name}", *arguments], capture_output=True, text=True, env=self.env)
        return done.stdout.strip() if done.returncode == 0 else done.stderr.split(":")[0]

    def power_off(self):
        return self.ask("PowerOff", LOGIN, "/org/freedesktop/login1", LOGIN + ".Manager", "boolean:false")

    LOCKED = "lock shutdown:sleep Luma A call is running block"
    LOCKED_AFTER = "lock shutdown:sleep Luma A call just ended, they may call back block"

    def test_restart_power_off_and_sleep_are_locked(self):
        self.watch()
        self.assertEqual((self.log(), self.ask("Reason")), ([], ""))
        self.plan(calls=[[DIALING, OUT, "5550100"]])
        self.until(lambda: self.log() == [self.LOCKED])
        self.assertEqual(self.ask("Reason"), "call")
        self.assertNotEqual(self.power_off(), "")
        self.plan(calls=[])
        self.until(lambda: self.ask("Reason") == "")
        self.until(lambda: self.log()[-1] == "unlock", 20)
        self.assertEqual(self.log(), [self.LOCKED, "refused", "unlock"])
        self.assertEqual(self.guard("busy").returncode, 1)

    def test_after_an_emergency_call_the_phone_stays_on_and_awake(self):
        self.watch()
        self.plan(calls=[[DIALING, OUT, "112"]])
        self.until(lambda: self.log() == [self.LOCKED])
        self.plan(calls=[], battery=5)
        self.until(lambda: self.log()[-1] == "unlock", 20)          # the new lock is there before the old one goes
        self.assertEqual(self.log(), [self.LOCKED, self.LOCKED_AFTER, "unlock"])
        self.assertEqual(self.ask("Reason"), "callback")
        self.assertEqual(self.guard("busy").returncode, 0)

    def test_a_person_turns_off_all_the_same(self):
        self.watch()
        self.plan(calls=[EMERGENCY], battery=5)
        self.until(lambda: self.log() == [self.LOCKED])
        self.assertEqual(self.ask("LetGo"), "")
        self.assertEqual(self.power_off(), "")                      # at once, not when logind gets round to it
        self.assertEqual(self.log(), [self.LOCKED, "unlock", "power off"])
        self.plan(calls=[EMERGENCY, [RINGING_IN, IN, "5550100"]])
        time.sleep(1)
        self.assertEqual(self.ask("Reason"), "call")
        self.assertEqual(len(self.log()), 3)                        # let go for a minute, whatever happens meanwhile

    def test_a_voicemail_call_is_never_called_an_emergency_to_the_person(self):
        self.watch()
        self.plan(calls=[[ACTIVE, OUT, "123"]])
        self.until(lambda: self.log() == [self.LOCKED])
        self.plan(calls=[])
        self.until(lambda: self.log()[-1] == "unlock", 20)
        self.assertEqual(self.ask("Reason"), "callback")            # kept like one: it can't be told apart
        self.assertNotIn("emergency", " ".join(self.log()).lower())

    def test_letting_go_without_a_call_leaves_the_next_call_kept(self):
        self.watch()
        self.assertEqual(self.ask("LetGo"), "")                     # Sleep and Power Off always ask for it
        self.plan(calls=[[ACTIVE, IN, "5550100"]])
        self.until(lambda: self.log() == [self.LOCKED])

    def test_the_lock_outlives_the_modem_service(self):
        self.watch()
        self.plan(calls=[EMERGENCY])
        self.until(lambda: len(self.log()) == 1)
        self.stop("mm"), self.stop("ims")
        time.sleep(2)
        self.assertEqual(len(self.log()), 1)

    def test_an_empty_battery_turns_off_after_the_call(self):
        self.watch()
        self.plan(calls=[[ACTIVE, IN, "5550100"]], battery=5)
        self.until(lambda: len(self.log()) == 1)
        self.plan(calls=[], battery=5)
        self.until(lambda: self.log()[-1] == "power off", 20)

    def test_the_restart_after_a_failed_update(self):
        script = next((p for p in (ROOT / "src/luma-update/data/greenboot/red.d/60-luma-wait-for-call.sh",) if p.exists()), None)
        if script is None:
            self.skipTest("the updater's script isn't in this package")
        self.plan(calls=[[ACTIVE, IN, "5550100"]])
        self.guard("busy")
        env = dict(self.env, LUMA_CALL_GUARD=str(pathlib.Path(self.dir.name) / "luma-call-guard"))
        greenboot = subprocess.Popen(["bash", str(script)], env=env, stderr=subprocess.DEVNULL)
        time.sleep(3)
        self.assertIsNone(greenboot.poll())
        self.plan(calls=[])
        self.assertEqual(greenboot.wait(timeout=25), 0)

    def test_the_network_kinds_of_the_fairphone(self):
        source = ROOT / "src/luma-fp6-platform/root/usr/libexec/luma-fp6-cellular-link"
        if not source.exists():
            self.skipTest("the Fairphone's service isn't in this package")
        import importlib.machinery
        import types
        link = types.ModuleType("link")
        importlib.machinery.SourceFileLoader("link", str(source)).exec_module(link)
        self.guard("busy")
        link.CALL_GUARD = str(pathlib.Path(self.dir.name) / "luma-call-guard")
        done, saved = [], dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(self.env)

        def run(arguments, **_):
            if "-L" in arguments:
                return "/org/freedesktop/ModemManager1/Modem/0"
            if "--output-keyvalue" in arguments:
                return ("modem.generic.state : registered\nmodem.3gpp.registration-state : home\n"
                        "modem.generic.current-modes : allowed: 4g; preferred: none\n")
            done.extend(a for a in arguments if "modes" in a)
            return ""
        link.run = run
        service = link.CellularLink()
        service.allowed_modes, service.last_modem_action, service.cleanup = "4g,5g", -1000.0, lambda: None
        service.schedule_reconcile = lambda *_: None
        self.plan(calls=[EMERGENCY])
        service.reconcile()
        self.assertEqual(done, [])
        self.plan(calls=[])
        pathlib.Path(self.env["LUMA_CALL_GUARD_STATE"]).unlink()    # 15 minutes later
        service.reconcile()
        self.assertEqual(done, ["--set-allowed-modes=4g,5g"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--fake"]:
        fake(*sys.argv[2:4])
    unittest.main()
