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
            for value, title in self.widths:
                button = Gtk.Button(label=title)
                apply_type(button, 'caption')
                button.connect('clicked', lambda _b, v=value: self._width_chosen(v))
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
