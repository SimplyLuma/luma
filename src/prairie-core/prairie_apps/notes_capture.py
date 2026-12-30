# SPDX-License-Identifier: Apache-2.0
"""Take photos and scan pages into a note, without leaving Notes.

One capture view, two modes (Apple Notes' Take Photo and Scan Documents in one place):

- Photo: the shutter adds a shot to the tray and the camera stays up, so a walk through a space is
  shot after shot; Done puts them all in the note.
- Scan: the page in view is outlined live; held steady it is taken by itself (Auto), or with the
  shutter (Manual, which then shows the corners to adjust). Every page can be reopened from the tray
  to move its corners, pick a filter (Colour, Greyscale, B&W, Photo), retake or delete it.

The camera is Luma Camera's: the portal in a sandbox, libcamera (FP6 sensors and UVC webcams) outside
one, through `camera_backend.create_camera_source`. With no camera (or in the fixture library) the
view offers Choose from Photos / Choose a File, and chosen pictures join the tray the same way.
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from luma_appkit import EmptyState, ModeSwitch, TextButton, ToastHost, Toast  # noqa: E402
from luma_appkit.action_center import BarAction, make_control  # noqa: E402
from luma_appkit.lumaui import media_context  # noqa: E402

from . import notes_scan as scan  # noqa: E402
from .notes_capture_insert import Capture  # noqa: E402

MODES = (("photo", "Photo", "camera"), ("scan", "Scan", "scan-text"))
DETECT_EVERY_MS = 250
STEADY_FOR = 1.0            # seconds a page must hold still before Auto takes it
AUTO_REST = 1.5             # seconds after an Auto capture before the next can be taken
FULL_FRAME = [(0.06, 0.06), (0.94, 0.06), (0.94, 0.94), (0.06, 0.94)]
SCAN_KEEP_QUALITY = 95      # the unflattened original a scan keeps until Done
REVIEW_EDGE = 1400


# ---------------------------------------------------------------------------------------------- session

@dataclass
class Shot:
    original: bytes                 # JPEG: the final photo, or a scan's unflattened frame
    width: int
    height: int
    thumb: Gdk.Texture
    corners: list | None = None     # a scan's page corners (fractions); None for a photo
    filter: str = "colour"

    @property
    def scan(self) -> bool:
        return self.corners is not None

    def pixbuf(self, max_edge: int = 0):
        loader = GdkPixbuf.PixbufLoader.new()
        if max_edge:
            scale = min(1.0, max_edge / max(self.width, self.height))
            loader.set_size(max(1, round(self.width * scale)), max(1, round(self.height * scale)))
        loader.write(self.original)
        loader.close()
        return loader.get_pixbuf()


def _thumb(pixbuf, longest: int = 160) -> Gdk.Texture:
    small = scan.fit_edge(scan.opaque(pixbuf), longest)
    return scan.texture_of(small)


@dataclass
class CaptureSession:
    """The tray: shots in the order taken. Pure data; the view draws it."""
    mode: str = "photo"
    shots: list = field(default_factory=list)
    retaking: int | None = None

    def add(self, pixbuf, corners=None) -> int:
        """Keep a frame (a photo now; a scan with its corners) and return its place in the tray."""
        pixbuf = scan.fit_edge(scan.opaque(pixbuf))
        data = scan.jpeg_bytes(pixbuf, SCAN_KEEP_QUALITY if corners is not None else scan.JPEG_QUALITY)
        shot = Shot(data, pixbuf.get_width(), pixbuf.get_height(), _thumb(pixbuf),
                    [tuple(c) for c in corners] if corners is not None else None)
        if self.retaking is not None and self.retaking < len(self.shots):
            index, self.retaking = self.retaking, None
            shot.filter = self.shots[index].filter
            self.shots[index] = shot
            return index
        self.retaking = None
        self.shots.append(shot)
        return len(self.shots) - 1

    def delete(self, index: int) -> None:
        del self.shots[index]
        if self.retaking is not None:
            self.retaking = None if self.retaking == index else self.retaking - (self.retaking > index)

    def retake(self, index: int) -> None:
        self.retaking = index

    @staticmethod
    def render(shot: Shot, max_edge: int = scan.MAX_EDGE):
        """What goes in the note for a shot, as a pixbuf."""
        pixbuf = shot.pixbuf(max_edge if max_edge < scan.MAX_EDGE else 0)
        if not shot.scan:
            return pixbuf
        return scan.apply_filter(scan.flatten(pixbuf, shot.corners, max_edge), shot.filter)

    def captures(self) -> list[Capture]:
        out = []
        for shot in self.shots:
            if not shot.scan:
                out.append(Capture(shot.original, shot.width, shot.height, False))
                continue
            page = self.render(shot)
            out.append(Capture(scan.jpeg_bytes(page), page.get_width(), page.get_height(), True))
        return out


# ---------------------------------------------------------------------------------------------- sources

class StillFrames:
    """A camera stand-in that shows pictures as the live feed (tests, fixtures, screenshots)."""

    def __init__(self, pixbufs) -> None:
        self.frames = [scan.opaque(p) for p in pixbufs]
        self.index = 0
        self.paintable = None
        self.changed: Callable[[], None] = lambda: None

    def start(self, ready: Callable[[], None], failed: Callable[[str], None]) -> None:
        self.paintable = scan.texture_of(self.frames[self.index])
        GLib.idle_add(lambda: ready() and False)

    def show(self, index: int) -> None:
        self.index = index % len(self.frames)
        self.paintable = scan.texture_of(self.frames[self.index])
        self.changed()

    def latest(self):
        return self.frames[self.index]

    def stop(self) -> None:
        pass


class CameraFrames:
    """Luma Camera's source with two branches: the viewfinder (gtk4paintablesink) and the latest frame
    as RGB for page finding and the shutter (an appsink, a few frames a second)."""

    def __init__(self, device) -> None:
        self.device = device
        self.pipeline = None
        self.paintable = None
        self.sink = None
        self._sample = None

    def start(self, ready: Callable[[], None], failed: Callable[[str], None]) -> None:
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        from .camera_backend import (
            create_camera_source,
            image_rotation_from_mount,
            strip_image_orientation_tag,
            video_direction_for_transform,
        )
        Gst.init(None)
        device = self.device
        make = Gst.ElementFactory.make
        pipeline = Gst.Pipeline.new("notes-capture")
        source = create_camera_source(device, "notes-camera")
        parts = [source, make("capsfilter", "mode"),
                 make("jpegdec" if device.stream_format == "image/jpeg" else "identity", "decode"),
                 make("videoconvert", "convert"), make("videoflip", "mount"), make("tee", "split")]
        view = [make("queue", "view-queue"), make("videorate", "view-rate"), make("videoscale", "view-scale"),
                make("capsfilter", "view-caps"), make("videoconvert", "view-convert"),
                make("gtk4paintablesink", "view")]
        still = [make("queue", "still-queue"), make("videorate", "still-rate"),
                 make("videoconvert", "still-convert"), make("capsfilter", "still-caps"),
                 make("appsink", "still")]
        if pipeline is None or None in parts + view + still:
            failed("The camera components are missing.")
            return
        caps = f"{device.stream_format},width={device.preview_width},height={device.preview_height}"
        parts[1].set_property("caps", Gst.Caps.from_string(caps))
        rotation = image_rotation_from_mount(
            device.rotation, front_facing=device.location == "front")
        parts[4].set_property("video-direction", video_direction_for_transform(rotation))
        # Strip the pipewiresrc image-orientation tag before the tee so the
        # gtk4paintablesink view branch does not double-rotate on top of this
        # videoflip. The appsink still branch ignores the tag.
        strip_image_orientation_tag(parts[4])
        for queue in (view[0], still[0]):
            queue.set_property("leaky", 2)
            queue.set_property("max-size-buffers", 1)
            queue.set_property("max-size-bytes", 0)
            queue.set_property("max-size-time", 0)
        for rate, fps in ((view[1], device.viewfinder_framerate), (still[1], 6)):
            rate.set_property("drop-only", True)
            if rate.find_property("max-rate") is not None:
                rate.set_property("max-rate", fps)
        long_side = max(device.viewfinder_width, device.viewfinder_height)
        view[3].set_property("caps", Gst.Caps.from_string(
            f"video/x-raw,width=[1,{long_side}],height=[1,{long_side}],pixel-aspect-ratio=1/1"))
        view[5].set_property("sync", False)
        still[3].set_property("caps", Gst.Caps.from_string("video/x-raw,format=RGB"))
        still[4].set_property("max-buffers", 1)
        still[4].set_property("drop", True)
        still[4].set_property("sync", False)
        for element in parts + view + still:
            pipeline.add(element)
        linked = all(a.link(b) for a, b in zip(parts, parts[1:]))
        linked = linked and parts[-1].link(view[0]) and all(a.link(b) for a, b in zip(view, view[1:]))
        linked = linked and parts[-1].link(still[0]) and all(a.link(b) for a, b in zip(still, still[1:]))
        if not linked:
            failed("The camera could not be connected.")
            return
        self.pipeline, self.sink = pipeline, still[4]
        self.paintable = view[5].get_property("paintable")
        bus = pipeline.get_bus()
        bus.add_signal_watch()

        def message(_bus, msg):
            if msg.type == Gst.MessageType.ERROR and self.pipeline is pipeline:
                self.stop()
                failed("The camera stopped. Another app may be using it.")
            elif (msg.type == Gst.MessageType.STATE_CHANGED and msg.src is pipeline
                  and msg.parse_state_changed()[1] == Gst.State.PLAYING):
                ready()
        bus.connect("message", message)
        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self.stop()
            failed("The camera could not start.")

    def latest(self):
        if self.sink is None:
            return None
        sample = self.sink.emit("try-pull-sample", 0)
        if sample is not None:
            self._sample = sample
        sample = self._sample
        if sample is None:
            return None
        structure = sample.get_caps().get_structure(0)
        width, height = structure.get_value("width"), structure.get_value("height")
        buffer = sample.get_buffer()
        data = buffer.extract_dup(0, buffer.get_size())
        stride = (width * 3 + 3) & ~3
        return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8,
                                               width, height, stride)

    def stop(self) -> None:
        pipeline, self.pipeline, self.sink, self._sample = self.pipeline, None, None, None
        if pipeline is not None:
            from gi.repository import Gst
            pipeline.get_bus().remove_signal_watch()
            pipeline.set_state(Gst.State.NULL)


def fixture_frames(window) -> StillFrames | None:
    """The stand-in camera a fixture asks for, or None. A fixture library never opens a real camera."""
    paths = os.environ.get("LUMA_NOTES_CAMERA_FIXTURE")
    if paths:
        return StillFrames([GdkPixbuf.Pixbuf.new_from_file(p) for p in paths.split(os.pathsep) if p])
    if os.environ.get("LUMA_CAMERA_FIXTURE"):
        from .camera_fixture import fixture_from_environment
        return StillFrames([GdkPixbuf.Pixbuf.new_from_file(str(fixture_from_environment().camera.image))])
    return None


def pick_device(devices):
    """Back camera first (what you point at a room or a page), then an external one, then the front."""
    order = {"back": 0, "external": 1, "front": 2}
    return min(devices, key=lambda d: order.get(d.location, 3)) if devices else None


def discover_cameras(executor, done: Callable[[tuple, str, object], None]) -> object:
    """Camera's discovery: the portal in a sandbox, libcamera outside it. `done(devices, error, portal)`
    on the main loop. Returns the portal (to close) or None."""
    from .camera_backend import list_camera_devices
    portal = None

    def listed(future):
        try:
            devices, error = future.result(), ""
        except Exception as failure:      # discovery reports, never raises into the UI
            devices, error = (), str(failure)
        GLib.idle_add(lambda: done(devices, error, portal) and False)

    def granted(error=""):
        if error:
            GLib.idle_add(lambda: done((), error, portal) and False)
            return
        executor.submit(portal.devices if portal else list_camera_devices).add_done_callback(listed)

    if Path("/.flatpak-info").exists():
        from .camera_portal import CameraPortal
        portal = CameraPortal()
        try:
            portal.access(granted)
        except GLib.Error:
            granted("Camera access is unavailable. Try again.")
    else:
        granted()
    return portal


# ---------------------------------------------------------------------------------------------- widgets

def _rgba(widget, name, fallback, alpha=1.0):
    found, value = widget.get_style_context().lookup_color(name)
    if not found:
        value = Gdk.RGBA()
        value.parse(fallback)
    return value.red, value.green, value.blue, value.alpha * alpha


class PageOutline(Gtk.DrawingArea):
    """The page's outline over a picture shown with ContentFit.CONTAIN; with handles when editable."""
    __gtype_name__ = "NotesCapturePageOutline"
    HANDLE = 11
    REACH = 36

    def __init__(self, picture: Gtk.Picture, on_change: Callable[[list], None] | None = None) -> None:
        super().__init__(hexpand=True, vexpand=True, can_target=False)
        self.picture = picture
        self.corners: list | None = None
        self.editable = False
        self.on_change = on_change
        self._held: int | None = None
        self._start = (0.0, 0.0)
        self.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._begin)
        drag.connect("drag-update", self._update)
        drag.connect("drag-end", lambda *_: setattr(self, "_held", None))
        self.add_controller(drag)

    def set_corners(self, corners, editable: bool = False) -> None:
        self.corners = [tuple(c) for c in corners] if corners else None
        self.editable = editable and corners is not None
        self.set_can_target(self.editable)
        self.queue_draw()

    def image_rect(self) -> tuple[float, float, float, float]:
        paintable = self.picture.get_paintable()
        w, h = self.get_width(), self.get_height()
        if paintable is None or w <= 0 or h <= 0:
            return 0.0, 0.0, float(max(w, 1)), float(max(h, 1))
        iw = paintable.get_intrinsic_width() or w
        ih = paintable.get_intrinsic_height() or h
        scale = min(w / iw, h / ih)
        return (w - iw * scale) / 2, (h - ih * scale) / 2, iw * scale, ih * scale

    def points(self) -> list[tuple[float, float]]:
        x, y, w, h = self.image_rect()
        return [(x + cx * w, y + cy * h) for cx, cy in self.corners or ()]

    def _draw(self, _area, cr, _w, _h) -> None:
        if not self.corners:
            return
        pts = self.points()
        accent = _rgba(self, "luma_accent", "#527fae")
        cr.move_to(*pts[0])
        for p in pts[1:]:
            cr.line_to(*p)
        cr.close_path()
        cr.set_source_rgba(*accent[:3], 0.22)
        cr.fill_preserve()
        cr.set_source_rgba(*accent[:3], 1.0)
        cr.set_line_width(3)
        cr.stroke()
        if self.editable:
            import math
            for x, y in pts:
                cr.arc(x, y, self.HANDLE, 0, math.tau)
                cr.set_source_rgba(1, 1, 1, 0.95)
                cr.fill_preserve()
                cr.set_source_rgba(*accent[:3], 1.0)
                cr.set_line_width(3)
                cr.stroke()

    def _begin(self, _gesture, x, y) -> None:
        import math
        self._held = None
        if not self.editable:
            return
        pts = self.points()
        near = min(range(4), key=lambda i: math.dist(pts[i], (x, y)))
        if math.dist(pts[near], (x, y)) <= self.REACH:
            self._held, self._start = near, (x, y)

    def _update(self, _gesture, dx, dy) -> None:
        if self._held is None:
            return
        ix, iy, iw, ih = self.image_rect()
        x = min(1.0, max(0.0, (self._start[0] + dx - ix) / iw))
        y = min(1.0, max(0.0, (self._start[1] + dy - iy) / ih))
        moved = list(self.corners)
        moved[self._held] = (x, y)
        if scan.is_convex(moved):
            self.corners = moved
            self.queue_draw()
            if self.on_change is not None:
                self.on_change(list(moved))


class Thumb(Gtk.Picture):
    """A tray thumbnail: a fixed size whatever the picture's own (cropped to fill it)."""
    __gtype_name__ = "NotesCaptureThumb"

    def __init__(self, paintable, size: tuple[int, int]) -> None:
        super().__init__(paintable=paintable, content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        self.size = size

    def do_measure(self, orientation, _for_size):
        value = self.size[0] if orientation == Gtk.Orientation.HORIZONTAL else self.size[1]
        return value, value, -1, -1


class ShutterHost:
    """What Luma Camera's Shutter reads from its window: the mode, recording, the phone posture."""

    def __init__(self, view: "CaptureView") -> None:
        from types import SimpleNamespace
        self.state = SimpleNamespace(mode="photo", recording=False)
        self._surface = SimpleNamespace(phone=view.phone)
        self._on_capture = view.shutter_pressed


# ---------------------------------------------------------------------------------------------- the view

class CaptureView(ToastHost):
    """The capture view over the note. `on_done(captures)` gets what to insert; `on_close()` always runs."""
    __gtype_name__ = "NotesCaptureView"

    def __init__(self, mode: str = "photo", *, phone: bool = False, frames=None, fixture: bool = False,
                 on_done: Callable[[list], None] = lambda _c: None, on_close: Callable[[], None] = lambda: None,
                 parent_window: Gtk.Window | None = None) -> None:
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        super().__init__(self.root)
        self.set_name("nt-capture")
        self.add_css_class("nt-capture")
        self.phone = phone
        self.session = CaptureSession(mode)
        self.on_done, self.on_close = on_done, on_close
        self.parent_window = parent_window
        self.frames = frames
        self.fixture = fixture
        self.auto = True
        self.live_corners: list | None = None
        self._seen_at = 0.0
        self._steady_since: float | None = None
        self._rest_until = 0.0
        self._detecting = False
        self._timer = 0
        self._closed = False
        self._discard_armed = 0
        self._reviewing: int | None = None
        self._cropping = False
        self._render_serial = 0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="notes-capture")
        self._portal = None
        self._build()
        self.set_mode(mode)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self.set_focusable(True)
        self._open_source()

    # -- layout
    def _build(self) -> None:
        top = Gtk.CenterBox(name="nt-capture-top")
        top.add_css_class("nt-capture-top")
        self.cancel_button = TextButton("Cancel", on_click=self.cancel)
        self.cancel_button.set_name("nt-capture-cancel")
        top.set_start_widget(self.cancel_button)
        self.mode_switch = ModeSwitch(MODES, current=self.session.mode, on_change=self.set_mode, label="Capture")
        self.mode_switch.set_name("nt-capture-mode")
        top.set_center_widget(self.mode_switch)
        self.auto_switch = ModeSwitch([("auto", "Auto"), ("manual", "Manual")], current="auto",
                                      on_change=lambda key: self.set_auto(key == "auto"), label="Scan capture",
                                      size="small")
        self.auto_switch.set_name("nt-capture-auto")
        top.set_end_widget(self.auto_switch)
        self.root.append(top)

        self.stage = Gtk.Stack(hexpand=True, vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stage.add_css_class("nt-capture-stage")
        live = Gtk.Overlay()
        self.viewfinder = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True, vexpand=True)
        self.viewfinder.set_name("nt-capture-viewfinder")
        live.set_child(self.viewfinder)
        self.live_outline = PageOutline(self.viewfinder)
        live.add_overlay(self.live_outline)
        self.hint = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.START, margin_top=12)
        self.hint.set_name("nt-capture-hint")
        self.hint.add_css_class("nt-capture-hint")
        live.add_overlay(self.hint)
        self.stage.add_named(live, "live")
        review = Gtk.Overlay()
        self.review_picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self.review_picture.set_name("nt-capture-review")
        review.set_child(self.review_picture)
        self.review_outline = PageOutline(self.review_picture, on_change=self._corners_moved)
        review.add_overlay(self.review_outline)
        self.stage.add_named(review, "review")
        from luma_appkit.icons import resolve
        self.empty = EmptyState("No camera found", "Add pictures you already have instead.", resolve("camera"),
                                primary=("Choose from Photos", self.choose_photos),
                                secondary=("Choose a File", self.choose_files))
        self.empty.set_name("nt-capture-empty")
        self.stage.add_named(self.empty, "empty")
        self.root.append(self.stage)

        self.tray = Gtk.Box(spacing=8, name="nt-capture-tray", halign=Gtk.Align.CENTER)
        self.tray.add_css_class("nt-capture-tray")
        self.tray_scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_width=True,
                                              hscrollbar_policy=Gtk.PolicyType.AUTOMATIC, visible=False)
        self.tray_scroll.set_child(self.tray)
        self.root.append(self.tray_scroll)

        self.foot = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.foot.add_css_class("nt-capture-foot")
        shoot = Gtk.CenterBox(name="nt-capture-shoot")
        self.photos_button = make_control(BarAction("image", tooltip="Choose from Photos", on_activate=self.choose_photos))
        self.photos_button.set_name("nt-capture-photos")
        shoot.set_start_widget(self.photos_button)
        from .camera_surface import Shutter
        self.shutter = Shutter(ShutterHost(self))
        self.shutter.set_name("nt-capture-shutter")
        self.shutter.set_phone(self.phone)
        self.shutter.set_tooltip_text("Take Picture")
        shoot.set_center_widget(self.shutter)
        self.done_button = TextButton("Done", style="key", on_click=self.finish)
        self.done_button.set_name("nt-capture-done")
        shoot.set_end_widget(self.done_button)
        self.foot.add_named(shoot, "live")

        check_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        check = Gtk.CenterBox(name="nt-capture-check")
        actions = Gtk.Box(spacing=4)
        self.retake_button = make_control(BarAction("refresh-ccw", tooltip="Retake", on_activate=self.retake))
        self.retake_button.set_name("nt-capture-retake")
        self.delete_button = make_control(BarAction("trash-2", tooltip="Delete", on_activate=self.delete))
        self.delete_button.set_name("nt-capture-delete")
        actions.append(self.retake_button)
        actions.append(self.delete_button)
        check.set_start_widget(actions)
        self.crop_button = make_control(BarAction("crop", tooltip="Adjust corners", on_activate=self.toggle_crop))
        self.crop_button.set_name("nt-capture-crop")
        check.set_center_widget(self.crop_button)
        self.filter_switch = ModeSwitch(scan.FILTERS, current="colour", on_change=self.set_filter,
                                        label="Filter", fill=self.phone)
        self.filter_switch.set_name("nt-capture-filter")
        self.filter_switch.set_halign(Gtk.Align.FILL if self.phone else Gtk.Align.CENTER)
        check_rows.append(self.filter_switch)
        self.keep_button = TextButton("Keep", style="key", on_click=self.back_to_camera)
        self.keep_button.set_name("nt-capture-keep")
        check.set_end_widget(self.keep_button)
        check_rows.append(check)
        self.foot.add_named(check_rows, "review")
        self.root.append(self.foot)
        self._refresh()

    # -- source
    def _open_source(self) -> None:
        if self.frames is not None:
            self.frames.start(self._ready, self._failed)
            return
        if self.fixture:
            self._failed("")
            return
        self.stage.set_visible_child_name("live")
        self.hint.set_label("Starting the camera…")
        self._portal = discover_cameras(self._executor, self._discovered)

    def _discovered(self, devices, error, portal) -> None:
        if self._closed:
            if portal is not None:
                portal.close()
            return
        device = pick_device(devices)
        if device is None:
            self._failed(error)
            return
        self.frames = CameraFrames(device)
        self.frames.start(self._ready, self._failed)

    def _ready(self) -> None:
        if self._closed or self.frames is None:
            return
        self.viewfinder.set_paintable(self.frames.paintable)
        if hasattr(self.frames, "changed"):
            self.frames.changed = lambda: self.viewfinder.set_paintable(self.frames.paintable)
        media_context(self, True)
        self.stage.set_visible_child_name("live")
        self._refresh()
        if not self._timer:
            self._timer = GLib.timeout_add(DETECT_EVERY_MS, self._tick)

    def _failed(self, error: str) -> None:
        if self._closed:
            return
        self.frames = None
        if error:
            self.empty.set_tooltip_text(error)
        media_context(self, False)          # nothing photographic to show: the island's own colours
        self.stage.set_visible_child_name("empty")
        self._refresh()

    @property
    def has_camera(self) -> bool:
        return self.frames is not None

    # -- modes
    def set_mode(self, mode: str) -> None:
        self.session.mode = mode
        if self.mode_switch.current != mode:
            self.mode_switch.set_current(mode)
        self.live_corners = None
        self._steady_since = None
        self._refresh()

    def set_auto(self, auto: bool) -> None:
        self.auto = auto
        if self.auto_switch.current != ("auto" if auto else "manual"):
            self.auto_switch.set_current("auto" if auto else "manual")
        self._steady_since = None
        self._refresh()

    def _refresh(self) -> None:
        scanning = self.session.mode == "scan"
        live = self.stage.get_visible_child_name() != "review"
        self.auto_switch.set_visible(scanning and self.has_camera and live)
        self.mode_switch.set_visible(live)
        self.shutter.set_sensitive(self.has_camera)
        self.shutter.set_visible(self.has_camera)
        self.photos_button.set_visible(True)
        count = len(self.session.shots)
        noun = ("page" if scanning else "photo") if count == 1 else ("pages" if scanning else "photos")
        self.done_button.set_label(f"Add {count}" if self.phone and count else
                                   f"Add {count} {noun}" if count else "Done")
        self.done_button.set_sensitive(count > 0)
        if not self._discard_armed:
            self.cancel_button.set_label("Cancel")
        self.live_outline.set_corners(self.live_corners if scanning and live else None)
        self.tray_scroll.set_visible(count > 0)
        if self.has_camera and live:
            self.hint.set_visible(scanning)
            if self.live_corners is None:
                self.hint.set_label("Point at a page")
            elif not self.auto:
                self.hint.set_label("Press the shutter to scan")
            else:
                self.hint.set_label("Hold still…")
        elif self.stage.get_visible_child_name() == "live":
            self.hint.set_visible(True)

    # -- live page finding and Auto
    def _tick(self) -> bool:
        if self._closed:
            self._timer = 0
            return GLib.SOURCE_REMOVE
        if (self.session.mode != "scan" or self.frames is None or self._detecting
                or self.stage.get_visible_child_name() != "live"):
            return GLib.SOURCE_CONTINUE
        frame = self.frames.latest()
        if frame is None:
            return GLib.SOURCE_CONTINUE
        self._detecting = True

        def find():
            grey, w, h = scan.grey_thumbnail(frame)
            return scan.find_page(grey, w, h)

        def found(future):
            corners = None
            try:
                corners = future.result()
            except Exception:       # a frame that cannot be read is a frame with no page
                corners = None
            GLib.idle_add(lambda: self.page_seen(corners, frame) and False)
        self._executor.submit(find).add_done_callback(found)
        return GLib.SOURCE_CONTINUE

    def page_seen(self, corners, frame=None, now: float | None = None) -> None:
        """A detection result: outline it; take it when Auto and it has held still long enough."""
        self._detecting = False
        if self._closed:
            return
        now = time.monotonic() if now is None else now
        previous = self.live_corners
        self.live_corners = corners
        if corners is not None:
            self._seen_at = now
        if corners is None or not scan.steady(previous, corners):
            self._steady_since = now if corners is not None else None
        self._refresh()
        if (self.auto and corners is not None and self._steady_since is not None and now >= self._rest_until
                and now - self._steady_since >= STEADY_FOR and self.session.mode == "scan"):
            self._steady_since = None
            self._rest_until = now + AUTO_REST
            self.take(frame, corners, auto=True)

    # -- taking
    def shutter_pressed(self) -> None:
        self.take(None, None, auto=False)

    def take(self, frame=None, corners=None, *, auto: bool = False) -> int | None:
        if self.frames is None:
            return None
        frame = frame if frame is not None else self.frames.latest()
        if frame is None:
            Toast.show(self, "The camera isn’t ready yet.", kind="warning")
            return None
        if self.session.mode == "scan":
            if corners is None:
                # The shutter's own frame decides; the live outline only stands in when that finds nothing.
                grey, w, h = scan.grey_thumbnail(frame)
                corners = scan.find_page(grey, w, h)
                if corners is None and self.live_corners is not None and time.monotonic() - self._seen_at < 0.8:
                    corners = self.live_corners
            found = corners is not None
            retaking = self.session.retaking is not None
            index = self.session.add(frame, corners or FULL_FRAME)
            self._flash()
            self._tray_changed()
            if not auto and (not self.auto or not found or retaking):
                self.review(index, crop=True)          # Manual (Apple): adjust the corners, then Keep
            return index
        index = self.session.add(frame)
        self._flash()
        self._tray_changed()
        return index

    def add_pictures(self, pixbufs) -> None:
        """Pictures chosen from Photos or Files join the tray (scans find their page)."""
        for pixbuf in pixbufs:
            if self.session.mode == "scan":
                grey, w, h = scan.grey_thumbnail(pixbuf)
                self.session.add(pixbuf, scan.find_page(grey, w, h) or FULL_FRAME)
            else:
                self.session.add(pixbuf)
        self._tray_changed()

    def _flash(self) -> None:
        self.stage.set_opacity(0.35)
        GLib.timeout_add(110, lambda: self.stage.set_opacity(1.0) or False)

    def _tray_changed(self) -> None:
        child = self.tray.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.tray.remove(child)
            child = following
        for index, shot in enumerate(self.session.shots):
            button = Gtk.Button(name=f"nt-capture-shot-{index}", tooltip_text=f"{'Page' if shot.scan else 'Photo'} {index + 1}")
            button.add_css_class("nt-capture-thumb")
            if index == self._reviewing:
                button.add_css_class("on")
            picture = Thumb(shot.thumb, (44, 58) if self.phone else (52, 68))
            button.set_child(picture)
            button.connect("clicked", lambda _b, i=index: self.review(i))
            self.tray.append(button)
        self._refresh()
        GLib.idle_add(self._scroll_tray_end)

    def _scroll_tray_end(self) -> bool:
        adjustment = self.tray_scroll.get_hadjustment()
        adjustment.set_value(adjustment.get_upper())
        return GLib.SOURCE_REMOVE

    # -- review one shot
    def review(self, index: int, crop: bool = False) -> None:
        if not 0 <= index < len(self.session.shots):
            return
        self._reviewing = index
        shot = self.session.shots[index]
        self.stage.set_visible_child_name("review")
        self.foot.set_visible_child_name("review")
        self.crop_button.set_visible(shot.scan)
        self.filter_switch.set_visible(shot.scan)
        if shot.scan and self.filter_switch.current != shot.filter:
            self.filter_switch.set_current(shot.filter)
        self.keep_button.set_label("Keep Scan" if crop else "Done")
        self._cropping = crop and shot.scan
        self._show_review()
        self._tray_changed()

    def _show_review(self) -> None:
        shot = self.session.shots[self._reviewing]
        lit = "on" in self.crop_button.get_css_classes()
        if self._cropping != lit:
            (self.crop_button.add_css_class if self._cropping else self.crop_button.remove_css_class)("on")
        if not shot.scan or self._cropping:
            self.review_picture.set_paintable(scan.texture_of(shot.pixbuf(REVIEW_EDGE)))
            self.review_outline.set_corners(shot.corners if self._cropping else None, editable=True)
            return
        self.review_outline.set_corners(None)
        self._render_serial += 1
        serial = self._render_serial
        corners, kind = list(shot.corners), shot.filter

        def render():
            preview = Shot(shot.original, shot.width, shot.height, shot.thumb, corners, kind)
            return CaptureSession.render(preview, REVIEW_EDGE)

        def rendered(future):
            try:
                pixbuf = future.result()
            except Exception:
                return
            def show():
                if serial == self._render_serial and not self._closed:
                    # Shrunk here (box-filtered) to what shows: thin B&W strokes survive any renderer.
                    room = max(self.review_picture.get_width(), self.review_picture.get_height())
                    shown = scan.fit_edge(pixbuf, room * self.get_scale_factor()) if room > 0 else pixbuf
                    self.review_picture.set_paintable(scan.texture_of(shown))
                return False
            GLib.idle_add(show)
        self._executor.submit(render).add_done_callback(rendered)

    def _corners_moved(self, corners) -> None:
        if self._reviewing is not None:
            self.session.shots[self._reviewing].corners = corners

    def toggle_crop(self) -> None:
        if self._reviewing is None:
            return
        self._cropping = not self._cropping
        self._show_review()

    def set_filter(self, kind: str) -> None:
        if self._reviewing is None or not self.session.shots[self._reviewing].scan:
            return
        self.session.shots[self._reviewing].filter = kind
        if self.filter_switch.current != kind:
            self.filter_switch.set_current(kind)
        self._cropping = False
        self.keep_button.set_label("Done")
        self._show_review()

    def retake(self) -> None:
        if self._reviewing is None:
            return
        self.session.retake(self._reviewing)
        self.back_to_camera()
        if not self.has_camera:
            self.choose_photos()

    def delete(self) -> None:
        if self._reviewing is None:
            return
        self.session.delete(self._reviewing)
        self.back_to_camera()

    def back_to_camera(self) -> None:
        self._reviewing = None
        self._cropping = False
        self.stage.set_visible_child_name("live" if self.has_camera else "empty")
        self.foot.set_visible_child_name("live")
        self._tray_changed()

    # -- choosing pictures instead
    def choose_photos(self) -> None:
        self._choose("Choose from Photos", GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES))

    def choose_files(self) -> None:
        self._choose("Choose a File", None)

    def _choose(self, title: str, folder: str | None) -> None:
        dialog = Gtk.FileDialog(title=title)
        images = Gtk.FileFilter(name="Pictures")
        images.add_mime_type("image/*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(images)
        dialog.set_filters(filters)
        dialog.set_default_filter(images)
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(folder))
        dialog.open_multiple(self.parent_window, None, self._chosen)

    def _chosen(self, dialog, result) -> None:
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return
        pixbufs = []
        for index in range(files.get_n_items()):
            path = files.get_item(index).get_path()
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(path) if path else None
            except GLib.Error:
                pixbuf = None
            if pixbuf is None:
                Toast.show(self, "That picture could not be opened.", kind="warning")
                continue
            pixbufs.append(pixbuf.apply_embedded_orientation() or pixbuf)
        self.add_pictures(pixbufs)

    # -- finishing
    def finish(self) -> None:
        if not self.session.shots or self._closed:
            return
        self.done_button.set_sensitive(False)
        self.shutter.set_sensitive(False)
        self.hint.set_label("Adding…")
        self.hint.set_visible(True)

        def done(future):
            try:
                captures, error = future.result(), ""
            except Exception as failure:
                captures, error = [], str(failure) or "The pictures could not be prepared."
            def deliver():
                if error:
                    Toast.show(self, error, kind="error")
                    self._refresh()
                    return False
                self.on_done(captures)
                self.close()
                return False
            GLib.idle_add(deliver)
        self._executor.submit(self.session.captures).add_done_callback(done)

    def cancel(self) -> None:
        count = len(self.session.shots)
        if count and not self._discard_armed:
            # The bar asks in place (no dialog): a second press discards.
            self._discard_armed = GLib.timeout_add_seconds(3, self._disarm)
            self.cancel_button.set_label(f"Discard {count}?")
            return
        self.close()

    def _disarm(self) -> bool:
        self._discard_armed = 0
        self._refresh()
        return GLib.SOURCE_REMOVE

    def _key(self, _controller, keyval, _code, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self._reviewing is not None:
                self.back_to_camera()
            else:
                self.cancel()
            return True
        if keyval in (Gdk.KEY_space, Gdk.KEY_Return) and self._reviewing is None and self.has_camera:
            self.shutter_pressed()
            return True
        return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self._discard_armed:
            GLib.source_remove(self._discard_armed)
            self._discard_armed = 0
        if self.frames is not None:
            self.frames.stop()
        if self._portal is not None:
            self._portal.close()
        self._executor.shutdown(wait=False, cancel_futures=True)
        parent = self.get_parent()
        if parent is not None and hasattr(parent, "remove_overlay"):
            parent.remove_overlay(self)
        self.on_close()


def open_capture(window, mode: str) -> CaptureView | None:
    """Notes' hook: the capture view over the open note; what it takes goes in at the caret."""
    if window.current is None or not window.editor.get_editable() or getattr(window, "capture_view", None):
        return None
    from .notes_capture_insert import insert_captures
    from luma_appkit.structure_layers import LayerHost
    phone = getattr(window, "phone", False)
    # A phone gives the whole screen to the camera (over its title island); a desktop the note's island.
    host = LayerHost.window_host(window) if phone else window.document_host
    # The note's bar and its corner (layout, Share) step aside: the view has the island to itself.
    aside = [part for part in (getattr(window, "format_toolbar", None), getattr(window, "corner", None))
             if part is not None and part.get_visible()]
    for part in aside:
        part.set_visible(False)
    subject = window.current.id

    def done(captures):
        if window.current is None or window.current.id != subject:
            return
        count = insert_captures(window.page, captures)
        window.editor.grab_focus()
        if count:
            what = "page" if captures[0].scan else "photo"
            Toast.show(window.document_host, f"Added {count} {what}{'s' if count != 1 else ''}", kind="added")

    def closed():
        window.capture_view = None
        for part in aside:
            part.set_visible(True)

    view = CaptureView(mode, phone=phone, frames=fixture_frames(window),
                       fixture=bool(getattr(window, "fixture", None)), on_done=done, on_close=closed,
                       parent_window=window)
    window.capture_view = view
    host.add_overlay(view)
    view.grab_focus()
    return view
