# SPDX-License-Identifier: Apache-2.0
"""Mods: what the service's JSON and errors become, the words a Mod's state and transactions show,
the fixture's stand-in, and (where there is a display) the cards and the remove sheet."""
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace

from luma_depot import mods_client as mods

try:  # the page needs the platform's typelibs (the package build has them)
    from luma_depot.mods_view import ModsController
except (ImportError, ValueError):
    ModsController = None

LISTING = {
    "schema": "org.luma.builtin-mods/v1",
    "mods": [{"name": "android", "id": "org.projectluma.mod.android", "title": "Android on Luma",
              "kind": "compatibility", "summary": "Run Android apps next to your Luma apps.",
              "state": "installed", "code_bytes": 1_600_000_000, "data_bytes": 820_000_000, "kept_data": False}],
    "transaction": None,
}
RUNNING = {"id": "t1", "mod": "android", "action": "remove", "step": "Stopping Android", "progress": 0.3,
           "result": "running", "message": "", "delete_data": False}


class Parsing(unittest.TestCase):
    def test_the_list(self):
        found, transaction = mods.parse_listing(json.dumps(LISTING))
        self.assertIsNone(transaction)
        self.assertEqual(found, (mods.Mod("android", "org.projectluma.mod.android", "Android on Luma",
                                          "compatibility", "Run Android apps next to your Luma apps.",
                                          "installed", 1_600_000_000, 820_000_000, False),))

    def test_a_list_with_a_transaction(self):
        found, transaction = mods.parse_listing(json.dumps(dict(LISTING, transaction=RUNNING)))
        self.assertTrue(transaction.running)
        self.assertEqual((transaction.id, transaction.step, transaction.progress), ("t1", "Stopping Android", .3))

    def test_another_schema_is_refused(self):
        with self.assertRaises(ValueError):
            mods.parse_listing(json.dumps(dict(LISTING, schema="org.luma.builtin-mods/v2")))

    def test_odd_values_are_made_safe(self):
        entry = dict(LISTING["mods"][0], state="exploded", code_bytes=-4, data_bytes=True, kept_data="yes")
        found, _ = mods.parse_listing(json.dumps(dict(LISTING, mods=[entry, {"title": "no name"}, 7])))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].state, found[0].code_bytes, found[0].data_bytes, found[0].kept_data),
                         ("needs-repair", 0, 0, False))

    def test_the_transaction(self):
        self.assertIsNone(mods.parse_transaction("null"))
        self.assertIsNone(mods.parse_transaction(""))
        self.assertIsNone(mods.parse_transaction({"step": "no id"}))
        done = mods.parse_transaction(json.dumps(dict(RUNNING, progress=4, result="done", delete_data=True)))
        self.assertEqual((done.progress, done.result, done.running, done.delete_data), (1.0, "done", False, True))
        self.assertEqual(mods.parse_transaction(dict(RUNNING, result="??")).result, "failed")


class Errors(unittest.TestCase):
    def test_the_remote_name_is_split_off(self):
        self.assertEqual(mods.split_remote_error(f"GDBus.Error:{mods.REFUSED}: Uninstall was not allowed."),
                         (mods.REFUSED, "Uninstall was not allowed."))
        self.assertEqual(mods.split_remote_error("Timeout was reached"), ("", "Timeout was reached"))

    def test_a_missing_service_is_absent(self):
        for name in ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.UnknownMethod"):
            error = mods.error_words(name, "whatever")
            self.assertTrue(error.absent)
            self.assertEqual(error.message, "Mods are not available on this computer")

    def test_a_refusal_keeps_the_service_words(self):
        error = mods.error_words(mods.REFUSED, "Android apps are still running.", "remove")
        self.assertEqual((error.message, error.absent), ("Android apps are still running.", False))
        self.assertEqual(mods.error_words(mods.REFUSED, "", "remove").message, "Uninstall was not allowed.")
        self.assertEqual(mods.error_words("org.freedesktop.PolicyKit1.Error.NotAuthorized", "x", "reinstall").message,
                         "Reinstall was not allowed.")

    def test_never_a_traceback(self):
        error = mods.error_words(mods.REFUSED, "Could not stop.\nTraceback (most recent call last):\n  File")
        self.assertEqual(error.message, "Could not stop.")
        self.assertEqual(mods.error_words("org.example.Error.Odd", "KeyError: 'x'").message,
                         "Depot could not reach the Mods service.")


class Words(unittest.TestCase):
    android = mods.ANDROID

    def test_sizes_are_decimal(self):
        self.assertEqual(mods.size_words(2_420_000_000), "2.4 GB")
        self.assertEqual(mods.size_words(380_000_000), "380 MB")
        self.assertEqual(mods.size_words(0), "")

    def test_state_lines(self):
        self.assertEqual(mods.status_words(self.android), "Installed · 2.4 GB")
        self.assertEqual(mods.status_words(replace(self.android, state="removed", kept_data=True)),
                         "Removed · your Android apps are kept")
        self.assertEqual(mods.status_words(replace(self.android, state="removed")), "Removed")
        self.assertEqual(mods.status_words(replace(self.android, state="needs-repair")), "Needs repair · 2.4 GB")

    def test_one_action(self):
        self.assertEqual(mods.action_for(self.android), "remove")
        for state in ("removed", "needs-repair"):
            self.assertEqual(mods.action_for(replace(self.android, state=state)), "reinstall")

    def test_the_remove_sheet(self):
        self.assertEqual(mods.delete_label(self.android), ("Also delete Android apps", "And their data"))
        self.assertEqual(mods.sheet_body(self.android, False),
                         "Android apps and their data are kept. Reinstall brings them back.")
        self.assertIn("cannot be undone", mods.sheet_body(self.android, True))

    def test_toasts(self):
        remove = mods.Transaction("t", "android", "remove", "", 1.0, "done")
        self.assertEqual(mods.finished_words("Android on Luma", "android", remove),
                         "Android on Luma uninstalled. Your Android apps are kept")
        self.assertEqual(mods.finished_words("Android on Luma", "android", replace(remove, delete_data=True)),
                         "Android on Luma uninstalled with its apps and data")
        self.assertEqual(mods.finished_words("Android on Luma", "android", replace(remove, action="reinstall")),
                         "Android on Luma reinstalled")

    def test_failures(self):
        failed = mods.Transaction("t", "android", "remove", "", .4, "rolled-back", "Android could not be stopped")
        self.assertEqual(mods.failure_words(failed), "Android could not be stopped. Nothing was changed.")
        self.assertEqual(mods.failure_words(replace(failed, result="failed")), "Android could not be stopped")
        self.assertEqual(mods.failure_words(replace(failed, result="failed", message="", action="reinstall")),
                         "Reinstall did not finish.")

    def test_fixture_states(self):
        self.assertEqual(mods.fixture_scene("mods"), "installed")
        self.assertEqual(mods.fixture_scene("mods:removing"), "removing")
        self.assertIsNone(mods.fixture_scene("mods:nonsense"))
        self.assertIsNone(mods.fixture_scene("updates"))


def answer():
    got = []
    return got, lambda value, error: got.append((value, error))


class Fake(unittest.TestCase):
    def run_to_end(self, client):
        for _ in range(10):
            got, reply = answer()
            client.transaction(reply)
            if not got[0][0].running:
                return got[0][0]
        self.fail("the transaction never finished")

    def test_uninstall_keeping_data_then_reinstall(self):
        client = mods.FakeModsClient(defer=False)
        got, reply = answer()
        client.remove("android", False, reply)
        self.assertTrue(got[0][0])
        self.assertEqual(self.run_to_end(client).result, "done")
        got, reply = answer()
        client.list(reply)
        (mod,), _transaction = got[0][0]
        self.assertEqual((mod.state, mod.kept_data), ("removed", True))
        got, reply = answer()
        client.reinstall("android", reply)
        self.run_to_end(client)
        got, reply = answer()
        client.list(reply)
        self.assertEqual(got[0][0][0][0].state, "installed")

    def test_uninstall_with_data(self):
        client = mods.FakeModsClient(defer=False)
        client.remove("android", True, lambda *_a: None)
        self.assertTrue(self.run_to_end(client).delete_data)
        self.assertEqual((client.mod.state, client.mod.kept_data, client.mod.data_bytes), ("removed", False, 0))

    def test_scenes(self):
        got, reply = answer()
        mods.FakeModsClient("unavailable", defer=False).list(reply)
        self.assertTrue(got[0][1].absent)
        removing = mods.FakeModsClient("removing", defer=False)
        got, reply = answer()
        removing.transaction(reply)
        removing.transaction(reply)
        self.assertEqual([value.progress for value, _e in got], [.45, .45])  # the screenshot holds still


@unittest.skipIf(ModsController is None, "needs the platform typelibs")
class Controller(unittest.TestCase):
    def controller(self, scene="installed", center=None):
        self.toasts, self.redraws = [], []
        controller = ModsController(mods.FakeModsClient(scene, defer=False), center=lambda: center,
                                    toast=lambda message, kind: self.toasts.append((message, kind)),
                                    changed=lambda: self.redraws.append(1))
        self.addCleanup(controller.close)
        controller.load()
        return controller

    def finish(self, controller):
        for _ in range(10):
            if not controller.busy:
                return
            controller._ask()  # what the one-second timer runs
        self.fail("the transaction never finished")

    def test_uninstall_runs_to_a_toast(self):
        controller = self.controller()
        self.assertEqual([item.label for item in controller.bar_items()], ["Uninstall"])
        controller.remove("android", False)
        self.assertTrue(controller.busy)
        self.assertFalse(controller.bar_items()[0].sensitive)
        self.finish(controller)
        self.assertEqual(self.toasts, [("Android on Luma uninstalled. Your Android apps are kept", "done")])
        self.assertEqual(controller.mods[0].state, "removed")
        self.assertEqual([(item.label, item.primary) for item in controller.bar_items()], [("Reinstall", True)])

    def test_a_rolled_back_transaction_stays_on_the_card(self):
        controller = self.controller("error")
        self.assertEqual(controller.failures, {"android": "Android could not be stopped. Nothing was changed."})
        self.assertFalse(controller.busy)

    def test_a_refusal_is_shown_and_nothing_runs(self):
        controller = self.controller()

        def refuse(name, delete_data, reply):
            reply(None, mods.error_words(mods.REFUSED, "Uninstall was not allowed.", "remove"))
        controller.client.remove = refuse
        controller.remove("android", True)
        self.assertFalse(controller.busy)
        self.assertEqual(controller.failures["android"], "Uninstall was not allowed.")

    def test_no_service(self):
        controller = self.controller("unavailable")
        self.assertTrue(controller.unavailable)
        self.assertEqual(controller.bar_items(), [])

    def test_a_running_transaction_is_followed(self):
        controller = self.controller("removing")
        self.assertTrue(controller.busy)
        self.assertNotEqual(controller._poll, 0)

    def test_widgets(self):
        from gi.repository import Gdk, Gtk
        # init_check() answers True without a display; widgets then crash in the package build.
        if not Gtk.init_check() or Gdk.Display.get_default() is None:
            return
        grown = []
        center = SimpleNamespace(grow=lambda key, widget, **_k: grown.append((key, widget)))
        controller = self.controller(center=center)
        self.assertIsNotNone(controller.build())
        controller.open_remove_sheet()
        key, make = grown[0]
        self.assertEqual(key, "mods-remove:android")
        sheet = make()
        body = sheet.get_first_child().get_next_sibling()
        self.assertEqual(body.get_label(), "Android apps and their data are kept. Reinstall brings them back.")
        sheet.delete_switch.emit("clicked")
        self.assertTrue(controller.delete_data)
        self.assertIn("cannot be undone", body.get_label())
        sheet.action_button.emit("clicked")
        self.assertTrue(controller.busy)
        self.assertTrue(controller.transaction.delete_data)
        self.assertIsNotNone(controller.build())  # the card with its progress line
        for scene in ("error", "unavailable"):
            self.assertIsNotNone(self.controller(scene).build())


if __name__ == "__main__":
    unittest.main()
