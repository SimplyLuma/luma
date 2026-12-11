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

    def make(self,width=900):
        from luma_appkit import PenTools
        from luma_appkit.action_center import ActionCenter,BarAction
        from luma_appkit.action_toast import ToastHost
        self.styles,self.states,self.chosen=[],[],[]
        host=ToastHost(Gtk.Box())
        tools=PenTools(('pen','highlighter','eraser','lasso'),context=self.context,
                       on_tool=lambda k:(self.chosen.append(k),tools.set_tool(k)),
                       on_style=lambda ink,width:self.styles.append((ink,width)),on_state=self.states.append,
                       options={'eraser':(('stroke','Whole strokes'),('partial','Partial'))})
        tools.set_tool('pen');tools.set_shown(True)
        self.window=Gtk.Window(child=host);self.window.set_default_size(width,600);self.window.present()
        self.center=ActionCenter().attach(host)
        self.center.show_tools(tools,before=[BarAction('pen-line',tooltip='Draw',active=True)],
                               after=[BarAction('undo',tooltip='Undo')])
        settle()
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
        self.assertFalse(tools.get_visible())                  # the bar folds to one row
        saved=tools.state()
        again=self.make()
        again.restore(saved)
        again.set_tool('pen')
        self.assertEqual(again.style(),('#2bb5b0',8.0))


    def test_tool_mode_is_one_bar_double_height(self):
        tools=self.make()
        center=self.center
        self.assertIs(center.tools,tools)
        self.assertTrue(tools.keys.is_ancestor(center.bar_row))   # the keys in the bar's own row
        self.assertTrue(tools.is_ancestor(center.head_row))       # the details over it, same glass
        self.assertTrue(center.head_row.get_visible())
        self.assertIn('tool-mode',center.bar.get_css_classes())
        from luma_appkit.action_center import BarAction
        center.show_bar([BarAction('plus',tooltip='Add')])        # any other bar leaves tool mode
        self.assertIsNone(center.tools)
        self.assertIsNone(tools.keys.get_parent())
        self.assertFalse(center.head_row.get_visible())

    def test_a_tool_without_details_leaves_no_gap(self):
        # The lasso's blank end: a folded vertical revealer kept the pen's detail (slider, colours) and
        # still measured its width, so the bar stayed as wide as that detail.
        tools=self.make()
        tools.set_expanded(True);settle()
        grown=tools.measure(Gtk.Orientation.HORIZONTAL,-1)[1]
        tools.tool_buttons['lasso'].emit('clicked');settle(.6)
        self.assertIsNone(tools.detail.get_child())
        self.assertEqual(tools.detail.measure(Gtk.Orientation.HORIZONTAL,-1)[1],0)
        bar=self.center.bar
        self.assertLess(bar.measure(Gtk.Orientation.HORIZONTAL,-1)[1],
                        self.center.bar_row.measure(Gtk.Orientation.HORIZONTAL,-1)[1]+40)
        self.assertGreater(grown,0)

    def test_a_press_outside_folds_the_details_once(self):
        from gi.repository import Gdk
        tools=self.make()
        tools.set_expanded(True)
        self.center._light_dismiss(Gdk.InputSource.TOUCHSCREEN)  # a palm or a pan: no fold
        self.assertTrue(tools.expanded)
        self.center._light_dismiss(Gdk.InputSource.PEN)
        self.assertFalse(tools.expanded)
        self.assertTrue(tools.fold_details())                    # the same press: the app lets it only fold
        settle()
        self.assertFalse(tools.fold_details())                   # the next press draws

    def test_a_tool_shows_its_own_actions(self):
        from luma_appkit.action_center import BarAction
        tools=self.make()
        done=[]
        tools.set_actions('lasso',[BarAction('trash-2',tooltip='Delete selection',sensitive=False),
                                   BarAction('x',tooltip='Deselect',on_activate=lambda:done.append(1))])
        self.assertFalse(tools.actions_box.get_visible())
        tools.tool_buttons['lasso'].emit('clicked');settle()
        self.assertTrue(tools.get_visible() and tools.actions_box.get_visible())
        delete,deselect=tools.actions['lasso']
        self.assertFalse(delete.get_sensitive())                 # shown, never hidden
        deselect.emit('clicked')
        self.assertEqual(done,[1])


def _walk(widget):
    yield widget
    child=widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child=child.get_next_sibling()


if __name__=='__main__':unittest.main()
