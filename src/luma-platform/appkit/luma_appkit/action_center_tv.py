# SPDX-License-Identifier: Apache-2.0
"""LumaUI on TV: the action center as the bar on demand.

The Python kit's half of the C kit's TV action bar (`LumaActionCenter`'s
`lumaui-tv-demand`, driven by `luma-tv-frame.c`; docs/developer-platform/
tv-mode.md, "The action bar on a TV"). An `ActionCenter` attached to a page's
layer host turns this mode on by itself in TV posture and off again when the
posture ends, putting every size and widget back as it was. Nothing changes
for the app's items (`BarAction`, `BarSearch`, `more=`, `grow()`,
`open_search()`); they are drawn at TV size and driven by the remote:

- The bar is hidden until asked for: the Menu key, `tv_open()` (an app's held
  OK), or `tv_peek()` (shown for a moment without the remote). While it is up
  it holds the remote; when it goes, the remote returns where it came from.
- Left and Right move along the row in order (never spatially, never
  wrapping); Up or Back puts it away; Down does nothing. OK acts, and an
  action that has acted puts the bar away, unless the item `stays`
  (`BarAction(stays=True)`: its result shows in the bar, as zoom and Save).
- ⋯ and other panels grow one row above the bar's row in the same glass;
  Down or Back folds it and the remote returns to ⋯.
- A field that is the point (a search, find) replaces the row; the app's
  row keeps its own keys (Up and Down there are the app's), and the bar goes
  when the field closes.
- An icon-only item keeps only an icon that needs no words (back, forward,
  reload, −, +, ⋯, ✕); every other one shows its words beside the icon.
- The bar holding a focused field rides the TV keyboard
  (`TV["keyboard"]["above"]`). `tv_covered()` is how much of the window,
  from its bottom, the bar and keyboard cover now (`tv-covered-changed`).

Sizes come from `TV["action_bar"]` in TV units (`add_tv_style`); the remote's
focus is the `key` material, a grown row's source the `chip`.
"""
from __future__ import annotations

import os
import weakref
from typing import TYPE_CHECKING, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import lumaui_tokens as tokens  # noqa: E402

if TYPE_CHECKING:  # pragma: no cover
    from .action_center import ActionCenter

__all__ = ["TvDemand", "QUIET_ICONS", "words_for"]

TV = tokens.TV
#: The bar on demand turns on in TV posture only once its TV conform has passed
#: (handoffs viola-find-20261124/TV-HANDOFF.md). Until then TV posture keeps
#: today's desktop bar; LUMA_UI_TV_DEMAND=1 turns it on for that work.
ENABLED = os.environ.get("LUMA_UI_TV_DEMAND") == "1"
#: Icons that need no words on a TV (spec: back, forward, reload, −, +, ⋯ and ✕).
QUIET_ICONS = frozenset({
    "chevron-left", "chevron-right", "arrow-left", "arrow-right", "rotate-cw", "rotate-ccw", "refresh-cw",
    "minus", "plus", "zoom-in", "zoom-out", "ellipsis", "x",
})
_OK_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter, Gdk.KEY_space, Gdk.KEY_Select)
_BACK_KEYS = (Gdk.KEY_Escape, Gdk.KEY_Back)
_MENU_KEYS = (Gdk.KEY_Menu,)


def words_for(button: Gtk.Widget) -> str:
    """The words an icon-only bar item shows beside its icon on a TV ("" for a quiet icon)."""
    item = getattr(button, "bar_item", None)
    icon = getattr(item, "icon", None)
    if not icon or icon in QUIET_ICONS:
        return ""
    words = getattr(item, "label", None) or getattr(item, "tooltip", None) or button.get_tooltip_text() or ""
    # A tooltip names its shortcut ("Previous (Shift+Enter)"): a TV shows the words alone.
    return words.split(" (")[0].strip()


def _sheet(opaque: bool) -> str:
    from .tv_stage import tv_material
    m = lambda name: tv_material(name, opaque=opaque)  # noqa: E731
    ab = TV["action_bar"]
    c = ".lumaui-action-center.lumaui-tv-demand"
    key = (f"background-image: linear-gradient(180deg, {m('key_top')}, {m('key_bottom')}); color: {m('key_ink')};"
           f" box-shadow: inset 0 1.5tv 0 {m('key_glint')}, 0 0 0 1.5tv {m('key_rim')}, 0 3tv 10tv {m('key_drop')};")
    chip = (f"background-color: {m('chip')}; background-image: none; color: {m('ink')};"
            f" box-shadow: inset 0 1.5tv 0 {m('chip_glint')}, 0 0 0 1.5tv {m('chip_rim')}, 0 2tv 5tv {m('chip_drop')};")
    return f"""
/* GTK cannot blur the page behind a bar (the engine's view is another surface): the bar is the
   opaque material of Reduce Transparency, never unblurred translucency (the C kit's bar_solid). */
{c} box.lumaui-ac-bar {{ min-height: {ab['item_height']}tv; padding: {ab['padding']}tv; border-radius: {ab['radius']}tv; border-spacing: 0;
  background-color: {tv_material('bar', opaque=True)}; background-image: none; border: none;
  box-shadow: inset 0 1.5tv 0 {m('bar_glint')}, 0 0 0 1.5tv {m('bar_rim')}, 0 18tv 44tv -10tv {m('bar_drop')}; }}
{c} box.lumaui-ac-row {{ border-spacing: {ab['gap']}tv; min-height: {ab['item_height']}tv; padding: 0; margin: 0; }}
{c} button.lumaui-bar-button {{ min-height: {ab['item_height']}tv; min-width: {ab['item_min_width']}tv;
  padding: 0 {ab['item_padding_x']}tv; margin: 0; border-radius: {ab['item_radius']}tv;
  border: none; outline: none; background: none; box-shadow: none; color: {m('ink_2')}; }}
{c} button.lumaui-bar-button.icon:not(.lumaui-tv-words) {{ padding: 0; }}
{c} button.lumaui-bar-button box {{ border-spacing: 12tv; }}
{c} button.lumaui-bar-button label {{ font-family: Figtree, sans-serif; font-size: {ab['item_size']}tv;
  font-weight: {ab['item_weight']}; color: inherit; }}
{c} button.lumaui-bar-button image {{ -gtk-icon-size: {ab['icon']}tv; color: inherit; }}
{c} button.lumaui-bar-button:disabled {{ opacity: 0.35; filter: none; }}
{c} button.lumaui-bar-button.on {{ {chip} }}
{c} button:focus-visible, {c} button.lumaui-bar-button:focus-visible {{ {key} }}
{c} button:focus-visible label, {c} button:focus-visible image {{ color: {m('key_ink')}; }}
{c} .lumaui-bar-rule {{ min-width: {ab['divider_width']}tv; min-height: {ab['divider_height']}tv;
  margin: 0 {ab['divider_margin']}tv; background-color: alpha(white, 0.14); }}
{c} .lumaui-bar-rule.space {{ min-width: 0; min-height: 0; margin: 0 2tv; background: none; }}
{c} label.lumaui-tv-quiet {{ font-family: Figtree, sans-serif; font-size: 22tv; font-weight: 650; color: {m('ink_3')}; }}
{c} entry.lumaui-bar-search {{ min-height: {ab['item_height']}tv; min-width: {ab['item_min_width']}tv; padding: 0 24tv;
  border-radius: 22tv; background-color: {m('well')}; background-image: none;
  box-shadow: inset 0 0 0 1px {m('well_rim')}, inset 0 1.5tv 3tv {m('well_shade')}; color: {m('ink_2')}; outline: none; }}
{c} entry.lumaui-bar-search text {{ font-size: 24tv; font-weight: 650; color: {m('ink')}; }}
{c} entry.lumaui-bar-search text > placeholder {{ color: {m('ink_3')}; }}
{c} entry.lumaui-bar-search image {{ -gtk-icon-size: 32tv; color: inherit; }}
{c} entry.lumaui-bar-search button {{ min-height: 0; min-width: 0; padding: 0; background: none; box-shadow: none; }}
{c} entry.lumaui-bar-search:focus-within {{ {key} }}
{c} entry.lumaui-bar-search:focus-within text {{ color: {m('key_ink')}; }}
{c} entry.lumaui-bar-search.lumaui-tv-typing {{ background-image: none; background-color: oklch(0.14 0.008 265 / 0.92);
  color: {m('ink')}; box-shadow: 0 0 0 4tv white; }}
{c} entry.lumaui-bar-search.lumaui-tv-typing text {{ color: {m('ink')}; caret-color: oklch(0.75 0.14 250); }}
{c} scrolledwindow.lumaui-ac-panel {{ margin: 0; padding: 0; border: none; background: none; }}
{c} scrolledwindow.lumaui-ac-panel > viewport {{ padding: 0; }}
{c} .lumaui-panel-list.lumaui-tv-row {{ border-spacing: {ab['gap']}tv; padding: 0 0 9tv; margin: 0 0 10tv;
  border-bottom: 1.5tv solid alpha(white, 0.1); }}
{c} .lumaui-panel-list.lumaui-tv-row > .lumaui-panel-rule {{ min-width: 0; min-height: 0; margin: 0; background: none; }}
{c} button.lumaui-panel-row {{ min-height: {ab['item_height']}tv; padding: 0 {ab['item_padding_x']}tv; margin: 0;
  border-radius: {ab['item_radius']}tv; border: none; outline: none; background: none; box-shadow: none; color: {m('ink_2')}; }}
{c} button.lumaui-panel-row box {{ border-spacing: 12tv; }}
{c} button.lumaui-panel-row label {{ font-family: Figtree, sans-serif; font-size: {ab['item_size']}tv;
  font-weight: {ab['item_weight']}; color: inherit; }}
{c} button.lumaui-panel-row image {{ -gtk-icon-size: {ab['icon']}tv; color: inherit; }}
{c} button.lumaui-panel-row:disabled {{ opacity: 0.35; filter: none; }}
{c} button.lumaui-panel-row:focus-visible {{ {key} }}
"""


class TvDemand:
    """One action center's TV mode: on demand, the remote's keys, the keyboard ride, words on TV."""

    def __init__(self, center: "ActionCenter") -> None:
        self._center = weakref.ref(center)
        self.demand = False
        self.opened = False
        self.peeking = False
        self._from: Callable[[], Gtk.Widget | None] = lambda: None
        self._stop_posture: Callable[[], None] | None = None
        self._stop_keyboard: Callable[[], None] | None = None
        self._keyboard = False
        self._keys: tuple[Gtk.Widget, Gtk.EventController] | None = None
        self._peek_source = 0
        self._covered = 0
        self._close_check = 0
        self._sheet_added = False

    @property
    def center(self) -> "ActionCenter | None":
        return self._center()

    # ── posture ─────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._stop_posture is None:
            from .lumaui import watch_posture
            self._stop_posture = watch_posture(self._posture)

    def stop(self) -> None:
        if self._stop_posture is not None:
            self._stop_posture()
            self._stop_posture = None
        self.set_demand(False)

    def _posture(self, tv: bool) -> None:
        center = self.center
        self.set_demand(ENABLED and bool(tv) and center is not None and center.host is not None)

    def set_demand(self, demand: bool) -> None:
        center = self.center
        if center is None or demand == self.demand:
            return
        from . import lumaui
        self.demand = demand
        self.opened = self.peeking = False
        self._from = lambda: None
        self._cancel_peek()
        lumaui.set_css_class(center, "lumaui-tv-demand", demand)
        if demand:
            if not self._sheet_added:
                from .tv_stage import add_tv_style
                add_tv_style(_sheet)
                self._sheet_added = True
            self._sync_unit()
            self._attach_keys()
            from .tv_keyboard import watch_tv_keyboard
            self._stop_keyboard = watch_tv_keyboard(self._keyboard_changed)
            self.dress()
        else:
            if self._stop_keyboard is not None:
                self._stop_keyboard()
                self._stop_keyboard = None
            self._keyboard = False
            self._detach_keys()
            self.undress()
        center.props.tv_demand = demand
        center._tv_visibility()
        center._apply_width()
        self._set_covered()

    def shown(self) -> bool:
        return not self.demand or self.opened or self.peeking

    def _sync_unit(self) -> None:
        center = self.center
        root = center.get_root() if center is not None else None
        if isinstance(root, Gtk.Widget) and root.get_width() > 0:
            from .lumaui import tv_unit
            from .tv_stage import _style
            style = _style(root.get_display())
            if style is not None:
                style.set_unit(tv_unit(root.get_width(), root.get_height()))

    def unit(self) -> float:
        center = self.center
        host = center.host if center is not None else None
        root = center.get_root() if center is not None else None
        from .lumaui import tv_unit
        for widget in (root, host):
            if isinstance(widget, Gtk.Widget) and widget.get_width() > 0:
                return tv_unit(widget.get_width(), widget.get_height())
        return 1.0

    # ── up and away ─────────────────────────────────────────────────────

    def open(self, from_widget: Gtk.Widget | None = None, *, focus: Gtk.Widget | None = None) -> None:
        center = self.center
        if center is None or not self.demand or center.state == "hidden":
            return
        self._cancel_peek()
        if from_widget is not None and not from_widget.is_ancestor(center):
            ref = weakref.ref(from_widget)
            self._from = ref
        if not self.opened:
            self.opened = True
            center._tv_visibility()
            self._set_covered()
        self._land(focus, tries=30)

    def close(self) -> None:
        center = self.center
        if center is None or not self.opened:
            return
        if center.grown is not None:
            center._fold_panel(quiet=True)
        if center.searching:
            center.close_search()
        self.opened = False
        root = center.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Root) else None
        inside = focus is not None and (focus is center or focus.is_ancestor(center))
        center._tv_visibility()
        self._set_covered()
        back = self._from()
        self._from = lambda: None
        if back is not None and back.get_mapped() and back.grab_focus():
            return
        host = center.host
        if isinstance(root, Gtk.Root) and (inside or focus is None) and host is not None:
            root.set_focus(None)
            host.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def peek(self, ms: int = 3000) -> None:
        center = self.center
        if center is None or not self.demand or self.opened or center.state == "hidden":
            return
        self._cancel_peek()
        self.peeking = True
        center._tv_visibility()
        self._set_covered()

        def done() -> bool:
            self._peek_source = 0
            self._end_peek()
            return GLib.SOURCE_REMOVE
        self._peek_source = GLib.timeout_add(max(0, int(ms)), done)

    def _end_peek(self) -> None:
        self._cancel_peek()
        if self.peeking:
            self.peeking = False
            center = self.center
            if center is not None:
                center._tv_visibility()
            self._set_covered()

    def _cancel_peek(self) -> None:
        if self._peek_source:
            GLib.source_remove(self._peek_source)
            self._peek_source = 0

    def _land(self, focus: Gtk.Widget | None, tries: int) -> None:
        """Put the remote on `focus`, or the row's first item that can act, once the bar is on screen."""
        center = self.center
        if center is None or not self.opened:
            return
        target = focus if focus is not None else self.first_item()
        root = center.get_root()
        if isinstance(root, Gtk.Window):
            root.set_focus_visible(True)   # the remote's focus is always shown (before the grab, which keeps it)
        if target is not None and target.get_mapped() and target.grab_focus():
            if isinstance(root, Gtk.Window):
                # GTK can drop the shown focus as the bar maps: show it again once it is up.
                GLib.idle_add(lambda: (root.set_focus_visible(True), False)[1])
            return
        if tries > 0:
            GLib.timeout_add(16, lambda: (self._land(focus, tries - 1), False)[1])

    # ── the row ─────────────────────────────────────────────────────────

    def row(self) -> list[Gtk.Widget]:
        """The items the remote moves along in the row that has it, in order."""
        center = self.center
        if center is None:
            return []
        root = center.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Root) else None
        if center.grown is not None and focus is not None and focus.is_ancestor(center.panel):
            return _items(center.panel)
        part = center.entry_row if center.entry_row.get_visible() else center.bar_row
        return _items(part)

    def first_item(self) -> Gtk.Widget | None:
        center = self.center
        if center is None:
            return None
        if center.grown is not None:
            items = _items(center.panel)
        else:
            part = center.entry_row if center.entry_row.get_visible() else center.bar_row
            items = _items(part)
        # The first item that can act, never a field: a field waits to be chosen.
        return next((w for w in items if not w.has_css_class("lumaui-bar-search")), None)

    def move(self, step: int) -> bool:
        center = self.center
        root = center.get_root() if center is not None else None
        focus = root.get_focus() if isinstance(root, Gtk.Root) else None
        items = self.row()
        index = next((i for i, w in enumerate(items) if focus is not None and (focus is w or focus.is_ancestor(w))), -1)
        if index < 0:
            target = items[0] if items else None
        else:
            target = items[index + step] if 0 <= index + step < len(items) else None
        if target is not None:
            if isinstance(root, Gtk.Window):
                root.set_focus_visible(True)
            target.grab_focus()
        return True

    # ── keys ────────────────────────────────────────────────────────────

    def _attach_keys(self) -> None:
        center = self.center
        root = center.get_root() if center is not None else None
        if not isinstance(root, Gtk.Widget) or self._keys is not None:
            return
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE, name="lumaui-tv-demand")
        keys.connect("key-pressed", self._key)
        root.add_controller(keys)
        self._keys = (root, keys)

    def _detach_keys(self) -> None:
        if self._keys is not None:
            root, keys = self._keys
            root.remove_controller(keys)
            self._keys = None

    def _key(self, _controller, keyval: int, _code: int, state: Gdk.ModifierType) -> bool:
        center = self.center
        if center is None or not self.demand or not center.get_root():
            return False
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        root = center.get_root()
        focus = root.get_focus()
        inside = focus is not None and (focus is center or focus.is_ancestor(center))
        if keyval in _MENU_KEYS:
            if center.searching:
                return True  # find (a field that is the point) keeps the bar: Menu does nothing
            if self.opened:
                self.close()
            else:
                self.open(focus)
            return True
        if not self.opened:
            if self.peeking:
                self._end_peek()   # the page takes the key; the peek goes
            return False
        if not inside:
            return False
        if keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left, Gdk.KEY_Right, Gdk.KEY_KP_Right):
            if self._keyboard and isinstance(focus, Gtk.Editable):
                return False
            return self.move(-1 if keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left) else 1)
        if keyval in _OK_KEYS and focus.has_css_class("lumaui-bar-search"):
            text = next((w for w in _walk(focus) if isinstance(w, Gtk.Text)), None)
            if text is not None:
                text.grab_focus()   # the field is chosen: the TV keyboard comes up into it
                text.set_position(-1)
            return True
        in_panel = center.grown is not None and focus.is_ancestor(center.panel)
        if center.searching and not in_panel:
            return False   # the field's row is the app's: Up/Down, Back and OK are its own
        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
            if not in_panel:
                self.close()
            return True
        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            if in_panel:
                self._fold_to_anchor()
            return True
        if keyval in _BACK_KEYS:
            if center.grown is not None:
                self._fold_to_anchor()
            else:
                self.close()
            return True
        return False

    def _fold_to_anchor(self) -> None:
        center = self.center
        anchor = center._panel_anchor if center is not None else None
        center._fold_panel(quiet=True)
        if anchor is not None and anchor.get_mapped():
            anchor.grab_focus()
        else:
            self._land(None, tries=10)

    # ── after an action ─────────────────────────────────────────────────

    def acted(self, button: Gtk.Widget) -> None:
        """A bar item acted: the bar goes, unless the item stays or the bar grew or became a field."""
        if not self.opened:
            return
        item = getattr(button, "bar_item", None)
        if getattr(item, "stays", False) or getattr(item, "panel", None) is not None:
            return
        if self._close_check:
            GLib.source_remove(self._close_check)

        def check() -> bool:
            self._close_check = 0
            center = self.center
            if center is not None and self.opened and center.grown is None and not center.searching:
                self.close()
            return GLib.SOURCE_REMOVE
        self._close_check = GLib.idle_add(check)

    def search_closed(self) -> None:
        """The field that replaced the row closed: the bar goes with it (find on TV)."""
        if not self.opened:
            return

        def check() -> bool:
            center = self.center
            if center is not None and self.opened and not center.searching:
                self.close()
            return GLib.SOURCE_REMOVE
        GLib.idle_add(check)

    # ── words on TV ─────────────────────────────────────────────────────

    def dress(self) -> None:
        """Words beside the icons that need them; an action that acts puts the bar away."""
        center = self.center
        if center is None or not self.demand:
            return
        for part in (center.bar_row, center.entry_row):
            for well in _entries_in(part):
                if not getattr(well, "_tv_stop", False):
                    well._tv_stop = (well.get_focusable(),)
                    well.set_focusable(True)
        for part in (center.bar_row, center.entry_row, center.panel):
            for button in _buttons_in(part):
                if not getattr(button, "_tv_acted", False):
                    button._tv_acted = True
                    button.connect("clicked", lambda b: self.acted(b))
                if not button.has_css_class("icon") or button.has_css_class("lumaui-tv-words"):
                    continue
                words = words_for(button)
                child = button.get_child()
                if not words or not isinstance(child, Gtk.Image):
                    continue
                line = Gtk.Box(halign=Gtk.Align.CENTER)
                line.add_css_class("lumaui-bar-button-content")
                button._tv_glyph = child
                button.set_child(None)
                line.append(child)
                label = Gtk.Label(label=words)
                label.add_css_class("lumaui-bar-button-label")
                line.append(label)
                button.set_child(line)
                button.add_css_class("lumaui-tv-words")
                button.remove_css_class("image-button")
        panel = center.panel.get_child()
        if isinstance(panel, Gtk.Viewport):
            panel = panel.get_child()
        if isinstance(panel, Gtk.Box) and panel.has_css_class("lumaui-panel-list"):
            panel.set_orientation(Gtk.Orientation.HORIZONTAL)
            panel.set_halign(Gtk.Align.CENTER)
            panel.add_css_class("lumaui-tv-row")

    def undress(self) -> None:
        center = self.center
        if center is None:
            return
        for part in (center.bar_row, center.entry_row):
            for well in _entries_in(part):
                stop = getattr(well, "_tv_stop", None)
                if stop is not None:
                    well.set_focusable(stop[0])
                    del well._tv_stop
        for part in (center.bar_row, center.entry_row, center.panel):
            for button in _buttons_in(part):
                glyph = getattr(button, "_tv_glyph", None)
                if glyph is None:
                    continue
                line = button.get_child()
                if line is not None:
                    line.remove(glyph)
                button.set_child(glyph)
                button.remove_css_class("lumaui-tv-words")
                button.remove_css_class("image-button")
                del button._tv_glyph

    # ── the keyboard and what the bar covers ────────────────────────────

    def _keyboard_changed(self, visible: bool, _height: float) -> None:
        self._keyboard = bool(visible)
        center = self.center
        if center is None:
            return
        for part in (center.entry_row, center.bar_row):
            for entry in _entries_in(part):
                text = next((w for w in _walk(entry) if isinstance(w, Gtk.Text)), None)
                typing = self._keyboard and text is not None and text.has_focus()
                from . import lumaui
                lumaui.set_css_class(entry, "lumaui-tv-typing", typing)
        host = center.host
        if host is not None:
            host.queue_allocate()

    def riding(self) -> bool:
        """The bar holds the focused field while the keyboard is up: it rides the keyboard."""
        center = self.center
        if center is None or not self._keyboard:
            return False
        root = center.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Root) else None
        return isinstance(focus, Gtk.Editable) and focus.is_ancestor(center)

    def bottom(self) -> float:
        """How far above the window's bottom the bar's bottom sits, in px."""
        units = TV["keyboard"]["above"] if self.riding() else TV["action_bar"]["bottom"]
        return units * self.unit()

    def side(self) -> float:
        return TV["layout"]["safe_x"] * self.unit()

    def placed(self, host_height: int, top: int) -> None:
        self._set_covered(max(0, host_height - top) if self.demand and self.shown() else 0)

    def _set_covered(self, value: int | None = None) -> None:
        center = self.center
        if center is None:
            return
        if value is None:
            value = self._covered if self.demand and self.shown() else 0
            if not (self.demand and self.shown()):
                value = 0
        if self.riding():
            unit = self.unit()
            value = max(value, int(round((TV["keyboard"]["above"] + TV["action_bar"]["height"]) * unit)))
        if value != self._covered:
            self._covered = value
            center.emit("tv-covered-changed", value)

    def covered(self) -> int:
        return self._covered if self.demand and self.shown() else 0


# ── helpers ────────────────────────────────────────────────────────────

def _walk(widget: Gtk.Widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _shown(widget: Gtk.Widget) -> bool:
    return widget.get_visible() and widget.get_child_visible()


def _buttons_in(part: Gtk.Widget) -> list[Gtk.Button]:
    return [w for w in _walk(part) if isinstance(w, Gtk.Button)]


def _entries_in(part: Gtk.Widget) -> list[Gtk.Widget]:
    return [w for w in _walk(part) if w.has_css_class("lumaui-bar-search")]


def _items(part: Gtk.Widget) -> list[Gtk.Widget]:
    """The remote's stops in a row, in order: buttons that can act, and fields (their text)."""
    found: list[Gtk.Widget] = []

    def visit(widget: Gtk.Widget) -> None:
        if not _shown(widget):
            return
        if widget.has_css_class("lumaui-bar-search"):
            # The remote stops on the field's well; OK on it gives the text the focus
            # (and the TV keyboard comes up), as the C kit's search field does.
            found.append(widget)
            return
        if isinstance(widget, Gtk.Button):
            if widget.is_sensitive() and widget.get_focusable() and not widget.has_css_class("lumaui-bar-search-clear"):
                found.append(widget)
            return
        child = widget.get_first_child()
        while child is not None:
            visit(child)
            child = child.get_next_sibling()

    visit(part)
    return found
