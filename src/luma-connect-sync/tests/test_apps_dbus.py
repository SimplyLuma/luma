# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.impl.portal.Sync on a real (private) session bus: only the portal may call it, the caller's
pidfd is checked, arguments, descriptors and answers keep their D-Bus types, and signals name their app."""
from __future__ import annotations

import fcntl
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from pathlib import Path

import apps_testkit as kit
from apps_accounts import AccountsBase  # noqa: E402
from apps_harness import APP, AppsBase

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = None

IMPL = ("org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1/Apps", "org.projectluma.impl.portal.Sync")


class ServiceManager:
    """systemd's side of a unit's descriptor store: it keeps what the service sends and hands it to the next start."""

    def __init__(self, folder: Path) -> None:
        self.path = str(folder / "notify")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC)
        self.sock.bind(self.path)
        self.sock.setblocking(False)
        self.store: dict[str, int] = {}

    def read(self) -> None:
        while True:
            try:
                data, fds, _flags, _address = socket.recv_fds(self.sock, 4096, 8)
            except BlockingIOError:
                return
            fields = dict(line.split("=", 1) for line in data.decode().splitlines())
            if fields.get("FDSTORE") == "1":
                self.store[fields["FDNAME"]] = fds[0]
            elif fields.get("FDSTOREREMOVE") == "1":
                os.close(self.store.pop(fields["FDNAME"]))

    def handed(self) -> list[tuple[str, int]]:
        self.read()
        return [(name, os.dup(fd)) for name, fd in self.store.items()]

    def close(self) -> None:
        self.read()
        for fd in self.store.values():
            os.close(fd)
        self.sock.close()


@unittest.skipIf(Gio is None or not shutil.which("dbus-daemon"), "needs GLib and a D-Bus daemon")
class OnTheBus(AppsBase):
    PATIENCE = 30                           # seconds for one call

    def setUp(self):
        super().setUp()
        self.ready(self.a)
        caller = self.a.callers[APP]
        self.proc = Path(tempfile.mkdtemp(dir=self.root))
        kit.flatpak_info(self.proc, os.getpid(), APP, caller.app_path, caller.commit)
        self.bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1", "--nopidfile"],
                                    stdout=subprocess.PIPE, text=True)
        self.address = self.bus.stdout.readline().strip()
        self.addCleanup(self.bus.wait)
        self.addCleanup(self.bus.terminate)
        self.manager = ServiceManager(self.root)
        self.addCleanup(self.manager.close)
        self.start_service()
        self.addCleanup(lambda: self.stop_service())
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.frontend = Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)
        self.frontend.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                GLib.Variant("(su)", ("org.freedesktop.portal.Desktop", 4)), None, Gio.DBusCallFlags.NONE, -1, None)
        self.app_name = ":1.4242"

    def start_service(self):
        """luma-connect-syncd's part of the bus: a new connection that owns its name, as after every start."""
        from luma_connect_sync.apps_api.dbus import AppsPortal
        self.context = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.context, False)
        ready = threading.Event()

        def serve():
            self.context.push_thread_default()
            conn = Gio.DBusConnection.new_for_address_sync(self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                                                           | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            self.portal = AppsPortal(lambda: self.a.api, proc=self.proc, trust_any_portal=True,
                                     roots=[self.a.callers[APP].installation], **self.service_options())
            self.portal.register(conn)
            conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                           GLib.Variant("(su)", (IMPL[0], 4)), None, Gio.DBusCallFlags.NONE, -1, None)
            self.after_start()
            ready.set()
            self.loop.run()
            conn.close_sync(None)
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        ready.wait(10)

    def service_options(self) -> dict:
        from luma_connect_sync.apps_api.kept import Kept
        return {"kept": Kept(self.manager.handed(), self.manager.path)}

    def after_start(self) -> None:
        self.portal.restore()

    def stop_service(self):
        self.loop.quit()
        self.thread.join(5)

    def call(self, conn, method, signature, args, reply, fds=None, handle="proc", sender="", unpack=True):
        # What xdg-desktop-portal really passes for a Flatpak app: its /proc/<pid> directory, not a pidfd.
        pidfd = os.open(f"/proc/{os.getpid()}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC) if handle == "proc" \
            else os.pidfd_open(os.getpid())
        fd_list = fds or Gio.UnixFDList.new()
        index = fd_list.append(pidfd)
        os.close(pidfd)
        caller = {"app_id": GLib.Variant("s", APP), "kind": GLib.Variant("s", "flatpak"), "pidfd": GLib.Variant("h", index),
                  "sender": GLib.Variant("s", sender or self.app_name)}
        variant = GLib.Variant(f"(a{{sv}}{signature})", (caller, *args))
        result, out = conn.call_with_unix_fd_list_sync(*IMPL, method, variant, GLib.VariantType(reply), Gio.DBusCallFlags.NONE,
                                                       self.PATIENCE * 1000, fd_list, None)
        return result.unpack() if unpack else result, out


class ImplOnTheBus(OnTheBus):
    def test_the_apps_own_folder(self):
        """Version 2: the other device's whole state, merged, and files of this device; for the caller's own app only."""
        home, kept = self.root / "home", self.root / "kept"
        (home / "data").mkdir(parents=True)
        kept.mkdir()
        (kept / "library").write_text("theirs")
        merged, asked = [], []
        state = self.a.api.one_state
        state.folder_of = lambda app: asked.append(app) or home
        state.source = lambda _binding: types.SimpleNamespace(
            other_state=lambda app: None if merged else {"id": "v1", "device": "Zenbook", "time": 5}, open_version=lambda app, _id: kept,
            merged=lambda app, version: merged.append((app, version)), only_elsewhere=lambda app: [("data/game.iso", f"{app} on Zenbook")])
        self.assertEqual(self.call(self.frontend, "LeftOut", "", (), "(a(ss))")[0], ([("data/game.iso", f"{APP} on Zenbook")],))
        (version, path, device, at), _ = self.call(self.frontend, "OtherState", "", (), "(sssx)")
        self.assertEqual((version, device, at, (Path(path) / "library").read_text()), ("v1", "Zenbook", 5000, "theirs"))
        with self.assertRaises(GLib.Error) as caught:
            self.call(self.frontend, "Merged", "s", ("v2",), "()")
        self.assertIn("NotFound", caught.exception.message)
        self.call(self.frontend, "Merged", "s", ("v1",), "()")
        self.assertEqual(self.call(self.frontend, "OtherState", "", (), "(sssx)")[0], ("", "", "", 0))
        self.call(self.frontend, "SetDeviceFiles", "as", (["data/sync.json"],), "()")
        self.assertEqual(state.device_files.of(APP), ["data/sync.json"])
        for globs, error in ((["../other"], "Invalid"), (["/etc"], "Invalid")):
            with self.assertRaises(GLib.Error) as caught:
                self.call(self.frontend, "SetDeviceFiles", "as", (globs,), "()")
            self.assertIn(error, caught.exception.message)
        self.assertEqual((merged, set(asked)), ([(APP, "v1")], {APP}))

    def test_only_the_portal_may_call(self):
        other = Gio.DBusConnection.new_for_address_sync(self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                                                        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        with self.assertRaises(GLib.Error) as caught:
            self.call(other, "GetStatus", "", (), "(a{sv})")
        self.assertIn("org.projectluma.portal.Sync.Error.Refused", caught.exception.message)
        (status,), _ = self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.assertEqual(status["status"], "available")
        (status,), _ = self.call(self.frontend, "GetStatus", "", (), "(a{sv})", handle="pidfd")
        self.assertEqual(status["status"], "available")

    def test_the_portal_check_reads_the_peer_through_its_pidfd(self):
        """A recycled PID can't pass: the unit is read through the peer's pidfd, alive before and after (review)."""
        from luma_connect_sync.apps_api import dbus as impl
        fake = Path(tempfile.mkdtemp(dir=self.root))
        child = subprocess.Popen(["sleep", "30"])
        pidfd = os.pidfd_open(child.pid)
        (fake / str(child.pid)).mkdir()
        (fake / str(child.pid) / "cgroup").write_text("0::/user.slice/user@1000.service/app.slice/xdg-desktop-portal.service\n")
        self.assertEqual(impl.pidfd_unit(pidfd, fake), "xdg-desktop-portal.service")
        child.kill()
        child.wait()
        self.assertEqual(impl.pidfd_unit(pidfd, fake), "", "a dead process (whose PID may be reused) names no unit")
        os.close(pidfd)
        unit = self.portal.peer_unit(self.frontend.get_unique_name())
        self.assertIsInstance(unit, str)

    def test_a_caller_whose_sandbox_names_another_app_is_refused(self):
        kit.flatpak_info(self.proc, os.getpid(), "org.example.Other", self.a.callers[APP].app_path, self.a.callers[APP].commit)
        with self.assertRaises(GLib.Error) as caught:
            self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.assertIn("Refused", caught.exception.message)

    def test_records_assets_and_types(self):
        (results,), _ = self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("slot", b"bytes\x00ok", "")], {}), "(aa{sv})")
        self.assertEqual((results[0]["outcome"], bytes(results[0]["record"]["value"])), ("saved", b"bytes\x00ok"))
        version = results[0]["record"]["version"]
        fd = os.memfd_create("t", os.MFD_ALLOW_SEALING)
        os.write(fd, b"asset bytes")
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK)
        fds = Gio.UnixFDList.new()
        index = fds.append(fd)
        os.close(fd)
        (put,), _ = self.call(self.frontend, "PutAsset", "ssshsa{sv}", ("saves", "slot", "state", index, version, {}), "(a{sv})", fds)
        self.assertEqual(put["outcome"], "saved")
        (state, info), out = self.call(self.frontend, "OpenAsset", "ssss", ("saves", "slot", "state", ""), "(sa{sv})")
        self.assertEqual(state, "here")
        raw, _fds = self.call(self.frontend, "OpenAsset", "ssss", ("saves", "slot", "state", ""), "(sa{sv})", unpack=False)
        info_types = {k: raw.get_child_value(1).lookup_value(k, None).get_type_string() for k in ("size", "flags")}
        self.assertEqual(info_types, {"size": "t", "flags": "u"}, "typed as in a record")
        got = out.get(info["fd"])
        self.assertEqual(os.pread(got, 100, 0), b"asset bytes")
        os.close(got)
        (records, token, more), _ = self.call(self.frontend, "FetchChanges", "ssa{sv}", ("saves", "", {}), "(aa{sv}sb)")
        self.assertEqual(([r["name"] for r in records], more), (["slot"], False))
        (lease,), _ = self.call(self.frontend, "GetLease", "ss", ("saves", "slot"), "(a{sv})")
        self.assertEqual((lease["active"], lease["until_ms"]), (False, 0))
        with self.assertRaises(GLib.Error) as caught:
            self.call(self.frontend, "Save", "sa(says)a{sv}", ("Bad Label", [("x", b"", "")], {}), "(aa{sv})")
        self.assertIn("org.projectluma.portal.Sync.Error.Invalid", caught.exception.message)

    def test_signals_name_the_subscribed_app(self):
        got = []
        self.frontend.signal_subscribe(IMPL[0], IMPL[2], "Changed", IMPL[1], None, Gio.DBusSignalFlags.NONE,
                                       lambda *a: got.append(a[5].unpack()))
        self.call(self.frontend, "Subscribe", "as", (["saves"],), "()")
        self.ready(self.b)
        self.b.api.save(self.b.ctx(), "saves", [["from-b", b"x", ""]], {})
        self.b.sync()
        self.a.sync()
        pending = [e for e in self.a.api.events if e[1] == "Changed"]
        self.assertTrue(pending, f"a's cycle saw b's write: {self.a.api.events} subs {self.portal.subs}")
        self.portal.flush()
        context = GLib.MainContext.default()
        for _ in range(200):
            context.iteration(False)
            if got:
                break
            import time
            time.sleep(0.02)
        self.assertTrue(got, "Changed reached the frontend")
        destination, zone, _details = got[0]
        self.assertEqual((destination, zone), (self.app_name, "saves"))

    def test_another_copy_of_the_app_hears_a_write_made_here(self):
        """Two processes of one app: the one that didn't write gets Changed, so it never writes over a version the other
        resolved or replaced (two-device proof, 2026-12-10). The writer waited for its answer and hears nothing."""
        import time
        got = []
        self.frontend.signal_subscribe(IMPL[0], IMPL[2], "Changed", IMPL[1], None, Gio.DBusSignalFlags.NONE,
                                       lambda *a: got.append(a[5].unpack()))
        for sender in (":1.1", ":1.2"):
            self.call(self.frontend, "Subscribe", "as", (["saves"],), "()", sender=sender)

        def heard():
            for _ in range(200):
                GLib.MainContext.default().iteration(False)
                if got:
                    break
                time.sleep(0.01)
            out = list(got)
            got.clear()
            return out
        (results,), _ = self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("slot", b"1", "")], {}), "(aa{sv})", sender=":1.1")
        base = results[0]["record"]["version"]
        self.assertEqual(heard(), [(":1.2", "saves", {})])
        self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("slot", b"2", base)], {}), "(aa{sv})", sender=":1.1")
        heard()
        (results,), _ = self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("slot", b"2b", base)], {}), "(aa{sv})", sender=":1.2")
        self.assertEqual(results[0]["outcome"], "kept-both")
        self.assertEqual(heard(), [(":1.1", "saves", {"siblings": ["slot"]})])
        keep = results[0]["record"]["version"]
        def resolve(sender):
            return self.call(self.frontend, "ResolveSiblings", "sss", ("saves", "slot", keep), "(a{sv})", sender=sender)[0][0]["outcome"]
        # The first connection was never given the other's 2b; the answer gives it, and a closed connection is forgotten.
        self.assertEqual(resolve(":1.1"), "conflict")
        self.portal._name_owner_changed(None, None, None, None, None, GLib.Variant("(sss)", (":1.1", ":1.1", "")))
        self.assertEqual(resolve(":1.1"), "conflict")
        self.assertEqual(resolve(":1.1"), "saved")
        self.assertEqual(heard(), [(":1.2", "saves", {"siblings": ["slot"]})])


class Restart(OnTheBus):
    """The service restarts with every package update; the app goes on and never calls Subscribe again."""

    def setUp(self):
        super().setUp()
        self.app = self.connect()
        self.app_name = self.app.get_unique_name()
        self.got = []
        for signal in ("Changed", "StatusChanged"):
            self.frontend.signal_subscribe(None, IMPL[2], signal, IMPL[1], None, Gio.DBusSignalFlags.NONE,
                                           lambda *a: self.got.append((a[4], *a[5].unpack())))

    def connect(self):
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        return Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)

    def heard(self, wait: float = 5.0) -> list:
        """The signals the portal got, once any came and then nothing more for a moment."""
        deadline, quiet = time.monotonic() + wait, 0
        while time.monotonic() < deadline and quiet < 20:
            before = len(self.got)
            GLib.MainContext.default().iteration(False)
            quiet = quiet + 1 if self.got and len(self.got) == before else 0
            time.sleep(0.01)
        out = list(self.got)
        self.got.clear()
        return out

    def settled(self) -> list:
        """The signals the portal got, once the service has sent all it had to: nothing here depends on time."""
        for thread in threading.enumerate():
            if thread.name == "luma-sync-restore":
                thread.join()
        context = GLib.MainContext.default()
        while context.iteration(False):                 # AppsPortal.flush runs here
            pass
        for connection in (self.portal.connection, self.frontend):      # the bus has them all; then so has the portal
            connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetId", None, None,
                                 Gio.DBusCallFlags.NONE, -1, None)
        while context.iteration(False):
            pass
        out = list(self.got)
        self.got.clear()
        return out

    def restart(self, meanwhile=lambda: None):
        for pool in self.portal.pools.values():
            pool.shutdown(wait=True)                    # a call may still have work to do after its answer
        self.stop_service()
        meanwhile()
        self.start_service()

    def subscribe(self, zones=("saves",), **kwargs):
        self.call(self.frontend, "Subscribe", "as", (list(zones),), "()", **kwargs)

    def change_from_b(self, name="from-b"):
        if not self.b.callers:
            self.ready(self.b)
        self.b.api.save(self.b.ctx(), "saves", [[name, b"x", ""]], {})
        self.b.sync()
        self.a.sync()
        self.portal.flush()

    def test_a_subscribed_app_still_hears_changes_after_a_restart(self):
        self.subscribe()
        for name in ("first", "second"):            # and after the next one
            self.restart()
            self.heard()
            self.change_from_b(name)
            heard = self.heard()
            self.assertTrue(any(h[:3] == ("Changed", self.app_name, "saves") and "reset" not in h[3] for h in heard), heard)
        self.assertEqual(len(self.manager.handed()), 1, "one list is kept")

    def test_after_a_restart_the_app_is_told_it_may_have_missed_something(self):
        self.a.api.lease(self.a.ctx(), "saves", "slot", 600, False)
        self.subscribe(["saves", "library"])
        self.restart()
        heard = self.heard()
        self.assertEqual(sorted(h[:3] for h in heard if h[0] == "Changed"),
                         [("Changed", self.app_name, "library"), ("Changed", self.app_name, "saves")])
        self.assertIn(("Changed", self.app_name, "saves", {"reset": True, "leases": ["slot"]}), heard)
        self.assertEqual([(h[1], h[2]["status"]) for h in heard if h[0] == "StatusChanged"], [(self.app_name, "available")])

    def test_only_its_own_zones_come_back(self):
        self.subscribe(["library"])
        self.restart()
        self.heard()
        self.change_from_b()
        self.assertEqual([h for h in self.heard(1) if h[0] == "Changed"], [], "saves was never asked for")

    def test_a_connection_that_left_meanwhile_is_dropped(self):
        self.subscribe()
        self.restart(lambda: self.app.close_sync(None))
        self.assertEqual(self.heard(1), [])
        self.assertEqual(self.portal.subs, {})

    def test_a_connection_whose_sandbox_names_another_app_is_dropped(self):
        caller = self.a.callers[APP]
        self.subscribe()
        for app, commit in (("org.example.Other", caller.commit), (APP, "0" * 64)):
            kit.flatpak_info(self.proc, os.getpid(), app, caller.app_path, commit)
            self.restart()
            self.assertEqual((self.heard(1), self.portal.subs), ([], {}))
            kit.flatpak_info(self.proc, os.getpid(), APP, caller.app_path, caller.commit)
            self.subscribe()

    def test_a_list_from_another_bus_is_dropped(self):
        self.subscribe()
        self.portal.bus_id = "another"
        self.subscribe(["library"])
        self.restart()
        self.assertEqual((self.heard(1), self.portal.subs), ([], {}))

    def test_only_a_sealed_list_from_the_service_manager_counts(self):
        from luma_connect_sync.apps_api import kept
        self.subscribe()
        (name, fd), = self.manager.handed()
        data = os.pread(fd, 1 << 20, 0)
        with self.assertRaises(OSError):
            os.write(fd, b"x")
        open_list = os.memfd_create("t", os.MFD_ALLOW_SEALING)
        os.write(open_list, data)
        self.assertIsNone(kept.Kept([(name, open_list)], "").value, "anyone holding it could still change it")
        self.assertIsNone(kept.Kept([("other", os.dup(fd))], "").value)
        self.assertEqual(kept.Kept([(name, fd)], "").value["subscriptions"][0]["sender"], self.app_name)

    def test_descriptors_are_taken_only_when_meant_for_this_process(self):
        from luma_connect_sync.apps_api import kept
        for pid, want in ((os.getpid() + 1, []), (os.getpid(), [("a", 3), ("b", 4)])):
            environ = {"LISTEN_PID": str(pid), "LISTEN_FDS": "2", "LISTEN_FDNAMES": "a:b"}
            with unittest.mock.patch.object(os, "set_inheritable"):
                self.assertEqual(kept.handed_over(environ), want)
            self.assertEqual(environ, {}, "children never see them")

    def test_signals_lost_while_the_portal_was_away_are_made_up_for(self):
        self.subscribe()
        self.heard(0.5)
        self.frontend.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ReleaseName",
                                GLib.Variant("(s)", ("org.freedesktop.portal.Desktop",)), None, Gio.DBusCallFlags.NONE, -1, None)
        self.change_from_b()
        self.assertEqual(self.heard(1), [])
        self.frontend.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                GLib.Variant("(su)", ("org.freedesktop.portal.Desktop", 4)), None, Gio.DBusCallFlags.NONE, -1, None)
        self.assertIn(("Changed", self.app_name, "saves", {"reset": True}), self.heard())


class AnotherAccount(AccountsBase, Restart):
    """The app keeps its connection and its subscription while another account signs in."""

    PATIENCE = 3600

    def setUp(self):
        # Not about the deadline of a call, which a busy disk can pass.
        deadline = unittest.mock.patch("luma_connect_sync.apps_api.dbus.CALL_DEADLINE", self.PATIENCE)
        deadline.start()
        self.addCleanup(deadline.stop)
        super().setUp()
        self.subscribe()
        self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("of-a", b"A", "")], {}), "(aa{sv})")
        self.settled()
        self.other = self.new_account()

    def switch(self):
        self.enrol(self.a, self.other)

    def save(self):
        self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [("late", b"made under A", "")], {}), "(aa{sv})")

    def check(self):
        """It is told to start over, with nothing of the other account's in it, and every other call fails until then."""
        told = self.settled()
        self.assertEqual({t[0] for t in told}, {"Changed", "StatusChanged"})
        for signal, _destination, *rest in told:
            if signal == "Changed":
                self.assertEqual(rest, ["saves", {"reset": True}])
        with self.assertRaises(GLib.Error) as refused:
            self.save()
        self.assertIn(".Failed", refused.exception.message)
        (records, token, more), _ = self.call(self.frontend, "FetchChanges", "ssa{sv}", ("saves", "", {}), "(aa{sv}sb)")
        self.assertEqual((records, token, more), ([], "", True))
        self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.save()

    def test_a_subscribed_app_is_told_and_starts_over(self):
        self.switch()
        self.portal.flush()
        self.check()

    def test_over_a_restart_too(self):
        self.restart(self.switch)
        self.check()

    def test_what_a_connection_was_told_outlives_a_restart(self):
        self.switch()
        self.call(self.frontend, "GetStatus", "", (), "(a{sv})")
        self.restart(self.a.api.told.clear)     # the next process begins empty
        self.assertEqual([known[1] for known in self.a.api.told.values()], [self.a.api.binding.scope])
        self.save()

    def test_another_bus_or_a_connection_that_left_counts_for_nothing(self):
        self.stop_service()
        kept = self.service_options()["kept"]
        bus = kept.value["bus"]
        told = {self.app_name: [APP, "a" * 33], ":1.99999": [APP, "a" * 33]}
        self.a.api.told.clear()
        kept.save({**kept.value, "told": told, "bus": "another"})
        self.start_service()
        self.assertEqual(self.a.api.told, {})
        self.stop_service()
        kept = self.service_options()["kept"]
        kept.save({**kept.value, "told": told, "bus": bus})
        self.a.api.told.clear()
        self.start_service()
        self.assertEqual(set(self.a.api.told), {self.app_name})


for _name in [n for n in dir(Restart) if n.startswith("test_")]:
    setattr(AnotherAccount, _name, None)        # they run in Restart

if __name__ == "__main__":
    unittest.main()
