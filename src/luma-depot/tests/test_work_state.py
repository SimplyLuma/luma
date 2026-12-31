#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Installs, updates and removals as every page shows them: the press, the wait, the step, the failure."""
from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from luma_depot import autoupdate, native  # noqa: E402
from luma_depot.model import live, rules  # noqa: E402
from luma_depot.model.store import Work  # noqa: E402
from luma_depot.providers import App, Catalogue, InstalledApp, Progress, ProviderError, Result  # noqa: E402

try:
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, Gtk
    # init_check() answers True without a display; widgets then crash in the package build.
    DISPLAY = Gtk.init_check() and Gdk.Display.get_default() is not None
except (ImportError, ValueError):
    DISPLAY = False

CHESS, TIDE = "org.example.Chess", "org.example.Tide"


class Installer:
    """The host's side: calls are kept until the test answers them."""

    def __init__(self):
        self.records, self.calls, self.reads, self.fail_next_read = {}, [], 0, False

    def installed(self, callback, cancellable=None):
        self.reads += 1
        if self.fail_next_read:
            self.fail_next_read = False
            callback(Result(error=ProviderError("Update permissions could not be refreshed.")))
            return
        callback(Result(value=tuple(self.records.values())))

    def install(self, app, on_progress, callback, cancellable=None):
        self.calls.append(SimpleNamespace(kind="install", id=app.app_id, progress=on_progress, end=callback,
                                          cancellable=cancellable))

    def update(self, app_id, on_progress, callback, cancellable=None, **_extra):
        self.calls.append(SimpleNamespace(kind="update", id=app_id, progress=on_progress, end=callback,
                                          cancellable=cancellable))

    def remove(self, app_id, *, keep_data, callback, cancellable=None):
        self.calls.append(SimpleNamespace(kind="remove", id=app_id, end=callback))

    def open(self, app_id, callback):
        self.calls.append(SimpleNamespace(kind="open", id=app_id, end=callback))


class Application:
    def __init__(self):
        self.held, self.app_updates = 0, None

    def hold(self):
        self.held += 1

    def release(self):
        self.held -= 1


def app(app_id, name):
    return App(app_id, name, f"{name} summary", "Example", "games")


def installed(app_id, name, *, update=False):
    return InstalledApp(app_id, "1", 1, app=app(app_id, name), commit="a" * 64,
                        update_commit="b" * 64 if update else "", update_version="2" if update else "")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.installer, self.application = Installer(), Application()
        listed = Catalogue(apps=(app(CHESS, "Chess"), app(TIDE, "Tide")), categories=())
        self.catalogue = SimpleNamespace(load_catalogue=lambda callback: callback(Result(value=listed)))
        for target in (patch("luma_depot.native.providers", lambda: (self.catalogue, self.installer, None)),
                       patch.object(live.LiveStore, "_load_listings", lambda s: None),
                       patch("luma_depot.system_updates.SystemUpdates", side_effect=OSError),
                       patch("luma_depot.model.events.send", lambda *_a: None)):
            target.start()
            self.addCleanup(target.stop)
        self.worlds, self.said = [], []
        self.store = live.LiveStore.of(self.application, self.worlds.append)
        self.item = SimpleNamespace(id=CHESS, name="Chess", kind="app", app=app(CHESS, "Chess"))

    def done(self, _world, words=""):
        self.said.append(words)

    def install(self):
        self.store.install(self.item, ["here"], self.done)
        return self.installer.calls[-1]


class Elsewhere(StoreCase):
    """Updates the Dock or Filer asked for run in the same queue; Depot shows them, and that they ended."""

    def test_an_update_from_the_dock_is_followed_to_its_end(self):
        self.installer.records[CHESS] = installed(CHESS, "Chess", update=True)
        self.store.reload()
        self.store._updating_elsewhere({CHESS: ("queued", 0.0)})
        self.assertTrue(self.store.work[CHESS].waiting)
        self.store._updating_elsewhere({CHESS: ("updating", 0.4)})
        self.assertEqual(rules.work_line(self.store.work[CHESS]), "Updating · 40%")
        self.installer.records[CHESS] = installed(CHESS, "Chess")
        self.store._updating_elsewhere({})
        self.assertEqual(self.store.work, {})
        self.assertFalse(self.store.installed[CHESS].has_update)

    def test_depots_own_update_is_not_taken_over(self):
        self.installer.records[CHESS] = installed(CHESS, "Chess", update=True)
        self.store.reload()
        self.store.update(self.item, ("here",), self.done)
        self.store._updating_elsewhere({CHESS: ("updating", 0.4)})
        self.store._updating_elsewhere({})
        self.assertIn(CHESS, self.store.work)
        self.installer.calls[-1].end(Result())
        self.assertEqual(self.store.work, {})


class Installing(StoreCase):
    def test_the_press_shows_at_once_and_steps_are_followed(self):
        call = self.install()
        self.assertEqual(rules.work_word(self.store.work[CHESS]), "Installing…")
        seen = []
        stop = self.store.follow(CHESS, seen.append)
        call.progress(Progress(CHESS, 0.0, 0, 0, "Queued"))
        self.assertEqual((rules.work_word(seen[-1]), rules.work_line(seen[-1])),
                         ("Waiting…", "Waiting for another app to finish"))
        call.progress(Progress(CHESS, 0.214, 5, 9, "Installing"))
        self.assertEqual(rules.work_line(seen[-1]), "Installing · 21%")
        call.progress(Progress(CHESS, 0.1, 5, 9, "Installing"))  # never back
        self.assertEqual(rules.work_line(seen.pop()), "Installing · 21%")
        stop()
        call.progress(Progress(CHESS, 0.5, 5, 9, "Installing"))
        self.assertEqual(len(seen), 2)

    def test_parts_without_an_overall_size_say_what_has_come(self):
        call = self.install()
        said = []
        for part, got in ((1, 0), (1, 30_000_000), (2, 0), (2, 4_000_000), (3, 1_000_000)):
            call.progress(Progress(CHESS, 0.2, got, 40_000_000, f"Installing ({part} of 7)"))
            said.append(rules.work_line(self.store.work[CHESS]))
        self.assertEqual(said, ["Getting ready", "Installing · 30 MB", "Installing · 30 MB", "Installing · 34 MB",
                                "Installing · 35 MB"])

    def test_a_second_press_never_queues_a_second_install(self):
        self.install()
        self.install()
        self.assertEqual(len(self.installer.calls), 1)

    def test_done_reads_what_is_installed_before_the_button_changes(self):
        call = self.install()
        self.installer.records[CHESS] = installed(CHESS, "Chess")
        call.end(Result())
        self.assertEqual(self.store.work, {})
        self.assertIn(CHESS, self.store.installed)
        self.assertEqual(self.said[-1], f"Chess was installed on {self.store.world.this_device.name}")

    def test_a_failure_stays_as_a_sentence_until_tried_again(self):
        call = self.install()
        call.end(Result(error=ProviderError("x", hint="There is no internet connection.")))
        self.assertEqual(rules.work_line(self.store.work[CHESS]), "There is no internet connection.")
        self.assertEqual(self.store.busy, set())
        self.assertEqual(self.said[-1], "Couldn't install Chess. Try again")
        self.assertEqual(rules.toast_kind(self.said[-1]), "error")
        self.install()
        self.assertEqual(len(self.installer.calls), 2)
        self.assertFalse(self.store.work[CHESS].failed)

    def test_a_failure_under_the_name_does_not_repeat_it(self):
        call = self.install()
        call.end(Result(error=ProviderError("x", hint="Chess couldn't be installed because the disk is full.")))
        self.assertEqual(rules.work_line(self.store.work[CHESS]), "Couldn't be installed because the disk is full.")

    def test_cancelled_is_not_a_failure(self):
        call = self.install()
        self.assertTrue(self.store.can_cancel(CHESS))
        self.store.cancel(CHESS)
        self.assertTrue(call.cancellable.is_cancelled())
        self.assertIn(CHESS, self.store.busy)  # until the service says it has stopped
        self.assertFalse(self.store.can_cancel(CHESS))
        call.end(Result(error=ProviderError("Cancelled")))
        self.assertEqual((self.store.work, self.said[-1]), ({}, ""))

    def test_a_closed_window_leaves_the_work_and_the_next_one_shows_it(self):
        call = self.install()
        self.assertEqual(self.application.held, 1)
        call.progress(Progress(CHESS, 0.4, 5, 9, "Installing"))
        again = live.LiveStore.of(self.application, lambda _w: None)
        self.assertIs(again, self.store)
        self.assertEqual(rules.work_line(again.work[CHESS]), "Installing · 40%")
        call.end(Result())
        self.assertEqual(self.application.held, 0)


class Uninstalling(StoreCase):
    def uninstall(self, result):
        self.installer.records[CHESS] = installed(CHESS, "Chess")
        self.store.reload()
        self.store.uninstall(self.item, "here", self.done)
        self.installer.calls[-1].end(result)
        return self.said[-1]

    def test_the_words_say_when_it_goes(self):
        self.assertIn("Chess was uninstalled from", self.uninstall(Result()))
        self.assertEqual(self.uninstall(Result(value={"restart": True})), "Chess is uninstalled when you restart")

    def test_a_failure_leaves_its_reason_beside_the_button(self):
        why = "Chess couldn’t be uninstalled: Android is still finishing startup."
        self.assertEqual(self.uninstall(Result(error=ProviderError(why, hint=why))), "Couldn't uninstall Chess. Try again")
        self.assertEqual(self.store.work[CHESS].failed, "Couldn’t be uninstalled: Android is still finishing startup.")


class Opening(StoreCase):
    def test_the_installer_opens_it_and_a_failure_is_said(self):
        self.store.open(self.item, self.said.append)
        call = self.installer.calls[-1]
        self.assertEqual((call.kind, call.id), ("open", CHESS))
        call.end(Result())
        self.assertEqual(self.said, [])
        call.end(Result(error=ProviderError("This application is no longer available.")))
        self.assertEqual(self.said, ["Couldn't open Chess"])


class OneShareOfTheWhole(unittest.TestCase):
    """The service counts every part by its size."""

    def test_parts_weigh_what_they_download(self):
        class Part:
            def __init__(self, ref, size):
                self.get_ref, self.get_download_size = (lambda: ref), (lambda: size)

        class Transaction:
            parts = [Part("runtime", 800), Part("locale", 0), Part("app", 199)]

            def connect(self, _signal, handler):
                self.handler = handler

            def get_operations(self):
                return self.parts

            def run(self, _cancellable):
                for part in self.parts:
                    for done in (0, 50, 100):
                        value = SimpleNamespace(get_progress=lambda d=done: d, get_bytes_transferred=lambda: 0)
                        moves = []
                        self.handler(self, part, SimpleNamespace(
                            connect=lambda _s, f: moves.append(f), get_progress=value.get_progress,
                            get_bytes_transferred=value.get_bytes_transferred))

        seen = []
        with patch.object(native.GLib, "idle_add", lambda f, *a: f(*a)):
            native.NativeInstallation._run(Transaction(), CHESS, seen.append, None, "Installing")
        shares = [round(p.fraction, 2) for p in seen]
        self.assertEqual(shares, sorted(shares))
        self.assertEqual((shares[1], shares[2], shares[-2]), (0.4, 0.8, 0.9))
        self.assertEqual({p.stage for p in seen}, {"Installing"})


class Updating(StoreCase):
    def setUp(self):
        super().setUp()
        self.installer.records = {CHESS: installed(CHESS, "Chess", update=True), TIDE: installed(TIDE, "Tide", update=True)}
        self.store.reload()

    def pending(self):
        return [p.app for p in self.store.world.pending]

    def test_update_all_counts_only_what_waits(self):
        self.store.outside(TIDE, Work("update", 0.1, "Updating"))
        self.assertEqual([p.app for p in self.store.waiting()], [CHESS])
        self.store.update_all(self.done)
        self.assertEqual([c.id for c in self.installer.calls], [CHESS])
        self.assertEqual(self.said[-1], "Updating 1 app")
        self.assertEqual(self.store.waiting(), [])
        self.store.update_all(self.done)
        self.assertEqual(len(self.installer.calls), 1)

    def test_a_check_that_fails_still_drops_what_was_updated_meanwhile(self):
        self.installer.records[TIDE] = installed(TIDE, "Tide")
        self.installer.fail_next_read = True
        self.store.reload()
        self.assertEqual(self.pending(), [CHESS])

    def test_a_look_that_finds_nothing_new_draws_nothing(self):
        drawn = len(self.worlds)
        self.store.check_installed()
        self.assertEqual(len(self.worlds), drawn)
        self.installer.records[TIDE] = installed(TIDE, "Tide")
        self.store.check_installed()
        self.assertEqual(len(self.worlds), drawn + 1)
        self.assertEqual(self.pending(), [CHESS])

    def test_an_update_something_else_made_is_not_a_failure(self):
        self.store.update_all(self.done)
        self.installer.records[CHESS] = installed(CHESS, "Chess")
        self.installer.calls[0].end(Result(error=ProviderError("This update changed. Refresh and review it again.")))
        self.assertNotIn(CHESS, self.store.work)
        self.assertNotIn(CHESS, self.pending())

    def test_the_background_run_shows_in_the_same_state(self):
        run = autoupdate.AppUpdateRun(self.application, SimpleNamespace(jobs={}, install_listeners=[]))
        run.active, run.queue, run.running, run.pending = True, [CHESS], {TIDE}, {}
        run.tell()
        self.assertTrue(self.store.work[CHESS].waiting)
        run.update_progress(TIDE, Progress(TIDE, 0.5, 1, 2, "Updating"))
        self.assertEqual(rules.work_line(self.store.work[TIDE]), "Updating · 50%")
        self.assertEqual(self.store.waiting(), [])
        self.installer.records[TIDE] = installed(TIDE, "Tide")
        with patch.object(autoupdate.GLib, "idle_add", lambda *_a: 0):
            run.update_finished(TIDE, Result(), False)
        self.assertNotIn(TIDE, self.store.busy)
        self.assertEqual(self.pending(), [CHESS])

    def test_an_app_the_run_could_not_start_does_not_wait_for_ever(self):
        window = SimpleNamespace(jobs={CHESS: SimpleNamespace(failed=False)}, install_listeners=[])
        run = autoupdate.AppUpdateRun(self.application, window)
        run.active, run.queue, run.running, run.pending = True, [CHESS], set(), {}
        run.tell()
        self.assertTrue(self.store.work[CHESS].waiting)
        self.assertFalse(run._start(run.queue.pop(0)))
        self.assertNotIn(CHESS, self.store.work)
        self.assertEqual(self.application.held, 0)


class LumaItself(StoreCase):
    def test_its_share_is_the_services_and_moves_without_a_new_page(self):
        from luma_installer.depot_system_update import SystemUpdate
        self.store.system = SimpleNamespace(busy="", state=SystemUpdate(service="dbus", state="downloading", progress=0.1))
        self.store._system_seen = None
        self.store._system_changed()
        drawn, heard = len(self.worlds), []
        self.store.follow("luma", lambda _w: heard.append(rules.system_line(self.store.system_progress)))
        for share in (0.11, 0.5, 0.96, 1.0):
            self.store.system.state = SystemUpdate(service="dbus", state="downloading", progress=share)
            self.store._system_changed()
        self.assertEqual(heard, ["Downloading in the background · 11%", "Downloading in the background · 50%",
                                 "Getting it ready…", "Downloading in the background…"])
        self.assertEqual(len(self.worlds), drawn)
        self.store.system.state = SystemUpdate(service="dbus", state="staged", progress=1.0)
        self.store._system_changed()
        self.assertEqual(len(self.worlds), drawn + 1)


@unittest.skipUnless(DISPLAY, "needs a display")
class Drawn(StoreCase):
    @staticmethod
    def words(widget):
        found, stack = [], [widget]
        while stack:
            at = stack.pop(0)
            if isinstance(at, Gtk.Label):
                found.append(at.get_label())
            child = at.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        return found

    def row(self):
        from luma_depot.parts.work import work_button, work_line
        box = Gtk.Box()
        box.append(work_line(self.store, CHESS, Gtk.Label(label="Games · Example")))
        box.append(work_button(self.store, CHESS, "Install", lambda: None))
        return box

    def test_a_row_says_what_its_app_is_doing(self):
        self.assertEqual(self.words(self.row()), ["Games · Example", "Install"])
        call = self.install()
        call.progress(Progress(CHESS, 0.214, 5, 9, "Installing"))
        row = self.row()
        self.assertEqual(self.words(row), ["Installing · 21%", "Installing…"])
        self.assertIsInstance(row.get_last_child(), Gtk.Label)  # words: nothing to press
        call.end(Result(error=ProviderError("x", hint="There is no internet connection.")))
        row = self.row()
        self.assertEqual(self.words(row), ["There is no internet connection.", "Try again"])
        self.assertTrue(row.get_last_child().get_sensitive())


@unittest.skipUnless(DISPLAY, "needs a display")
class RestingPointer(unittest.TestCase):
    """GTK finds what lies under a resting pointer only after a frame that changed something on screen."""

    def test_a_new_page_makes_gtk_look_after_its_layout(self):
        from gi.repository import Gdk, Gtk
        from luma_depot.shell import DepotShell
        shell, ticks, asked = DepotShell.__new__(DepotShell), [], []
        shell.frame = Gtk.Box()
        with patch.object(DepotShell, "add_tick_callback", lambda _s, tick: ticks.append(tick)), \
             patch.object(DepotShell, "get_focus", lambda _s: None):
            shell._set_body(Gtk.Box())
        clock = SimpleNamespace(request_phase=asked.append)
        self.assertEqual([ticks[0](None, clock) for _ in range(4)], [True, True, True, False])
        self.assertEqual(asked, [Gdk.FrameClockPhase.FLUSH_EVENTS] * 4)


@unittest.skipUnless(DISPLAY, "needs a display")
class FocusOnANewPage(unittest.TestCase):
    """GTK gives the focus of a control that goes to the next one: a row's hidden Uninstall, for instance."""

    def test_the_page_itself_takes_the_focus(self):
        from gi.repository import Gtk
        from luma_depot.shell import DepotShell
        shell = DepotShell.__new__(DepotShell)
        shell.frame, window = Gtk.Box(), Gtk.Window()
        shell.scroller = Gtk.ScrolledWindow(child=shell.frame)
        window.set_child(shell.scroller)
        card, outside = Gtk.Button(), Gtk.Button()
        shell.frame.append(card)
        with patch.object(DepotShell, "add_tick_callback", lambda *_a: 0), \
             patch.object(DepotShell, "get_focus", lambda _s: card):
            card.grab_focus()
            self.assertIs(window.get_focus(), card)
            shell._set_body(Gtk.Button(label="Uninstall"))
        self.assertIs(window.get_focus(), shell.scroller)
        with patch.object(DepotShell, "add_tick_callback", lambda *_a: 0), \
             patch.object(DepotShell, "get_focus", lambda _s: outside), \
             patch.object(shell.scroller, "grab_focus", create=True) as taken:
            shell._set_body(Gtk.Box())
        taken.assert_not_called()  # the search field keeps it while the results change
        window.destroy()


@unittest.skipUnless(DISPLAY, "needs a display")
class LeavingAGoneApp(unittest.TestCase):
    """An app Depot doesn't list has no page once it is uninstalled."""

    def test_its_page_goes_back_to_where_it_was_opened(self):
        from unittest.mock import Mock
        from luma_depot.shell import DepotShell, Visit
        shell = DepotShell.__new__(DepotShell)
        shell.tv, shell.item, shell.pages = None, ("app", TIDE), {"item": Mock()}
        shell.history = [Visit("library"), Visit("library", ("app", TIDE)), Visit("library", ("app", CHESS))]
        shell.center = Mock(grown=None)
        left = []
        with patch.object(DepotShell, "_refresh_badge", lambda _s: None), \
                patch.object(DepotShell, "back", lambda s: left.append([visit.item for visit in s.history])):
            shell.set_world(SimpleNamespace(item=lambda _kind, app_id: app_id == CHESS or None))
            self.assertEqual(left, [[None, ("app", CHESS)]])
            shell.item = ("app", CHESS)
            shell.set_world(SimpleNamespace(item=lambda _kind, app_id: app_id == CHESS or None))
            self.assertEqual((len(left), shell.item), (1, ("app", CHESS)))


@unittest.skipUnless(DISPLAY, "needs a display")
class Presses(unittest.TestCase):
    """A page drawn again between a button going down and up would take the button, and the press, away."""

    def setUp(self):
        from luma_depot.shell import DepotShell
        shell = self.shell = DepotShell.__new__(DepotShell)
        shell._pressed = shell._body_waits = False
        shell._body_source = 0
        self.drawn = shell.drawn = []

    def event(self, kind, buttons=0):
        from gi.repository import Gdk
        from luma_depot import shell as module
        idle = []
        with patch.object(module.GLib, "idle_add", lambda call, *_a: idle.append(call)):
            module.DepotShell._pointer(self.shell, SimpleNamespace(get_current_event=lambda: SimpleNamespace(
                get_event_type=lambda: getattr(Gdk.EventType, kind),
                get_modifier_state=lambda: Gdk.ModifierType(buttons))), None)
            for call in idle:
                call()

    def drawing(self):
        from luma_depot import shell as module
        with patch.object(module.DepotShell, "scroller", SimpleNamespace(get_vadjustment=lambda: SimpleNamespace(
                get_value=lambda: 0, get_upper=lambda: 0, set_value=lambda _v: None)), create=True), \
             patch.object(module.DepotShell, "get_application", lambda _s: True), \
             patch.object(module.DepotShell, "current_page", SimpleNamespace(build=lambda: "page")), \
             patch.object(module.DepotShell, "_set_body", self.set_body):
            yield

    @staticmethod
    def set_body(shell, page):
        shell._body_waits = False
        shell.drawn.append(page)

    def test_the_page_waits_for_the_button_to_come_up(self):
        for _ in self.drawing():
            self.event("BUTTON_PRESS")
            self.shell.refresh_body()
            self.shell.refresh_body()
            self.event("MOTION_NOTIFY", buttons=256)
            self.assertEqual(self.drawn, [])
            self.event("BUTTON_RELEASE", buttons=256)
            self.assertEqual(self.drawn, ["page"])
            self.shell.refresh_body()
            self.assertEqual(self.drawn, ["page", "page"])

    def test_changes_that_come_together_draw_one_page(self):
        from luma_depot import shell as module
        idle = []
        for _ in self.drawing():
            with patch.object(module.GLib, "idle_add", lambda call, *_a: idle.append(call) or 1):
                for _change in range(9):
                    self.shell._body_soon()
            self.assertEqual((len(idle), self.drawn), (1, []))
            with patch.object(module.GLib, "idle_add", lambda *_a: 1):
                idle[0]()
            self.assertEqual(self.drawn, ["page"])

    def test_an_icon_is_decoded_once_while_it_shows(self):
        from luma_depot.parts import face
        icon = next((Path(__file__).resolve().parents[1]).glob("data/**/*.svg"))
        first = face._image(str(icon))
        again = face._image(str(icon))
        self.assertIs(first.get_paintable(), again.get_paintable())
        del first, again
        import gc
        gc.collect()
        self.assertEqual(len(face._shown), 0)

    def test_a_release_outside_the_window_is_noticed(self):
        for _ in self.drawing():
            self.event("BUTTON_PRESS")
            self.shell.refresh_body()
            self.event("MOTION_NOTIFY")
            self.assertEqual(self.drawn, ["page"])


if __name__ == "__main__":
    unittest.main()
