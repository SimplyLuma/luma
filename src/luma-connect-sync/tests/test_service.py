# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1 on a private session bus, against the fake Hub:
turn on, join by code with the approval card's signals, the recovery key
behind polkit, and the state, device and app lists the UI reads."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None

from fake_hub import FakeHub, serve  # noqa: E402
from harness import enrol_fake  # noqa: E402

CHILD = r"""
import os, sys
sys.path.insert(0, os.environ["LCS_SOURCE"])
from luma_connect_sync import service
# The real caller check runs: this Python is admitted as a test program (LUMA_CONNECT_SYNC_TRUSTED, honoured only for
# a service run from a source tree), gdbus is not.
# In a labelled build container (podman, container_t) every process carries one label, this service's own, so the
# label says nothing there. Only then, and only for a caller with exactly that label, the label rule is set aside;
# every other rule is judged as on a device. The label rule has its own tests (test_callers).
from luma_connect_sync import callers
try:
    _own = open("/proc/self/attr/current").read().strip("\0\n ")
except OSError:
    _own = ""
_sandbox_reason = callers.sandbox_reason


def _sandbox_reason_in_build(found):
    if ":container_t:" in _own and found.get("label") == _own:
        found = {**found, "label": ""}
    return _sandbox_reason(found)


callers.sandbox_reason = _sandbox_reason_in_build
# A service running as root never reads LUMA_CONNECT_SYNC_TRUSTED (rpmbuild's %check runs as root in a container):
# there the test hands the service the same program list itself. The variable has its own tests (test_callers).
if os.getuid() == 0:
    _programs = tuple(path for path in os.environ.get("LUMA_CONNECT_SYNC_TRUSTED", "").split(":") if path.startswith("/"))
    callers.extra_callers = lambda *args, **kw: _programs
if os.environ.get("LCS_TEST_SLOW_FIRST_APPS"):
    # The first cycle after a join installs apps for minutes on a real device (the A16, 6 Dec: about four).
    from luma_connect_sync import sync as _sync
    _apps, _slow = _sync.Sync.sync_apps, [float(os.environ["LCS_TEST_SLOW_FIRST_APPS"])]

    def _slow_apps(self, *args, **kwargs):
        if _slow:
            import time
            time.sleep(_slow.pop())
        return _apps(self, *args, **kwargs)
    _sync.Sync.sync_apps = _slow_apps
service.Service().run()
"""


def write_registration(home: Path, url: str, device: str, token: str, name: str) -> None:
    folder = home / ".local/share/luma/connect"
    folder.mkdir(parents=True, mode=0o700)
    os.chmod(home / ".local/share/luma", 0o700)
    os.chmod(folder, 0o700)
    path = folder / "device.json"
    path.write_text(json.dumps({"device_id": device, "token": token, "hub": url, "name": name}))
    os.chmod(path, 0o600)


@unittest.skipIf(Gio is None or not shutil.which("dbus-daemon"), "needs GLib and a D-Bus daemon")
class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="lcs-service-"))
        self.fake = FakeHub()
        self.server = serve(self.fake)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.buses: list[subprocess.Popen] = []
        self.children: list[subprocess.Popen] = []

    def tearDown(self) -> None:
        for process in self.children + self.buses:
            process.kill()
            process.wait()
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.root, ignore_errors=True)

    def device(self, name: str, signed_in: bool = True, env: dict | None = None):
        home = self.root / name
        home.mkdir()
        device, token = enrol_fake(self.url, "owner", name)
        if signed_in:
            write_registration(home, self.url, device, token, name)
        else:
            self.pending = (home, device, token)    # the test signs in later (write_registration)
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1", "--nopidfile"], stdout=subprocess.PIPE, text=True)
        address = bus.stdout.readline().strip()
        self.address = address
        self.buses.append(bus)
        env = {**os.environ, "HOME": str(home), "XDG_DATA_HOME": str(home / ".local/share"), "XDG_STATE_HOME": str(home / ".local/state"),
               "XDG_RUNTIME_DIR": str(home / "run"), "DBUS_SESSION_BUS_ADDRESS": address, "LCS_SOURCE": str(HERE.parent),
               "LUMA_CONNECT_SYNC_KEYSTORE": f"file:{home / 'keys'}", "PATH": "/usr/bin:/bin",
               "LUMA_CONNECT_SYNC_TRUSTED": os.path.realpath(sys.executable),
               "GSETTINGS_BACKEND": "memory",   # synced settings never reach the machine's own dconf
               "LUMA_SYNC_NETWORKMANAGER": "off",   # nor synced networks the machine's NetworkManager
               **(env or {})}
        (home / "run").mkdir(mode=0o700)
        child = subprocess.Popen([sys.executable, "-c", CHILD], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.children.append(child)
        connection = Gio.DBusConnection.new_for_address_sync(address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        for _ in range(600):        # a loaded build machine can take a while to start Python and GLib
            try:
                connection.call_sync("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.freedesktop.DBus.Peer", "Ping", None, None, Gio.DBusCallFlags.NONE, 1000, None)
                break
            except GLib.Error:
                time.sleep(0.1)
        return connection, device

    def approve_directly(self, name: str, join_id: str, code: str) -> None:
        """What the CLI does as the person, outside any sandbox."""
        from harness import make_device
        home = self.root / name
        registration = json.loads((home / ".local/share/luma/connect/device.json").read_text())
        device = make_device(name, self.url, registration["device_id"], registration["token"], self.root / f"{name}-cli")
        device.keystore.root = home / "keys"
        device.account.approve(join_id, code)

    @staticmethod
    def call(connection, method: str, args=None, reply: str | None = None):
        result = connection.call_sync("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1", method,
                                      args, GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 60000, None)
        return result.unpack() if result is not None else None

    def test_an_account_the_hub_does_not_admit(self) -> None:
        # The Hub keeps Sync owner-only (sync.accounts); anyone else hears so plainly, and nothing breaks.
        self.fake.admitted = {"someone-else"}
        a, _a_id = self.device("Desktop")
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
        self.assertIn("NotEnabled", refused.exception.message)
        self.assertIn("isn’t open to this account", refused.exception.message)
        self.fake.admitted = None
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
        self.fake.admitted = {"someone-else"}           # closed again after Sync was on: an attention state, no crash
        deadline, state = time.monotonic() + 30, {}
        while time.monotonic() < deadline:
            self.call(a, "SyncNow")
            state = json.loads(self.call(a, "GetState", None, "(s)")[0])
            if (state.get("attention") or {}).get("reason") == "not_enabled":
                break
            time.sleep(0.3)
        self.assertEqual((state.get("attention") or {}).get("reason"), "not_enabled", state)

    def test_one_button_turns_sync_on(self) -> None:
        """A new account: Sync works after one call, and the key is owed until its words come back. Asked again: nothing to
        do, and no words. The account's second device: another one is asked."""
        a, _a_id = self.device("Desktop")
        self.fake.admitted = {"someone-else"}
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "TurnOn")
        self.assertIn("NotEnabled", refused.exception.message)
        self.fake.admitted = None
        first = json.loads(self.call(a, "TurnOn", None, "(s)")[0])
        self.assertEqual((first["next"], len(first["words"])), ("key", 24))
        state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertTrue(state["member"] and state["enabled"], state)
        self.assertEqual((state["recovery"]["saved_at"], state["recovery"]["owed"]), (None, True))
        self.assertEqual(json.loads(self.call(a, "TurnOn", None, "(s)")[0]), {"next": "done"})
        with self.assertRaises(GLib.Error) as wrong:
            self.call(a, "RecoveryKeySaved", GLib.Variant("(as)", (first["words"][:23] + ["zoo zoo"],)))
        self.assertIn("CheckFailed", wrong.exception.message)
        self.call(a, "RecoveryKeySaved", GLib.Variant("(as)", (first["words"],)))
        state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertTrue(state["recovery"]["saved_at"])
        self.assertFalse(state["recovery"]["owed"])
        b, _b_id = self.device("Laptop")
        second = json.loads(self.call(b, "TurnOn", None, "(s)")[0])
        self.assertEqual((second["next"], "words" in second), ("join", False))
        self.assertEqual(json.loads(self.call(b, "GetState", None, "(s)")[0])["state"], "joining")

    def test_a_device_that_joins_sees_the_others_online_during_its_first_cycle(self) -> None:
        """The A16, 6 Dec: Sync and Hop turned on, and Devices showed every device offline, with no Hop, until a
        restart. The others' offers were sealed before it joined (renewed every five minutes, and not kept at all
        while a device was alone), and the first cycle, minutes of app installs, held back every PeersChanged."""
        a, a_id = self.device("Desktop")
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
        key = bytes(range(32))
        self.assertEqual(self.call(a, "PublishGlideOffer", GLib.Variant("(uay)", (47120, key)), "(s)")[0], "no_readers")
        self.assertEqual(self.call(a, "PublishHopOffer", GLib.Variant("(uay)", (47130, key)), "(s)")[0], "no_readers")
        self.call(a, "SyncNow")

        b, _b_id = self.device("Laptop", env={"LCS_TEST_SLOW_FIRST_APPS": "120"})
        heard: list[str] = []
        b.signal_subscribe(None, "org.projectluma.ConnectSync1", "HopPeersChanged", "/org/projectluma/ConnectSync1", None,
                           Gio.DBusSignalFlags.NONE, lambda *args: heard.append(args[4]))
        view = json.loads(self.call(b, "RequestJoin", None, "(s)")[0])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and view["state"] != "code":
            self.call(a, "SyncNow")
            time.sleep(0.3)
            view = json.loads(self.call(b, "GetJoin", None, "(s)")[0])
        requests = []
        while time.monotonic() < deadline and not (requests and requests[0]["code"]):
            requests = json.loads(self.call(a, "ListJoinRequests", None, "(s)")[0])
            time.sleep(0.2)
        self.approve_directly("Desktop", requests[0]["id"], view["code"])
        self.assertEqual(json.loads(self.call(b, "ConfirmJoin", GLib.Variant("(b)", (True,)), "(s)")[0])["state"], "approved")
        self.assertEqual(json.loads(self.call(b, "GetState", None, "(s)")[0])["settings_join"], {"state": "done", "choice": "account"})     # its page said so: no wait
        joined = time.monotonic()
        self.call(b, "SyncNow")                         # its first cycle starts, and sleeps in the apps pass

        context = GLib.MainContext.default()
        glide_peers = hop_peers = []
        while time.monotonic() - joined < 45 and not (glide_peers and hop_peers and heard):
            while context.pending():
                context.iteration(False)
            glide_peers = json.loads(self.call(b, "GlidePeers", None, "(s)")[0])
            hop_peers = json.loads(self.call(b, "HopPeers", None, "(s)")[0])
            time.sleep(0.5)
        took = time.monotonic() - joined
        self.assertEqual([p["device"] for p in glide_peers], [a_id], f"Glide after {took:.0f} s")
        self.assertEqual([p["device"] for p in hop_peers], [a_id], f"Hop after {took:.0f} s")
        self.assertTrue(heard, "luma-hop is told (HopPeersChanged) while the first cycle still runs")
        self.assertNotEqual(json.loads(self.call(b, "GetState", None, "(s)")[0])["state"], "up_to_date",
                            "all of this while the first cycle is still installing apps")

    def test_signed_out_idles_then_signs_in(self) -> None:
        # A fresh install: no Connect registration yet. The service starts, its sync thread idles (it used to die on
        # the first pass), every call answers SignedOut, and the first call after a sign-in starts Sync.
        a, _a_id = self.device("Desktop", signed_in=False)
        time.sleep(1.5)                                 # the sync thread's first pass runs at start
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "GetState", None, "(s)")
        self.assertIn("SignedOut", refused.exception.message)
        home, device, token = self.pending
        write_registration(home, self.url, device, token, "Desktop")
        state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertIsInstance(state, dict)
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
        deadline, state = time.monotonic() + 30, {}
        while time.monotonic() < deadline and not state.get("last_sync"):
            self.call(a, "SyncNow")
            time.sleep(0.3)
            state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertTrue(state.get("last_sync"), state)  # the sync thread is alive and ran a cycle
        child = self.children[-1]
        child.terminate()
        _out, errors = child.communicate(timeout=30)
        self.assertNotIn("Traceback", errors)
        self.assertNotIn("Exception in thread", errors)

    def test_reads_and_snapshots_cost_no_hub_requests_and_a_pause_keeps_the_lists(self) -> None:
        """The Shell's Devices (every 30 s), Glide, Hop and Nearby read the devices and offers often, and a Continue
        snapshot is written every few seconds while windows move: none of it may cost Hub requests while nothing
        changed on the Hub (the Dell, 4 Dec: ~1 request a second, then a paused hour). Paused, the lists stay."""
        a, a_id = self.device("Desktop")
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))

        def settled() -> int:
            """This device's Hub requests once none came for 2 s."""
            last = -1
            while self.fake.by_device.get(a_id, 0) != last:
                last = self.fake.by_device.get(a_id, 0)
                time.sleep(2)
            return last

        mine = [("Desktop", True)]
        self.call(a, "SyncNow")
        before = settled()
        snapshot = self.root / "Desktop/.local/state/luma/session/current.json"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        for n in range(20):
            for method in ("ListDevices", "GlidePeers", "HopPeers", "NearbyPeers", "GetState"):
                self.call(a, method, None, "(s)")
            if n % 5 == 0:
                snapshot.write_text(json.dumps({"taken": n + 1, "windows": [], "reason": "periodic"}))
                self.call(a, "SyncNow")
        devices = json.loads(self.call(a, "ListDevices", None, "(s)")[0])
        self.assertEqual([(d["name"], d["this_device"]) for d in devices], mine)
        used = settled() - before
        kinds = Counter(f"{method} {path.split('?')[0].split('/api/sync/v1/')[-1].split('/')[0]}"
                        for device, method, path in self.fake.calls[-used:] if device == a_id) if used else {}
        self.assertLessEqual(used, 4, f"100 reads and 4 snapshots took {used} Hub requests: {dict(kinds)}")

        # Paused by the Hub, with something new there: the lists stay, and GetState says why Sync waits.
        self.fake.paused[a_id] = time.time() + 120
        with self.fake.lock:
            self.fake.bump(self.fake.accounts["owner"])
        deadline = time.monotonic() + 30
        state = {}
        while time.monotonic() < deadline and state.get("reason") != "rate_limited":
            self.call(a, "SyncNow")
            time.sleep(0.5)
            state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertEqual(state.get("reason"), "rate_limited", state)
        self.assertIn("Sync paused until", state["detail"])
        for method in ("GlidePeers", "HopPeers", "NearbyPeers"):
            self.assertEqual(json.loads(self.call(a, method, None, "(s)")[0]), [], method)
        devices = json.loads(self.call(a, "ListDevices", None, "(s)")[0])
        self.assertEqual([(d["name"], d["this_device"]) for d in devices], mine, "the list stays while Sync is paused")

    def test_turn_on_join_and_lists(self) -> None:
        a, a_id = self.device("Desktop")
        b, b_id = self.device("Laptop")
        words, check = self.call(a, "BeginSetup", None, "(asai)")
        self.assertEqual(len(words), 24)
        self.assertEqual(len(check), 3)
        with self.assertRaises(GLib.Error) as wrong:
            self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: "nope" for i in check},)))
        self.assertIn("CheckFailed", wrong.exception.message)
        self.call(a, "FinishSetup", GLib.Variant("(a{is})", ({i: words[i - 1] for i in check},)))
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "RevealRecoveryKey", None, "(as)")
        self.assertIn("NotAuthorized", refused.exception.message, "no polkit agent here: the key stays hidden")

        cards: list[tuple] = []
        a.signal_subscribe(None, "org.projectluma.ConnectSync1", "JoinRequested", "/org/projectluma/ConnectSync1", None,
                           Gio.DBusSignalFlags.NONE, lambda *args: cards.append(args[5].unpack()))
        view = json.loads(self.call(b, "RequestJoin", None, "(s)")[0])
        self.assertIn(view["state"], {"waiting", "code"})
        self.assertEqual([x["name"] for x in view["approvers"]], ["Desktop"])
        self.call(a, "SyncNow")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            view = json.loads(self.call(b, "GetJoin", None, "(s)")[0])
            if view["state"] == "code":
                break
            self.call(a, "SyncNow")
            time.sleep(0.3)
        self.assertEqual(view["state"], "code")
        requests = []
        while time.monotonic() < deadline and not (requests and requests[0]["code"]):
            requests = json.loads(self.call(a, "ListJoinRequests", None, "(s)")[0])
            time.sleep(0.2)
        self.assertEqual(requests[0]["code"], view["code"])
        # Approving needs the person's password (polkit); with no agent here the service refuses.
        with self.assertRaises(GLib.Error) as refused:
            self.call(a, "ApproveJoin", GLib.Variant("(ss)", (requests[0]["id"], view["code"])))
        self.assertIn("NotAuthorized", refused.exception.message)
        self.assertEqual(json.loads(self.call(b, "GetJoin", None, "(s)")[0])["state"], "code", "nothing was approved")
        self.approve_directly("Desktop", requests[0]["id"], view["code"])
        self.assertEqual(json.loads(self.call(b, "GetJoin", None, "(s)")[0])["state"], "code", "taken only after the person confirms here")
        self.assertEqual(json.loads(self.call(b, "ConfirmJoin", GLib.Variant("(b)", (True,)), "(s)")[0])["state"], "approved")
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)

        state = json.loads(self.call(a, "GetState", None, "(s)")[0])
        self.assertIn(state["state"], {"up_to_date", "syncing"})
        self.assertEqual(set(state["categories"]), {"apps", "app_data", "settings", "appearance", "wallpaper", "keyboard", "dock", "wifi", "passwords", "browser", "clipboard"})
        self.assertFalse(state["categories"]["wallpaper"], "same wallpaper everywhere is off by default")
        devices = json.loads(self.call(b, "ListDevices", None, "(s)")[0])
        self.assertEqual(sorted((d["name"], d["this_device"]) for d in devices), [("Desktop", False), ("Laptop", True)])
        self.assertEqual({d["class"] for d in devices}, {"computer"})
        self.call(a, "SetCategory", GLib.Variant("(sb)", ("wifi", False)))
        self.assertFalse(json.loads(self.call(a, "GetState", None, "(s)")[0])["categories"]["wifi"])
        self.assertIsInstance(json.loads(self.call(a, "ListApps", None, "(s)")[0]), list)
        self.assertIsInstance(json.loads(self.call(a, "GetRestore", None, "(s)")[0]), list)
        # Removing a device, deleting synced data and turning Sync off need the password too.
        for method, args in (("RemoveDevice", GLib.Variant("(sb)", (b_id, False))), ("DeleteAppData", GLib.Variant("(s)", ("org.example.App",))),
                             ("SetEnabled", GLib.Variant("(b)", (False,)))):
            with self.assertRaises(GLib.Error) as refused:
                self.call(a, method, args)
            self.assertIn("NotAuthorized", refused.exception.message, method)
        self.assertEqual(self.fake.accounts["owner"]["epoch"], 1)
        self.call(a, "SetEnabled", GLib.Variant("(b)", (True,)))

        # Records (ConnectSync1.Records): a declared zone, sealed in the service, read on the other device.
        def records(connection, method, *args):
            reply = connection.call_sync("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1.Records",
                                         method, GLib.Variant("(st)" if method == "FetchChanges" else "(ss)" if len(args) == 2 else "(s)", args),
                                         GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 60000, None)
            return json.loads(reply.unpack()[0])
        self.assertEqual(records(a, "GetZone", "photos-library")["state"], "available")
        put = records(a, "Put", "photos-library", json.dumps([{"name": "p:00", "value": {"x": "luma-records-canary"}, "base": 0}]))
        self.assertEqual([r["name"] for r in put["saved"]], ["p:00"])
        with self.assertRaises(GLib.Error) as refused:
            records(b, "FetchChanges", "photos-library", 0)
        self.assertIn("ConnectSync1.Error.AccountChanged", refused.exception.message)
        records(b, "GetZone", "photos-library")
        page = records(b, "FetchChanges", "photos-library", 0)
        self.assertEqual([(r["name"], r["value"]) for r in page["records"]], [("p:00", {"x": "luma-records-canary"})])
        self.assertEqual(records(b, "FetchChanges", "photos-library", page["token"])["records"], [])
        stale = records(b, "Put", "photos-library", json.dumps([{"name": "p:00", "value": {"x": 2}, "base": 0}]))
        self.assertEqual([(c["name"], c["value"]) for c in stale["conflicts"]], [("p:00", {"x": "luma-records-canary"})])
        self.assertNotIn(b"luma-records-canary", self.fake.everything())
        for zone in ("keychain", "settings-appearance-computer", "notes"):
            with self.assertRaises(GLib.Error) as refused:
                records(a, "Put", zone, json.dumps([{"name": "x", "value": 1, "base": 0}]))
            self.assertIn("UnknownZone", refused.exception.message, zone)

        # Files (ConnectSync1.Files): one photo, sealed in the service, whole again on the other device.
        def files(connection, method, signature, *args):
            reply = connection.call_sync("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1.Files",
                                         method, GLib.Variant(signature, args), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 60000, None)
            return json.loads(reply.unpack()[0])
        heard = []
        b.signal_subscribe(None, "org.projectluma.ConnectSync1.Files", "FilesChanged", "/org/projectluma/ConnectSync1", None,
                           Gio.DBusSignalFlags.NONE, lambda *args: heard.append(args[5].unpack()))
        data = b"\xff\xd8\xff luma-files-canary" + os.urandom(50000)
        photo, sha = Path(self.root) / "photo.jpg", hashlib.sha256(data).hexdigest()
        photo.write_bytes(data)
        self.assertTrue(files(a, "FilesState", "(s)", "photos-files")["move"]["closed"], "nothing readable was ever here")
        self.assertTrue(files(a, "FilesStore", "(ss)", "photos-files", json.dumps({"sha256": sha, "path": str(photo), "name": "Rimini.jpg"}))["stored"])
        files(b, "FilesState", "(s)", "photos-files")
        self.assertEqual([item["name"] for item in files(b, "FilesList", "(sx)", "photos-files", -1)["items"]], ["Rimini.jpg"])
        self.call(b, "SyncNow")
        deadline = time.monotonic() + 30
        while not heard and time.monotonic() < deadline:
            context.iteration(False) or time.sleep(0.05)
        self.assertEqual(heard[:1], [("photos-files",)], "Photos' worker is told that another device changed something")
        there = Path(self.root) / "there.jpg"
        self.assertTrue(files(b, "FilesLoad", "(sss)", "photos-files", sha, str(there))["loaded"])
        self.assertEqual(there.read_bytes(), data)
        self.assertNotIn(b"luma-files-canary", self.fake.everything())
        with self.assertRaises(GLib.Error) as refused:
            files(b, "FilesLoad", "(sss)", "photos-files", sha, "photo.jpg")
        self.assertIn("Invalid", refused.exception.message, "only a whole path")
        with self.assertRaises(GLib.Error) as refused:
            files(a, "FilesStore", "(ss)", "photos-library", json.dumps({"sha256": sha, "path": str(photo)}))
        self.assertIn("UnknownZone", refused.exception.message)

    def test_only_the_shell_and_settings_take_keys(self) -> None:
        """Another host program in the person's own session reads the state but never reaches a key or a join code."""
        gdbus = shutil.which("gdbus")
        if not gdbus:
            self.skipTest("needs gdbus")
        self.device("Desktop")

        def call(method: str) -> subprocess.CompletedProcess:
            return subprocess.run([gdbus, "call", "--session", "-d", "org.projectluma.ConnectSync1", "-o", "/org/projectluma/ConnectSync1",
                                   "-m", f"org.projectluma.ConnectSync1.{method}"], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": self.address})
        self.assertEqual(call("GetState").returncode, 0, "reading the state is open to the person's programs")
        zone = subprocess.run([gdbus, "call", "--session", "-d", "org.projectluma.ConnectSync1", "-o", "/org/projectluma/ConnectSync1",
                               "-m", "org.projectluma.ConnectSync1.Records.GetZone", "photos-library"], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "DBUS_SESSION_BUS_ADDRESS": self.address})
        self.assertEqual(zone.returncode, 0, "records are open to the person's programs, as Glide: no list of trusted programs")
        self.assertIn("not-member", zone.stdout)
        for method in ("BeginSetup", "RequestJoin", "ListJoinRequests", "GetContinueOffer"):
            refused = call(method)
            self.assertNotEqual(refused.returncode, 0, method)
            self.assertIn("Only the Shell or Settings", refused.stderr, method)
        self.assertEqual(self.fake.acct("owner")["epoch"], 0, "nothing was set up")


if __name__ == "__main__":
    unittest.main()
