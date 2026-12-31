# SPDX-License-Identifier: MPL-2.0
"""The question for the saved passwords, against a made-up gnome-keyring stopped at it.

The Secret portal's question stops the real daemon: it takes no call until
it is answered. The one here does the same, and the service must open the
keyring through the question itself. No display, no bus: GTK's application
and the sheet are stood in for, the main loop is real.
"""

import os
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gi.repository import GLib  # noqa: E402

from luma_keyring import asked, autounlock, cli, ready, repair, state  # noqa: E402
from luma_keyring.secrets import Collection, KeyringError, NoAnswer  # noqa: E402
from luma_keyring.state import State, read  # noqa: E402


class Application:
    def __init__(self, **_properties):
        self.holds, self.over = 0, False

    def add_action_entries(self, _entries):
        pass

    def hold(self):
        self.holds += 1

    def release(self):
        self.holds -= 1

    def quit(self):
        self.over = True

    def do_startup(self):
        pass

    def do_shutdown(self):
        pass


def load_service():
    """service.py, with GTK's application stood in for (GTK is not there when the package is built)."""
    import gi
    import gi.repository

    adw = types.ModuleType("gi.repository.Adw")
    adw.Application = Application
    with mock.patch.dict(sys.modules, {"gi.repository.Adw": adw}), \
            mock.patch.object(gi.repository, "Adw", adw, create=True), \
            mock.patch.object(gi, "require_version", lambda *_args: None):
        from luma_keyring import service
    return service


service = load_service()
TURN_SECONDS = 0.1


class Daemon:
    """gnome-keyring: one login keyring, and one loop, which its portal's question stops."""

    def __init__(self, password="old", entries=True):
        self.password, self.locked, self.there = password, True, True
        self.stopped_at = None      # the question the loop is stopped at
        self.early = []             # what would have changed a key or a file while it was
        self.keys = [password]      # every key the keyring was ever on
        self.slip = None            # typed at the lock screen and refused: its next question re-keys to it
        self.prompter = Prompter()

    # -- the Keyring's side
    def running(self):
        return True

    def activate(self):
        pass

    def answers(self):
        return self.stopped_at is None

    def must_answer(self):
        if self.stopped_at is not None:
            raise NoAnswer("stopped")

    def supports_repair(self):
        return True

    def collection(self, path=None):
        if self.stopped_at is not None:
            return Collection("/login", locked=True, label="", answered=False)
        return Collection("/login", locked=self.locked, label="Login") if self.there else None

    def unlock_with(self, password, path=None):
        self.must_answer()
        if password != self.password:
            raise KeyringError("The password was invalid")
        self.locked, self.slip = False, None

    def change_password(self, old, new, path=None):
        self.must_answer()
        if old != self.password:
            raise KeyringError("The password was invalid")
        self.password = new
        self.keys.append(new)
        self.locked = False

    def create_login(self, password, label="login"):
        self.must_answer()
        state.keyring_path().write_bytes(b"GnomeKeyring\n\r\0\nnew")
        self.password, self.locked, self.there = password, False, True
        self.keys.append(password)

    def forget_mistyped(self):
        if self.stopped_at is not None:
            return False
        self.slip = None
        return True

    # -- an app's side
    def portal(self):
        """A Flatpak asks for its secret. The loop stops until the question is answered."""
        app = App()
        if self.stopped_at is not None:
            self.stopped_at.behind.append(app)
            return app
        if not self.locked:
            app.got = "secret"
            return app
        self.stopped_at = Question(self, app, stops=True)
        self.prompter.add(self.stopped_at)
        return app

    def libsecret(self):
        """An app on the Secret Service: asked for on a thread, the loop goes on."""
        app = App()
        self.prompter.add(Question(self, app, stops=False))
        return app


class App:
    got = None


class Question:
    by_keyring, kind, sender, path = True, "password", ":1.5", "/prompt"

    def __init__(self, daemon, app, stops):
        self.daemon, self.app, self.stops, self.behind = daemon, app, stops, []
        self.properties = {"description": "The login keyring did not get unlocked"}
        self.waiting, self.closed, self.finished, self.ours, self.answers = True, False, False, False, 0
        self.given = []

    def answer(self, secret, _choice=None):
        self.answers += 1
        self.waiting = False
        self.given.append(secret)
        GLib.timeout_add(5, self._heard, secret)

    def _heard(self, secret):
        if secret is not None and secret != self.daemon.password:
            self.waiting = True
            self.daemon.prompter.on_request(self)
            return False
        if secret is not None:
            self.daemon.locked = False
            if self.by_keyring and self.daemon.slip:  # fix_login_keyring_if_unlock_failed
                self.daemon.password, self.daemon.slip = self.daemon.slip, None
                self.daemon.keys.append(self.daemon.password)
        self.app.got = "no" if secret is None else "secret"
        if self.stops:
            self.daemon.stopped_at = None
        self.closed, self.finished = True, True
        self.daemon.prompter.gone(self)
        for app in self.behind:  # the loop goes on with the next call
            app.got = self.daemon.portal().__dict__.setdefault("got", None)
            app.follows = self.daemon.stopped_at
        return False


class Prompter:
    forgotten = True  # as ready.decide leaves it, before anything could ask

    def __init__(self):
        self.active, self.queue, self.released = None, [], False
        self.on_request = self.on_closed = lambda _request: None

    def add(self, request):
        self.queue.append(request)
        self._next()

    def _next(self):
        if self.active is None and self.queue:
            self.active = self.queue.pop(0)
            GLib.idle_add(lambda request: self.on_request(request) and False, self.active)

    def gone(self, request):
        if request is self.active:
            self.active = None
        elif request in self.queue:
            self.queue.remove(request)
        self.on_closed(request)
        self._next()

    def pending(self):
        return ([self.active] if self.active else []) + list(self.queue)

    def take(self, replace=False):
        return True

    def release(self):
        self.released = True
        for request in self.pending():
            if request.waiting:
                request.answer(None)


class Sheet:
    """The sheet, as far as the service knows it."""
    up = []

    def __init__(self, _application, use, _keyring, work=None, on_done=None, request=None):
        self.use, self.work, self.on_done, self._request = use, work, on_done, request
        self.busy, self.said, self.finished, self.fresh_work, self.closes = False, None, False, None, []

    def ask_password_only(self, _line, _fresh_line, fresh_work, fresh_now=False):
        self.fresh_work = fresh_work

    def connect(self, _signal, handler):
        self.closes.append(handler)

    def present(self):
        Sheet.up.append(self)

    def keep_in_front(self):
        pass

    def prompt_again(self, request):
        self.said = "again"

    def type(self, password):
        self._run(lambda: self.work(password, True))

    def fresh(self):
        self._run(self.fresh_work)

    def _run(self, work):
        self.busy, self.said = True, None

        def run():
            result = work()
            GLib.idle_add(self._answered, result)
        threading.Thread(target=run, daemon=True).start()

    def _answered(self, result):
        self.busy, self.said = False, result.kind.value
        if result.unlocked:
            self._finish(result)
        return False

    def _finish(self, result):
        if self.finished:
            return
        self.finished = True
        if self in Sheet.up:
            Sheet.up.remove(self)
        self.on_done(result)
        for handler in self.closes:
            handler(self)


class ServiceCase(unittest.TestCase):
    autologin = False

    def setUp(self):
        # PyGObject's, three lines at each turn of the loop: thousands, and a build's log can stop taking them.
        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings("ignore", "'asyncio", DeprecationWarning)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        Sheet.up = []
        self.daemon = Daemon()
        sheet = types.ModuleType("luma_keyring.sheet")
        sheet.UnlockSheet, sheet.Use = Sheet, types.SimpleNamespace(FIRST="first", PROMPT="prompt", MANAGE="manage")
        self.door = self.locked = False
        patches = [
            mock.patch.dict(os.environ, HOME=str(self.home), XDG_DATA_HOME=str(self.home / "data"),
                            XDG_STATE_HOME=str(self.home / "state"), XDG_RUNTIME_DIR=str(self.home)),
            mock.patch.dict(sys.modules, {"luma_keyring.sheet": sheet}),
            mock.patch.object(service, "Keyring", lambda *_a, **_k: self.daemon),
            mock.patch.object(service.KeyringService, "_watch_the_lock_screen", lambda _self: None),
            mock.patch.object(service.KeyringService, "_screen_locked", lambda _self: self.locked),
            mock.patch.object(service, "DOOR_MS", 20), mock.patch.object(service, "FREE_SECONDS", 1), mock.patch.object(service, "ASIDE_SECONDS", 1),
            mock.patch.object(service, "RELEASE_GRACE_SECONDS", 0),
            mock.patch.object(autounlock, "is_autologin", lambda *_a, **_k: self.autologin),
            mock.patch.object(autounlock, "tv", lambda: False),
            mock.patch.object(autounlock, "seal_key", lambda key, user=None: b"sealed:" + key.encode()),
            mock.patch.object(autounlock, "unseal_key", self.unseal),
            mock.patch.object(autounlock, "FREE_WAIT_SECONDS", 1),
            mock.patch.object(autounlock, "ARGON2ID", {"memory_cost": 19456, "iterations": 2, "lanes": 1}),
            mock.patch("luma_keyring.first_unlock.login_password_differs", lambda *_a: False),
            mock.patch("luma_keyring.first_unlock.device_noun", lambda: "this computer"),
            mock.patch("luma_keyring.login.signed_in_with_password", lambda: False),
            mock.patch.object(repair, "check_login_password", lambda _password: True),
            mock.patch.object(asked, "someone_at_the_door", lambda: self.door),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.file = state.keyring_path()
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"GnomeKeyring\n\r\0\nold")
        self.addCleanup(self.workers_end)  # the last one added is the first one done: before the patches go

    def unseal(self, path=None, user=None):
        data = Path(path or autounlock.credential_path()).read_bytes()
        if not data.startswith(b"sealed:"):
            raise KeyringError("Bad credential format.")
        return data[len(b"sealed:"):].decode()

    def workers_end(self):
        """No worker goes on into the next test, or on this account's own PAM and keys."""
        for thread in threading.enumerate():
            if thread is not threading.current_thread():
                self.until(lambda thread=thread: not thread.is_alive(), said=f"the end of {thread.name}")

    def start(self):
        add, context = GLib.unix_signal_add, GLib.MainContext.default()

        def add_for_this_test(*args):
            number = add(*args)
            self.addCleanup(lambda: context.find_source_by_id(number) and GLib.source_remove(number))
            return number
        self.service = service.KeyringService(prompter=self.daemon.prompter)
        with mock.patch.object(GLib, "unix_signal_add", add_for_this_test):
            self.service.do_startup()

    def until(self, done, seconds=8.0, said=""):
        """Turn the main loop until DONE, for SECONDS of its turning.

        A turn counts for TURN_SECONDS at most: where the whole process stands still
        (a build's log that takes no more output), nothing here had its time.
        """
        context, left = GLib.MainContext.default(), seconds
        while not done():
            if left <= 0:
                self.fail(f"never came: {said or done}")
            began = time.monotonic()
            context.iteration(False)
            time.sleep(0.001)
            left -= min(time.monotonic() - began, TURN_SECONDS)

    def settle(self, seconds=0.3):
        end = time.monotonic() + seconds
        self.until(lambda: time.monotonic() > end)

    def sheet(self):
        self.until(lambda: Sheet.up, said="the sheet")
        return Sheet.up[0]


class AskedWhileStoppedTests(ServiceCase):
    def test_a_stopped_daemon_is_a_locked_keyring_not_a_missing_one(self):
        self.daemon.portal()
        reading = read(self.daemon)
        self.assertIs(reading.state, State.LOCKED)
        self.assertFalse(reading.answered)
        self.assertIn("locked", reading.sentence)

    def test_the_right_password_opens_them_through_the_question(self):
        self.start()
        app = self.daemon.portal()
        self.sheet().type("old")
        self.until(lambda: app.got, said="the app's answer")
        self.assertEqual(app.got, "secret")
        self.until(lambda: self.service.over or self.daemon.prompter.released, said="the prompter let go")
        self.assertFalse(Sheet.up)
        self.assertFalse(self.daemon.locked)

    def test_asked_before_the_service_was_there(self):
        app = self.daemon.portal()
        self.start()
        self.sheet().type("old")
        self.until(lambda: app.got == "secret")

    def test_a_wrong_password_says_so_and_the_next_one_opens_them(self):
        self.start()
        app = self.daemon.portal()
        sheet = self.sheet()
        for _ in range(3):
            sheet.type("wrong")
            self.until(lambda: sheet.said == "wrong-password")
            self.assertIsNone(app.got)
            self.assertEqual(Sheet.up, [sheet])  # one sheet, however often
        sheet.type("old")
        self.until(lambda: app.got == "secret")
        self.assertEqual(self.daemon.password, self.daemon.keys[-1])

    def test_cancel_lets_the_app_go_on_and_does_not_ask_again(self):
        self.start()
        first = self.daemon.portal()
        self.sheet()._finish(None)
        self.until(lambda: first.got == "no")
        second = self.daemon.portal()
        self.until(lambda: second.got == "no")
        self.assertFalse(Sheet.up)
        self.assertTrue(self.daemon.locked)
        self.assertEqual(self.daemon.keys, ["old"])

    def test_two_apps_at_once_one_sheet(self):
        self.start()
        first = self.daemon.libsecret()
        second = self.daemon.portal()  # its question queues behind the first one, the daemon stops
        third = self.daemon.portal()
        self.sheet().type("old")
        self.until(lambda: first.got and second.got and third.got, said="all three")
        self.assertEqual([first.got, second.got, third.got], ["secret"] * 3)
        self.until(lambda: not Sheet.up)

    def test_two_apps_cancelled(self):
        self.start()
        first, second = self.daemon.portal(), self.daemon.portal()
        self.sheet()._finish(None)
        self.until(lambda: first.got == "no" and self.daemon.stopped_at is None and not self.daemon.prompter.pending())
        self.assertFalse(Sheet.up)

    def test_opened_by_the_lock_screen_nobody_is_asked(self):
        self.start()
        self.daemon.locked = False
        app = self.daemon.libsecret()
        self.until(lambda: app.got)
        self.assertFalse(Sheet.up)

    def test_the_service_ending_answers_what_waits(self):
        self.start()
        app = self.daemon.portal()
        self.sheet()
        self.service.do_shutdown()
        self.until(lambda: app.got == "no")

    def test_a_password_for_somebody_else_is_never_given_ours(self):
        self.start()
        passphrase = Question(self.daemon, App(), stops=False)
        passphrase.by_keyring = False
        self.daemon.prompter.add(passphrase)
        self.assertEqual(self.sheet().use, "prompt")  # its own words, its own sheet
        self.daemon.locked = True
        app = self.daemon.portal()  # behind it
        self.settle()
        self.assertEqual(passphrase.given, [])
        passphrase.daemon = types.SimpleNamespace(password="gpg", locked=True, prompter=self.daemon.prompter,
                                                  stopped_at=None)
        passphrase.answer("gpg")
        self.until(lambda: Sheet.up and Sheet.up[0].use == "first")
        self.sheet().type("old")
        self.until(lambda: app.got == "secret")
        self.assertEqual(passphrase.given, ["gpg"])

    def test_another_keyring_or_a_new_password_is_not_the_login_keyring(self):
        (self.file.parent / "work.keyring").write_text("[keyring]\ndisplay-name=Work & play\n")
        question = Question(self.daemon, App(), stops=False)
        self.assertTrue(asked.for_login(question))
        question.properties["description"] = "An application wants access to the keyring “Work &amp; play”"
        self.assertFalse(asked.for_login(question))
        question.properties = {"description": "Choose a password", "password-new": True}
        self.assertFalse(asked.for_login(question))

    def test_the_lock_screen_goes_first_and_the_question_comes_back(self):
        self.start()
        app = self.daemon.portal()
        self.sheet()
        self.door = True
        self.until(lambda: app.got == "no", said="the question stepping aside")
        self.assertFalse(Sheet.up)
        self.door = False
        self.settle(1.2)
        again = self.daemon.portal()
        self.sheet().type("old")
        self.until(lambda: again.got == "secret")

    def test_the_lock_screen_goes_first_behind_somebody_elses_question(self):
        self.start()
        gpg = types.SimpleNamespace(password="gpg", locked=True, slip=None, prompter=self.daemon.prompter, stopped_at=None)
        passphrase = Question(gpg, App(), stops=False)
        passphrase.by_keyring = False
        self.daemon.prompter.add(passphrase)
        self.assertEqual(self.sheet().use, "prompt")
        self.door = True
        self.settle()
        self.assertEqual(passphrase.given, [])  # gnome-keyring asks nothing: it takes the password itself
        app = self.daemon.portal()  # queued behind it, and gnome-keyring is stopped
        self.until(lambda: self.daemon.stopped_at is None, said="gnome-keyring let go")
        self.assertEqual((passphrase.given, app.got), ([None], "no"))

    def test_the_service_told_to_end_ends_in_order(self):
        told = []
        before = signal.signal(signal.SIGTERM, lambda *_args: told.append("by nobody"))
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        self.start()
        app = self.daemon.portal()
        self.sheet()
        os.kill(os.getpid(), signal.SIGTERM)
        self.until(lambda: self.service.over or told)
        self.assertEqual(told, [])
        self.service.do_shutdown()  # what the end of GTK's main loop does
        self.until(lambda: app.got == "no")


class SlipTests(ServiceCase):
    """gnome-keyring re-keys to what the lock screen refused, once its own question is answered."""

    def screen(self, locked):
        self.locked = locked
        self.service._screen(locked)

    def opened_on_the_old_key(self, app):
        self.sheet().type("old")
        self.until(lambda: app.got == "no" and not Sheet.up)
        self.assertEqual(self.daemon.keys, ["old"])
        self.assertFalse(self.daemon.locked)

    def test_a_slip_an_app_behind_the_lock_and_in_with_a_finger(self):
        self.start()
        self.settle(0.1)
        self.screen(True)
        self.daemon.slip = "slipped"
        app = self.daemon.portal()  # before it could be forgotten
        self.sheet()
        self.screen(False)
        self.settle()
        self.opened_on_the_old_key(app)

    def test_the_next_app_gets_its_secret_through_the_question_again(self):
        self.start()
        self.screen(True)
        self.daemon.slip = "slipped"
        self.screen(False)
        self.until(lambda: self.daemon.slip is None and not self.service._slip, said="the slip forgotten")
        app = self.daemon.portal()
        self.sheet().type("old")
        self.until(lambda: app.got == "secret")
        self.assertEqual(self.daemon.keys, ["old"])

    def test_forgotten_while_the_screen_is_still_locked_is_not_enough(self):
        self.start()
        self.screen(True)
        self.service._forget()
        self.daemon.slip = "slipped"  # the next one typed there
        app = self.daemon.portal()
        self.screen(False)
        self.settle()
        self.opened_on_the_old_key(app)

    def test_locked_again_while_it_is_being_forgotten(self):
        self.start()
        self.settle(0.1)
        real = self.daemon.forget_mistyped

        def forget():
            self.service._screen(True)
            return real()
        with mock.patch.object(self.daemon, "forget_mistyped", forget):
            self.service._forget()
        self.assertTrue(self.service._slip)

    def test_locked_before_the_service_was_there(self):
        self.locked = True
        self.start()
        self.until(lambda: self.service._slip, said="the lock screen noticed")

    def test_nobody_knows_what_was_typed_before(self):
        self.daemon.prompter.forgotten = False
        self.daemon.slip = "slipped"
        app = self.daemon.portal()
        self.start()
        self.opened_on_the_old_key(app)

    def test_forgotten_at_the_first_look_of_the_session(self):
        self.daemon.prompter.forgotten = False
        self.daemon.slip = "slipped"
        with mock.patch.object(ready, "_take_prompter", lambda: self.daemon.prompter), \
                mock.patch("luma_keyring.secrets.Keyring", lambda *_a, **_k: self.daemon), \
                mock.patch("luma_keyring.first_unlock.is_automatic", lambda *_a: False), \
                mock.patch("luma_keyring.first_unlock.should_ask", lambda *_a: False), \
                mock.patch.object(ready, "wait_for_display", lambda: True):
            self.assertEqual(ready.decide(["luma-keyring", "--gapplication-service"]), (False, self.daemon.prompter))
        self.assertIsNone(self.daemon.slip)
        self.assertTrue(self.daemon.prompter.forgotten)

    def test_the_device_seal_does_not_answer_after_a_slip(self):
        autounlock.write_private(autounlock.credential_path(), b"sealed:old")
        self.start()
        self.settle(0.1)
        self.screen(True)
        self.daemon.slip = "slipped"
        app = self.daemon.portal()
        self.sheet()
        self.assertEqual(self.daemon.keys, ["old"])
        self.screen(False)
        self.settle()
        self.opened_on_the_old_key(app)

    @mock.patch.object(service, "ASIDE_SECONDS", 3)
    def test_a_slip_the_question_stepped_aside_for_is_forgotten_before_the_next_question(self):
        self.start()
        self.settle(0.1)
        app = self.daemon.portal()
        self.sheet()
        self.door = True
        self.until(lambda: app.got == "no")
        self.daemon.slip = "slipped"  # it gets in, and is refused
        self.door = False
        self.until(lambda: self.daemon.slip is None, said="the slip forgotten")
        self.assertLess(time.monotonic(), self.service._aside_until)


class UntilTests(ServiceCase):
    """What these tests wait with: the loop's own time, neither more nor less."""

    def test_a_process_that_stood_still_had_no_time(self):
        came = []

        def stands_still():
            time.sleep(0.5)
            GLib.timeout_add(1, came.append, True)
        GLib.idle_add(stands_still)
        self.until(lambda: came, seconds=0.3)

    def test_what_never_comes_fails(self):
        with self.assertRaises(self.failureException):
            self.until(lambda: False, seconds=0.2)

    def test_no_worker_goes_on_after_its_test(self):
        worker = threading.Thread(target=time.sleep, args=(0.2,), daemon=True)
        worker.start()
        self.doCleanups()
        self.assertFalse(worker.is_alive())


class LockScreenTests(unittest.TestCase):
    """Which lock screen counts: this person's, and one nobody can tell about."""

    def locked(self, hints, fails=False):
        def call_sync(_name, path, _iface, method, _params, _reply, *_rest):
            if fails:
                raise GLib.Error("no logind")
            if method == "ListSessions":
                return GLib.Variant("(a(susso))", ([(str(n), uid, "x", "seat0", f"/s/{n}")
                                                    for n, (uid, _hint) in enumerate(hints)],))
            return GLib.Variant("(v)", (GLib.Variant("b", hints[int(path[3:])][1]),))
        here = types.SimpleNamespace(_logind=types.SimpleNamespace(call_sync=call_sync))
        return service.KeyringService._screen_locked(here)

    def test_only_ones_own(self):
        me, other = os.getuid(), os.getuid() + 1
        self.assertTrue(self.locked([(other, False), (me, False), (me, True)]))
        self.assertFalse(self.locked([(other, True), (me, False)]))
        self.assertTrue(self.locked([(me, False)], fails=True))
        self.assertFalse(service.KeyringService._screen_locked(types.SimpleNamespace(_logind=None)))


class AutomaticSignInTests(ServiceCase):
    autologin = True

    def slots(self, key="old", seal=b"broken", password="login"):
        autounlock.write_private(autounlock.credential_path(), seal)
        autounlock.write_private(autounlock.wrap_path(), autounlock.wrap_key(key, password, changed=0))

    def test_a_broken_seal_asks_once_and_is_mended(self):
        self.slots()
        self.start()
        app = self.daemon.portal()
        self.sheet().type("login")
        self.until(lambda: app.got == "secret" and not Sheet.up)
        self.assertEqual(self.unseal(), self.daemon.password)

    def test_a_good_seal_answers_the_question_itself(self):
        self.slots(seal=b"sealed:old")
        self.start()
        app = self.daemon.portal()
        self.until(lambda: app.got == "secret")
        self.assertFalse(Sheet.up)

    def test_at_the_start_of_the_session_too(self):
        self.slots(seal=b"sealed:old")
        app = self.daemon.portal()
        with mock.patch.object(ready, "SEAL_WAIT_SECONDS", 3):
            self.assertTrue(ready._opened_by_seal(self.daemon, self.daemon.prompter, 3))
        self.assertEqual(app.got, "secret")

    def test_a_seal_refused_at_the_start_still_gets_the_sheet(self):
        self.slots(seal=b"sealed:other")
        app = self.daemon.portal()
        self.assertFalse(ready._opened_by_seal(self.daemon, self.daemon.prompter, 0.5))
        self.start()
        self.sheet().type("login")
        self.until(lambda: app.got == "secret")

    def test_start_fresh_keeps_the_old_set_and_frees_the_daemon_first(self):
        self.slots()
        self.start()
        first, second = self.daemon.portal(), self.daemon.portal()
        self.sheet().fresh()
        self.until(lambda: not Sheet.up, said="the new set")
        self.assertEqual(first.got, "no")
        kept = [p for p in self.file.parent.iterdir() if ".kept-" in p.name]
        self.assertEqual([p.read_bytes() for p in kept], [b"GnomeKeyring\n\r\0\nold"])
        self.assertEqual(self.unseal(), self.daemon.password)
        self.assertIsNone(self.daemon.stopped_at)

    def test_start_fresh_that_cannot_be_moves_nothing(self):
        self.slots()
        self.start()
        self.daemon.portal()
        sheet = self.sheet()
        with mock.patch.object(service.KeyringService, "_decline_for_login", lambda _self: False):
            sheet.fresh()
            self.until(lambda: sheet.said == "unavailable")
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["login.keyring"])
        self.assertEqual(self.file.read_bytes(), b"GnomeKeyring\n\r\0\nold")
        self.assertEqual(self.daemon.keys, ["old"])


class NothingIsLostTests(ServiceCase):
    autologin = True

    def test_nothing_is_made_or_moved_while_it_is_stopped(self):
        autounlock.write_private(autounlock.credential_path(), b"broken")
        self.daemon.portal()
        self.assertEqual(autounlock.ensure(self.daemon, wait=0.1), autounlock.Result.ASKING)
        with mock.patch.object(autounlock, "tv", lambda: True):
            self.assertEqual(autounlock.ensure(self.daemon, wait=0.1), autounlock.Result.ASKING)
        for work in (lambda: autounlock.start_fresh_on_device(self.daemon),
                     lambda: repair.start_again("login", self.daemon, verify=lambda _p: True),
                     lambda: repair.unlock_when_used("old", self.daemon)):
            with self.assertRaises(NoAnswer):
                work()
        self.assertEqual(self.file.read_bytes(), b"GnomeKeyring\n\r\0\nold")
        self.assertEqual(self.daemon.keys, ["old"])

    def test_a_change_nobody_confirmed_keeps_the_key_it_may_have_moved_to(self):
        real = self.daemon.change_password

        def change(old, new, path=None):
            real(old, new)
            if new not in ("old",) and new == self.daemon.password and old != new:
                raise NoAnswer("went away before it said so")
        self.daemon.change_password = change
        with self.assertRaises(NoAnswer):
            repair.enable_auto_unlock("old", self.daemon, verify=lambda _p: True)
        moved_to = self.daemon.password
        self.assertNotEqual(moved_to, "old")
        self.daemon.change_password = real
        self.daemon.locked = True
        # Trying again with the old password must not write over the only key that opens it.
        repair.enable_auto_unlock("old", self.daemon, verify=lambda _p: True)
        self.daemon.locked = True
        self.assertEqual(autounlock.open_with_slots(self.daemon, self.unseal), autounlock.Result.UNLOCKED)
        self.assertEqual(self.daemon.password, moved_to)

    def test_a_new_set_nobody_confirmed_puts_the_old_one_back(self):
        def create(_password, label="login"):
            raise NoAnswer("nothing came")
        self.daemon.create_login = create
        self.assertEqual(autounlock.start_fresh_on_device(self.daemon), autounlock.Result.SEAL_UNUSABLE)
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["login.keyring"])
        # And where it stays without an answer: the same, with the new key kept.
        with mock.patch.object(self.daemon, "answers", lambda: False), self.assertRaises(NoAnswer):
            autounlock.start_fresh_on_device(self.daemon)
        self.assertEqual(self.file.read_bytes(), b"GnomeKeyring\n\r\0\nold")
        self.assertTrue(autounlock.pending(autounlock.credential_path()).exists())


class LetGoTests(unittest.TestCase):
    """The service was killed with a question open: the unit has gnome-keyring told "no"."""

    def test_each_question_is_told_no(self):
        told = []

        def call_sync(_name, path, _iface, method, params, *_rest):
            if method == "Introspect":
                return GLib.Variant("(s)", ('<node><node name="p1"/><node name="p2"/></node>',))
            told.append((path, method, params.unpack()))
            return None
        self.assertEqual(asked.let_go(types.SimpleNamespace(call_sync=call_sync)), 2)
        self.assertEqual(told, [(f"/org/gnome/keyring/Prompt/{name}", "PromptReady", ("no", {}, ""))
                                for name in ("p1", "p2")])

    def test_only_where_it_is_stopped_at_one(self):
        for answers in (True, False):
            with mock.patch("luma_keyring.secrets.Keyring", lambda **_k: types.SimpleNamespace(answers=lambda: answers)), \
                    mock.patch.object(asked, "let_go") as let_go:
                self.assertEqual(cli.dispatch(["luma-keyring", "--let-go"]), 0)
            self.assertEqual(let_go.called, not answers)

    def test_the_unit_does_it_after_every_end_but_its_own(self):
        unit = Path(__file__).resolve().parents[1] / "data/systemd/luma-keyring.service"
        line = next(line for line in unit.read_text().splitlines() if line.startswith("ExecStopPost=-"))
        command = [word.replace("$$", "$").replace("/usr/libexec/luma-keyring", "echo") if n else "sh"
                   for n, word in enumerate(shlex.split(line.partition("=-")[2]))]
        for code, status, told in (("exited", "0", ""), ("exited", "1", "--let-go"), ("killed", "KILL", "--let-go"),
                                   ("dumped", "SEGV", "--let-go")):
            done = subprocess.run(command, env={**os.environ, "EXIT_CODE": code, "EXIT_STATUS": status},
                                  capture_output=True, text=True, check=True)
            self.assertEqual(done.stdout.strip(), told, (code, status))


class DoorTests(unittest.TestCase):
    def test_a_connection_not_let_in_yet(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, XDG_RUNTIME_DIR="/run/user/7"):
            table = Path(folder, "unix")
            listening = "0000000000000000: 00000002 00000000 00010000 0001 01 4711 /run/user/7/keyring/control\n"
            let_in = "0000000000000000: 00000003 00000000 00000000 0001 03 4712 /run/user/7/keyring/control\n"
            waits = "0000000000000000: 00000002 00000000 00000000 0001 02 0 /run/user/7/keyring/control\n"
            other = "0000000000000000: 00000002 00000000 00000000 0001 02 0 /run/user/7/bus\n"
            table.write_text("Num       RefCount Protocol Flags    Type St Inode Path\n" + listening + let_in + other)
            self.assertFalse(asked.someone_at_the_door(table))
            table.write_text(listening + waits)
            self.assertTrue(asked.someone_at_the_door(table))
            self.assertFalse(asked.someone_at_the_door(Path(folder, "none")))


if __name__ == "__main__":
    unittest.main()
