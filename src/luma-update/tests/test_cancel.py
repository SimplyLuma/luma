# SPDX-License-Identifier: Apache-2.0
"""A download can be cancelled, and an automatic one stops when the policy no longer allows it.

Before, a download ran to the end once started: a connection that became
metered part-way (a phone hotspot) kept pulling hundreds of megabytes, and
neither Depot nor the command line could stop it.
"""

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fakes
from fakes import commit, graph_doc, release
from luma_update import cli
from luma_update.engine import NothingToDo


class Cancelling(unittest.TestCase):
    def setUp(self):
        self.rig = fakes.Rig()
        self.rig.publish(graph_doc([release("1.0.0", 1), release("1.0.1", 2)]))
        self.engine = self.rig.engine()
        self.engine.policy_recheck_seconds = 0

    def tearDown(self):
        self.rig.close()

    def state(self):
        return json.loads(self.rig.paths.state_file.read_text())

    def assert_cancelled_cleanly(self):
        status = self.engine.status()
        self.assertEqual((status.state, status.staged_version, status.available_version, status.last_error,
                          status.progress), ("available", "", "1.0.1", "", 0.0))
        self.assertIsNone(self.state()["pending"])
        self.assertEqual([r for r in self.state()["reports"] if r.get("result") == "failed"], [])
        self.assertFalse(self.engine.download_running())

    def test_person_cancels_a_running_download(self):
        self.engine.check()
        seen = []

        def cancel_now():
            seen.append((self.engine.download_running(), self.engine.status().state))
            self.engine.cancel_download("asked over D-Bus")
        self.rig.backend.during_download = cancel_now
        self.assertFalse(self.engine.download(user_initiated=True))
        self.assertEqual(seen, [(True, "downloading")])
        self.assert_cancelled_cleanly()
        # Download again later: it completes.
        self.rig.backend.during_download = None
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.engine.status().state, "staged")

    def test_nothing_to_cancel(self):
        with self.assertRaises(NothingToDo):
            self.engine.cancel_download()
        self.assertFalse(self.engine.connection_changed())

    def test_automatic_download_stops_when_the_connection_becomes_metered(self):
        def hotspot():
            self.rig.probes.net.metered = True
        self.rig.backend.during_download = hotspot
        self.engine.automatic()
        self.assert_cancelled_cleanly()
        self.assertTrue(self.engine.status().metered)

    def test_automatic_download_stops_when_power_runs_low(self):
        def unplugged():
            self.rig.probes.pwr.on_battery = True
            self.rig.probes.pwr.percentage = 12.0
        self.rig.backend.during_download = unplugged
        self.engine.automatic()
        self.assert_cancelled_cleanly()

    def test_network_signal_cancels_an_automatic_download(self):
        self.engine.policy_recheck_seconds = 3600  # only the signal path

        def hotspot():
            self.rig.probes.net.metered = True
            self.assertTrue(self.engine.connection_changed())
        self.rig.backend.during_download = hotspot
        self.engine.automatic()
        self.assert_cancelled_cleanly()

    def test_a_download_the_person_asked_for_continues_on_a_metered_connection(self):
        self.engine.check()

        def hotspot():
            self.rig.probes.net.metered = True
            self.assertFalse(self.engine.connection_changed())
        self.rig.backend.during_download = hotspot
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.engine.status().staged_commit, commit(2))

    def test_cancel_arriving_after_staging_keeps_the_update(self):
        self.engine.check()
        original = self.rig.backend.update_deployment

        def finish_then_cancel(**kwargs):
            original(**kwargs)
            kwargs["cancellable"].cancel()
        self.rig.backend.update_deployment = finish_then_cancel
        self.assertTrue(self.engine.download(user_initiated=True))
        self.assertEqual(self.engine.status().state, "staged")


class CommandLine(unittest.TestCase):
    def test_cancel_calls_the_service(self):
        client = mock.Mock()
        with mock.patch.object(cli, "Client", return_value=client), mock.patch.object(cli, "_gio",
                                                                                         return_value=(mock.Mock(), mock.Mock())):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["cancel"]), cli.EXIT_OK)
        client.call.assert_called_once_with("Cancel")
        self.assertIn("download was stopped", out.getvalue())


try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio
    from luma_update import rpmostree
except (ImportError, ValueError):  # no GObject introspection here
    rpmostree = None


@unittest.skipIf(rpmostree is None, "PyGObject is not available")
class RpmOstreeCancellable(unittest.TestCase):
    def test_cancelled_before_start_never_asks_rpm_ostree(self):
        connection = mock.Mock()
        client = rpmostree.RpmOstree(connection)
        cancellable = client.new_cancellable()
        self.assertIsInstance(cancellable, Gio.Cancellable)
        cancellable.cancel()
        with self.assertRaises(rpmostree.TransactionError):
            client.update_deployment(revision=commit(2), refspec=None, allow_downgrade=False, cancellable=cancellable)
        connection.call_sync.assert_not_called()


TRANSACTION_XML = """<node><interface name="org.projectatomic.rpmostree1.Transaction">
<method name="Start"><arg type="b" direction="out"/></method><method name="Cancel"/>
<signal name="Finished"><arg type="b"/><arg type="s"/></signal>
<signal name="TaskBegin"><arg type="s"/></signal>
<signal name="DownloadProgress"><arg type="(tt)"/><arg type="(uu)"/><arg type="(uuu)"/><arg type="(uuut)"/>
<arg type="(uu)"/><arg type="(tt)"/></signal></interface></node>"""


@unittest.skipIf(rpmostree is None, "PyGObject is not available")
class RunningTransaction(unittest.TestCase):
    """The runner against a peer that behaves like rpm-ostree's transaction socket."""

    def setUp(self):
        from gi.repository import GLib
        self.GLib = GLib
        self.folder = tempfile.TemporaryDirectory()
        self.cancels = 0
        self.finishes = False
        self.deaf = False  # libostree: no request ends, so nothing looks at the Cancel
        self.started = threading.Event()
        ready = threading.Event()

        def serve():
            context = GLib.MainContext.new()
            context.push_thread_default()
            observer = Gio.DBusAuthObserver.new()
            self.server = Gio.DBusServer.new_sync("unix:path=" + self.folder.name + "/t", Gio.DBusServerFlags.NONE,
                                                  Gio.dbus_generate_guid(), observer, None)
            self.server.connect("new-connection", self.accept)
            self.server.start()
            self.loop = GLib.MainLoop.new(context, False)
            ready.set()
            self.loop.run()
            self.server.stop()
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        ready.wait(5)

    def tearDown(self):
        self.loop.quit()
        self.thread.join(5)
        self.folder.cleanup()

    def accept(self, _server, connection):
        def emit(name, value):
            connection.emit_signal(None, "/", rpmostree.TRANSACTION_IFACE, name, value)

        def call(_connection, _sender, _path, _iface, method, _params, invocation):
            if method == "Start":
                invocation.return_value(self.GLib.Variant("(b)", (True,)))
                # 7 of 7 parts are here, and 45 MB of 800: the rest are whole files.
                emit("DownloadProgress", self.GLib.Variant(
                    "((tt)(uu)(uuu)(uuut)(uu)(tt))",
                    ((0, 1), (5, 0), (1, 1, 0), (7, 7, 1, 800_000_000), (1, 6), (45_000_000, 1500))))
                self.started.set()
                if self.finishes:
                    emit("TaskBegin", self.GLib.Variant("(s)", ("Staging deployment",)))
                    emit("Finished", self.GLib.Variant("(bs)", (True, "")))
            else:
                self.cancels += 1
                invocation.return_value(None)
                if self.deaf:
                    return
                emit("Finished", self.GLib.Variant("(bs)", (False, "Operation was cancelled")))
        node = Gio.DBusNodeInfo.new_for_xml(TRANSACTION_XML)
        getattr(connection, "register_object_with_closures2", connection.register_object)(
            "/", node.interfaces[0], call, None, None)
        self.connection = connection
        return True

    def runner(self, *, cancellable=None, watch=None, stop_daemon=None):
        self.progress = []
        return rpmostree._TransactionRunner(self.server.get_client_address(), lambda *seen: self.progress.append(seen),
                                            None, cancellable, watch, stop_daemon)

    def test_cancel_reaches_the_running_transaction(self):
        token = Gio.Cancellable.new()
        threading.Thread(target=lambda: (self.started.wait(5), token.cancel()), daemon=True).start()
        with self.assertRaisesRegex(rpmostree.TransactionError, "cancelled"):
            self.runner(cancellable=token).run()
        self.assertEqual(self.cancels, 1)
        self.assertEqual(self.progress, [(45 / 800, 45_000_000, 800_000_000, 0)])

    def test_writing_starts_when_the_download_is_done(self):
        self.finishes = True
        self.runner().run()
        self.assertEqual([(fraction, received) for fraction, received, *_ in self.progress],
                         [(45 / 800, 45_000_000), (0.0, None)])

    def test_a_cancel_nobody_looks_at_stops_the_daemon(self):
        self.deaf = True
        stopped = []
        token = Gio.Cancellable.new()
        threading.Thread(target=lambda: (self.started.wait(5), token.cancel()), daemon=True).start()
        with mock.patch.object(rpmostree, "CANCEL_GRACE_SECONDS", 1), \
                self.assertRaises(rpmostree.TransactionError):
            self.runner(cancellable=token, stop_daemon=lambda: (stopped.append(1), self.connection.close_sync())).run()
        self.assertEqual((self.cancels, stopped), (1, [1]))

    def test_a_pull_that_hardly_moves_is_stopped(self):
        watch = rpmostree.StallWatch(window=0.0)
        with mock.patch.object(rpmostree, "STALL_CHECK_SECONDS", 1), \
                self.assertRaises(rpmostree.StalledError) as caught:
            self.runner(watch=watch).run()
        self.assertEqual((self.cancels, caught.exception.error_class), (1, "network"))


@unittest.skipIf(rpmostree is None, "PyGObject is not available")
class StallWatching(unittest.TestCase):
    def test_only_a_slow_pull_with_open_requests_stalls(self):
        now = [0.0]
        watch = rpmostree.StallWatch(window=180, least=900_000, clock=lambda: now[0])
        now[0] = 1000.0
        self.assertFalse(watch.stalled())  # nothing is being fetched yet
        watch.update(5, 0)
        now[0] += 179
        self.assertFalse(watch.stalled())
        watch.update(5, 900_000)
        now[0] += 1
        self.assertFalse(watch.stalled())  # 5 kB/s is enough
        watch.update(5, 1_170_000)
        now[0] += 180
        self.assertTrue(watch.stalled())  # 1500 B/s is not
        watch.update(0, 1_170_000)  # everything is here; rpm-ostree is writing
        now[0] += 1000
        self.assertFalse(watch.stalled())


@unittest.skipIf(rpmostree is None, "PyGObject is not available")
class PullCounts(unittest.TestCase):
    def test_the_bytes_of_the_delta_and_its_whole_files(self):
        # 7 of 7 parts are here, but only 45 of 800 MB.
        self.assertEqual(rpmostree.pull_fraction((1, 1, 0), (7, 7, 1, 800), (1, 6), (45, 1)), 45 / 800)

    def test_without_a_delta_the_bar_is_never_full(self):
        self.assertIsNone(rpmostree.pull_fraction((9, 5, 3), (0, 0, 0, 0), (5, 6), (1000, 1)))  # files still listed
        many_small = rpmostree.pull_fraction((1, 1, 0), (0, 0, 0, 0), (1743, 1749), (110_000_000, 1))
        whole = rpmostree.pull_fraction((1, 1, 0), (0, 0, 0, 0), (1749, 1749), (1_102_000_000, 1))
        self.assertLess(many_small, 0.3)
        self.assertTrue(many_small < whole < 0.8, (many_small, whole))

    def test_only_files_of_this_pull_count_as_finished(self):
        runner = rpmostree._TransactionRunner("", None, None, None)
        self.assertEqual(runner.finished_files((1, 1, 0), (0, 0, 0, 0), (1, 1)), 0)  # the commit
        self.assertEqual(runner.finished_files((1, 1, 0), (7, 5, 1, 800), (1, 4)), 0)  # 5 parts from before
        self.assertEqual(runner.finished_files((1, 1, 0), (7, 7, 1, 800), (4, 4)), 5)


if __name__ == "__main__":
    unittest.main()
