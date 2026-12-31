# SPDX-License-Identifier: Apache-2.0
"""The desktops, full screen: the one in use in front, the others at its sides. Choosing one is the whole action.

A chosen card glides to the front at once. While its desktop gets ready a light runs around its edge and the line
under it says what happens; then the card grows until it is the screen. Where the desktop can't change under open
apps (`door` is None) the card in front asks before it signs the person out, and says that this closes the apps.

This file draws and listens; desktop_change.py talks to the parts of Luma that do it. The motion's numbers are in M.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
import time
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

READY, MISSING, BROKEN = "ready", "missing", "broken"
AGAIN = 45.0  # seconds: what got ready is put away after a minute without a choice


@dataclass(frozen=True)
class M:
    """Seconds and spring constants."""
    glide: float = 17.0
    damp: float = 0.86
    grow: float = 12.5
    open: float = 13.0
    live: float = 0.30     # from the click: the card comes alive
    say: float = 0.55      # and says what it waits for
    late: float = 3.0      # it says that it takes longer
    turn: float = 2.8      # once around the card
    done: float = 0.60     # a grown card is the screen


@dataclass(frozen=True)
class Item:
    name: str
    title: str
    line: str
    colors: tuple[str, str]
    state: str = READY
    note: str = ""          # why it is broken, or its size when it is missing
    signs_out: bool = False  # even where others change under open apps, this one doesn't


COLORS = {"prairie": ("#ff7a4d", "#b06bff"), "kde-plasma": ("#3daee9", "#8be0ff"), "gnome": ("#3584e4", "#99c1f1"),
          "hyprland": ("#33ccff", "#00ff99"), "cosmic": ("#63d0df", "#ffad7a")}


def crit(t: float, w: float) -> float:
    return 0.0 if t <= 0 else 1 - (1 + w * t) * math.exp(-w * t)


def spring(t: float, w: float, z: float) -> float:
    if t <= 0:
        return 0.0
    d = w * math.sqrt(1 - z * z)
    return 1 - math.exp(-z * w * t) * (math.cos(d * t) + z * w / d * math.sin(d * t))


def smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def lerp(a: float, b: float, k: float) -> float:
    return a + (b - a) * k


def slot(index: int, front: int, count: int) -> int:
    """Where a card stands: 0 in front, -1 and 1 beside it, around the corner."""
    half = (count - 1) // 2
    return (index - front + half) % count - half


def edge_point(x: float, y: float, w: float, h: float, s: float) -> tuple[float, float]:
    """The point `s` (0..1) of the way around a rectangle, from its top left."""
    s = (s % 1.0) * 2 * (w + h)
    for length, at in ((w, lambda d: (x + d, y)), (h, lambda d: (x + w, y + d)), (w, lambda d: (x + w - d, y + h)),
                       (h, lambda d: (x, y + h - d))):
        if s <= length:
            return at(s)
        s -= length
    return x, y


def rgba(color: str, alpha: float = 1.0) -> Gdk.RGBA:
    value = Gdk.RGBA()
    value.parse(color)
    value.alpha *= alpha
    return value


def _rect(x: float, y: float, w: float, h: float) -> Graphene.Rect:
    return Graphene.Rect().init(x, y, w, h)


def _rounded(x: float, y: float, w: float, h: float, r: float) -> Gsk.RoundedRect:
    out = Gsk.RoundedRect()
    out.init_from_rect(_rect(x, y, w, h), max(0.0, r))
    return out


def _stop(offset: float, color: Gdk.RGBA) -> Gsk.ColorStop:
    stop = Gsk.ColorStop()
    stop.offset, stop.color = offset, color
    return stop


class CardButton(Gtk.Button):
    """One desktop: a button, so that keyboard, touch and screen readers have it for nothing."""

    def __init__(self, item: Item) -> None:
        super().__init__(has_frame=False, overflow=Gtk.Overflow.VISIBLE, css_classes=["lg-card"])
        self.item = item
        self.paintable: Gdk.Paintable | None = None
        self.radius = 0.0
        self.shade = 0.0
        self.ring = 0.0

    def do_measure(self, _orientation, _for_size):
        return 0, 0, -1, -1

    def do_snapshot(self, snapshot) -> None:
        w, h = self.get_width(), self.get_height()
        shape = _rounded(0, 0, w, h, self.radius)
        snapshot.push_rounded_clip(shape)
        if self.paintable is not None:
            snapshot.append_scaled_texture(self.paintable, Gsk.ScalingFilter.TRILINEAR, _rect(0, 0, w, h)) \
                if isinstance(self.paintable, Gdk.Texture) else self.paintable.snapshot(snapshot, w, h)
        else:
            snapshot.append_color(rgba("#23262b"), _rect(0, 0, w, h))
        if self.shade > 0:
            snapshot.append_color(rgba("#000000", self.shade), _rect(0, 0, w, h))
        snapshot.pop()
        if self.ring > 0.01:
            b = 3.0
            snapshot.append_border(_rounded(-b, -b, w + 2 * b, h + 2 * b, self.radius + b), [b] * 4,
                                   [rgba("#ffffff", 0.85 * self.ring)] * 4)


class DesktopGallery(Gtk.Widget):
    """`use(name)`: the person chose it. The caller answers with ready(texture), failed(sentence), or closes.
    `look(name or None)`: what they are looking at, so that it can be got ready ahead. `get(name)`: install it."""

    __gtype_name__ = "LumaDesktopGallery"
    __gsignals__ = {"grown": (GObject.SignalFlags.RUN_FIRST, None, ()),
                    "leave": (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, items: list[Item], current: str, *, live: bool, use: Callable[[str], None],
                 look: Callable[[str | None], None] = lambda _name: None,
                 get: Callable[[str], None] = lambda _name: None, keep: Callable[[], None] = lambda: None, motion: M = M()) -> None:
        super().__init__(focusable=False, overflow=Gtk.Overflow.HIDDEN)
        self.items, self.live, self.m = items, live, motion
        self._use, self._look, self._get, self._keep = use, look, get, keep
        self.here = self.front = next((i for i, item in enumerate(items) if item.name == current), 0)
        self.pictures: dict[str, Gdk.Texture] = {}
        self.soft: dict[str, Gdk.Texture] = {}
        self.now = 0.0
        self.opened = -1.0
        self.moved, self.moved_from = -9.0, float(self.front)
        self.chosen: int | None = None
        self.chosen_at = self.ready_at = 0.0
        self.told_grown = False
        # only the first change signs out, and not even that one when it waits for the next sign-in
        self.once = self.prepared = False
        self.why = ""  # a sentence of its own: why the apps close here
        self.progress: float | None = None
        self.trouble = ""
        self.unsaved: list[str] = []  # apps with work that would be gone, where the next one signs out
        self._looking: str | None = None
        self._looked = 0.0
        self.likely: int | None = None  # what gets ready as soon as the gallery is open, before anything is pointed at
        self._ticking = 0
        self._drag = 0.0
        self.cards = [CardButton(item) for item in items]
        for i, card in enumerate(self.cards):
            card.set_parent(self)
            card.connect("clicked", lambda _b, i=i: self.choose(i))
            card.connect("notify::has-focus", lambda c, _p, i=i: c.has_focus() and i == self.front and self.look_at(i))
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda _c, _x, _y, i=i: self.look_at(i))
            hover.connect("leave", lambda _c, i=i: self.look_at(None))
            card.add_controller(hover)
        self.title, self.line = self._label("lg-title"), self._label("lg-line")
        self.act = Gtk.Button(css_classes=["lg-act"], visible=False)
        self.act.connect("clicked", lambda _b: self._act())
        self.back = Gtk.Button(label="Not now", css_classes=["lg-back"], visible=False)
        self.back.connect("clicked", lambda _b: self._later())
        self.words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        buttons = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER, css_classes=["lg-buttons"])
        for child in (self.title, self.line, buttons):
            self.words.append(child)
        buttons.append(self.act)
        buttons.append(self.back)
        self.pills = Gtk.Box(css_classes=["lg-pills"])
        for i, item in enumerate(items):
            pill = Gtk.Button(label=item.title, css_classes=["lg-pill"])
            pill.connect("clicked", lambda _b, i=i: self.choose(i))
            hover = Gtk.EventControllerMotion()
            hover.connect("enter", lambda _c, _x, _y, i=i: self.look_at(i))
            hover.connect("leave", lambda _c, i=i: self.look_at(None))
            pill.add_controller(hover)
            self.pills.append(pill)
        for child in (self.words, self.pills):
            child.set_parent(self)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        swipe = Gtk.GestureDrag(touch_only=False)
        swipe.connect("drag-update", self._dragged)
        swipe.connect("drag-end", self._dropped)
        self.add_controller(swipe)
        self.connect("map", lambda _w: self._start())
        self.connect("destroy", lambda _w: self._dispose())
        self._say()

    @staticmethod
    def _label(css: str) -> Gtk.Label:
        return Gtk.Label(css_classes=[css], wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                         justify=Gtk.Justification.CENTER, natural_wrap_mode=Gtk.NaturalWrapMode.WORD)

    def _dispose(self) -> None:
        for child in (*self.cards, self.words, self.pills):
            if child.get_parent() is self:
                child.unparent()

    # ── what the person does ──────────────────────────────────────────────

    @property
    def busy(self) -> bool:
        return self.chosen is not None

    @property
    def narrow(self) -> bool:
        return self.get_width() < 700

    def _keeps(self, index: int) -> bool:
        """The change to that desktop leaves the apps open."""
        return self.live and not self.items[index].signs_out

    def look_at(self, index: int | None) -> None:
        """Interest: that desktop may start where nobody sees it."""
        if self.busy:
            return
        if index is None and self.front != self.here:
            index = self.front
        for i, card in enumerate(self.cards):
            card.ring_goal = float(i == index and i != self.front)
        if index in (None, self.here) or self.items[index].state != READY or not self._keeps(index):
            index = self.likely
        name = self.items[index].name if index is not None else None
        now = time.monotonic()
        if name != self._looking or name and now - self._looked > AGAIN:
            self._looking, self._looked = name, now
            if self.live:
                self._look(name)
        self._run()

    def browse(self, index: int) -> None:
        """Bring a card to the front without changing anything."""
        if self.busy:
            return
        self.moved_from, self.moved, self.front, self._drag = self._position(), self.now, index, 0.0
        self.trouble = ""
        self._say()
        self.look_at(None)
        self._run()

    def choose(self, index: int) -> None:
        """A click. On the desktop in use it goes back to work; on another one it changes, or asks where it has to."""
        if self.busy:
            return
        if index == self.here:
            if self.front == self.here:
                self.emit("leave")
            else:
                self.browse(index)
            return
        if self._keeps(index) and self.items[index].state == READY:
            if self.front != index:
                self.browse(index)
            self._begin(index)
            self._use(self.items[index].name)
        elif self.front != index:
            self.browse(index)
            self.act.grab_focus()

    def _can_wait(self) -> bool:
        item = self.items[self.front]
        return self.once and not self.prepared and item.state == READY and not item.signs_out

    def _later(self) -> None:
        if self._can_wait():
            self._keep()
        else:
            self.browse(self.here)

    def not_saved(self, names: list[str]) -> None:
        self.unsaved = names
        self._say()

    def _named(self) -> str:
        names = self.unsaved if len(self.unsaved) < 4 else [*self.unsaved[:2], f"{len(self.unsaved) - 2} more"]
        return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"

    def was_prepared(self, error: str = "") -> None:
        """From the next sign-in on the apps stay open; `error` where that can't be."""
        self.prepared, self.trouble = not error, error
        if not error and self.front != self.here:
            self.trouble = f"Ready. After your next sign-in, open this again and choose {self.items[self.front].title}: your apps stay open."
        self._say()

    def _act(self) -> None:
        item = self.items[self.front]
        if self.busy or self.front == self.here:
            return
        self._begin(self.front)
        (self._use if item.state == READY else self._get)(item.name)

    def _begin(self, index: int) -> None:
        self.chosen, self.chosen_at, self.ready_at, self.told_grown = index, self.now, 0.0, False
        self.progress, self.trouble = None, ""
        self._say()
        self._run()

    def _key(self, _c, key, _code, _state) -> bool:
        if self.busy:
            if key == Gdk.KEY_Escape and self.progress is not None:
                self.emit("leave")  # a download goes on without the gallery
            return True
        if key in (Gdk.KEY_Left, Gdk.KEY_Right):
            step = -1 if (key == Gdk.KEY_Left) != (self.get_direction() == Gtk.TextDirection.RTL) else 1
            self.browse((self.front + step) % len(self.items))
            self.cards[self.front].grab_focus()
            return True
        if key == Gdk.KEY_Escape:
            if self.front == self.here:
                self.emit("leave")
            else:
                self.browse(self.here)
            return True
        return False

    def _dragged(self, gesture, dx: float, _dy: float) -> None:
        if self.busy or abs(dx) < 12:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._drag = -dx / max(1.0, self._step())
        self._run()

    def _dropped(self, _gesture, dx: float, _dy: float) -> None:
        if self.busy or abs(dx) < 12:
            return
        moved = -dx / max(1.0, self._step())
        at = self._position()
        self.browse((self.front + (0 if abs(moved) < 0.18 else 1 if moved > 0 else -1)) % len(self.items))
        self.moved_from = at

    # ── what the caller answers ───────────────────────────────────────────

    def set_picture(self, name: str, picture: Gdk.Texture, soft: Gdk.Texture | None = None) -> None:
        self.pictures[name] = picture
        if soft is not None:
            self.soft[name] = soft
        for card in self.cards:
            if card.item.name == name:
                card.paintable = picture
                card.queue_draw()
        self.queue_draw()

    def ready(self, picture: Gdk.Texture | None = None) -> None:
        """Its desktop stands behind the screen: the card grows. Later pictures only replace what it shows."""
        if self.chosen is None:
            return
        if picture is not None:
            self.set_picture(self.items[self.chosen].name, picture)
        if not self.ready_at:
            self.ready_at = self.now
        self._run()

    def failed(self, sentence: str) -> None:
        """Nothing has changed: the card in use comes back to the front, and one sentence says why."""
        self.chosen = None
        self.ready_at = 0.0
        self.browse(self.here)
        self.trouble = sentence
        self._say()

    def update(self, name: str, **changes) -> None:
        """A desktop's state, size or download changed."""
        for i, item in enumerate(self.items):
            if item.name == name:
                self.items[i] = self.cards[i].item = replace(item, **changes)
        self._say()

    def fetching(self, progress: float) -> None:
        self.progress = progress
        self._say()
        self._run()

    def fetched(self, error: str = "") -> None:
        """The install is over. The person still decides when to change."""
        index, self.chosen, self.progress = self.chosen, None, None
        if error:
            self.trouble = error
        elif index is not None:
            self.items[index] = self.cards[index].item = replace(self.items[index], state=READY, note="")
        self._say()
        self.act.grab_focus()

    # ── words ─────────────────────────────────────────────────────────────

    def _say(self) -> None:
        item, here = self.items[self.front], self.items[self.here]
        title, line, act, back = item.title, item.line, "", False
        if self.busy:
            waited = self.now - self.chosen_at
            if self.progress is not None or item.state == MISSING:
                title, line = f"Getting {item.title}", f"{item.note}. You can keep working." if item.note else "You can keep working."
            elif waited >= self.m.say:
                title = f"Switching to {item.title}"
                line = "Your apps stay open." if self._keeps(self.front) else "You’ll sign in again in a moment."
                if self._keeps(self.front) and waited >= self.m.late:
                    line = "Your apps stay open. This is taking a little longer."
        elif self.trouble:
            line = self.trouble
            if self.front != self.here and item.state == MISSING:
                act, back = f"Get {item.title}", True  # to try it again
        elif self.front != self.here:
            back = True
            if item.state == MISSING:
                act = f"Get {item.title}"
                line = f"{item.line} {item.note + ' download.' if item.note else 'It has to be downloaded first.'}"
            elif item.state == BROKEN:
                line, back = item.note, False
            elif self._keeps(self.front):
                act = f"Use {item.title}"
            else:
                act = "Sign out and switch"
                line = f"{self.why} Save your work first." if self.why else \
                    "You sign out and in again for this one. Your apps will close, so save your work first."
                if self.once and not item.signs_out:
                    line = "From your next sign-in on, your apps stay open. To switch now they close: save your work first." \
                        if self.prepared else "Now, your apps close: save your work first. From your next sign-in on, they stay open."
                if self.unsaved:
                    line = f"Not saved yet: {self._named()}. Switching now closes your apps." \
                        + (" From your next sign-in on, they stay open." if self.once and not item.signs_out else "")
        elif not self.live and len(self.items) > 1:
            line = f"{here.line} You’re using it now."
        self.title.set_label(title)
        self.line.set_label(line)
        (self.title.add_css_class if title.startswith(("Switching", "Getting")) else self.title.remove_css_class)("big")
        self.act.set_visible(bool(act))
        self.act.set_label(act or " ")
        self.back.set_visible(back and bool(act))
        self.back.set_label("Next sign-in" if self._can_wait() else "Not now")
        for i, card in enumerate(self.cards):
            state = "in use" if i == self.here else self.items[i].note if self.items[i].state != READY else ""
            card.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                 [self.items[i].title, ", ".join(x for x in (self.items[i].line, state) if x)])
        pill = self.pills.get_first_child()
        i = 0
        while pill is not None:
            (pill.add_css_class if i == self.front else pill.remove_css_class)("on")
            pill, i = pill.get_next_sibling(), i + 1

    # ── motion ────────────────────────────────────────────────────────────

    def _start(self) -> None:
        self.opened = -1.0
        self.cards[self.front].grab_focus()
        self._run()

    def _run(self) -> None:
        if not self._ticking and self.get_mapped():
            self._ticking = self.add_tick_callback(self._tick)

    def _still(self) -> bool:
        settings = self.get_settings()
        return not settings.get_property("gtk-enable-animations")

    def _tick(self, _widget, clock) -> bool:
        return self.advance(clock.get_frame_time() / 1e6)

    def advance(self, now: float) -> bool:
        """The picture at that moment; False when nothing moves any more."""
        last, self.now = self.now, now
        if self.opened < 0:
            self.opened, self.chosen_at = now, self.chosen_at and now
            self.moved = now - 9
        moving = now - self.opened < 0.7 or now - self.moved < 0.7 or self.busy or self._drag != 0
        step = 1 - math.exp(-min(0.05, max(0.0, now - last)) * 14)
        for card in self.cards:
            goal = getattr(card, "ring_goal", 0.0) if not self.busy else 0.0
            card.ring += (goal - card.ring) * step
            moving |= abs(goal - card.ring) > 0.01
        if self.busy and self.progress is None:
            waited, before = now - self.chosen_at, last - self.chosen_at
            if any(before < mark <= waited for mark in (self.m.say, self.m.late)):
                self._say()
        self.queue_allocate()
        self.queue_draw()
        if self.ready_at and now - self.ready_at > self.m.done and not self.told_grown:
            # this picture is still to be drawn: the word goes out after it is on the screen
            self.told_grown = True
            GLib.timeout_add(34, lambda: self.emit("grown") and False)
        if not moving:
            self._ticking = 0
        return moving

    def _position(self) -> float:
        """Which card is in front, between two of them while they glide."""
        d = slot(self.front, round(self.moved_from) % len(self.items), len(self.items))
        whole = round(self.moved_from)
        k = 1.0 if self._still() else spring(self.now - self.moved, self.m.glide, self.m.damp)
        return lerp(self.moved_from, whole + d, k) + self._drag

    def _step(self) -> float:
        w = self.get_width()
        return w * (0.86 if self.narrow else 0.535)

    def _frames(self, W: float, H: float):
        """For each card: x, y, width, height, corner, opacity; and how alive the chosen one is, how far it has grown."""
        still, m, now = self._still(), self.m, self.now
        waits = self.busy and (not self.ready_at or self.ready_at - self.chosen_at > m.live)
        alive = (crit(now - self.chosen_at - m.live, 8) if not still else float(waits)) if waits else 0.0
        t = now - self.ready_at if self.ready_at else -1.0
        grown = 0.0 if t < 0 else smooth(t / 0.18) if still else 1.0 if t >= m.done else min(1.0, crit(t, m.grow) * 1.004)
        opened = 1.0 if still else crit(now - self.opened, m.open) if self.opened >= 0 else 0.0  # the first picture is the screen as it was
        size, ratio = 0.84 if self.narrow else 0.5, H / W if W > H else 0.62
        cy = H * (0.36 if self.narrow else 0.4426)
        at, count, frames = self._position(), len(self.items), []
        half = count / 2
        for i in range(count):
            s = (i - at + half) % count - half
            me = i == self.chosen
            near = min(1.0, abs(s))
            z = lerp(1.0, 0.92, near) * (1 + 0.05 * alive if me else 1 - 0.05 * alive + 0.012 * self.cards[i].ring)
            w = W * size * z
            h = w * ratio
            x = W / 2 + s * (self._step() + (0 if me else 26 * alive)) - w / 2 + math.copysign(90 * (1 - opened), s) * (abs(s) > 0.01)
            y, r = cy - h / 2, 22.0 * min(1.0, W / 1200 + 0.35)
            a = (1.0 if me else lerp(1.0, 0.3, alive)) * smooth((now - self.opened) / 0.25)
            if i == self.front and self.live:
                a = 1.0  # it was on the screen before: it doesn't come out of the dark
            if i == self.front and not self.busy and opened < 1 and self.live:
                x, y, w, h = lerp(0, x, opened), lerp(0, y, opened), lerp(W, w, opened), lerp(H, h, opened)
                r, a = lerp(0, r, min(1.0, opened * 1.5)), 1.0
            if me:
                x, y, w, h = lerp(x, 0, grown), lerp(y, 0, grown), lerp(w, W, grown), lerp(h, H, grown)
                r = lerp(r, 0, smooth((grown - 0.55) / 0.45))
            else:
                a *= 1 - smooth(t / 0.3)
            frames.append((x, y, w, h, r, a, s))
        return frames, alive, grown, opened, t

    def do_size_allocate(self, W: int, H: int, _baseline: int) -> None:
        if W <= 0 or H <= 0:
            return
        frames, alive, _grown, opened, t = self._frames(W, H)
        for card, (x, y, w, h, r, a, s) in zip(self.cards, frames):
            card.radius, card.shade = r, 0.35 if card.item.state == MISSING and not self.busy else 0.0
            card.set_child_visible(a > 0.003 and x < W and x + w > 0)
            card.set_opacity(a)
            place = Gsk.Transform().translate(Graphene.Point().init(x, y))
            # allocated at whole pixels, the rest of the size by the transform: text and pictures stay sharp and nothing trembles
            iw, ih = max(1, round(w)), max(1, round(h))
            card.allocate(iw, ih, -1, place.scale(w / iw, h / ih))
        seen = smooth((self.now - self.opened) / 0.3) * (1 - smooth(t / 0.26))
        self.words.set_opacity(seen * smooth((self.now - self.moved - 0.05) / 0.2))
        self.pills.set_opacity(seen * (1 - 0.72 * alive))
        low = (H * 0.36 + W * 0.84 * (H / W if W > H else 0.62) / 2 if self.narrow else H * 0.4426 + H * 0.263) + 0.012 * H
        width = min(W - 32, 900)
        _min, height, _a, _b = self.words.measure(Gtk.Orientation.VERTICAL, width)
        _m, pw, _a, _b = self.pills.measure(Gtk.Orientation.HORIZONTAL, -1)
        _m, ph, _a, _b = self.pills.measure(Gtk.Orientation.VERTICAL, -1)
        show = pw <= W - 24
        self.pills.set_child_visible(show)
        top = min(low + 10 * alive + 18 * (1 - opened), H - (ph + 48 if show else 16) - height)
        self.words.allocate(width, height, -1, Gsk.Transform().translate(Graphene.Point().init((W - width) / 2, top)))
        self.pills.allocate(max(pw, 1), ph, -1, Gsk.Transform().translate(Graphene.Point().init((W - pw) / 2, H - ph - 34)))

    def do_snapshot(self, snapshot) -> None:
        W, H = self.get_width(), self.get_height()
        frames, alive, _grown, _opened, t = self._frames(W, H)
        whole = _rect(0, 0, W, H)
        snapshot.append_color(rgba("#0b0c0f"), whole)
        for index, a in ((round(self.moved_from) % len(self.items), 1.0),
                         (self.front, min(1.0, max(0.0, spring(self.now - self.moved, self.m.glide, self.m.damp))))):
            soft = self.soft.get(self.items[index].name)
            if soft is not None and a > 0:
                snapshot.push_opacity(a)
                q = max(W / soft.get_width(), H / soft.get_height())  # fills a tall window too, not stretched
                sw, sh = soft.get_width() * q, soft.get_height() * q
                snapshot.append_texture(soft, _rect((W - sw) / 2, (H - sh) / 2, sw, sh))
                snapshot.pop()
        snapshot.append_radial_gradient(whole, Graphene.Point().init(W / 2, H * 0.4), W * 0.9, H * 0.8, 0, 1,
                                        [_stop(0, rgba("#000000", 0.45)), _stop(1, rgba("#000000", 0.8))])
        order = sorted(range(len(self.items)), key=lambda i: (i == self.chosen, -abs(frames[i][6])))
        for i in order:
            if i == order[-1] and self.busy:
                self.snapshot_child(self.words, snapshot)  # the card grows over them
                self.snapshot_child(self.pills, snapshot)
            x, y, w, h, r, a, _s = frames[i]
            if a <= 0.003 or x > W or x + w < 0:
                continue
            snapshot.append_outset_shadow(_rounded(x, y, w, h, r), rgba("#000000", 0.55 * a), 0, 26, 0, 65)
            if i == self.chosen and alive > 0.01:
                self._light(snapshot, x, y, w, h, r, alive * (1 - smooth(t / 0.24)), self.items[i].colors)
            self.snapshot_child(self.cards[i], snapshot)
        if not self.busy:
            self.snapshot_child(self.words, snapshot)
            self.snapshot_child(self.pills, snapshot)

    def _light(self, snapshot, x, y, w, h, r, a: float, colors: tuple[str, str]) -> None:
        """A light that runs around the card at an even pace, drawn beneath it: a glow at its head, a line that fades behind it. While something
        is downloaded the line is how much of it is here."""
        if a <= 0.004:
            return
        waits = self.progress is None
        head = ((self.now - self.chosen_at) / self.m.turn + 0.12) if waits and not self._still() else (self.progress or 0.999)
        for back, size, strength in ((0.0, 0.20, 0.55), (0.05, 0.17, 0.4), (0.11, 0.14, 0.25)) if waits else ():
            px, py = edge_point(x, y, w, h, head - back)
            q = W = w * size
            snapshot.append_radial_gradient(_rect(px - q, py - q, 2 * q, 2 * q), Graphene.Point().init(px, py), W, q, 0, 1,
                                            [_stop(0, rgba(colors[1], strength * a)), _stop(0.35, rgba(colors[0], strength * a * 0.35)),
                                             _stop(1, rgba(colors[0], 0.0))])
        b = 3.0
        outer = _rounded(x - b, y - b, w + 2 * b, h + 2 * b, r + b)
        px, py = edge_point(x, y, w, h, head)
        cx, cy = x + w / 2, y + h / 2
        turn = math.degrees(math.atan2(px - cx, cy - py))
        dim, mid, full = rgba(colors[0], 0.30 * a), rgba(colors[1], 0.9 * a), rgba("#ffffff", a)
        if waits:
            stops = [_stop(0, dim), _stop(0.45, dim), _stop(0.85, mid), _stop(0.97, full), _stop(1, full)]
        else:
            start = math.degrees(math.atan2(x - cx, cy - y))
            part = ((turn - start) % 360) / 360 if head < 0.999 else 1.0
            turn, stops = start, [_stop(0, mid), _stop(part, full), _stop(min(1.0, part + 0.001), dim), _stop(1, dim)]
        snapshot.push_rounded_clip(outer)
        snapshot.append_conic_gradient(outer.bounds, Graphene.Point().init(cx, cy), turn, stops)
        snapshot.pop()


CSS = """
button.lg-card, button.lg-card:hover, button.lg-card:active { padding: 0; margin: 0; min-width: 0; min-height: 0; border: none; background: none; box-shadow: none; outline: none; }
.lg-title { font-size: 44px; font-weight: 600; letter-spacing: -0.5px; color: #fff; }
.lg-title.big { font-size: 52px; letter-spacing: -0.8px; }
.lg-line { font-size: 18px; font-weight: 500; color: alpha(#fff, .74); margin-top: 6px; }
.lg-buttons { margin-top: 18px; }
.lg-act, .lg-back { border-radius: 999px; padding: 10px 22px; min-height: 24px; font-weight: 600; font-size: 16px; box-shadow: none; border: none; }
.lg-act { background: #fff; color: #111; } .lg-act:hover { background: #e9e9ec; }
.lg-back { background: alpha(#fff, .13); color: #fff; } .lg-back:hover { background: alpha(#fff, .2); }
.lg-act:focus-visible, .lg-back:focus-visible, .lg-pill:focus-visible { outline: 3px solid alpha(#fff, .8); outline-offset: 2px; }
.lg-pills { background: rgba(31,33,37,.92); border-radius: 17px; padding: 6px; box-shadow: 0 12px 36px rgba(0,0,0,.5), inset 0 0 0 1px alpha(#fff,.07); }
.lg-pill { background: none; border: none; box-shadow: none; border-radius: 12px; padding: 8px 20px; font-weight: 600; font-size: 16px; color: alpha(#fff, .62); min-height: 26px; }
.lg-pill:hover { color: #fff; } .lg-pill.on { background: alpha(#fff, .15); color: #fff; }
window.lg-small .lg-title { font-size: 30px; } window.lg-small .lg-title.big { font-size: 31px; } window.lg-small .lg-line { font-size: 16px; }
"""


def load_css(display: Gdk.Display) -> None:
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
