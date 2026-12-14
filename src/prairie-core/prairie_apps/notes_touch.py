"""Touch on the open note: one owner for every finger (GoodNotes / Apple Notes behaviour).

A TouchRouter sits on the note's scroller in the capture phase and claims each touch sequence as it
begins, so nothing below it (text view, ink canvases, pictures, block edges) ever sees a finger. It then
decides what the fingers mean:

- one finger, released without moving: a tap, handed to ``NoteInk.touch_tap`` (caret + keyboard on text,
  choose a picture, nothing on empty space);
- one finger moving: the note pans under it, and keeps gliding after a flick; in the Draw mode on a device
  without a pen (``NoteInk.finger_draws``) it draws instead (``NoteInk.finger_stroke``);
- a second finger: a pinch. Whatever the first finger started is dropped; the note zooms about the
  fingers' middle and pans with it, drawn from a picture of the note taken when the pinch began; the
  layout runs once, when the fingers lift.

The pen and the mouse never reach it (touch only). A press on the chosen picture's handles is left to the
picture (a chosen object moves and resizes under a finger).
"""
from __future__ import annotations

import math
import os
import sys

_DEBUG = bool(os.environ.get("NOTES_TOUCH_DEBUG"))


def _log(*parts) -> None:
    if _DEBUG:
        print("touch:", *parts, file=sys.stderr, flush=True)

TAP_SLOP = 10.0          # px a tapping finger may wander
TAP_MS = 500             # longer than this is not a tap
PALM_MS = 600            # a finger still down that went down this soon before the pen came is the hand
PALM_EASE_MS = 160       # how long the note takes to slide back from a pan the hand made
FLING_DECAY = 0.998      # per ms (UIScrollView "normal" deceleration)
FLING_REST_MS = 80       # a finger that has not moved for this long lifts without a glide
FLING_MIN = 0.05         # px/ms below which a glide stops


class TouchRouter:
    """Two controllers on the scroller, both CAPTURE: a GestureZoom (the pinch) and, after it, an
    EventControllerLegacy that sees each touch event once the zoom has. On a finger's touch-begin it claims
    the sequence on the zoom's behalf (gtk_gesture_set_state) and stops the event: a claimed sequence is
    denied to every other gesture on the way (window, scroller's own kinetic drag, note frame, text view,
    ink), and no touch event travels below the scroller. A second finger completes the zoom, which then
    begins. Pen, mouse and touchpad events pass by untouched (a touchpad pinch still zooms)."""

    def __init__(self, ink, scroller) -> None:
        from gi.repository import Gtk
        self.ink, self.scroller = ink, scroller
        self.zoom = Gtk.GestureZoom(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        self.zoom.set_name("nt-touch-zoom")
        self.zoom.connect("begin", self._pinch_begin)
        self.zoom.connect("scale-changed", self._pinch)
        self.zoom.connect("end", self._pinch_end)
        self.zoom.connect("cancel", self._pinch_end)
        self.legacy = Gtk.EventControllerLegacy(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        self.legacy.set_name("nt-touch")
        self.legacy.connect("event", self._event)
        # GTK runs a widget's controllers newest first: the zoom must see each touch before the legacy
        # controller claims it on the zoom's behalf (and stops it), so it is added last.
        scroller.add_controller(self.legacy)
        scroller.add_controller(self.zoom)
        self.mode = None            # None | "press" | "pan" | "pinch" | "done" | "picture" | "twist" | "picture-done"
        self.fingers = {}           # sequence -> (x, y) window px, every finger we own
        self.first = None           # the first finger's sequence
        self._start = (0.0, 0.0)    # where it went down (frame px: what a tap is on)
        self._down = (0.0, 0.0)     # ...and in window px (what a pan follows)
        self._t0 = 0
        self._from = (0.0, 0.0)     # scroll values when the pan took over
        self._slop = (0.0, 0.0)     # finger offset (window px) when the pan took over
        self._samples = []          # (ms, dx, dy) of the last moves, for the flick
        self._glide = None          # tick callback id while gliding
        self._velocity = (0.0, 0.0)
        self._scroll0 = None        # scroll values when the first finger went down (a palm's pan undoes to it)
        self._pinch_at = None       # (zoom, frame point under the fingers at the start)
        self._inking = False        # a finger stroke is open on the ink

    def _event(self, controller, event) -> bool:
        from gi.repository import Gdk, Gtk
        event = event or controller.get_current_event()   # PyGObject hands the GdkEvent over as None
        if event is None:
            return False
        kind = event.get_event_type()
        if kind not in (Gdk.EventType.TOUCH_BEGIN, Gdk.EventType.TOUCH_UPDATE, Gdk.EventType.TOUCH_END,
                        Gdk.EventType.TOUCH_CANCEL):
            if self._is_pen(event):
                self._pen_near(event.get_time() if hasattr(event, "get_time") else None)
            return False
        sequence = event.get_event_sequence()
        if kind == Gdk.EventType.TOUCH_BEGIN:
            wx, wy = self._window_point(event)
            self._drop_lost(sequence)
            if not self.fingers:
                self._stop_glide()
                x, y = self._frame_point(wx, wy)
                _log("begin", round(x), round(y))
                if self.ink.fold_details():
                    # The pen tools' details were open: this finger only folds them (no tap, pan or stroke).
                    self.mode, self.first = "done", sequence
                    self.fingers[sequence] = (wx, wy)
                    self.zoom.set_sequence_state(sequence, Gtk.EventSequenceState.CLAIMED)
                    return True
                if self.ink.touch_on_chosen_picture(x, y) and self.ink.touch_picture("begin", [(x, y)]):
                    # The chosen picture takes this finger (move, corner, turn handle) and a second one
                    # (twist and scale). The note's pinch never sees them: denied to it, not claimed.
                    self.mode, self.first = "picture", sequence
                    self.fingers[sequence] = (wx, wy)
                    self.zoom.set_sequence_state(sequence, Gtk.EventSequenceState.DENIED)
                    return True
                self.mode, self.first, self._start, self._down = "press", sequence, (x, y), (wx, wy)
                self._t0 = event.get_time()
                h, v = self.scroller.get_hadjustment(), self.scroller.get_vadjustment()
                self._scroll0 = (h.get_value(), v.get_value())   # where the note was: a palm's pan goes back here
                self._samples = [(self._t0, 0.0, 0.0)]
            elif self.mode in ("picture", "twist", "picture-done"):
                self.fingers[sequence] = (wx, wy)
                self.zoom.set_sequence_state(sequence, Gtk.EventSequenceState.DENIED)
                if self.mode == "picture" and len(self.fingers) == 2:
                    pair = [self._frame_point(*f) for f in self.fingers.values()]
                    self.mode = "twist" if self.ink.touch_picture("twist", pair) else "picture-done"
                return True
            elif self._inking:
                self._inking = False
                self.ink.finger_stroke("cancel")        # a second finger: the stroke was a pinch's start
            self.fingers[sequence] = (wx, wy)
            self.zoom.set_sequence_state(sequence, Gtk.EventSequenceState.CLAIMED)
            return True
        if sequence not in self.fingers:
            return False                                # not ours (another device)
        if self.mode in ("picture", "twist", "picture-done"):
            return self._picture_event(kind, sequence, event)
        if kind == Gdk.EventType.TOUCH_UPDATE:
            x, y = self._window_point(event)
            self.fingers[sequence] = (x, y)
            if sequence == self.first:
                self._move(event.get_time(), x - self._down[0], y - self._down[1])
            return True
        self.fingers.pop(sequence, None)
        if sequence == self.first:
            self.first = None
            if kind == Gdk.EventType.TOUCH_END:
                self._lift(event.get_time())
            elif self._inking:
                self._inking = False
                self.ink.finger_stroke("cancel")
        if not self.fingers:
            self.mode = None if self.mode != "pinch" else self.mode
        return True

    def _drop_lost(self, new=None) -> None:
        """Forget fingers that are gone. A menu or dialog that opens while one rests here takes its lift, and
        no event says so; kept, it counts as down for good and one finger never pans again. GTK clears such
        a touch from its gestures, where every finger held here is claimed or denied. `new`: the touch that
        begins now; one held under the same sequence is an older one."""
        from gi.repository import Gtk
        lost = [s for s in self.fingers
                if s == new or self.zoom.get_sequence_state(s) == Gtk.EventSequenceState.NONE]
        if not lost:
            return
        _log("lost", len(lost), "of", len(self.fingers), self.mode)
        for sequence in lost:
            del self.fingers[sequence]
        if self.first in lost:
            self.first = None
            if self._inking:
                self._inking = False
                self.ink.finger_stroke("cancel")
        if self.mode in ("picture", "twist"):
            self.ink.touch_picture("cancel", [])
            self.mode = "picture-done"
        if not self.fingers:
            self.mode = None

    def _picture_event(self, kind, sequence, event) -> bool:
        """Fingers on the chosen picture: one moves/scales/turns it by its handles, two twist it."""
        from gi.repository import Gdk
        if kind == Gdk.EventType.TOUCH_UPDATE:
            self.fingers[sequence] = self._window_point(event)
            if self.mode == "picture" and sequence == self.first:
                self.ink.touch_picture("move", [self._frame_point(*self.fingers[sequence])])
            elif self.mode == "twist":
                self.ink.touch_picture("twist-move", [self._frame_point(*f) for f in list(self.fingers.values())[:2]])
            return True
        self.fingers.pop(sequence, None)
        cancel = kind == Gdk.EventType.TOUCH_CANCEL
        if self.mode == "picture" and sequence == self.first:
            self.ink.touch_picture("cancel" if cancel else "end", [])
            self.mode = "picture-done"
        elif self.mode == "twist":
            self.ink.touch_picture("twist-end", [])     # the finger left behind does nothing more
            self.mode = "picture-done"
        if sequence == self.first:
            self.first = None
        if not self.fingers:
            self.mode = None
        return True

    def _window_point(self, event) -> tuple[float, float]:
        """The finger in window px: fixed to the screen, so it never moves with the scroll."""
        native = self.scroller.get_native()
        _ok, x, y = event.get_position()
        tx, ty = native.get_surface_transform()
        return x - tx, y - ty

    def _frame_point(self, x, y) -> tuple[float, float]:
        found = self.scroller.get_native().translate_coordinates(self.ink.frame, x, y)
        return (found[1], found[2]) if len(found) == 3 else found

    # ── one finger ──
    def _move(self, ms, dx, dy) -> None:
        """(dx, dy): the finger's way in window px since it went down. The pan is that way less the slop,
        set from the scroll the pan started at (UIScrollView): never from the frame's coordinates, which
        only follow the scroll at the next layout (GTK sends two or three updates a frame; each read a
        stale frame and fed the error back into the next frame)."""
        if self.mode == "press" and math.hypot(dx, dy) > TAP_SLOP and self.ink.finger_draws():
            self.mode, self._inking = "ink", True
            self.ink.finger_stroke("begin", *self._start)
        if self.mode == "ink":
            self.ink.finger_stroke("move", *self._frame_point(self._down[0] + dx, self._down[1] + dy))
            return
        if self.mode == "press" and math.hypot(dx, dy) > TAP_SLOP:
            h, v = self.scroller.get_hadjustment(), self.scroller.get_vadjustment()
            self.mode, self._from, self._slop = "pan", (h.get_value(), v.get_value()), (dx, dy)
        if self.mode == "pan":
            h, v = self.scroller.get_hadjustment(), self.scroller.get_vadjustment()
            h.set_value(self._from[0] - (dx - self._slop[0]))
            v.set_value(self._from[1] - (dy - self._slop[1]))
        if self.mode in ("press", "pan"):
            self._samples = (self._samples + [(ms, dx, dy)])[-6:]

    def rebase(self, dx: float, dy: float) -> None:
        """The note moved the scroll by (dx, dy) to keep what shows still (the Canvas grew left or up): a
        pan under way goes on from there."""
        if self.mode == "pan":
            self._from = (self._from[0] + dx, self._from[1] + dy)
        if self._scroll0 is not None:
            self._scroll0 = (self._scroll0[0] + dx, self._scroll0[1] + dy)

    def _lift(self, ms) -> None:
        mode, self.mode = self.mode, None
        _log("end", mode, ms - self._t0)
        if mode == "press" and ms - self._t0 <= TAP_MS:
            _log("tap", self.ink.touch_tap(*self._start))
        elif mode == "pan" and not self._fling(ms):
            self.ink.frame.rescue()                     # let go with the board out of sight
        if self._inking:
            self._inking = False
            self.ink.finger_stroke("end")

    # ── the flick ──
    def _fling(self, ms) -> bool:
        if ms - self._samples[-1][0] > FLING_REST_MS:
            return False                                # the finger lay still before it lifted
        old = [s for s in self._samples if self._samples[-1][0] - s[0] <= 100]
        if len(old) < 2 or old[-1][0] <= old[0][0]:
            return False
        dt = float(old[-1][0] - old[0][0])
        vx, vy = -(old[-1][1] - old[0][1]) / dt, -(old[-1][2] - old[0][2]) / dt
        if math.hypot(vx, vy) < FLING_MIN * 4:
            return False
        self._velocity, self._last = (vx, vy), None
        self._glide = self.scroller.add_tick_callback(self._glide_step)
        return True

    def _glide_step(self, widget, clock) -> bool:
        now = clock.get_frame_time() / 1000.0
        if self._last is None:
            self._last = now
            return True
        ms, self._last = max(0.0, now - self._last), now
        vx, vy = self._velocity
        h, v = self.scroller.get_hadjustment(), self.scroller.get_vadjustment()
        h.set_value(h.get_value() + vx * ms)
        v.set_value(v.get_value() + vy * ms)
        k = FLING_DECAY ** ms
        self._velocity = (vx * k, vy * k)
        if math.hypot(*self._velocity) < FLING_MIN:
            self._glide = None
            self.ink.frame.rescue()
            return False
        return True

    @staticmethod
    def _is_pen(event) -> bool:
        from .notes_ink import by_pen
        return by_pen(event)

    def _pen_near(self, ms: int | None = None) -> None:
        """The pen came to the glass. The touch screen drops fingers resting there (the writing hand)
        without a touch-end reaching the app, so every touch held here is forgotten: otherwise a lost
        finger stays 'down' and each later finger completes a pinch. (On the Surface no touch event
        reaches the app within 200 ms of a pen event, so nothing real is dropped.)"""
        if self.fingers or self.mode is not None:
            _log("pen near: drop", len(self.fingers), "fingers", self.mode)
            if self.mode in ("picture", "twist"):
                self.ink.touch_picture("cancel", [])      # a picture a hand was moving goes back
            if self._pinch_at is not None:
                # A pinch under way ends where it shows: resetting the zoom gesture sends no end, and a
                # pinch picture left up draws the note stretched while the pen writes underneath (the ink
                # lands off the nib, more so toward the edges).
                self._pinch_at = None
                self.ink.pinch_end()
            palm = (self.mode == "pan" and self._scroll0 is not None and ms is not None
                    and 0 <= ms - self._t0 <= PALM_MS)
            self.fingers.clear()
            self.first, self.mode = None, None
            self._stop_glide()
            self.zoom.reset()
            if palm:
                # The hand came down just before the pen and the screen took it for a finger: its pan is
                # undone, the note slides back to where it was (an iPad ignores a palm by its size; GTK
                # never says how big a touch is, so the pen's arrival is what tells them apart).
                _log("pen near: palm pan undone", ms - self._t0)
                self._ease_to(self._scroll0)
        self._scroll0 = None

    def _ease_to(self, target) -> None:
        h, v = self.scroller.get_hadjustment(), self.scroller.get_vadjustment()
        start, t0 = (h.get_value(), v.get_value()), None

        def step(_widget, clock):
            nonlocal t0
            now = clock.get_frame_time()
            t0 = now if t0 is None else t0
            k = min(1.0, (now - t0) / (PALM_EASE_MS * 1000.0))
            k = 1 - (1 - k) ** 3                          # ease out
            h.set_value(start[0] + (target[0] - start[0]) * k)
            v.set_value(start[1] + (target[1] - start[1]) * k)
            if k >= 1.0:
                self._glide = None
                return False
            return True
        self._glide = self.scroller.add_tick_callback(step)

    def _stop_glide(self) -> None:
        if self._glide is not None:
            self.scroller.remove_tick_callback(self._glide)
            self._glide = None

    # ── two fingers ──
    def _center(self):
        ok, x, y = self.zoom.get_bounding_box_center()
        return self._to_frame(x, y) if ok else None

    def _pinch_begin(self, gesture, _sequence) -> None:
        from gi.repository import Gtk
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._stop_glide()
        if self.mode == "pan":                       # the first finger's pan stops where it is
            pass
        self.mode = "pinch"
        at = self._center()
        _log("pinch begin", at)
        if at is None:
            return
        self._pinch_at = (self.ink.frame.zoom, at)
        self.ink.pinch_begin(at)

    def _pinch(self, gesture, scale: float) -> None:
        if self._pinch_at is None:
            return
        at = self._center()
        _log("pinch", round(scale, 3), at)
        if at is not None:
            self.ink.pinch_move(scale, at)

    def _pinch_end(self, _gesture, _sequence) -> None:
        _log("pinch end", self._pinch_at, self.ink.frame.pinch_scale)
        if self._pinch_at is None:
            return
        self._pinch_at = None
        self.ink.pinch_end()
        self.mode = "done"                            # the finger left behind neither taps nor pans

    def _to_frame(self, x: float, y: float) -> tuple[float, float]:
        found = self.scroller.translate_coordinates(self.ink.frame, x, y)
        if len(found) == 3:
            ok, fx, fy = found
            return (fx, fy) if ok else (x, y)
        return found
