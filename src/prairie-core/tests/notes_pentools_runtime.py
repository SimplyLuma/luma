# SPDX-License-Identifier: Apache-2.0
"""Notes' pen tools in the bar and the paper's colour, in a real Notes window (fixture library).

The lit tool's three widths and three colours sit in the bar with the one in use marked; the lit tool
again grows the bar (width slider, opacity, colours); each tool keeps its own and they outlive the app.
The paper colour is saved in the note's ink layer and decides the ink and text tone on Pages and Canvas.
NOTES_INK_SHOTS=<dir> also writes pictures (desktop and phone, collapsed and grown, every paper).
"""
import json
import os
import unittest
from pathlib import Path

from notes_ink_runtime import InkWindow, Pictures, pump, render_window  # noqa: E402  (sets the gi versions)
from gi.repository import Adw, Gtk  # noqa: E402
from prairie_apps.notes_ink import read_layer  # noqa: E402


def pressed(widget):
    return 'on' in widget.get_css_classes()


class PenToolsTest(InkWindow):
    def test_widths_and_colours_sit_in_the_bar_with_the_one_in_use_marked(self):
        self.w._toggle_draw()
        tools = self.w.markup
        self.assertTrue(tools.style_row.get_visible())
        self.assertEqual([pressed(b) for b in tools.width_buttons], [False, True, False])
        self.assertEqual([b.get_active() for b in tools.colour_buttons], [True, False, False])
        self.assertEqual((self.ink.over.ink, self.ink.over.width), ('ink', 3.0))
        tools.width_buttons[2].emit('clicked')
        self.assertEqual(self.ink.over.width, 6.0)
        self.assertEqual([pressed(b) for b in tools.width_buttons], [False, False, True])
        tools.colour_buttons[1].emit('clicked')
        self.assertEqual(self.ink.over.ink, '#3d8bff')
        self.assertEqual([b.get_active() for b in tools.colour_buttons], [False, True, False])
        self.assertFalse(tools.expanded)

    def test_lit_tool_again_grows_the_bar_and_edits_the_slot_in_use(self):
        self.w._toggle_draw()
        tools = self.w.markup
        tools.tool_buttons['pen'].emit('clicked')            # the lit tool: its details, no menu
        self.assertTrue(tools.expanded)
        self.assertTrue(tools.detail.get_reveal_child())
        self.assertIsNone(tools.opacity_slider)               # the pen has no opacity
        tools.size_slider.range.set_value(4.5, notify=True)
        self.assertEqual(self.ink.over.width, 4.5)
        self.assertEqual(tools.memory['pen']['widths'], [2.0, 4.5, 6.0])
        tools.palette_buttons['#a35dff'].set_active(True)    # the slot in use takes the colour (a preset)
        self.assertEqual(self.ink.over.ink, '#a35dff')
        self.assertEqual(tools.colour_buttons[0].value, '#a35dff')
        tools.tool_buttons['pen'].emit('clicked')
        self.assertFalse(tools.expanded)

    def test_each_tool_keeps_its_own_and_they_outlive_the_app(self):
        self.w._toggle_draw()
        tools = self.w.markup
        tools.width_buttons[0].emit('clicked')
        self.assertEqual(self.ink.over.width, 2.0)
        tools.tool_buttons['highlighter'].emit('clicked')
        self.assertEqual(self.ink.over.tool, 'highlighter')
        self.assertEqual((self.ink.over.ink, self.ink.over.width), ('#ffb02061', 16.0))
        tools.set_expanded(True)
        self.assertIsNotNone(tools.opacity_slider)
        tools.opacity_slider.range.set_value(60, notify=True)
        self.assertEqual(self.ink.over.ink, '#ffb02099')
        tools.tool_buttons['pen'].emit('clicked')
        self.assertFalse(tools.expanded)                      # another tool folds the bar (Apple)
        self.assertEqual((self.ink.over.ink, self.ink.over.width), ('ink', 2.0))
        tools.tool_buttons['eraser'].emit('clicked')          # the eraser: its modes in place of widths
        self.assertFalse(tools.widths_box.get_visible())
        self.assertTrue(tools.modes_box.get_visible())
        tools.mode_buttons['eraser'][1]['partial'].set_active(True)
        self.assertEqual(self.ink.over.eraser, 'partial')
        self.w._pen_tools_write()
        saved = json.loads(Path(os.environ['LUMA_NOTES_PEN_TOOLS']).read_text())
        self.assertEqual(saved['tool'], 'eraser')
        self.assertEqual(saved['tools']['highlighter']['opacity'], 60)
        self.w._flush_save()
        self.w.destroy()
        pump()
        self.setUp_again()
        tools = self.w.markup
        self.assertEqual(tools.tool, 'eraser')
        self.assertEqual(self.w.page.ink.over.eraser, 'partial')
        self.assertEqual(tools.memory['pen']['width'], 0)
        self.assertEqual(tools.memory['highlighter']['opacity'], 60)
        self.w._ink_tool('pen')
        self.assertEqual(self.w.page.ink.over.width, 2.0)

    def setUp_again(self):
        from unittest import mock
        from prairie_apps.notes_lumaui import NotesLumaWindow
        with mock.patch.object(NotesLumaWindow, '_watch_store', side_effect=AssertionError('real store watcher')):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(*self.size)
        self.w.present()
        pump(.3)
        self.w._open_note(self.w.store.get_note('3'))
        pump(.2)

    def test_a_damaged_save_keeps_the_defaults(self):
        tools = self.w.markup
        tools.restore({'tools': {'pen': {'widths': [1, 'x', 3], 'inks': ['ink', 'nope', '#fff'], 'width': 7},
                                 'highlighter': {'opacity': 900}}, 'options': {'eraser': 'sideways'}})
        self.assertEqual(tools.memory['pen'], tools.defaults['pen'])
        self.assertEqual(tools.memory['highlighter']['opacity'], 38)
        self.assertEqual(tools.option['eraser'], 'stroke')

    def test_phone_puts_the_keys_over_the_row_in_one_bar(self):
        self.resize(390, 844)
        self.w._flush_save()
        self.w._phone_open(self.w.store.get_note('3'))
        pump(.4)
        self.w.page.ink.over.emit('pen-near', True)
        pump(.8)
        self.assertIn('phone', self.w.markup.get_css_classes())
        bar = self.w.format_toolbar
        self.assertTrue(self.w.markup.keys.is_ancestor(bar.head_row))   # the keys over the row, in one bar
        self.assertFalse(self.w.markup.keys.is_ancestor(bar.bar_row))
        self.assertTrue(bar.head_row.get_visible())


class PaperColourTest(InkWindow):
    def test_paper_colour_is_saved_with_the_note_and_sets_the_ink_tone(self):
        light = not Adw.StyleManager.get_default().get_dark()
        self.w._set_ink_layout('pages')
        self.ink.set_paper(colour='dark')
        self.assertEqual(self.ink.frame.paper_colour, 'dark')
        self.assertTrue(self.ink.over.dark)                  # "Ink" turns light on dark paper
        self.assertIn('nt-on-dark-paper', self.ink.frame.get_css_classes())
        pump(.2)
        self.assertGreater(self.ink.view.get_color().red, 0.8)   # the text turns light with the ink
        self.ink.set_paper(colour='cream')
        self.assertFalse(self.ink.over.dark)
        self.assertIn('nt-on-light-paper', self.ink.frame.get_css_classes())
        run = self.ink.run(self.page.buffer.get_text(*self.page.buffer.get_bounds(), True))
        self.assertEqual(read_layer(run, self.ink.directory, self.ink.device).paper_colour, 'cream')
        self.w._set_ink_layout('scroll')                     # Scroll has no paper: the appearance decides
        self.assertEqual(self.ink.frame.paper_colour, '')
        self.assertEqual(self.ink.over.dark, not light)
        self.assertNotIn('nt-on-light-paper', self.ink.frame.get_css_classes())

    def test_paper_menu_has_the_colours(self):
        self.w._set_ink_layout('canvas')
        pump(.2)
        self.w._paper_menu()
        pump(.2)
        swatches = self.w.paper_swatches
        self.assertEqual(list(swatches), ['', 'white', 'cream', 'grey', 'dark'])
        self.assertTrue(swatches[''].get_active())
        swatches['grey'].set_active(True)
        self.assertEqual(self.ink.layer.paper_colour, 'grey')
        self.assertFalse(swatches[''].get_active())
        self.assertEqual(self.ink.frame.paper_colour, 'grey')

    def test_custom_paper_colour_sets_the_tone_by_luminance(self):
        self.w._set_ink_layout('pages')
        self.ink.set_paper(colour='#1F2A38')
        self.assertEqual(self.ink.layer.paper_colour, '#1f2a38')
        self.assertEqual(self.ink.frame.paper_colour, '#1f2a38')
        self.assertTrue(self.ink.over.dark)                  # dark custom paper: "Ink" turns light
        self.assertIn('nt-on-dark-paper', self.ink.frame.get_css_classes())
        self.ink.set_paper(colour='#fff4c2')
        self.assertFalse(self.ink.over.dark)
        self.assertIn('nt-on-light-paper', self.ink.frame.get_css_classes())
        self.assertEqual(self.ink.paper_tone, 'light')

    def test_paper_menu_custom_colour_and_recent_swatch(self):
        self.w._set_ink_layout('canvas')
        pump(.2)
        self.w._paper_menu()
        pump(.2)
        self.assertFalse(self.w.paper_custom_slot.get_visible())
        self.w.paper_custom_button.emit('clicked')
        pump(.2)
        self.assertTrue(self.w.paper_custom_slot.get_visible())
        self.assertIsNotNone(self.w.paper_custom_slot.get_first_child())   # the picker, or the grid + hex field
        self.w.paper_custom('#20304A')
        pump(.2)
        self.assertEqual(self.ink.layer.paper_colour, '#20304a')
        self.assertTrue(self.ink.over.dark)
        recent = self.w.paper_recent_swatch
        self.assertTrue(recent.get_visible() and recent.get_active())
        self.assertFalse(self.w.paper_swatches[''].get_active())
        self.w.paper_swatches['white'].set_active(True)
        self.assertEqual(self.ink.layer.paper_colour, 'white')
        self.assertFalse(recent.get_active())
        pump(.6)
        self.w._paper_menu()                                 # reopened: the last custom colour stays offered
        pump(.2)
        self.assertTrue(self.w.paper_recent_swatch.get_visible())
        self.assertEqual(self.w.paper_recent_swatch.paper_key, '#20304a')
        self.w.paper_recent_swatch.set_active(True)
        self.assertEqual(self.ink.layer.paper_colour, '#20304a')


@unittest.skipUnless(os.environ.get('NOTES_INK_SHOTS'), 'NOTES_INK_SHOTS not set')
class PenPictures(InkWindow):
    """Pictures of the bar and the papers. Run once light, once with DARK=1."""
    scene = Pictures.scene

    def _open(self, width, height):
        self.scene()
        self.resize(width, height)
        if width < 560:
            self.w._flush_save()
            self.w._phone_open(self.w.store.get_note('3'))
            pump(.4)
        self.w.page.ink.set_markup(True)
        pump(.4)

    def _save(self, name):
        pump(.8)
        render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / f'notes-pen-{name}.png')

    def _theme(self):
        return 'dark' if Adw.StyleManager.get_default().get_dark() else 'light'

    def bar(self, width, height, where, tool='pen', grown=False, custom=False):
        self._open(width, height)
        self.w._ink_tool(tool)
        if grown:
            self.w.markup.set_expanded(True)
            if custom:
                if not self.w.markup._picker_available():
                    self.skipTest('this LumaUI has no ColorPicker')
                self.w.markup._toggle_custom()
        self._save(f'{where}-{self._theme()}-{tool}-{"grown" if grown else "bar"}{"-custom" if custom else ""}')

    def paper(self, width, height, where, colour, layout='pages', paper='lines'):
        self.scene()
        self.w._set_ink_layout(layout)
        self.ink.set_paper(paper=paper, colour=colour)
        self.resize(width, height)
        if width < 560:
            self.w._flush_save()
            self.w._phone_open(self.w.store.get_note('3'))
            pump(.4)
        ink = self.w.page.ink
        ink.set_markup(True)
        pump(.6)
        scroll = self.w.body_scroll.get_vadjustment()
        if layout == 'canvas':
            frame = ink.frame
            self.w.body_scroll.get_hadjustment().set_value(frame.offset[0] * frame.scale - 60)
            scroll.set_value((frame.offset[1] - frame.head_h) * frame.scale - 40)
        else:
            scroll.set_value(0)
        self._save(f'{where}-{self._theme()}-{layout}-{colour or "auto"}')

    def test_desktop_bar(self):
        self.bar(1180, 740, 'desktop')

    def test_desktop_grown_pen(self):
        self.bar(1180, 740, 'desktop', grown=True)

    def test_desktop_grown_highlighter(self):
        self.bar(1180, 740, 'desktop', tool='highlighter', grown=True)

    def test_desktop_grown_custom(self):
        self.bar(1180, 740, 'desktop', grown=True, custom=True)

    def test_desktop_eraser(self):
        self.bar(1180, 740, 'desktop', tool='eraser')

    def test_phone_bar(self):
        self.bar(390, 844, 'phone')

    def test_phone_grown_pen(self):
        self.bar(390, 844, 'phone', grown=True)

    def test_phone_grown_highlighter(self):
        self.bar(390, 844, 'phone', tool='highlighter', grown=True)

    def test_papers_desktop(self):
        for colour in ('', 'white', 'cream', 'grey', 'dark'):
            with self.subTest(colour=colour):
                self.paper(1180, 740, 'desktop', colour)
                self.tearDown()
                self.setUp()

    def test_papers_phone(self):
        for colour in ('', 'white', 'cream', 'grey', 'dark'):
            with self.subTest(colour=colour):
                self.paper(390, 844, 'phone', colour)
                self.tearDown()
                self.setUp()

    def test_papers_canvas(self):
        for colour in ('cream', 'dark'):
            with self.subTest(colour=colour):
                self.paper(1180, 740, 'desktop', colour, layout='canvas', paper='plain')
                self.tearDown()
                self.setUp()

    def test_paper_menu(self):
        self.scene()
        self.w._set_ink_layout('pages')
        self.ink.set_paper(colour='cream')
        self.resize(1180, 740)
        pump(.4)
        self.w._paper_menu()
        self._save(f'desktop-{self._theme()}-paper-menu')


@unittest.skipUnless(os.environ.get('NOTES_INK_SHOTS'), 'NOTES_INK_SHOTS not set')
class BarPictures(PenPictures):
    """The one draw-mode bar for every tool, folded and grown: desktop and phone, or the Surface-sized tablet
    with LUMA_DEVICE_CLASS=tablet. Run once light, once with DARK=1."""

    def sizes(self):
        if os.environ.get('LUMA_DEVICE_CLASS') == 'tablet':
            return (('tablet', 1464, 976),)
        return (('desktop', 1180, 740), ('phone', 390, 844))

    def shoot(self, where, width, height, tool, grown):
        self._open(width, height)
        self.w._ink_tool(tool)
        pump(.3)
        if grown and tool == 'lasso':
            self.w._ink_select_all()                 # the lasso's actions live with a selection
        elif grown:
            self.w.markup.set_expanded(True)
        pump(.6)
        state = 'grown' if grown else 'folded'
        render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / f'notes-bar-{where}-{self._theme()}-{tool}-{state}.png')

    def test_every_tool_folded_and_grown(self):
        for where, width, height in self.sizes():
            for tool in ('pen', 'pencil', 'highlighter', 'eraser', 'lasso'):
                for grown in (False, True):
                    if grown and tool == 'eraser':
                        continue                     # the eraser's modes are all it has
                    with self.subTest(where=where, tool=tool, grown=grown):
                        self.shoot(where, width, height, tool, grown)
                        self.tearDown()
                        self.setUp()

    def test_writing_bar(self):
        for where, width, height in self.sizes():
            self.scene()
            self.resize(width, height)
            if width < 560:
                self.w._flush_save()
                self.w._phone_open(self.w.store.get_note('3'))
            pump(.8)
            render_window(self.w, Path(os.environ['NOTES_INK_SHOTS']) / f'notes-bar-{where}-{self._theme()}-writing.png')
            self.tearDown()
            self.setUp()

    # the paper and older bar pictures run from PenPictures
    test_desktop_bar = test_desktop_grown_pen = test_desktop_grown_highlighter = test_desktop_grown_custom = None
    test_desktop_eraser = test_phone_bar = test_phone_grown_pen = test_phone_grown_highlighter = None
    test_papers_desktop = test_papers_phone = test_papers_canvas = test_paper_menu = None


del Pictures   # its own pictures run from notes_ink_runtime

if __name__ == '__main__':
    unittest.main()
