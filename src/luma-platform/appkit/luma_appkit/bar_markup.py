# SPDX-License-Identifier: Apache-2.0
"""MarkupTools: the markup tool row, its inks and widths, for every app that draws on content.

Viewer (marking up a picture or a PDF) and Notes (handwriting) use the same row:
a ToolPalette of tool keys over the action bar, then one "Color and width" key
that opens the ink and width editor (a floating card on a computer, the bar
growing into it on a phone).

    tools = MarkupTools(("select", "ink", "highlight", "box"), context=context,
                        on_tool=set_tool, on_ink=set_ink, on_width=set_width)
    tools.attach(overlay)
    tools.show_tools(("select", "ink"))      # the visible subset, in this order
    tools.set_tool("ink")                    # the lit key
    tools.set_ready(document_loaded)

`swatch=True` shows the current ink as a dot on the Color and width key;
the ink given as `text_ink` (Notes' "Ink") is drawn in the text colour.
`options={tool: ((value, title), ...)}` gives a tool its own choices in that
editor instead of inks and widths (Notes: the eraser's Whole strokes or
Partial); the choice is reported through `on_option(tool, value)`.

Tools are named by key from `MARKUP_TOOLS` (one Lucide glyph and one name each),
or given as `MarkupTool(key, icon, title)` for an app's own tool. The app keeps
the drawing state; the row reports choices through the callbacks and shows what
the app sets.
"""
from __future__ import annotations

from typing import Callable, Iterable, NamedTuple

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from .bar_palette import ToolPalette
from .widgets import ColorSwatch


class MarkupTool(NamedTuple):
    key: str
    icon: str
    title: str


MARKUP_TOOLS = {tool.key: tool for tool in (
    MarkupTool('select', 'mouse-pointer-2', 'Select and move'),
    MarkupTool('ink', 'pencil', 'Pen'),
    MarkupTool('highlight', 'highlighter', 'Highlighter'),
    MarkupTool('box', 'square', 'Rectangle'),
    MarkupTool('ellipse', 'circle', 'Ellipse'),
    MarkupTool('arrow', 'arrow-up-right', 'Arrow'),
    MarkupTool('text', 'type', 'Text'),
    MarkupTool('step', 'list-ordered', 'Numbered steps'),
    MarkupTool('blur', 'droplets', 'Blur'),
    MarkupTool('redact', 'eye-off', 'Redact (removed for good when you save)'),
    MarkupTool('sign', 'signature', 'Signature'),
    # handwriting (Notes)
    MarkupTool('pen', 'pen-tool', 'Pen'),
    MarkupTool('pencil', 'pencil', 'Pencil'),
    MarkupTool('highlighter', 'highlighter', 'Highlighter'),
    MarkupTool('eraser', 'eraser', 'Eraser'),
    MarkupTool('lasso', 'lasso', 'Lasso'),
    MarkupTool('shapes', 'shapes', 'Shapes'),
)}

#: Choices a tool shows in place of inks and widths: the eraser rubs out whole strokes or part of one.
ERASER_MODES = (('stroke', 'Whole strokes'), ('partial', 'Partial'))

#: The five inks, as document colours, with their names.
MARKUP_INKS = (('#ff5a4f', 'Red'), ('#ffb020', 'Gold'), ('#3ccf7c', 'Green'),
               ('#3d8bff', 'Blue'), ('#111111', 'Black'))
#: Stroke widths at 100 %, with their names.
MARKUP_WIDTHS = ((3, 'Thin'), (6, 'Medium'), (12, 'Thick'))


def _tool(tool) -> MarkupTool:
    if isinstance(tool, MarkupTool):
        return tool
    if isinstance(tool, tuple):
        return MarkupTool(*tool)
    if tool not in MARKUP_TOOLS:
        raise ValueError(f'unknown markup tool: {tool}')
    return MARKUP_TOOLS[tool]


class MarkupTools(ToolPalette):
    """The markup tool row and its ink and width editor."""
    __gtype_name__ = 'LumaUIMarkupTools'

    def __init__(self, tools: Iterable, *, context, inks=MARKUP_INKS, widths=MARKUP_WIDTHS,
                 ink: str | None = None, width: float | None = None,
                 on_tool: Callable[[str], None] | None = None,
                 on_ink: Callable[[str], None] | None = None,
                 on_width: Callable[[float], None] | None = None,
                 style_label: str = 'Color and width', swatch: bool = False, text_ink: str | None = None,
                 options: dict | None = None,
                 on_option: Callable[[str, str], None] | None = None):
        from .action_center import BarAction
        self.tools = tuple(_tool(tool) for tool in tools)
        self.context = context
        self.inks = tuple(inks)
        self.widths = tuple(widths)
        self.ink = ink if ink is not None else self.inks[0][0]
        self.width = width if width is not None else self.widths[1][0]
        self.tool = None
        self.style_label = style_label
        self.on_tool, self.on_ink, self.on_width = on_tool, on_ink, on_width
        self.style_menu = None
        self.widths_shown = True
        self.ink_buttons = {}
        self.options = dict(options or {})
        self.option = {tool: choices[0][0] for tool, choices in self.options.items()}
        self.on_option = on_option
        items = [BarAction(tool.icon, tooltip=tool.title, on_activate=lambda k=tool.key: self._chosen(k))
                 for tool in self.tools]
        items.append(BarAction('chevron-down', tooltip=style_label,
                               on_activate=lambda: self.open_style(self.style_button)))
        super().__init__(items)
        self.tools_by_key = {tool.key: tool for tool in self.tools}
        self.tool_buttons = {tool.key: button for tool, button in zip(self.tools, self.buttons)}
        self.style_button = self.buttons[-1]
        self.swatch = None
        self.text_ink = text_ink
        if swatch:
            self._add_swatch()

    def _add_swatch(self) -> None:
        icon = self.style_button.get_child()
        self.style_button.set_child(None)
        box = Gtk.Box(spacing=3, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.swatch = Gtk.DrawingArea(content_width=14, content_height=14, valign=Gtk.Align.CENTER)
        self.swatch.set_draw_func(self._draw_swatch)
        box.append(self.swatch)
        if icon is not None:
            box.append(icon)
        self.style_button.set_child(box)

    def _draw_swatch(self, area, cr, width, height) -> None:
        from gi.repository import Gdk
        rgba = Gdk.RGBA()
        if self.ink == self.text_ink:
            rgba = area.get_color()  # "Ink" follows the text colour: black on light paper, white on dark
        elif not rgba.parse(self.ink):
            return
        cr.arc(width / 2, height / 2, 6, 0, 6.283185307179586)
        cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
        cr.fill_preserve()
        ring = area.get_color()  # the key's foreground keeps black ink visible on a dark bar
        cr.set_source_rgba(ring.red, ring.green, ring.blue, 0.35)
        cr.set_line_width(1)
        cr.stroke()

    def _chosen(self, key: str) -> None:
        if self.on_tool is not None:
            self.on_tool(key)
        else:
            self.set_tool(key)

    def set_tool(self, key: str | None) -> None:
        """Light `key`'s button (pressed for assistive technology); None lights nothing."""
        self.tool = key
        self.set_current(self.tool_buttons.get(key))

    def show_tools(self, keys: Iterable[str]) -> None:
        """Show only `keys`, in that order, before the Color and width key."""
        keys = tuple(keys)
        previous = None
        for key in keys:
            button = self.tool_buttons[key]
            self.row.reorder_child_after(button, previous)
            previous = button
        for key, button in self.tool_buttons.items():
            button.set_visible(key in keys)

    def set_ready(self, ready: bool) -> None:
        """Tools take input only while the content can be marked."""
        for button in self.tool_buttons.values():
            button.set_sensitive(ready)

    def set_ink(self, colour: str) -> None:
        self.ink = colour
        if self.swatch is not None:
            self.swatch.queue_draw()
        for value, swatch in self.ink_buttons.items():
            if swatch.get_active() != (value == colour):
                swatch.set_active(value == colour)

    def open_style(self, anchor: Gtk.Widget | None = None, *, widths: bool | None = None):
        """The ink swatches and the width choices (unless `widths` or `widths_shown` is false), as a bar menu."""
        if widths is None:
            widths = self.widths_shown
        from .menus import bar_menu
        from .rows_menu import MenuSection
        from .content_type import apply_type
        from .widgets import ColorSwatch, ConnectedButtonGroup
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        if self.tool in self.options:
            row = ConnectedButtonGroup()
            self.option_buttons = {}
            group = None
            for value, title in self.options[self.tool]:
                button = Gtk.ToggleButton(label=title, group=group)
                group = group or button
                apply_type(button, 'caption')
                button.set_active(value == self.option[self.tool])
                button.connect('toggled', self._option_toggled, self.tool, value)
                row.append(button)
                self.option_buttons[value] = button
            content.append(row)
            self.style_menu = bar_menu(anchor or self.style_button, [MenuSection(content)],
                                       label=self.tools_by_key[self.tool].title)
            return self.style_menu
        colours = ConnectedButtonGroup()
        self.ink_buttons = {}
        for colour, title in self.inks:
            swatch = ColorSwatch(colour, title, context=self.context)
            swatch.set_active(colour == self.ink)
            swatch.connect('toggled', self._ink_toggled, colour)
            colours.append(swatch)
            self.ink_buttons[colour] = swatch
        content.append(colours)
        if widths:
            row = ConnectedButtonGroup()
            group = None
            for value, title in self.widths:
                button = Gtk.ToggleButton(label=title, group=group)   # the width in use stays pressed
                group = group or button
                apply_type(button, 'caption')
                button.set_active(value == self.width)
                button.connect('toggled', lambda b, v=value: b.get_active() and self._width_chosen(v))
                row.append(button)
            content.append(row)
        self.style_menu = bar_menu(anchor or self.style_button, [MenuSection(content)], label=self.style_label)
        return self.style_menu

    def _ink_toggled(self, button: Gtk.ToggleButton, colour: str) -> None:
        if button.get_active():
            self.ink = colour
            if self.swatch is not None:
                self.swatch.queue_draw()
            for value, other in self.ink_buttons.items():
                if value != colour and other.get_active():
                    other.set_active(False)
            if self.on_ink is not None:
                self.on_ink(colour)
        elif colour == self.ink:
            button.set_active(True)

    def _option_toggled(self, button: Gtk.ToggleButton, tool: str, value: str) -> None:
        if button.get_active() and self.option.get(tool) != value:
            self.option[tool] = value
            if self.on_option is not None:
                self.on_option(tool, value)

    def _width_chosen(self, value: float) -> None:
        self.width = value
        if self.on_width is not None:
            self.on_width(value)


# ── PenTools: handwriting tools with their widths and colours in the bar ──

#: The fuller colour set: "Ink" follows the paper (dark on light paper, light on dark), then eleven inks.
PEN_COLOURS = (('ink', 'Ink'), ('#8e8e93', 'Grey'), ('#ff5a4f', 'Red'), ('#ff8a3d', 'Orange'),
               ('#ffb020', 'Gold'), ('#3ccf7c', 'Green'), ('#2bb5b0', 'Teal'), ('#3d8bff', 'Blue'),
               ('#a35dff', 'Purple'), ('#ff5aa8', 'Pink'), ('#a2734a', 'Brown'), ('#ffffff', 'White'))

#: Each drawing tool's three quick widths and three quick colours, the slot in use and, for the
#: highlighter, its opacity (percent). People change the slots; these are where they start.
PEN_DEFAULTS = {
    'pen': {'widths': [2.0, 3.0, 6.0], 'width': 1, 'inks': ['ink', '#3d8bff', '#ff5a4f'], 'ink': 0},
    'pencil': {'widths': [2.0, 3.0, 5.0], 'width': 1, 'inks': ['ink', '#8e8e93', '#3d8bff'], 'ink': 0},
    'highlighter': {'widths': [10.0, 16.0, 24.0], 'width': 1, 'inks': ['#ffb020', '#3ccf7c', '#ff5aa8'], 'ink': 0,
                    'opacity': 38},
    'shapes': {'widths': [2.0, 3.0, 6.0], 'width': 1, 'inks': ['ink', '#3d8bff', '#ff5a4f'], 'ink': 0},
}
#: The width slider's range, in screen pixels.
PEN_RANGES = {'highlighter': (4.0, 40.0)}
PEN_RANGE = (0.5, 24.0)
PEN_OPACITY = (10, 100)
_TAU = 6.283185307179586


def _valid_ink(value) -> bool:
    from gi.repository import Gdk
    return value == 'ink' or (isinstance(value, str) and value.startswith('#') and len(value) == 7
                              and Gdk.RGBA().parse(value))


def _ink_name(value: str) -> str:
    return dict(PEN_COLOURS).get(value, value.upper())


def ink_with_opacity(ink: str, opacity: float | None) -> str:
    """The highlighter's ink as a stroke stores it: '#rrggbb' plus its opacity as alpha ('#rrggbbaa')."""
    if opacity is None or ink == 'ink' or len(ink) != 7:
        return ink
    return ink + f'{max(0, min(255, round(opacity * 2.55))):02x}'


def _luminance(c) -> float:
    return 0.2126 * c.red + 0.7152 * c.green + 0.0722 * c.blue


def _faint(rgba, fg) -> bool:
    """Ink close to the bar's own background (dark ink on a dark bar, white on a light one)."""
    return abs(_luminance(rgba) - (1.0 - _luminance(fg))) < 0.3


def _stroke_sample(cr, width: float, height: float, size: float, rgba, flat: bool, pad: float = 6.0,
                   fg=None) -> None:
    """A short handwritten-looking stroke across (pad .. width - pad) at its real width; ink that would vanish
    into the bar (`fg` is the bar's text colour) gets a hairline edge in the text colour."""
    size = max(0.75, min(size, height - 4))
    left = pad + size / 2 if not flat else pad
    right = width - (pad + size / 2 if not flat else pad)
    mid = height / 2
    amp = 0.0 if flat else max(0.0, min(height / 2 - size / 2 - 2, height * 0.16))   # a highlighter runs straight
    cr.move_to(left, mid + amp)
    cr.curve_to(left + (right - left) * 0.35, mid - amp * 2.2, left + (right - left) * 0.65, mid + amp * 2.2,
                right, mid - amp)
    import cairo
    cr.set_line_cap(cairo.LINE_CAP_BUTT if flat else cairo.LINE_CAP_ROUND)
    if fg is not None and not flat and _faint(rgba, fg):
        cr.set_line_width(size + 2)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.45)
        cr.stroke_preserve()
    cr.set_line_width(size)
    cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
    cr.stroke()


def _ink_rgba(widget, ink: str, tool: str, opacity: float | None, paper_ink: str | None = None):
    from gi.repository import Gdk
    rgba = Gdk.RGBA()
    if ink == 'ink' or not rgba.parse(ink):
        # "Ink" as the page draws it (set_paper_ink), else the text colour
        if not (paper_ink and rgba.parse(paper_ink)):
            rgba = widget.get_color()
    if tool == 'highlighter':
        rgba.alpha = (opacity if opacity is not None else 38) / 100
    elif tool == 'pencil':
        rgba.alpha = 0.82
    return rgba


class InkSwatch(ColorSwatch):
    """ColorSwatch that also takes 'ink' (drawn in the control's text colour: the ink that follows the
    paper) and 'auto' (half light, half dark: follows the appearance), and draws a hairline edge so a
    white or near-background colour still reads. `set_value()` changes the colour in place."""
    __gtype_name__ = 'LumaUIInkSwatch'

    def __init__(self, value: str, label: str, *, context, auto=('#ffffff', '#23252b')):
        self.value, self.auto = value, auto
        self.ink_colour = None      # how 'ink' draws (the page's ink); None: the control's text colour
        super().__init__('#000000' if value in ('ink', 'auto') else value, label, context=context)
        self.add_css_class('lumaui-ink-swatch')

    def set_value(self, value: str, label: str) -> None:
        from gi.repository import Gdk
        rgba = Gdk.RGBA()
        if value not in ('ink', 'auto') and not rgba.parse(value):
            raise ValueError('Invalid swatch colour')
        self.value, self._rgba = value, rgba
        self.set_tooltip_text(label)
        self.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self.get_child().queue_draw()

    def _draw_colour(self, widget, cr, width, height):
        from gi.repository import Gdk
        cx, cy, r = width / 2, height / 2, 7
        fg = self.get_color()
        if self.value == 'auto':
            for start, colour in ((_TAU / 4, self.auto[0]), (-_TAU / 4, self.auto[1])):
                c = Gdk.RGBA()
                c.parse(colour)
                cr.move_to(cx, cy)
                cr.arc(cx, cy, r, start, start + _TAU / 2)
                cr.close_path()
                cr.set_source_rgba(c.red, c.green, c.blue, 1)
                cr.fill()
        else:
            c = fg if self.value == 'ink' else self._rgba
            if self.value == 'ink' and self.ink_colour:
                c = Gdk.RGBA()
                c.parse(self.ink_colour)
            cr.arc(cx, cy, r, 0, _TAU)
            cr.set_source_rgba(c.red, c.green, c.blue, 1)
            cr.fill()
        edge = 0.22
        if self.value not in ('auto',):
            edge = 0.5 if _faint(c, fg) else 0.22       # dark ink on a dark bar keeps its outline
        cr.arc(cx, cy, r - 0.5, 0, _TAU)
        cr.set_line_width(1)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, edge)
        cr.stroke()
        if self.get_active():
            cr.arc(cx, cy, 10, 0, _TAU)
            cr.set_line_width(2)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, fg.alpha)
            cr.stroke()


class PenTools(MarkupTools):
    """Handwriting tools for the action bar's tool mode: one bar, never an island over it.

        tools = PenTools(('pen', 'pencil', 'highlighter', 'eraser', 'lasso', 'shapes'), context=context,
                         on_tool=choose_tool, on_style=lambda ink, width: canvas.set_style(ink=ink, width=width),
                         on_option=lambda tool, mode: canvas.set_eraser(mode), on_state=save)
        tools.restore(saved)            # each tool's own widths, colours and slots
        center.show_tools(tools, before=[draw], after=[undo, redo, SEPARATOR, camera, scan, insert])
        tools.set_actions('lasso', [BarAction('trash-2', tooltip='Delete selection', sensitive=False, ...)])

    `tools.keys` (the tool keys) goes in the bar's row; the PenTools box itself is the lit tool's details,
    the bar's second row (`ActionCenter.show_tools`): its three quick widths (drawn as strokes at their real
    width and colour) and its three quick colours; the eraser's modes; a tool's own actions (`set_actions`).
    The slot in use is filled (widths) or ringed (colours), and pressed for assistive technology.
    Tapping the lit tool, the slot in use or the Options key grows the bar further in place: a width slider
    with a live stroke, the highlighter's opacity, the fuller colour set and a custom colour. Moving
    the slider or choosing a colour changes the slot in use (GoodNotes' presets). A press outside the bar
    folds that (`fold_details`). Each tool keeps its own slots; `state()` is everything to keep across
    restarts and `on_state(state)` reports changes. On a phone the bar puts the keys under the details:
    the whole bar is the bottom drawer.
    """
    __gtype_name__ = 'LumaUIPenTools'

    def __init__(self, tools: Iterable, *, context, colours=PEN_COLOURS, defaults=None,
                 on_tool: Callable[[str], None] | None = None,
                 on_style: Callable[[str, float], None] | None = None,
                 on_state: Callable[[dict], None] | None = None,
                 options: dict | None = None,
                 on_option: Callable[[str, str], None] | None = None):
        import copy
        super().__init__(tools, context=context, inks=((c, n) for c, n in colours if c != 'ink'), widths=(),
                         ink='ink', width=3.0, on_tool=on_tool, style_label='Options',
                         options=options, on_option=on_option)
        self.add_css_class('lumaui-pen-tools')
        self.colours = tuple(colours)
        self.defaults = copy.deepcopy(defaults or PEN_DEFAULTS)
        self.memory = copy.deepcopy(self.defaults)
        self.on_style, self.on_state = on_style, on_state
        self.expanded = False
        self.custom_open = False
        self._detail_tool = None
        self._quiet = False
        self._shown = False
        self._press_folded = False
        self.actions = {}
        from .icons import image
        # The options key (sliders) leaves the tool row for the end of the style row.
        self.row.remove(self.style_button)
        self.buttons.remove(self.style_button)
        self.style_button.set_child(image('sliders-horizontal'))
        # Not a palette of its own: the box is the bar's details row, the keys go in the bar's row.
        for css in ('lumaui-ac-bar', 'lumaui-tool-palette'):
            self.remove_css_class(css)
        self.add_css_class('lumaui-pen-details')
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.remove(self.scroller)
        self.keys = self.scroller
        self.keys.add_css_class('lumaui-pen-keys')
        self.detail = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, reveal_child=False)
        self.detail.add_css_class('lumaui-pen-detail-reveal')
        # A folded vertical revealer still measures its child's full width: a stale detail (the pen's
        # slider and colours) would hold the bar wide after a tool without one is lit (the lasso's gap).
        self.detail.connect('notify::child-revealed', self._detail_folded)
        self.style_row = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.style_row.add_css_class('lumaui-pen-styles')
        self.append(self.detail)
        self.append(self.style_row)
        self._build_quick()
        self._show_style()

    # ── the quick row ──
    def _build_quick(self) -> None:
        from .action_center import BarAction, make_control
        from .widgets import ConnectedButtonGroup
        from .content_type import apply_type
        rule = Gtk.Box(valign=Gtk.Align.CENTER)
        rule.add_css_class('lumaui-bar-rule')
        rule.add_css_class('explicit-rule')
        self.width_buttons = []
        self.widths_box = Gtk.Box(spacing=2)
        self.widths_box.add_css_class('lumaui-pen-widths')
        for slot in range(3):
            button = make_control(BarAction('minus', tooltip='Width', on_activate=lambda s=slot: self._width_slot(s)))
            button.add_css_class('lumaui-pen-width')
            area = Gtk.DrawingArea(content_width=34, content_height=26, valign=Gtk.Align.CENTER)
            area.set_draw_func(self._draw_width, slot)
            button.set_child(area)
            self.widths_box.append(button)
            self.width_buttons.append(button)
        self.colours_box = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER)
        self.colours_box.add_css_class('lumaui-pen-colours')
        self.colour_buttons = []
        for slot in range(3):
            swatch = InkSwatch('ink', 'Ink', context=self.context)
            swatch.connect('clicked', self._colour_slot, slot)
            self.colours_box.append(swatch)
            self.colour_buttons.append(swatch)
        self.modes_box = Gtk.Box(valign=Gtk.Align.CENTER)
        self.modes_box.add_css_class('lumaui-pen-modes')
        self.mode_buttons = {}
        for tool, choices in self.options.items():
            row = ConnectedButtonGroup()
            group = None
            buttons = {}
            for value, title in choices:
                button = Gtk.ToggleButton(label=title, group=group)
                group = group or button
                apply_type(button, 'caption')
                button.set_active(value == self.option[tool])
                button.connect('toggled', self._mode_toggled, tool, value)
                row.append(button)
                buttons[value] = button
            row.option_tool = tool
            self.modes_box.append(row)
            self.mode_buttons[tool] = (row, buttons)
        self.actions_box = Gtk.Box(valign=Gtk.Align.CENTER)
        self.actions_box.add_css_class('lumaui-pen-actions')
        self.style_rule = rule
        for child in (self.widths_box, rule, self.colours_box, self.modes_box, self.actions_box, self.style_button):
            self.style_row.append(child)

    def set_actions(self, tool: str, items) -> None:
        """`tool`'s own actions in its details row (Notes' lasso: Select all, Delete, Deselect), as bar
        actions; one that can't act now is `BarAction(sensitive=False)`, shown, never hidden. Called again,
        it replaces them (the app follows its selection)."""
        from .action_center import make_control
        self.actions[tool] = [make_control(item) for item in items]
        if tool == self.tool:
            self._show_style()

    def set_shown(self, shown: bool) -> None:
        """The tool mode is on: the details show while the lit tool has any."""
        self._shown = bool(shown)
        self._sync_visible()

    def _sync_visible(self) -> None:
        self.set_visible(self._shown and (self.style_row.get_visible() or self.expanded))

    def fold_details(self, source=None) -> bool:
        """A press outside the bar: fold the grown details. True when this press folded them, now or a
        moment ago (the bar's light dismiss runs first, in the window's capture phase), so the app can
        let the press only fold, never draw. A touch never folds: it is a palm or a pan until it lifts."""
        from gi.repository import Gdk, GLib
        if source == Gdk.InputSource.TOUCHSCREEN:
            return False
        if self.expanded:
            self.set_expanded(False)
            self._press_folded = True
            GLib.idle_add(self._forget_press_fold)
            return True
        return self._press_folded

    def _forget_press_fold(self) -> bool:
        self._press_folded = False
        return False

    def _detail_folded(self, revealer, _pspec) -> None:
        if not revealer.get_child_revealed() and not self.expanded:
            revealer.set_child(None)
            self._detail_tool = None

    def _mode_toggled(self, button, tool, value) -> None:
        if button.get_active():
            self._option_toggled(button, tool, value)
            self._changed_state()

    def set_option(self, tool: str, value: str) -> None:
        """The app's choice for `tool` (the eraser's mode); never reports it."""
        if tool in self.mode_buttons and value in self.mode_buttons[tool][1]:
            self.option[tool] = value
            self.mode_buttons[tool][1][value].set_active(True)

    def _draw_width(self, area, cr, width, height, slot) -> None:
        memory = self.memory.get(self.tool)
        if memory is None:
            return
        size = memory['widths'][slot]
        rgba = _ink_rgba(area, memory['inks'][memory['ink']], self.tool, memory.get('opacity'), self.paper_ink)
        _stroke_sample(cr, width, height, size, rgba, self.tool == 'highlighter', pad=4, fg=area.get_color())

    paper_ink = None

    def set_paper_ink(self, colour: str | None) -> None:
        """How "Ink" draws on the page now ('#1d1d22' on light paper, '#f2f2f4' on dark): the samples and
        swatches show it, so a light paper in a dark window still shows dark ink."""
        if colour == self.paper_ink:
            return
        self.paper_ink = colour
        swatches = list(self.colour_buttons) + list(getattr(self, 'palette_buttons', {}).values())
        for swatch in swatches:
            swatch.ink_colour = colour
            swatch.get_child().queue_draw()
        for button in self.width_buttons:
            button.get_child().queue_draw()
        if getattr(self, 'preview', None) is not None:
            self.preview.queue_draw()

    # ── state ──
    def _memory(self):
        return self.memory.get(self.tool)

    def style(self) -> tuple[str, float] | None:
        """(ink, width) the lit tool draws with, or None for a tool without (eraser, lasso)."""
        memory = self._memory()
        if memory is None:
            return None
        ink = memory['inks'][memory['ink']]
        opacity = memory.get('opacity') if self.tool == 'highlighter' else None
        return ink_with_opacity(ink, opacity), float(memory['widths'][memory['width']])

    def state(self) -> dict:
        """Everything worth keeping across restarts, as JSON-ready data."""
        import copy
        return {'v': 1, 'tool': self.tool, 'options': dict(self.option), 'tools': copy.deepcopy(self.memory)}

    def restore(self, state) -> None:
        """Take back what `state()` gave (a damaged or older save keeps the defaults where it is wrong)."""
        if not isinstance(state, dict):
            return
        tools = state.get('tools') if isinstance(state.get('tools'), dict) else {}
        for tool, saved in tools.items():
            if tool not in self.memory or not isinstance(saved, dict):
                continue
            memory = self.memory[tool]
            low, high = PEN_RANGES.get(tool, PEN_RANGE)
            widths = saved.get('widths')
            if isinstance(widths, list) and len(widths) == 3 and all(
                    isinstance(w, (int, float)) and low <= w <= high for w in widths):
                memory['widths'] = [float(w) for w in widths]
            inks = saved.get('inks')
            if isinstance(inks, list) and len(inks) == 3 and all(_valid_ink(i) for i in inks):
                memory['inks'] = list(inks)
            for key in ('width', 'ink'):
                if saved.get(key) in (0, 1, 2):
                    memory[key] = saved[key]
            opacity = saved.get('opacity')
            if 'opacity' in memory and isinstance(opacity, (int, float)) and PEN_OPACITY[0] <= opacity <= PEN_OPACITY[1]:
                memory['opacity'] = round(opacity)
        options = state.get('options') if isinstance(state.get('options'), dict) else {}
        for tool, value in options.items():
            self.set_option(tool, value)
        self._show_style()

    def saved_tool(self, state) -> str | None:
        """The tool `state` was left on, if it is one of these tools."""
        tool = state.get('tool') if isinstance(state, dict) else None
        return tool if tool in self.tool_buttons else None

    def _changed_state(self) -> None:
        if self.on_state is not None and not self._quiet:
            self.on_state(self.state())

    def _changed_style(self) -> None:
        style = self.style()
        if style is not None and self.on_style is not None:
            self.on_style(*style)
        self._changed_state()

    # ── choosing ──
    def _chosen(self, key: str) -> None:
        if key == self.tool:
            self.set_expanded(not self.expanded)    # the lit tool again: its details, in the bar
            return
        super()._chosen(key)

    def set_tool(self, key: str | None) -> None:
        """Light `key`, show its widths and colours and report its style (each tool keeps its own)."""
        changed = key != self.tool
        first = self.tool is None
        super().set_tool(key)
        if changed:
            self.custom_open = False
            if self.expanded:
                self.set_expanded(False)    # another tool folds the details (Apple, GoodNotes)
        self._show_style()
        if self.expanded:
            self._build_detail()
        if changed:
            self._quiet = first            # lighting the first tool is not a change worth saving
            try:
                self._changed_style()
            finally:
                self._quiet = False

    def open_style(self, anchor=None, *, widths=None):
        """The Options key: grow or fold the bar (no floating menu)."""
        self.set_expanded(not self.expanded)
        return None

    def _width_slot(self, slot: int) -> None:
        memory = self._memory()
        if memory is None:
            return
        if memory['width'] == slot:
            self.set_expanded(not self.expanded)
            return
        memory['width'] = slot
        self._show_style()
        self._sync_detail()
        self._changed_style()

    def _colour_slot(self, swatch, slot: int) -> None:
        memory = self._memory()
        if memory is None or self._quiet:
            return
        if memory['ink'] == slot:
            self._show_style()          # a toggle button flips itself: keep the slot in use pressed
            self.set_expanded(not self.expanded)
            return
        memory['ink'] = slot
        self._show_style()
        self._sync_detail()
        self._changed_style()

    def set_expanded(self, expanded: bool) -> None:
        """Grow the bar into the lit tool's details (width slider, colours), or fold it."""
        expanded = bool(expanded) and self._memory() is not None
        if expanded and not self.expanded:
            self._build_detail()
        self.expanded = expanded
        if not expanded:
            self.custom_open = False
        self.detail.set_reveal_child(expanded)
        if not expanded and not self.detail.get_child_revealed():
            self._detail_folded(self.detail, None)
        self._sync_visible()
        for css in ('on',):
            (self.style_button.add_css_class if expanded else self.style_button.remove_css_class)(css)
        self.style_button.update_state([Gtk.AccessibleState.EXPANDED], [int(expanded)])
        self.queue_resize()

    # ── what shows ──
    def _show_style(self) -> None:
        memory = self._memory()
        drawing = memory is not None
        option_tool = self.tool if self.tool in self.mode_buttons else None
        actions = self.actions.get(self.tool, ())
        child = self.actions_box.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            if child not in actions:
                self.actions_box.remove(child)
            child = following
        for widget in actions:
            if widget.get_parent() is not self.actions_box:
                self.actions_box.append(widget)
        self.actions_box.set_visible(bool(actions))
        self.widths_box.set_visible(drawing)
        self.colours_box.set_visible(drawing)
        self.style_rule.set_visible(drawing)
        self.style_button.set_visible(drawing)
        self.modes_box.set_visible(option_tool is not None)
        for row, _buttons in self.mode_buttons.values():
            row.set_visible(row.option_tool == option_tool)
        self.style_row.set_visible(drawing or option_tool is not None or bool(actions))
        self._sync_visible()
        if not drawing:
            return
        for slot, button in enumerate(self.width_buttons):
            on = slot == memory['width']
            (button.add_css_class if on else button.remove_css_class)('on')
            button.update_state([Gtk.AccessibleState.PRESSED],
                                [int(Gtk.AccessibleTristate.TRUE if on else Gtk.AccessibleTristate.FALSE)])
            label = f'Width {memory["widths"][slot]:g}'
            button.set_tooltip_text(label)
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.get_child().queue_draw()
        self._quiet = True
        try:
            for slot, swatch in enumerate(self.colour_buttons):
                value = memory['inks'][slot]
                swatch.set_value(value, _ink_name(value))
                swatch.set_active(slot == memory['ink'])
        finally:
            self._quiet = False

    # ── the grown bar ──
    def _build_detail(self) -> None:
        from .media_adjust import ValueSlider
        from .widgets import ConnectedButtonGroup
        from .action_center import BarAction, make_control
        memory = self._memory()
        if memory is None:
            return
        self._detail_tool = self.tool
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class('lumaui-pen-detail')
        self.preview = Gtk.DrawingArea(content_height=44, hexpand=True)
        self.preview.add_css_class('lumaui-pen-preview')
        self.preview.set_draw_func(self._draw_preview)
        box.append(self.preview)
        low, high = PEN_RANGES.get(self.tool, PEN_RANGE)
        default = self.defaults[self.tool]['widths'][memory['width']]
        self.size_slider = ValueSlider('Size', memory['widths'][memory['width']], low, high, step=0.5,
                                       default=default, on_change=self._size_moved)
        box.append(self.size_slider)
        self.opacity_slider = None
        if 'opacity' in memory:
            self.opacity_slider = ValueSlider('Opacity', memory['opacity'], *PEN_OPACITY, unit='%', step=1,
                                              default=self.defaults[self.tool].get('opacity', 38),
                                              on_change=self._opacity_moved)
            box.append(self.opacity_slider)
        grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, halign=Gtk.Align.CENTER)
        grid.add_css_class('lumaui-pen-palette')
        self.palette_buttons = {}
        per_row = 6
        rows = [self.colours[i:i + per_row] for i in range(0, len(self.colours), per_row)]
        for k, chunk in enumerate(rows):
            row = ConnectedButtonGroup(compact=True, context=self.context)
            for value, title in chunk:
                swatch = InkSwatch(value, title, context=self.context)
                swatch.ink_colour = self.paper_ink
                swatch.connect('toggled', self._palette_toggled, value)
                row.append(swatch)
                self.palette_buttons[value] = swatch
            if k == len(rows) - 1 and self._picker_available():
                custom = make_control(BarAction('plus', tooltip='Custom colour', on_activate=self._toggle_custom))
                custom.add_css_class('lumaui-pen-custom')
                row.append(custom)
                self.custom_button = custom
            grid.append(row)
        box.append(grid)
        self.picker_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        box.append(self.picker_slot)
        self.detail.set_child(box)
        self._sync_detail()

    def _picker_available(self) -> bool:
        try:
            from .creative_parts import lumaui_module
            return hasattr(lumaui_module(), 'ColorPicker')
        except (ImportError, ValueError):
            return False

    def _sync_detail(self) -> None:
        """The grown bar follows the slot in use (its width, its colour) and the tool."""
        if self.detail.get_child() is None:
            return
        if self._detail_tool != self.tool:
            self._build_detail()
            return
        memory = self._memory()
        self._quiet = True
        try:
            self.size_slider.set_value(memory['widths'][memory['width']])
            self.size_slider.default = self.defaults[self.tool]['widths'][memory['width']]
            ink = memory['inks'][memory['ink']]
            for value, swatch in self.palette_buttons.items():
                swatch.set_active(value == ink)
        finally:
            self._quiet = False
        self.preview.queue_draw()
        self.picker_slot.set_visible(self.custom_open)

    def _draw_preview(self, area, cr, width, height) -> None:
        memory = self._memory()
        if memory is None:
            return
        rgba = _ink_rgba(area, memory['inks'][memory['ink']], self.tool, memory.get('opacity'), self.paper_ink)
        span = min(width, 240)
        cr.translate((width - span) / 2, 0)
        _stroke_sample(cr, span, height, memory['widths'][memory['width']], rgba, self.tool == 'highlighter', pad=10,
                       fg=area.get_color())

    def _size_moved(self, value: float) -> None:
        memory = self._memory()
        if memory is None or self._quiet:
            return
        memory['widths'][memory['width']] = round(float(value), 1)
        self._show_style()
        self.preview.queue_draw()
        self._changed_style()

    def _opacity_moved(self, value: float) -> None:
        memory = self._memory()
        if memory is None or self._quiet or 'opacity' not in memory:
            return
        memory['opacity'] = round(value)
        self._show_style()
        self.preview.queue_draw()
        self._changed_style()

    def _palette_toggled(self, swatch, value: str) -> None:
        if self._quiet:
            return
        memory = self._memory()
        if not swatch.get_active():
            if memory is not None and memory['inks'][memory['ink']] == value:
                self._quiet = True
                swatch.set_active(True)     # choosing the colour in use again leaves it chosen
                self._quiet = False
            return
        self._set_slot_ink(value)

    def _set_slot_ink(self, value: str) -> None:
        memory = self._memory()
        if memory is None or not _valid_ink(value):
            return
        memory['inks'][memory['ink']] = value       # the slot in use takes the colour (it is a preset)
        self._show_style()
        self._sync_detail()
        self._changed_style()

    def _toggle_custom(self) -> None:
        self.custom_open = not self.custom_open
        if self.custom_open and self.picker_slot.get_first_child() is None:
            from .creative_parts import ColorPicker
            memory = self._memory()
            ink = memory['inks'][memory['ink']]
            picker = ColorPicker(None if ink == 'ink' else ink.lstrip('#').upper(), with_alpha=False,
                                 palette=[c.lstrip('#').upper() for c, _n in self.colours if c != 'ink'],
                                 on_change=self._picked)
            self.picker_slot.append(picker)
        (self.custom_button.add_css_class if self.custom_open else self.custom_button.remove_css_class)('on')
        self.picker_slot.set_visible(self.custom_open)
        self.queue_resize()

    def _picked(self, *args) -> None:
        rgba = next((a for a in args if hasattr(a, 'red')), None)
        if rgba is None:
            return
        value = '#{:02x}{:02x}{:02x}'.format(*(round(max(0.0, min(1.0, c)) * 255)
                                               for c in (rgba.red, rgba.green, rgba.blue)))
        self._set_slot_ink(value)

    _phone_shape = None

    def _width(self, width):
        self._set_phone(0 < width < 560)

    def _set_phone(self, phone: bool) -> bool:
        """A phone: the details span the bar (the bar itself is the bottom drawer)."""
        if phone == self._phone_shape:
            return False
        self._phone_shape = phone
        (self.add_css_class if phone else self.remove_css_class)('phone')
        self.queue_resize()
        return False
