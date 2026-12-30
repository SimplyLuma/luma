# SPDX-License-Identifier: GPL-3.0-only
"""A slow start waits as long as its engine lives, and shows itself meanwhile."""
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import gi
gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, GLib, Gtk
from browser_services import BrowserServices
from command_timeout import EngineCommandTimeout
from engine_pipe import EnginePipe, run_patiently
from native_start import SIGN_INS, STARTING, STOPPED, SignInsNotice, StartNotice, finish
from native_windows import NativeWindows


def pipe(patient):
    engine = EnginePipe.__new__(EnginePipe)
    engine.patient, engine.pending, engine.lock = patient, {}, threading.Lock()
    engine.future = Future()
    engine.future.command_id = 1
    engine.request = lambda *_: engine.future
    engine.process = SimpleNamespace(poll=lambda: None)
    return engine


class PatienceTest(unittest.TestCase):
    def test_a_starting_engine_is_waited_for_past_the_deadline(self):
        engine = pipe(True)
        threading.Timer(1.3, lambda: engine.future.set_result({'targetId': 'T'})).start()
        self.assertEqual(engine.call('Target.createTarget', timeout=.05), {'targetId': 'T'})

    def test_a_dead_engine_ends_the_wait(self):
        engine = pipe(True)
        threading.Timer(.1, lambda: engine.future.set_exception(RuntimeError('Viola engine pipe closed'))).start()
        with self.assertRaisesRegex(RuntimeError, 'pipe closed'):
            engine.call('Target.createTarget', timeout=.05)

    def test_a_running_browser_keeps_its_deadline(self):
        engine = pipe(False)
        with self.assertRaises(EngineCommandTimeout):
            engine.call('Page.reload', timeout=.05)

    def test_the_deadline_is_back_when_the_start_is_over(self):
        engine = pipe(True)
        threading.Timer(.2, lambda: setattr(engine, 'patient', False)).start()
        with self.assertRaises(EngineCommandTimeout):
            engine.call('Page.reload', timeout=.05)

    def test_the_first_window_is_waited_for_and_a_dead_engine_is_not(self):
        code = [None]
        windows = SimpleNamespace(ready=threading.Condition(), primary_description=None,
            engine=SimpleNamespace(patient=True, process=SimpleNamespace(poll=lambda: code[0])))
        with patch('native_windows.time.monotonic', side_effect=iter(range(0, 10 ** 6, 100)).__next__):
            timer = threading.Timer(1.2, lambda: setattr(windows, 'primary_description', {'window_id': 1}))
            timer.start()
            self.assertEqual(NativeWindows.wait_primary(windows), {'window_id': 1})
        windows.primary_description, code[0] = None, 9
        with self.assertRaisesRegex(RuntimeError, 'ended before its first window'):
            NativeWindows.wait_primary(windows)

    def test_the_first_state_is_waited_for_and_a_closed_pipe_is_not(self):
        engine = SimpleNamespace(on_event=None, patient=True, pipe_closed=False)
        services = BrowserServices(engine, lambda _state: None)
        threading.Timer(.2, lambda: setattr(services, 'state', {'tabs': []})).start()
        self.assertEqual(services.wait_state(bool, timeout=0), {'tabs': []})
        engine.pipe_closed = True
        with self.assertRaisesRegex(RuntimeError, 'pipe closed'):
            services.wait_state(lambda _state: False, timeout=0)

    def test_a_link_given_at_the_start_waits_for_the_engine(self):
        engine = pipe(True)
        threading.Timer(1.5, lambda: setattr(engine, 'patient', False)).start()
        began = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            run_patiently(engine, [sys.executable, '-c', 'import time; time.sleep(30)'], timeout=.1)
        self.assertGreater(time.monotonic() - began, 1.5)


class Window:
    def __init__(self):
        self.presented, self.visible, self.controllers, self.closed = 0, False, [], 0
    def present(self): self.presented += 1; self.visible = True
    def set_visible(self, visible): self.visible = visible
    def add_controller(self, controller): self.controllers.append(controller)
    def remove_controller(self, controller): self.controllers.remove(controller)
    def close(self): self.closed += 1


class StartNoticeTest(unittest.TestCase):
    def setUp(self):
        self.window, self.left = Window(), []
        self.layers = Gtk.Overlay(child=Gtk.Box())
        self.notice = StartNotice(self.window, self.layers, lambda: self.left.append(True), delay=60000)
        self.addCleanup(self.notice.end_timer)

    def shown(self):
        return self.notice.cover.state.heading.get_label() if self.notice.cover else None

    def test_an_ordinary_start_shows_nothing_of_it(self):
        self.notice.ready()
        self.assertEqual((self.shown(), self.window.presented, self.notice.timer), (None, 0, 0))
        self.notice.show()
        self.assertFalse(self.notice.failed())
        self.assertFalse(self.notice.close())
        self.assertEqual(self.window.presented, 0)

    def test_a_slow_start_opens_the_window_and_leaves_no_trace(self):
        self.notice.end_timer()
        self.notice.due()
        self.assertEqual((self.shown(), self.window.presented), (STARTING[0], 1))
        self.assertEqual(len(self.window.controllers), 1)
        self.assertFalse(self.layers.get_child().get_visible())
        self.notice.ready()
        self.assertEqual((self.shown(), self.window.controllers), (None, []))
        self.assertTrue(self.layers.get_child().get_visible())
        self.assertIs(self.layers.get_last_child(), self.layers.get_child())

    def test_shortcuts_wait_and_the_window_can_be_closed(self):
        self.notice.show()
        self.assertTrue(self.notice.key(None, Gdk.KEY_t, 0, Gdk.ModifierType.CONTROL_MASK))
        self.assertEqual(self.window.closed, 0)
        self.notice.key(None, Gdk.KEY_w, 0, Gdk.ModifierType.CONTROL_MASK)
        self.assertEqual(self.window.closed, 1)
        self.assertTrue(self.notice.close())
        self.assertTrue(self.notice.close())
        self.assertEqual((self.left, self.window.visible), ([True], False))
        self.assertFalse(self.notice.failed())     # nobody is left to tell

    def test_an_engine_that_ended_is_said_until_the_window_is_closed(self):
        self.assertTrue(self.notice.failed())
        self.assertTrue(self.notice.failed())
        self.assertEqual((self.shown(), self.notice.cover.spinner.get_visible()), (STOPPED[0], False))
        self.assertFalse(self.notice.key(None, Gdk.KEY_Tab, 0, Gdk.ModifierType(0)))
        self.assertTrue(self.notice.close())
        self.assertEqual(self.left, [True])

    def test_the_window_answers_while_the_engine_starts(self):
        ticks = []
        source = GLib.timeout_add(10, lambda: ticks.append(1) or True)
        with ThreadPoolExecutor(1) as pool:
            self.assertEqual(finish(pool.submit(lambda: time.sleep(.2) or 'engine')), 'engine')
            with self.assertRaisesRegex(RuntimeError, 'no display'):
                def fail(): raise RuntimeError('no display')
                finish(pool.submit(fail))
        GLib.source_remove(source)
        self.assertGreater(len(ticks), 3)


class SignInsNoticeTest(unittest.TestCase):
    """A page that waits for locked passwords says so; nothing else changes."""
    def setUp(self):
        self.asked, self.private = [], []
        def request(method, params, session):
            self.asked.append((method, session, Future()))
            return self.asked[-1][2]
        self.windows = SimpleNamespace(contexts={}, engine=SimpleNamespace(request=request))
        self.add(1), self.add(2, incognito=True)
        self.notice = SignInsNotice(self.windows, delay=60000)
        self.notice.start()
        self.addCleanup(self.notice.end)

    def add(self, identity, **state):
        window = SimpleNamespace(page_notice=Adw.Bin(visible=False),
                                 _new_private_window=lambda: self.private.append(identity))
        self.windows.contexts[identity] = {'window': window, 'closed': False,
            'services': SimpleNamespace(state=state, sessions={'sidebar': 'S%d' % identity})}
        return window

    def shown(self):
        return [identity for identity, context in self.windows.contexts.items()
                if context['window'].page_notice.get_visible()]

    def settle(self):
        while GLib.MainContext.default().iteration(False):
            pass

    def test_open_passwords_show_nothing(self):
        self.assertEqual(self.asked[0][:2], ('Network.getCookies', 'S1'))
        self.asked[0][2].set_result({'cookies': []})
        self.settle()
        self.assertTrue(self.notice.over)
        self.assertEqual((self.shown(), self.notice.timer), ([], 0))

    def test_locked_passwords_are_said_until_they_open(self):
        GLib.source_remove(self.notice.timer)
        self.notice.due()
        self.assertEqual(self.shown(), [1])       # a private window has nothing to wait for
        cover = self.windows.contexts[1]['window'].page_notice.get_child()
        self.assertEqual(cover.state.heading.get_label(), SIGN_INS[0])
        cover.state.primary_button.emit('clicked')
        self.assertEqual(self.private, [1])
        self.add(3)
        self.notice.sync()
        self.assertEqual(self.shown(), [1, 3])
        self.asked[0][2].set_result({'cookies': []})
        self.settle()
        self.assertEqual(self.shown(), [])
        self.assertIsNone(self.windows.contexts[1]['window'].page_notice.get_child())
        self.add(4)
        self.notice.sync()
        self.assertEqual(self.shown(), [])

    def test_a_closed_window_does_not_end_the_wait_of_the_others(self):
        self.add(3)
        del self.windows.contexts[1]
        self.asked[0][2].set_exception(RuntimeError('Session with given id not found'))
        self.settle()
        self.assertFalse(self.notice.over)
        self.assertEqual(self.asked[1][:2], ('Network.getCookies', 'S3'))

    def test_an_engine_without_an_answer_ends_it(self):
        self.asked[0][2].set_exception(RuntimeError('Viola engine pipe closed'))
        self.settle()
        self.assertTrue(self.notice.over)


if __name__ == '__main__':
    unittest.main()
