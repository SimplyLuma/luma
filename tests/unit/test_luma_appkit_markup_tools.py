"""MarkupTools: one tool row, inks and widths for every app that marks up content."""
import time
import unittest
import gi
gi.require_version('Gtk','4.0')
from gi.repository import Gtk,GLib
from luma_appkit import (MarkupTools,MarkupTool,MARKUP_TOOLS,MARKUP_INKS,MARKUP_WIDTHS,
                         install_appkit,install_lumaui)
from luma_appkit.context import AppContext


def settle(seconds=.25):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        while GLib.MainContext.default().pending():GLib.MainContext.default().iteration(False)
        time.sleep(.005)


class MarkupToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init();install_appkit();install_lumaui()
        cls.context=AppContext.from_environment({})

    def test_catalogue_names_every_tool(self):
        for key,tool in MARKUP_TOOLS.items():
            self.assertEqual(tool.key,key)
            self.assertTrue(tool.icon and tool.title)
        with self.assertRaises(ValueError):
            MarkupTools(('no-such-tool',),context=self.context)

    def test_swatch_shows_the_ink_and_options_replace_inks(self):
        from luma_appkit.bar_markup import ERASER_MODES
        picked=[]
        tools=MarkupTools(("pen","eraser","lasso","shapes"),context=self.context,swatch=True,
                          options={'eraser':ERASER_MODES},on_option=lambda t,v:picked.append((t,v)))
        overlay=Gtk.Overlay(child=Gtk.Box());tools.attach(overlay);tools.set_shown(True)
        window=Gtk.Window(child=overlay);window.set_default_size(720,500);window.present();settle()
        self.assertIsNotNone(tools.swatch)
        self.assertIs(tools.swatch.get_parent().get_parent(),tools.style_button)
        tools.set_ink('#3d8bff')
        self.assertEqual(tools.ink,'#3d8bff')
        self.assertEqual(tools.option['eraser'],'stroke')
        tools.set_tool('pen')
        tools.open_style();settle()
        self.assertTrue(tools.ink_buttons)
        tools.style_menu.close();settle()
        tools.set_tool('eraser')
        tools.ink_buttons={}
        tools.open_style();settle()
        self.assertEqual(tools.ink_buttons,{})
        tools.option_buttons['partial'].set_active(True)
        self.assertEqual(picked,[('eraser','partial')])
        self.assertEqual(tools.option['eraser'],'partial')
        plain=MarkupTools(('select','ink'),context=self.context)
        self.assertIsNone(plain.swatch)                    # Viewer's key is unchanged
        tools.style_menu.close();window.destroy();settle()

    def test_choice_reports_and_app_sets_state(self):
        chosen=[]
        tools=MarkupTools(('select','ink',MarkupTool('lasso','lasso','Lasso')),context=self.context,
                          on_tool=chosen.append)
        self.assertEqual(list(tools.tool_buttons),['select','ink','lasso'])
        self.assertIs(tools.buttons[-1],tools.style_button)
        tools.tool_buttons['lasso'].emit('clicked')
        self.assertEqual(chosen,['lasso'])
        self.assertIsNone(tools.tool)                      # the app decides
        tools.set_tool('ink')
        self.assertTrue(tools.tool_buttons['ink'].has_css_class('on'))
        self.assertFalse(tools.tool_buttons['select'].has_css_class('on'))

    def test_without_callback_the_row_lights_the_choice(self):
        tools=MarkupTools(('select','ink'),context=self.context)
        tools.tool_buttons['select'].emit('clicked')
        self.assertEqual(tools.tool,'select')
        self.assertTrue(tools.tool_buttons['select'].has_css_class('primary'))

    def test_visible_subset_order_and_readiness(self):
        tools=MarkupTools(('select','ink','highlight','box','text'),context=self.context)
        tools.show_tools(('text','select'))
        shown=[]
        child=tools.row.get_first_child()
        while child:
            if child.get_visible():shown.append(child)
            child=child.get_next_sibling()
        self.assertEqual(shown,[tools.tool_buttons['text'],tools.tool_buttons['select'],tools.style_button])
        tools.set_ready(False)
        self.assertFalse(any(b.get_sensitive() for b in tools.tool_buttons.values()))
        self.assertTrue(tools.style_button.get_sensitive())

    def test_style_editor_inks_and_widths(self):
        inks,widths=[],[]
        overlay=Gtk.Overlay(child=Gtk.Box())
        tools=MarkupTools(('ink',),context=self.context,on_ink=inks.append,on_width=widths.append).attach(overlay)
        tools.set_shown(True)
        window=Gtk.Window(child=overlay);window.set_default_size(720,500);window.present();settle()
        self.assertEqual(tools.ink,MARKUP_INKS[0][0]);self.assertEqual(tools.width,MARKUP_WIDTHS[1][0])
        tools.open_style();settle()
        self.assertEqual(len(tools.ink_buttons),len(MARKUP_INKS))
        self.assertTrue(tools.ink_buttons[MARKUP_INKS[0][0]].get_active())
        blue=MARKUP_INKS[3][0]
        tools.ink_buttons[blue].set_active(True)
        self.assertEqual(inks,[blue]);self.assertEqual(tools.ink,blue)
        self.assertEqual([c for c,b in tools.ink_buttons.items() if b.get_active()],[blue])
        tools.ink_buttons[blue].set_active(False)          # the chosen ink stays chosen
        self.assertTrue(tools.ink_buttons[blue].get_active())
        window.close();settle()

    def test_style_editor_marks_the_width_in_use(self):
        widths=[]
        overlay=Gtk.Overlay(child=Gtk.Box())
        tools=MarkupTools(('ink',),context=self.context,on_width=widths.append).attach(overlay)
        tools.set_shown(True)
        window=Gtk.Window(child=overlay);window.set_default_size(720,500);window.present();settle()
        menu=tools.open_style();settle()
        buttons=[b for b in _walk(menu) if isinstance(b,Gtk.ToggleButton) and b.get_label() in dict((t,v) for v,t in MARKUP_WIDTHS)]
        self.assertEqual([b.get_active() for b in buttons],[False,True,False])
        buttons[2].set_active(True)
        self.assertEqual(widths,[MARKUP_WIDTHS[2][0]])
        self.assertEqual([b.get_active() for b in buttons],[False,False,True])
        window.close();settle()


class PenToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init();install_appkit();install_lumaui()
        cls.context=AppContext.from_environment({})

    def make(self):
        from luma_appkit import PenTools
        self.styles,self.states,self.chosen=[],[],[]
        overlay=Gtk.Overlay(child=Gtk.Box())
        tools=PenTools(('pen','highlighter','eraser','lasso'),context=self.context,
                       on_tool=lambda k:(self.chosen.append(k),tools.set_tool(k)),
                       on_style=lambda ink,width:self.styles.append((ink,width)),on_state=self.states.append,
                       options={'eraser':(('stroke','Whole strokes'),('partial','Partial'))}).attach(overlay)
        tools.set_tool('pen');tools.set_shown(True)
        self.window=Gtk.Window(child=overlay);self.window.set_default_size(900,600);self.window.present();settle()
        return tools

    def tearDown(self):
        self.window.close();settle()

    def test_quick_slots_report_and_mark_the_one_in_use(self):
        tools=self.make()
        self.assertEqual(self.states,[])                       # lighting the first tool saves nothing
        self.assertEqual(tools.style(),('ink',3.0))
        tools.width_buttons[0].emit('clicked')
        self.assertEqual(self.styles[-1],('ink',2.0))
        self.assertEqual(['on' in b.get_css_classes() for b in tools.width_buttons],[True,False,False])
        tools.colour_buttons[2].emit('clicked')
        self.assertEqual(self.styles[-1],('#ff5a4f',2.0))
        self.assertEqual([b.get_active() for b in tools.colour_buttons],[False,False,True])
        tools.colour_buttons[2].emit('clicked')               # the colour in use again: its details
        self.assertTrue(tools.expanded)
        self.assertTrue(tools.colour_buttons[2].get_active())

    def test_lit_tool_grows_the_bar_and_each_tool_keeps_its_own(self):
        tools=self.make()
        tools.tool_buttons['pen'].emit('clicked')
        self.assertEqual(self.chosen,[])                       # no tool change: the bar grew
        self.assertTrue(tools.expanded)
        tools.size_slider.range.set_value(8,notify=True)
        self.assertEqual(self.styles[-1],('ink',8.0))
        tools.palette_buttons['#2bb5b0'].set_active(True)
        self.assertEqual(self.styles[-1],('#2bb5b0',8.0))
        tools.tool_buttons['highlighter'].emit('clicked')
        self.assertFalse(tools.expanded)
        self.assertEqual(self.styles[-1],('#ffb02061',16.0))
        tools.tool_buttons['pen'].emit('clicked')
        self.assertEqual(self.styles[-1],('#2bb5b0',8.0))
        tools.tool_buttons['lasso'].emit('clicked')
        self.assertFalse(tools.style_row.get_visible())        # nothing to choose for the lasso
        saved=tools.state()
        again=self.make()
        again.restore(saved)
        again.set_tool('pen')
        self.assertEqual(again.style(),('#2bb5b0',8.0))


def _walk(widget):
    yield widget
    child=widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child=child.get_next_sibling()


if __name__=='__main__':unittest.main()
