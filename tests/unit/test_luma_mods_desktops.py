#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Desktops in Mods: what the service lists, the words a card says, and how the service switches one."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-mods"))
from luma_mods import desktops  # noqa: E402

LISTING = {
    "schema": "org.luma.desktop-mods/v1",
    "mods": [
        {"name": "kde-plasma", "title": "KDE Plasma", "summary": "KDE's desktop.", "kind": "desktop",
         "state": "installed", "code_bytes": 254_000_000, "in_use": False, "sessions": ["plasma"],
         "desktop_names": ["KDE"]},
        {"name": "cosmic", "title": "COSMIC", "summary": "System76's desktop.", "kind": "desktop",
         "state": "removed", "code_bytes": 340_000_000, "sessions": ["cosmic"], "desktop_names": ["COSMIC"]},
        {"name": "broken", "title": "Broken", "state": "needs-repair"},
        "not a desktop",
    ],
    "transaction": {"id": "t1", "mod": "cosmic", "action": "reinstall", "step": "Turning COSMIC on",
                    "progress": 0.4, "result": "running"},
}


class Listing(unittest.TestCase):
    def test_the_service_list_reads_as_desktops(self):
        found, transaction = desktops.parse_listing(json.dumps(LISTING))
        self.assertEqual([desktop.name for desktop in found], ["broken", "cosmic", "kde-plasma"])
        kde = found[2]
        self.assertTrue(kde.on)
        self.assertEqual(kde.size, 254_000_000)
        self.assertFalse(found[1].on)
        self.assertTrue(found[0].needs_repair)
        self.assertTrue(transaction.running and transaction.turning_on)
        self.assertEqual(transaction.step, "Turning COSMIC on")

    def test_another_list_is_refused(self):
        with self.assertRaises(ValueError):
            desktops.parse_listing(json.dumps({**LISTING, "schema": "org.luma.builtin-mods/v1"}))

    def test_the_window_knows_its_own_desktop(self):
        kde = desktops.parse_listing(json.dumps(LISTING))[0][2]
        self.assertTrue(kde.current({"XDG_SESSION_DESKTOP": "plasma"}))
        self.assertTrue(kde.current({"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertFalse(kde.current({"XDG_SESSION_DESKTOP": "gnome", "XDG_CURRENT_DESKTOP": "GNOME"}))
        # Plasma Mobile is KDE too: only its own session file's name is Plasma Mobile.
        self.assertFalse(kde.current({"XDG_SESSION_DESKTOP": "plasma-mobile", "XDG_CURRENT_DESKTOP": "KDE"}))

    def test_prairie_is_not_the_gnome_mod(self):
        gnome = desktops.Desktop(name="gnome", title="GNOME", summary="", on=True, sessions=("luma-gnome",),
                                 desktop_names=("GNOME",))
        self.assertFalse(gnome.current({"XDG_SESSION_DESKTOP": "gnome", "XDG_CURRENT_DESKTOP": "GNOME"}))
        self.assertTrue(gnome.current({"XDG_SESSION_DESKTOP": "luma-gnome", "XDG_CURRENT_DESKTOP": "GNOME"}))


class UseNow(unittest.TestCase):
    def test_use_now_is_offered_only_where_the_service_can_do_it(self):
        self.assertFalse(desktops.parse_listing(json.dumps(LISTING)).use)
        self.assertTrue(desktops.parse_listing(json.dumps({**LISTING, "use": True})).use)

    def test_the_app_asks_the_service_not_a_program_of_its_sandbox(self):
        view = (ROOT / "src/luma-mods/luma_mods/desktops_view.py").read_text(encoding="utf-8")
        self.assertNotIn("Subprocess", view)
        self.assertIn("self.client.use(name", view)


class Words(unittest.TestCase):
    def desktop(self, **values):
        return desktops.Desktop(**{"name": "kde-plasma", "title": "KDE Plasma", "summary": "", "on": False,
                                   "size": 254_000_000, **values})

    def test_the_cards_quiet_line(self):
        self.assertEqual(desktops.status_words(self.desktop(), False), "Off · 254 MB")
        self.assertEqual(desktops.status_words(self.desktop(on=True), False), "On · pick it when you sign in")
        self.assertEqual(desktops.status_words(self.desktop(on=True), True), "In use now")
        self.assertEqual(desktops.status_words(self.desktop(on=True), True, True), "In use now")
        self.assertTrue(desktops.status_words(self.desktop(on=True), False, True).endswith("didn’t start twice. Try again?"))
        self.assertEqual(desktops.status_words(self.desktop(), False, True), "Off · 254 MB")
        self.assertEqual(desktops.status_words(self.desktop(on=True, in_use=True), False),
                         "In use · sign out of it to turn it off")
        self.assertEqual(desktops.status_words(self.desktop(needs_repair=True), False),
                         "Needs repair · turn it on again")

    def test_how_a_change_ends(self):
        on = desktops.Transaction("t", "kde-plasma", "reinstall", "", 1.0, "done")
        off = desktops.Transaction("t", "kde-plasma", "remove", "", 1.0, "done")
        self.assertEqual(desktops.finished_words("KDE Plasma", on), "KDE Plasma is on. Pick it when you sign in.")
        self.assertEqual(desktops.finished_words("KDE Plasma", off), "KDE Plasma is off. Your settings for it are kept.")
        failed = desktops.Transaction("t", "kde-plasma", "remove", "", 0.5, "rolled-back",
                                      "KDE Plasma could not be turned off: it is busy")
        self.assertEqual(desktops.failure_words(failed), "KDE Plasma could not be turned off: it is busy. "
                                                         "Nothing was changed.")

    def test_errors_are_plain(self):
        self.assertTrue(desktops.error_words("org.freedesktop.DBus.Error.ServiceUnknown", "").absent)
        self.assertEqual(desktops.error_words(desktops.REFUSED, "KDE Plasma is in use. Sign out of it first.\nx").message,
                         "KDE Plasma is in use. Sign out of it first.")
        self.assertEqual(desktops.error_words("org.freedesktop.DBus.Error.AccessDenied", "").message,
                         "Only the person at this computer can change its desktops.")


try:
    from gi.repository import GLib
    from luma_mods import sessions, system_service
    from luma_mods import builtin_engine as engine
except ImportError:  # the service needs PyGObject
    GLib = None


@unittest.skipIf(GLib is None, "needs PyGObject")
class Service(unittest.TestCase):
    def setUp(self):
        self.service = system_service.ModTransactionService.__new__(system_service.ModTransactionService)
        self.service._authority = mock.Mock()
        self.service._connection = mock.Mock()
        self.service._admit = mock.Mock(return_value="org.projectluma.Mods")
        self.manifests = {"kde-plasma": {"name": "kde-plasma", "kind": "desktop", "title": "KDE Plasma"},
                          "android": {"name": "android", "kind": "compatibility", "title": "Android on Luma"}}
        for patch in (mock.patch.object(engine, "names", lambda: sorted(self.manifests)),
                      mock.patch.object(engine, "load", lambda name: self.manifests[name]),
                      mock.patch.object(engine, "read_journal", lambda: None),
                      mock.patch.object(engine, "desktop_sessions", lambda manifest: []),
                      mock.patch.object(engine, "_write_json", mock.Mock()),
                      mock.patch.object(engine, "REQUEST", Path("/nonexistent/request.json"))):
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, method, parameters):
        invocation = mock.Mock()
        self.service._method_call(None, ":1.9", "", "", method, parameters, invocation)
        return invocation

    def test_a_desktop_switches_without_a_password(self):
        invocation = self.call("SetDesktop", GLib.Variant("(sbb)", ("kde-plasma", True, False)))
        invocation.return_value.assert_called_once()
        self.assertEqual(self.service._authority.check.call_args.args[1:],
                         ("org.projectluma.mods.switch-desktop", False))
        request = engine._write_json.call_args.args[1]
        self.assertEqual((request["mod"], request["action"]), ("kde-plasma", "reinstall"))
        self.assertEqual(request["steps"][2], "Turning KDE Plasma on")
        self.service._connection.call_sync.assert_called_once()

    def test_the_switch_is_only_for_desktops_and_uninstall_only_for_the_rest(self):
        self.call("SetDesktop", GLib.Variant("(sbb)", ("android", False, False))).return_dbus_error.assert_called_once()
        self.call("RemoveBuiltin", GLib.Variant("(sbb)", ("kde-plasma", False, True))).return_dbus_error.assert_called_once()
        self.service._authority.check.assert_not_called()

    def test_a_desktop_in_use_is_refused_before_anything_is_asked(self):
        with mock.patch.object(engine, "desktop_sessions", lambda manifest: ["4"]):
            invocation = self.call("SetDesktop", GLib.Variant("(sbb)", ("kde-plasma", False, False)))
        self.assertIn("Sign out of it first", invocation.return_dbus_error.call_args.args[1])
        self.service._authority.check.assert_not_called()

    def test_depot_cannot_switch_desktops(self):
        self.service._admit = mock.Mock(return_value="org.projectluma.Depot")
        for method, parameters in (("ListDesktops", None),
                                   ("SetDesktop", GLib.Variant("(sbb)", ("kde-plasma", True, False)))):
            self.call(method, parameters).return_dbus_error.assert_called_once()
        self.service._authority.check.assert_not_called()

    def use(self, name):
        self.service._connection.call_sync.return_value = GLib.Variant("(u)", (1000,))
        with mock.patch.object(sessions, "set_session") as saved, \
                mock.patch.object(system_service.GLib, "idle_add") as later, \
                mock.patch.object(engine, "enabled", lambda manifest: manifest.get("on", False)), \
                mock.patch.object(sessions.os.path, "exists", lambda path: str(path).endswith(".desktop")):
            invocation = self.call("UseDesktop", GLib.Variant("(s)", (name,)))
        return invocation, saved, later

    def test_use_now_signs_the_caller_in_there_next_and_ends_their_session(self):
        self.manifests["kde-plasma"].update(on=True, desktop={"sessions": ["/usr/share/wayland-sessions/plasma.desktop"]})
        for name, session in (("kde-plasma", "plasma"), ("prairie", "gnome")):
            invocation, saved, later = self.use(name)
            invocation.return_value.assert_called_once_with(None)
            saved.assert_called_once_with(1000, session)
            later.assert_called_once()
            self.assertEqual(self.service._authority.check.call_args.args[1:],
                             ("org.projectluma.mods.switch-desktop", False))

    def test_kept_or_not_from_the_next_sign_in_on_without_ending_this_one(self):
        self.service._connection.call_sync.return_value = GLib.Variant("(u)", (1000,))
        with tempfile.TemporaryDirectory() as folder:
            for known, works, method, value, unit in ((True, True, "KeepApps", None, "on"), (True, True, "SetKeepApps", True, "on"),
                                                      (True, True, "SetKeepApps", False, "off"), (True, False, "KeepApps", None, "on"),
                                                      (False, True, "KeepApps", None, "")):
                with self.subTest(known=known, works=works, method=method, value=value), \
                        mock.patch.object(sessions, "HOLD", Path(folder)), mock.patch.object(sessions, "end_session") as ended, \
                        mock.patch.object(sessions, "run", return_value=mock.Mock(returncode=0 if works else 1)) as ran:
                    if known:
                        (Path(folder) / "prairie").mkdir(exist_ok=True)
                        (Path(folder) / "prairie/conf").write_text("")
                    else:
                        (Path(folder) / "prairie/conf").unlink()
                    invocation = self.call(method, None if value is None else GLib.Variant("(b)", (value,)))
                    ended.assert_not_called()
                    if unit:
                        ran.assert_called_once_with("systemctl", "start", f"luma-hold-{unit}@1000.service", check=False)
                    else:
                        ran.assert_not_called()
                    self.assertEqual(invocation.return_dbus_error.called, not (known and works))

    def test_what_is_true_of_open_apps(self):
        words = desktops.kept_words
        self.assertIn("stay open", words(True, True, ""))
        self.assertIn("until you sign out", words(False, True, ""))
        self.assertIn("next sign-in", words(True, False, "off"))
        self.assertIn("next update", words(True, False, "left-out"))
        self.assertIn("next sign in", words(True, False, "failed"))
        self.assertIn("this computer’s screen", words(True, False, "elsewhere"))
        self.assertTrue(words(True, False, "other ann").startswith("ann is signed in too"))
        for why in ("", "off", "failed"):
            self.assertEqual(words(False, False, why), "Your apps close when you change the desktop.")
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(desktops.why_not_held(folder), "")
            (Path(folder) / "luma-hold-not").write_text("other ann\n")
            self.assertEqual(desktops.why_not_held(folder), "other ann")
            self.assertTrue(desktops.wants_kept(folder))
            (Path(folder) / f"{os.getuid()}.off").write_text("")
            self.assertFalse(desktops.wants_kept(folder))

    def test_only_a_computer_with_that_desktop_known_there(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(sessions, "HOLD", Path(folder)), \
                mock.patch.object(engine, "device_presentation", lambda: "desktop"):
            self.assertEqual(sessions.held_name("kde-plasma"), "")
            (Path(folder) / "kde").mkdir()
            (Path(folder) / "kde/conf").write_text("")
            self.assertEqual(sessions.held_name("kde-plasma"), "kde")
            self.assertEqual(sessions.held_name("cinnamon"), "")
            with mock.patch.object(engine, "device_presentation", lambda: "mobile"):
                self.assertEqual(sessions.held_name("kde-plasma"), "")

    def test_use_now_of_a_desktop_that_is_off_changes_nothing(self):
        self.manifests["kde-plasma"].update(desktop={"sessions": ["/usr/share/wayland-sessions/plasma.desktop"]})
        invocation, saved, later = self.use("kde-plasma")
        self.assertIn("is off", invocation.return_dbus_error.call_args.args[1])
        saved.assert_not_called()
        later.assert_not_called()

    def test_use_now_needs_the_person_at_the_computer(self):
        self.service._authority.check.side_effect = system_service.TransactionError("not authorized")
        invocation, saved, later = self.use("prairie")
        invocation.return_dbus_error.assert_called_once()
        saved.assert_not_called()
        later.assert_not_called()

    def test_depot_cannot_use_a_desktop(self):
        self.service._admit = mock.Mock(return_value="org.projectluma.Depot")
        invocation, saved, _later = self.use("prairie")
        invocation.return_dbus_error.assert_called_once()
        saved.assert_not_called()

    def test_the_gallery_is_still_itself_after_a_merge(self):
        """A switch merges or unmerges /usr: the running gallery's Python is then named /bin/python3.14,
        from the earlier /usr. The same program, byte for byte, is still the system Python."""
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "usr/bin").mkdir(parents=True)
            (root / "old/bin").mkdir(parents=True)
            (root / "usr/bin/python3.14").write_bytes(b"python")
            os.symlink("python3.14", root / "usr/bin/python3")
            (root / "old/bin/python3.14").write_bytes(b"python")
            (root / "other").write_bytes(b"pythoN")
            running = root / "exe"
            os.symlink(root / "old/bin/python3.14", running)
            pattern = system_service.re.compile(rf"{root}/usr/bin/python3(?:\.[0-9]+)?")
            with mock.patch.object(system_service, "INTERPRETER", pattern), \
                    mock.patch.object(system_service, "_root_owned", return_value=True), \
                    mock.patch.object(system_service, "_root_program", return_value=True):
                self.assertTrue(system_service.trusted_interpreter(running, str(root / "usr/bin/python3")))
                running.unlink()
                os.symlink(root / "other", running)
                self.assertFalse(system_service.trusted_interpreter(running, str(root / "usr/bin/python3")))
            with mock.patch.object(system_service, "INTERPRETER", pattern), \
                    mock.patch.object(system_service, "_root_owned", return_value=True), \
                    mock.patch.object(system_service, "_root_program", return_value=False):
                running.unlink()
                os.symlink(root / "old/bin/python3.14", running)
                self.assertFalse(system_service.trusted_interpreter(running, str(root / "usr/bin/python3")))

    def test_the_policy_lets_the_person_at_the_computer_switch(self):
        policy = (ROOT / "src/luma-mods/data/org.projectluma.mods.policy").read_text()
        action = policy.split('<action id="org.projectluma.mods.switch-desktop">', 1)[1].split("</action>", 1)[0]
        self.assertIn("<allow_any>no</allow_any><allow_inactive>no</allow_inactive><allow_active>yes</allow_active>",
                      action)
        interface = (ROOT / "src/luma-mods/data/org.projectluma.ModTransactions1.xml").read_text()
        self.assertIn('<method name="SetDesktop">', interface)
        self.assertIn('<method name="ListDesktops">', interface)


if __name__ == "__main__":
    unittest.main()
