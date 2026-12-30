# SPDX-License-Identifier: GPL-3.0-only
"""A page's link to an app: who asks, what is opened, and what is never opened."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk
import link_handler
import native_link
from native_footer import BAR_PROMPTS
from native_link import LinkPanel, NativeLinks, allowed, is_link_prompt, words

ASK = {'id': 'l1', 'type': 'link', 'url': 'slack://T1/magic?token=a%20b&x=1', 'scheme': 'slack',
       'site': 'slack.com', 'around': '', 'ask': True, 'remember': True}


class WordsTest(unittest.TestCase):
    def test_the_asking_site_and_the_app_are_named(self):
        self.assertEqual(words(ASK, 'Slack')[:2], ('Open Slack?', 'slack.com wants to open a link in Slack.'))
        self.assertEqual(words(dict(ASK, around='news.example'), 'Slack')[1],
                         'slack.com, inside news.example, wants to open a link in Slack.')
        self.assertEqual(words(dict(ASK, site=''), 'Slack')[1], 'This page wants to open a link in Slack.')
        self.assertEqual(words(ASK, '')[1], 'slack.com wants to open a “slack” link in the app for it.')
        self.assertEqual(words(dict(ASK, site='אבג.example'), 'Slack')[1],
                         '\u2068אבג.example\u2069 wants to open a link in Slack.')

    def test_only_links_to_apps_are_link_prompts(self):
        self.assertTrue(is_link_prompt(ASK))
        self.assertIn('link', BAR_PROMPTS)
        for other in (None, {'type': 'link'}, {'id': 'x', 'type': 'permission'}):
            self.assertFalse(is_link_prompt(other))

    def test_web_and_script_addresses_are_never_handed_over(self):
        self.assertTrue(allowed(ASK))
        self.assertTrue(allowed(dict(ASK, scheme='x-github-client', url='x-github-client://oauth?code=1')))
        for url in ('javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x', 'https://a.example/', 'chrome://viola/'):
            self.assertFalse(allowed(dict(ASK, url=url, scheme=url.split(':')[0])), url)
        self.assertFalse(allowed(dict(ASK, url='file:///etc/passwd')))      # not its own scheme
        self.assertFalse(allowed(dict(ASK, url='slack://a\nb')))
        self.assertFalse(allowed(dict(ASK, scheme='c', url='c:/windows')))


class PanelTest(unittest.TestCase):
    def panel(self, prompt=ASK, **options):
        self.now, self.answers = [0.0], []
        return LinkPanel(prompt, lambda *answer: self.answers.append(answer), clock=lambda: self.now[0], **options)

    def test_open_answers_once_and_not_to_a_click_meant_for_the_page(self):
        panel = self.panel(name='Slack')
        panel.accept_button.emit('clicked')
        self.assertEqual(self.answers, [])
        for self.now[0] in (.4, .8, 1.2):       # clicking fast never gets through
            panel.accept_button.emit('clicked')
        self.assertEqual(self.answers, [])
        self.now[0] = 1.8
        panel.accept_button.emit('clicked')
        panel.accept_button.emit('clicked')
        panel.cancel()
        self.assertEqual(self.answers, [('l1', 'allow')])

    def test_always_is_offered_only_with_the_engines_word_and_never_set(self):
        panel = self.panel()
        self.assertFalse(panel.check.checked)
        panel.check.toggle()
        self.assertFalse(panel.check.checked)           # too soon
        self.now[0] = 1
        panel.check.toggle()
        self.assertTrue(panel.check.checked)
        panel.accept()
        self.assertEqual(self.answers, [('l1', 'always')])
        self.assertIsNone(self.panel(dict(ASK, remember=False)).check)
        self.assertIsNone(self.panel(dict(ASK, site='')).check)

    def test_growing_and_coming_to_the_front_start_the_time_again(self):
        panel = self.panel()
        height = [100]
        panel.compute_bounds = lambda _window: (True, SimpleNamespace(get_y=lambda: 0, get_height=lambda: height[0]))
        panel.window = object()
        for self.now[0], height[0] in ((.2, 120), (.4, 140), (.6, 160)):
            self.assertTrue(panel.moved())
        self.now[0] = 1
        panel.accept()
        self.assertEqual(self.answers, [])
        self.now[0] = 1.6
        self.assertFalse(panel.moved())
        panel.watch = lambda: None
        panel.fronted()                                 # a page's popup closed above it
        panel.accept()
        self.assertEqual(self.answers, [])
        self.now[0] = 2.2
        panel.accept()
        self.assertEqual(self.answers, [('l1', 'allow')])

    def test_escape_and_the_checked_box_decline(self):
        panel = self.panel()
        self.now[0] = 1
        panel.check.toggle()
        self.assertTrue(panel._key(None, Gdk.KEY_Escape, 0, 0))
        self.assertEqual(self.answers, [('l1', 'dismiss')])

    def test_a_note_has_one_button(self):
        panel = self.panel({'id': 'n1', 'type': 'link-note', 'text': 'No app.'})
        self.assertIsNone(panel.accept_button)
        self.assertEqual(panel.cancel_button.get_label(), 'OK')


class Launcher:
    opened, error = [], None
    @classmethod
    def new(cls, uri):
        self = cls(); self.uri = uri; return self
    def launch(self, parent, _cancel, done):
        Launcher.opened.append(self.uri); done(self, None)
    def launch_finish(self, _result):
        if Launcher.error: raise Launcher.error


class LinksTest(unittest.TestCase):
    def setUp(self):
        Launcher.opened, Launcher.error = [], None
        patcher = patch.object(native_link.Gtk, 'UriLauncher', Launcher)
        patcher.start(), self.addCleanup(patcher.stop)
        self.sent, self.changes, self.looked = [], [], []
        host = SimpleNamespace(send=lambda channel, payload: self.sent.append((channel, payload['id'], payload['decision'])))
        self.links = NativeLinks(host, lambda: self.changes.append(1), lookup=self.lookup)
        self.found = (True, 'Slack', b'')
        self.links.look = lambda prompt: self.looked.append(prompt['id'])

    def lookup(self, _scheme):
        return self.found

    def ask(self, prompt=ASK):
        first = self.links.prompt(prompt)
        self.assertIsNone(first)                # not before the app is known
        self.links.known(prompt, self.found)
        return self.links.prompt(prompt)

    def test_open_hands_over_the_whole_address_once(self):
        self.assertIs(self.ask(), ASK)
        self.assertIs(self.links.prompt(ASK), ASK)
        self.assertEqual(self.looked, ['l1'])
        self.links.answer('l1', 'always')
        self.assertEqual(Launcher.opened, [ASK['url']])
        self.assertEqual(self.sent, [('permission:respond', 'l1', 'always')])
        self.assertIsNone(self.links.prompt(ASK))       # until the engine takes it back
        self.links.answer('l1', 'allow')
        self.assertEqual(len(Launcher.opened), 1)

    def test_cancel_opens_nothing(self):
        self.ask()
        self.links.answer('l1', 'dismiss')
        self.assertEqual((Launcher.opened, self.sent), ([], [('permission:respond', 'l1', 'dismiss')]))

    def test_without_an_app_one_sentence_and_the_page_goes_on(self):
        self.found = (False, '', b'')
        note = self.ask()
        self.assertEqual(note['type'], 'link-note')
        self.assertIn('“slack”', note['text'])
        self.assertEqual(self.sent, [('permission:respond', 'l1', 'dismiss')])
        self.assertIs(self.links.prompt(None), note)    # still readable when the engine is done
        self.links.answer(note['id'], 'dismiss')
        self.assertIsNone(self.links.prompt(None))
        self.assertEqual(len(self.sent), 1)

    def test_decided_before_opens_without_a_question(self):
        mail = dict(ASK, id='l2', scheme='mailto', url='mailto:a@b.example?subject=x', ask=False)
        self.assertIsNone(self.links.prompt(mail))
        self.assertIsNone(self.links.prompt(mail))
        self.assertEqual((Launcher.opened, self.looked), ([mail['url']], []))
        self.assertEqual(self.sent, [('permission:respond', 'l2', 'allow')])

    def test_a_forbidden_address_is_declined_unseen(self):
        self.assertIsNone(self.links.prompt(dict(ASK, scheme='file', url='file:///etc/passwd', ask=False)))
        self.assertEqual((Launcher.opened, self.sent), ([], [('permission:respond', 'l1', 'dismiss')]))

    def test_a_sites_own_question_comes_before_a_note(self):
        self.links.say('One sentence.')
        login = {'id': 's1', 'type': 'login'}
        self.assertIs(self.links.prompt(login), login)
        self.assertEqual(self.links.prompt(None)['text'], 'One sentence.')

    def test_a_failed_opening_is_said(self):
        Launcher.error = GLib.Error.new_literal(Gio.io_error_quark(), 'nothing', Gio.IOErrorEnum.FAILED)
        self.ask()
        self.links.answer('l1', 'allow')
        self.assertEqual(self.links.prompt(None)['text'], 'Slack could not open this link.')

    def test_an_answer_for_an_older_link_does_nothing(self):
        self.ask()
        newer = dict(ASK, id='l9', url='zoommtg://x', scheme='zoommtg')
        self.ask(newer)
        self.links.known(ASK, (False, '', b''))
        self.links.answer('l1', 'allow')
        self.assertEqual((Launcher.opened, self.sent), ([], []))
        self.assertIs(self.links.prompt(newer), newer)

    def test_a_note_outlives_the_bars_rebuilding_only(self):
        self.links.say('One sentence.')
        key = self.links.note['id']
        self.links.folded(key)
        self.assertIsNotNone(self.links.note)
        self.links.said -= 10
        self.links.folded(key)
        self.assertIsNone(self.links.note)


class HandlerTest(unittest.TestCase):
    def test_the_apps_icon_is_found_as_the_desktop_has_it(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, XDG_DATA_HOME=folder, XDG_DATA_DIRS='/nowhere'):
            picture = Path(folder) / 'icons/hicolor/128x128/apps/com.example.App.png'
            picture.parent.mkdir(parents=True)
            picture.write_bytes(b'png')
            self.assertEqual(link_handler.icon_file(Gio.ThemedIcon.new('com.example.App')), picture)
            self.assertEqual(link_handler.icon_file(Gio.FileIcon.new(Gio.File.new_for_path(str(picture)))), picture)
            self.assertIsNone(link_handler.icon_file(Gio.ThemedIcon.new('../../../secret')))
            self.assertEqual(link_handler.icon_png(Gio.ThemedIcon.new('com.example.App')), b'')     # no picture

    def test_scheme_and_name_are_plain(self):
        for bad in ('', 'c', 'Slack', 'a/b', 'a b', '../x', 'x' * 80, None):
            self.assertFalse(link_handler.valid_scheme(bad), bad)
        self.assertTrue(link_handler.valid_scheme('x-github-desktop-auth'))
        with self.assertRaises(ValueError):
            link_handler.find('../x')
        self.assertEqual(link_handler.clean_name('Slack\n\u202e  evil'), 'Slack evil')


if __name__ == '__main__':
    unittest.main()
