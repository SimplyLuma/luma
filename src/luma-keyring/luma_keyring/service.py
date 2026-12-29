# SPDX-License-Identifier: MPL-2.0
"""The session service: look once, and say nothing unless something needs a saved password.

At the start of a session the keyring is still settling -- PAM unlocks it a
moment after the session starts -- so the check waits for that to finish
before deciding anything. Nothing is ever told at sign-in: the keyring
follows the password and the way the account signs in by itself, at the
password sign-in and at a password change (pam_luma_keyring.so,
autounlock.pam_login, autounlock.pam_rewrap), and an automatic sign-in
without a seal is sealed without asking (autounlock.ensure).

If the login keyring is still locked after all that, only a password can
open it (a seal that no longer opens, a keyring on a password this account
no longer uses). The service then becomes the keyring prompter and waits:
when something needs a saved password, it asks once, in its own sheet, in
plain words (repair.unlock_when_used), and the answer also makes sure the
question does not come back.

A password typed at the lock screen can still open it before that, and then
nobody is asked at all (autounlock.screen_unlocked, which says "settled").

It holds the prompter from the session's first moments: the unit is ordered
before the graphical session is reached and decides before GTK is even
loaded, so no app's prompt comes up anywhere else. Only a TV never enrolled,
whose screen nobody unlocks, shows the sheet at the start (see first_unlock
and sheet). It tells systemd it is ready once that sheet is up, or straight
away when there is nothing to show, and never later than READY_BOUND_SECONDS.
"""

from __future__ import annotations

import logging
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from . import autounlock  # noqa: E402
from .ready import READY_BOUND_SECONDS, decide, notify_ready  # noqa: E402
from .secrets import Keyring, KeyringError  # noqa: E402
from .state import SETTLE_SECONDS, State, read  # noqa: E402

__all__ = ("KeyringService", "main")

log = logging.getLogger("luma-keyring")

APP_ID = "org.projectluma.Keyring"
# How long the sheet waits for a prompter that cannot be replaced (a prompt
# gcr-prompter is showing) before it shows anyway.
GATE_WAIT_SECONDS = 5
# After the first unlock, how long the sheet stays the keyring prompter with nothing asked.
RELEASE_GRACE_SECONDS = 6
# The use-time sheet's line, under "Unlock your saved passwords"; and the one once it is
# known that the password in use now does not open them.
USE_LINE = "Type the password or PIN you use on {noun}."
OLDER_LINE = ("They were saved with an older password or PIN. If you don't know it, start fresh: "
              "the old ones stay on {noun}, locked.")

class KeyringService(Adw.Application):
    def __init__(self, ask_first: bool = False, prompter=None) -> None:
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._keyring = Keyring()
        self._window = None
        self._checked = False
        self._ask_first = ask_first
        self._prompter = prompter
        self._gate_tries = 0
        self._draining: str | None = None   # the sheet's password, only while answering held prompts
        self._parked: list = []             # prompts the sheet's password did not open (another keyring)
        self._prompt_sheet = None
        self._first_pending = ask_first      # the first-unlock sheet is still to come or up
        self._ask_on_use = False             # locked; the sheet comes with the first prompt for it
        self._holding_for_use = False        # the prompter is held for that
        self._declined = False               # the sheet was closed: not asked again this session
        self._fresh = False                  # started fresh: prompts for the old keyring end
        self._seal_tried = False             # the device seal had its turn before any question
        if prompter is not None:
            self._adopt(prompter)

        self.add_action_entries([
            ("open", lambda *_: self._open_window()),
            ("settled", lambda *_: self._settled()),
        ])

    # -- lifetime ---------------------------------------------------------
    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self.hold()
        GLib.timeout_add_seconds(READY_BOUND_SECONDS, notify_ready)
        if self._ask_first:
            self._checked = True
            GLib.idle_add(self._first_unlock)
        else:
            notify_ready()
            if self._prompter is not None:
                # Locked at the session's start: prompts wait here from the first one on.
                self.hold()
                self._hold_for_use()
            GLib.timeout_add_seconds(SETTLE_SECONDS, self._check)

    def do_activate(self) -> None:
        # Activated by hand: show the window.
        self._open_window()

    # -- the first unlock ---------------------------------------------------
    def _adopt(self, prompter) -> None:
        prompter.on_request = self._on_prompt
        prompter.on_closed = self._on_prompt_closed

    def _first_unlock(self, by_hand: bool = False) -> bool:
        """The sheet, as the session's keyring prompter while the keyring is locked.

        At session start only when should_ask(); by hand (the keyring page
        opened on an automatic sign-in that does not unlock by itself yet)
        also when it is already unlocked, to turn automatic unlock on.
        """
        from .first_unlock import is_automatic, should_ask

        locked = read(self._keyring).state is State.LOCKED
        if locked and self._prompter is None:
            from .prompter import LumaPrompter

            prompter = LumaPrompter()
            if prompter.take(replace=True):
                self._prompter = prompter
                self._adopt(prompter)
        wanted = should_ask(self._keyring) or (
            by_hand and autounlock.is_autologin() and not is_automatic()
            and read(self._keyring).state in (State.LOCKED, State.UNLOCKED))
        if not wanted:
            self._first_unlock_done(None)
            return GLib.SOURCE_REMOVE
        from .sheet import UnlockSheet, Use

        self._first_pending = True
        self._window = UnlockSheet(self, Use.FIRST, self._keyring, work=self._unlock_work,
                                   on_done=self._first_unlock_done)
        self._window.connect("close-request", self._closed)
        self._window.present()
        notify_ready()
        return GLib.SOURCE_REMOVE

    # -- prompts held while the sheet asks -----------------------------------
    def _unlock_work(self, password: str, automatic: bool):
        """The sheet's Unlock (on its thread): open the keyring, answer what waits, enrol."""
        from . import first_unlock, repair
        from .first_unlock import Kind, Result

        opened = first_unlock.unlock(password, False, self._keyring)
        if opened.kind is not Kind.UNLOCKED or self._prompter is None:
            if opened.kind is Kind.UNLOCKED and automatic:
                return first_unlock.unlock(password, True, self._keyring)
            return opened
        # Every prompt that waits (an app that asked meanwhile) is answered with the same
        # password, through the secret exchange, before the keyring moves to its device key.
        self._answer_waiting(password)
        if not automatic:
            return Result(Kind.UNLOCKED)
        if first_unlock.login_password_differs(password):
            return Result(Kind.NEEDS_LOGIN_PASSWORD, "")
        outcome = repair.enable_auto_unlock(password, self._keyring)
        if outcome.ok:
            return Result(Kind.AUTOMATIC, repair.password_quality_note(password).strip())
        return Result(Kind.UNLOCKED_ONLY, "They're unlocked for now, but can't unlock "
                                          "automatically yet. " + outcome.message)

    def _answer_waiting(self, secret: str) -> None:
        """Answer every prompt waiting for the login keyring with `secret` (on the sheet's thread)."""
        import threading
        import time

        done = threading.Event()
        GLib.idle_add(self._drain_start, secret)
        quiet_since = time.monotonic()
        # Up to two minutes: another keyring's question, answered meanwhile in its own
        # sheet, holds the queue; the password stays in this process's memory only.
        deadline = quiet_since + 120
        while time.monotonic() < deadline:
            pending = self._prompter.pending()
            busy = any(r not in self._parked for r in pending) or any(
                r is self._prompter.active for r in self._parked)
            if busy:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since > 0.8:
                break
            time.sleep(0.1)
        GLib.idle_add(lambda: (self._drain_stop(), done.set(), False)[2])
        done.wait(5)

    def _drain_start(self, password: str) -> bool:
        self._draining = password
        for request in self._prompter.pending():
            self._on_prompt(request)
        return GLib.SOURCE_REMOVE

    def _drain_stop(self) -> None:
        self._draining = None

    def _on_prompt(self, request) -> None:
        """A prompt from gnome-keyring is waiting for its answer."""
        if self._holding_for_use and self._window is None and self._draining is None and request.waiting \
                and request.answers == 0 and request.kind == "password":
            if read(self._keyring).state is not State.LOCKED:
                # Asked while it was locked, and it was opened since: the key answers.
                self._answer_with_key()
                return
            if self._declined:
                request.answer(None)
                return
            if self._ask_on_use and not self._seal_tried and autounlock.has_seal():
                # The session's first moments: the seal may be opening it right now.
                self._try_seal(request)
                return
            if self._ask_on_use:
                # Something needs a saved password, and only a password opens them: ask now.
                self._ask_on_use = False
                self._ask_for_use()
                return
        if not request.waiting or request in self._parked:
            if request is getattr(self._prompt_sheet, "_request", None) and request.waiting:
                self._prompt_sheet.prompt_again(request)
            return
        if self._draining is not None and request.kind == "password" and request.answers == 0:
            request.answer(self._draining)
            return
        if self._fresh and self._draining is not None:
            request.answer(None)  # it asked for the keyring that was put aside
            return
        if self._draining is not None or request.answers > 0 or (self._window is None and not self._first_pending):
            # Not opened by the sheet's password (another keyring, a key), or asked
            # when no sheet is up: it gets a sheet of its own, once the first is done.
            self._parked.append(request)
            self._show_parked(over_first=self._draining is not None)
        # Otherwise it waits: the first-unlock sheet is up, and its Unlock answers it.

    def _on_prompt_closed(self, request) -> None:
        if request in self._parked:
            self._parked.remove(request)
        if self._prompt_sheet is not None and self._prompt_sheet._request is request:
            sheet, self._prompt_sheet = self._prompt_sheet, None
            sheet._finish(None)
        self._show_parked()

    def _show_parked(self, over_first: bool = False) -> None:
        if self._prompt_sheet is not None or (self._window is not None and not over_first):
            return
        waiting = [r for r in self._parked if r.waiting and not r.closed]
        if not waiting:
            self._maybe_release()
            return
        from .sheet import UnlockSheet, Use

        self.hold()
        self._prompt_sheet = UnlockSheet(self, Use.PROMPT, self._keyring, request=waiting[0],
                                         on_done=lambda _r: self.release())
        self._prompt_sheet.present()

    def _maybe_release(self) -> None:
        """Back to the Shell once nothing here has waited for an answer for a while.

        gnome-keyring asks one keyring at a time: a question for another keyring
        can come seconds after the first unlock. Holding the name a little longer
        lets it come here, to the same sheet, rather than to the Shell.
        """
        if self._prompter is None or self._window is not None or self._prompt_sheet is not None:
            return
        if self._holding_for_use:
            return  # still locked: its prompts are answered here for as long as that lasts
        if self._prompter.pending():
            return
        if getattr(self, "_release_timer", 0):
            return  # already counting down
        self.hold()

        def release() -> bool:
            self._release_timer = 0
            if self._prompter is not None and not self._prompter.pending() and self._prompt_sheet is None \
                    and self._window is None:
                self._prompter.release()
                self._prompter = None
                log.info("keyring prompts go to the Shell again")
                if self._checked:
                    GLib.idle_add(self._done)
            self.release()
            return GLib.SOURCE_REMOVE
        self._release_timer = GLib.timeout_add_seconds(RELEASE_GRACE_SECONDS, release)

    def _first_unlock_done(self, result) -> None:
        from .first_unlock import Kind

        log.info("first unlock: %s", result.kind.value if result else "cancelled")
        if self._prompter is not None:
            if result is None or not result.unlocked:
                # Cancelled: what waits for the login keyring is cancelled with it, by the
                # person's choice; anything else still gets its own sheet.
                for request in self._prompter.pending():
                    if request.waiting and request not in self._parked:
                        request.answer(None)
            self.hold()

            def after() -> bool:
                self._show_parked()
                self.release()
                return GLib.SOURCE_REMOVE
            GLib.idle_add(after)
        self._first_pending = False
        self._fresh = False
        if self._holding_for_use and (result is None or not result.unlocked):
            # Not now: apps are told "locked" for this session, without another question.
            self._declined = True
            self.hold()  # the sheet's close gives back the one it held
            return
        if self._holding_for_use:
            self._holding_for_use = False
            self.hold()
            GLib.idle_add(lambda: (self._maybe_release(), self.release(), False)[2])
        if result is not None and result.kind is Kind.AUTOMATIC and result.message:
            notification = Gio.Notification.new("Your saved passwords unlock by themselves now")
            notification.set_body(result.message)
            self.send_notification("login-keyring-weak-password", notification)
        notify_ready()
        if self._window is None:
            self._done()

    # -- a TV that started its saved passwords afresh (autounlock.start_fresh_on_device)
    def _say_started_fresh(self) -> None:
        marker = autounlock.started_fresh_marker()
        if not marker.exists():
            return
        try:
            marker.unlink()
        except OSError:
            return
        notification = Gio.Notification.new("Saved passwords started fresh")
        notification.set_body(
            "The old ones were locked with a password this TV can't ask for, so it "
            "started a new set that opens by itself. The old set is kept on this TV.")
        notification.set_priority(Gio.NotificationPriority.NORMAL)
        self.send_notification("login-keyring-started-fresh", notification)

    # -- the check --------------------------------------------------------
    def _check(self) -> bool:
        self._checked = True
        reading = read(self._keyring)
        log.info("login keyring: %s", reading.sentence)
        autologin = autounlock.is_autologin()
        if autologin and reading.state is State.LOCKED and autounlock.tv():
            # A TV never asks for a password (a remote cannot type one): the device seal
            # opens the keyring, or the TV starts a fresh one sealed to it.
            log.info("login keyring on a TV: %s", autounlock.ensure(self._keyring))
            reading = read(self._keyring)
        elif reading.state in (State.LOCKED, State.NO_KEYRING):
            # Nothing in it, or none at all: made anew on a sealed key, nobody asked.
            result = autounlock.ensure(self._keyring, settled=True)
            if result in (autounlock.Result.STARTED_FRESH, autounlock.Result.CREATED,
                          autounlock.Result.UNLOCKED):
                log.info("login keyring: %s", result)
                reading = read(self._keyring)
        self._say_started_fresh()
        sealed = autounlock.credential_path().exists()
        if autounlock.tv() and reading.state is State.LOCKED:
            # Nothing could open or replace it (no seal possible). A remote cannot type a
            # password, so no keyboard dialog may appear: hold the system prompter for the
            # session and decline its prompts (apps read that as "locked", never "signed out").
            log.warning("login keyring on a TV: still locked; keyring prompts are declined for this session")
            from .prompt_gate import PromptGate
            self._tv_gate = PromptGate()
            if not self._tv_gate.take():
                self._done()
            return False

        if reading.state is State.LOCKED:
            # Nothing opened it at sign-in, and only a password can now: asked
            # when something needs a saved password, never at sign-in.
            if not self._holding_for_use:
                self._hold_for_use()
            else:
                self._done()  # held since the start
            return GLib.SOURCE_REMOVE
        if self._holding_for_use:
            self._settled()
        if reading.state is State.UNLOCKED and sealed and autounlock.wrap_is_stale():
            # The password changed where the PAM module did not see it. The seal
            # keeps opening the keyring; the next password sign-in or change
            # writes the recovery copy again. Nothing to ask.
            log.info("login keyring: the recovery copy is on an older password")
        self._done()
        return GLib.SOURCE_REMOVE

    def _hold_for_use(self) -> None:
        """Be the keyring prompter while the login keyring is locked, and ask at the first use."""
        from .prompter import LumaPrompter

        if self._prompter is None:
            prompter = LumaPrompter()
            if not prompter.take(replace=True):
                log.info("login keyring locked; the keyring prompter could not be taken")
                self._done()
                return
            self._prompter = prompter
            self._adopt(prompter)
        log.info("login keyring locked; asked for when something needs a saved password")
        self._holding_for_use = True
        self._ask_on_use = True
        for request in self._prompter.pending():
            self._on_prompt(request)
            if not self._ask_on_use:
                break

    def _try_seal(self, request) -> None:
        """The device seal before any question; then the prompt is looked at again."""
        import threading

        self._seal_tried = True
        self.hold()

        def again() -> bool:
            self._on_prompt(request)
            self.release()
            return GLib.SOURCE_REMOVE

        def run() -> None:
            try:
                autounlock.open_with_slots(self._keyring)
            except (OSError, KeyringError) as error:
                log.info("the device seal: %s", error)
            GLib.idle_add(again)

        threading.Thread(target=run, name="luma-keyring-seal", daemon=True).start()

    def _settled(self) -> None:
        """The login keyring was opened since (the lock screen's password, the device key)."""
        if not self._holding_for_use or read(self._keyring).state is not State.UNLOCKED:
            return
        if self._window is not None:
            from .first_unlock import Kind, Result

            if self._window.busy:
                return  # its own answer is on its way
            self._window._finish(Result(Kind.UNLOCKED))
        self._answer_with_key()

    def _answer_with_key(self) -> None:
        """Answer what waits with the key the keyring is on, then let the prompter go."""
        import threading

        self._ask_on_use = False
        self._first_pending = False
        self.hold()

        def let_go() -> bool:
            if self._holding_for_use:
                self._holding_for_use = False
                self._maybe_release()
                self.release()
            self.release()
            return GLib.SOURCE_REMOVE

        def run() -> None:
            from . import repair

            secret = repair.device_key(self._keyring)
            if secret is not None and self._prompter is not None and self._prompter.pending():
                self._answer_waiting(secret)
            GLib.idle_add(let_go)

        threading.Thread(target=run, name="luma-keyring-answer", daemon=True).start()

    def _ask_for_use(self) -> None:
        from .sheet import UnlockSheet, Use

        self._first_pending = True
        self._window = UnlockSheet(self, Use.FIRST, self._keyring, work=self._use_work,
                                   on_done=self._first_unlock_done)
        from .first_unlock import device_noun
        from .login import signed_in_with_password

        noun = device_noun()
        older = autounlock.password_tried_path().exists() or signed_in_with_password()
        self._window.ask_password_only(USE_LINE.format(noun=noun), OLDER_LINE.format(noun=noun),
                                       self._fresh_work, fresh_now=older)
        self._window.connect("close-request", self._closed)
        self._window.present()

    def _use_work(self, password: str, _automatic: bool):
        """The use-time sheet's Unlock (on its thread)."""
        from . import repair
        from .first_unlock import Kind, Result

        secret = repair.unlock_when_used(password, self._keyring)
        if secret is None:
            return Result(Kind.WRONG_PASSWORD, "That didn't unlock them.")
        if self._prompter is not None:
            self._answer_waiting(secret)
        return Result(Kind.UNLOCKED)

    def _fresh_work(self):
        """The use-time sheet's Start Fresh (on its thread): the old set is put aside, never deleted."""
        from .first_unlock import Kind, Result

        if autounlock.start_fresh_on_device(self._keyring) != autounlock.Result.STARTED_FRESH:
            return Result(Kind.UNAVAILABLE, "A new set couldn't be started right now. Nothing was changed.")
        autounlock.started_fresh_marker().unlink(missing_ok=True)  # chosen here, so known
        autounlock.note_wants_password(self._keyring)
        self._fresh = True
        from . import repair

        secret = repair.device_key(self._keyring)
        if secret is not None and self._prompter is not None:
            self._answer_waiting(secret)
        return Result(Kind.UNLOCKED)

    def _done(self) -> None:
        if self._window is None and self._prompt_sheet is None:
            if self._prompter is None:
                self.quit()  # looked once, and nothing is left to answer
            else:
                self.release()

    # -- the window -------------------------------------------------------
    def _open_window(self) -> None:
        if self._window is not None:
            self._window.present()
            return
        from .first_unlock import is_automatic

        if autounlock.is_autologin() and not is_automatic():
            # An automatic sign-in that does not unlock by itself yet: the
            # same sheet as at session start, switch on.
            self._first_unlock(by_hand=True)
            return
        # Otherwise the keyring's own page: its state and the switch.
        from .sheet import UnlockSheet, Use

        self._window = UnlockSheet(self, Use.MANAGE, self._keyring)
        self._window.connect("close-request", self._closed)
        self._window.present()

    def _closed(self, _window) -> bool:
        self._window = None
        GLib.idle_add(lambda: (self._show_parked(), False)[1])
        if self._checked:
            self.release()
        return False


def main(argv: list[str] | None = None, ask_first: bool | None = None, prompter=None) -> int:
    logging.basicConfig(level=logging.INFO, format="luma-keyring: %(message)s")
    argv = list(argv if argv is not None else sys.argv)
    from .cli import dispatch

    code = dispatch(argv)
    if code is not None:
        return code
    # The window takes passwords: no core dumps, no tracing.
    from .autounlock import no_core_dumps

    no_core_dumps()
    if ask_first is None:
        ask_first, prompter = decide(argv)
    return KeyringService(ask_first=ask_first, prompter=prompter).run(argv)
