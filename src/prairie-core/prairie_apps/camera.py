# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import tempfile
import time
import traceback
from types import MappingProxyType

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gst, GstVideo, Gtk  # noqa: E402

# CameraWindow is also instantiated directly by package/runtime composition
# tests rather than only through CameraApplication.do_startup(). GStreamer
# initialization is process-global and idempotent, so establish the native
# media boundary at import time before any window can construct a pipeline.
Gst.init(None)

from luma_appkit import (  # noqa: E402
    add_style_sheet,
    AppWindow,
    Command,
    CommandGroup,
    CommandRegistry,
    EmptyState,
    InputMode,
    Island,
    PresentationMode,
    Toast,
    install_appkit,
    install_lumaui,
)

from .camera_backend import (
    CameraDevice,
    create_camera_source,
    follow_stream_orientation,
    initial_stream_rotation,
    list_camera_devices,
    new_photo_path,
    publish_capture,
    sensor_point_from_display,
    still_focus_position,
    video_direction_for_transform,
)
from .camera_state import CameraState, SessionShot, crop_edges, output_dimensions
from .camera_media import ensure_catalog_backup
from .camera_fixture import fixture_from_environment
from .camera_video import VideoRecording
from .phone_system import TransientShellSurface
from .photos_backend import PhotoLibrary, PhotoRecord, default_database_path


# Match the conventional phone-camera preview ceiling: a screen-oriented
# stream no larger than 1080p, with high-resolution capture remaining a
# separate path. On the FP6 CPU ISP this is a deliberate quality/latency
# compromise; requesting the maximum sensor resolution for the viewfinder is much
# slower and is not how Android CameraX or AVFoundation structure preview.
STILL_SETTLE_FRAMES = 24
# No frame at all for this long: the start failed, try again. Once frames
# arrive, exposure settles at the speed of the CPU ISP and gets the longer time.
STILL_CAPTURE_TIMEOUT_SECONDS = 8
STILL_CAPTURE_SLOW_SECONDS = 20
STILL_CAPTURE_MAX_RETRIES = 2
LIVE_CAPTURE_TIMEOUT_SECONDS = 5
LIVE_EXPOSURE_MIN_LUMA = 8.0
LIVE_EXPOSURE_STABLE_RATIO = 0.15
LIVE_EXPOSURE_HISTORY_FRAMES = 3
LIVE_CAPTURE_FALLBACK_INTERVAL = 30
TEARDOWN_TIMEOUT_NS = 5 * Gst.SECOND
CLOSE_TIMEOUT_SECONDS = 8
LIVE_PACKED_FORMATS = frozenset(
    ("BGRx", "BGRA", "RGBx", "RGBA", "ARGB", "ABGR", "xRGB", "xBGR")
)
APPLICATION_ID = "org.projectluma.Camera"
# The scratch-preview launcher overrides APP_ID after importing this module.
# Keep the production identity stable for icons and normal launches.
APP_ID = APPLICATION_ID
_camera_style_provider: Gtk.CssProvider | None = None


def _install_camera_theme() -> None:
    global _camera_style_provider
    display = Gdk.Display.get_default()
    if display is None or _camera_style_provider is not None:
        return
    # The kit owns this sheet, so it is reloaded when the surface
    # treatment changes (luma_appkit.add_style_sheet). Loaded through a
    # provider of its own it was not: whatever the palette was when the
    # application started stayed on screen, so switching to Glass left
    # this application painting Light colours next to windows that had
    # followed, which is one of the ways two windows came out different.
    provider = add_style_sheet(
        os.environ.get(
            "LUMA_CAMERA_STYLE_PATH", "/usr/share/prairie-core/camera.css"
        )
    )
    _camera_style_provider = provider


class CameraWindow(AppWindow):
    def __init__(self, application: Adw.Application) -> None:
        self._fixture = fixture_from_environment()
        def activate(action: str):
            return lambda: application.activate_action(action, None)

        commands = CommandRegistry(
            (
                CommandGroup(
                    None,
                    (
                        Command("camera.capture", "Take photo", activate("capture"), "camera", shortcut=("space",)),
                        Command("camera.switch", "Switch camera", activate("switch-camera"), "refresh-cw"),
                        Command("camera.grid", "Grid", activate("grid"), "grid-2x2"),
                        Command("camera.quit", "Quit Camera", self.close, "log-out", shortcut=("Ctrl", "Q")),
                    ),
                ),
            )
        )
        super().__init__(
            application=application,
            app_id=application.get_application_id(),
            title="Camera",
            icon_name=APPLICATION_ID,
            commands=commands,
            default_width=1180,
            default_height=740,
            minimum_width=360,
            minimum_height=480,
        )
        self.add_css_class("prairie-camera")
        self.shell_surface = None if self._fixture else TransientShellSurface(
            "org.projectluma.Camera.desktop"
        )
        if self.context.presentation is PresentationMode.FULLSCREEN:
            self.add_css_class("mobile")
            # Preserve the shell-owned status and gesture safe areas. Camera
            # is immersive inside that work area, not a compositor-fullscreen
            # surface that hides critical system state.
            self.maximize()
            self.title_bar.set_visible(False)
            if self.shell_surface is not None:
                self.shell_surface.set("deep")
        # v71: on a phone Camera is full black and runs under the clock; the kit's
        # phone frame (AppWindow on a phone device) takes the title row and frame away,
        # and Camera's own rows keep clear of the clock and the gesture chin.
        self.set_phone_bleed(True)
        if self.context.input_mode is InputMode.TOUCH:
            self.add_css_class("luma-touch")

        self.state = self._fixture.state if self._fixture else CameraState()
        self._desktop = self.context.presentation is PresentationMode.WINDOWED
        self._crop = None
        self._recorder = None
        self._video_clock_source = 0
        self._close_after_video = False
        self._pipeline: Gst.Pipeline | None = None
        self._source: Gst.Element | None = None
        self._bus: Gst.Bus | None = None
        self._bus_handler_id = 0
        self._stopping_pipeline: Gst.Pipeline | None = None
        self._stopping_sink: Gst.Element | None = None
        self._teardown_pipelines: list[Gst.Pipeline] = []
        self._stop_callbacks = []
        self._viewfinder_sink: Gst.Element | None = None
        self._pending_camera_index: int | None = None
        self._switch_wait_count = 0
        self._switch_settle_source = 0
        self._capture_pipeline: Gst.Pipeline | None = None
        self._capture_bus: Gst.Bus | None = None
        self._capture_bus_handler_id = 0
        self._capture_device: CameraDevice | None = None
        self._capture_focus_position: float | None = None
        self._capture_frame_count = 0
        self._capture_release_count = 0
        self._capture_sample_received = False
        self._capture_retry_count = 0
        self._capture_retry_source = 0
        self._capture_pathway: str | None = None
        self._live_capture_probe_id = 0
        self._live_capture_pad: Gst.Pad | None = None
        self._live_capture_timeout_source = 0
        self._live_capture_generation = 0
        self._live_capture_in_flight = False
        self._live_capture_snapshot = None
        self._live_capture_fallback = None
        self._live_capture_fallback_generation = 0
        self._live_capture_frame_count = 0
        self._live_capture_submitted = False
        self._live_capture_future = None
        self._preview_exposure_ready = False
        self._live_capture_luma_history = []
        self._stream_rotation = 0
        self._devices = ()
        self._timer_source = 0
        self._last_capture_path: Path | None = None
        self._last_capture_record: PhotoRecord | None = None
        self._closed = False
        self._close_pending = False
        self._close_finalized = False
        self._resume_when_idle = False
        self._discovery_generation = 0
        self._camera_portal = None
        self._camera_discovery_future = None
        self._request_camera_access = None
        self._library_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="luma-camera-library"
        )
        self._encode_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="luma-camera-still"
        )
        self._teardown_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="luma-camera-teardown"
        )
        # Handhelds release the CPU ISP when backgrounded. Desktop capture
        # remains live across focus changes, including during a recording.
        self._preview_suspended = True
        self.connect("notify::is-active", self._on_window_activity_changed)

        self._refresh_camera_availability()

    def _refresh_camera_availability(self) -> None:
        # Native discovery may invoke libcamera/V4L2; never block the window.
        self._discovery_generation += 1
        generation = self._discovery_generation
        if self._fixture:
            self._camera_devices_loaded(generation, self._fixture.devices, "")
            return
        self.set_body(EmptyState("Loading cameras…", "", "camera"))
        portal = None
        def discover(error=''):
            if self._closed or generation != self._discovery_generation:
                if portal:
                    portal.close()
                return
            if error:
                self._camera_devices_loaded(generation, (), error)
                return
            future = self._library_executor.submit(portal.devices if portal else list_camera_devices)
            self._camera_discovery_future = future
            def finished(result):
                try:
                    devices, error = result.result(), ""
                except Exception as failure:
                    devices, error = (), str(failure)
                if self._closed or generation != self._discovery_generation:
                    if portal:
                        portal.close()
                    return
                GLib.idle_add(self._camera_devices_loaded, generation, devices, error)
            future.add_done_callback(finished)
        if Path('/.flatpak-info').exists():
            from .camera_portal import CameraPortal
            portal = self._camera_portal = CameraPortal()
            def request():
                try:
                    portal.access(discover)
                except GLib.Error:
                    discover('Camera access is unavailable. Try again.')
            self._request_camera_access = request
            self._begin_camera_access()
        else:
            discover()

    def _begin_camera_access(self):
        # The shell accepts permission dialogs only from the focused app.
        # Discovery is scheduled during construction, before present/map/focus.
        if not self.is_active() or not self._request_camera_access:
            return
        request, self._request_camera_access = self._request_camera_access, None
        request()

    def _camera_devices_loaded(self, generation, devices, error):
        if self._closed or generation != self._discovery_generation:
            return GLib.SOURCE_REMOVE
        self._devices = devices
        if self.state.source >= len(self._devices):
            self.state.select_source(0)
        if not self._devices:
            if self._camera_portal:
                self._camera_portal.close()
                self._camera_portal = None
            empty = EmptyState("No camera found",
                error or "Connect one, or check that another app isn’t using it.",
                "camera-off", primary=("Try again", self._refresh_camera_availability))
            island = Island()
            island.append(empty)
            self.set_body(island)
        else:
            self.set_body(self._build_camera_surface())
            self._on_window_activity_changed(self, None)
        return GLib.SOURCE_REMOVE

    def _show_fixture_camera(self, index: int) -> None:
        """Static fixture texture: never acquire a device or start GStreamer."""
        camera = self._fixture.cameras[index]
        self.state.source = index
        self._picture.set_paintable(Gdk.Texture.new_from_filename(str(camera.image)))
        self._source_label.set_label(camera.name)
        self._camera_label.set_label(camera.name)
        self._status.set_visible(False)
        self._grid_overlay.set_visible(self.state.grid)
        for source_index, check in self._source_checks.items():
            check.set_visible(source_index == index)
        self._capture_button.set_sensitive(True)
        self._switch_button.set_sensitive(len(self._devices) > 1)
        self._preview_suspended = False
        if hasattr(self, "_surface"):
            self._surface.refresh()

    def _build_camera_surface(self) -> Gtk.Widget:
        self._camera_stack = Gtk.Stack(hexpand=True, vexpand=True)
        self._camera_stack.add_named(self._build_viewfinder(), "camera")
        self._review_note = Gtk.Label()
        return self._camera_stack

    def _build_viewfinder(self) -> Gtk.Widget:
        from .camera_surface import CameraSurface
        self._surface = CameraSurface(self)
        return self._surface.host


    def _start_video(self):
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        if not self._devices or self._pipeline is None:
            return
        if not self._devices[self.state.source].managed_stream:
            self._show_pipeline_error("Video recording is not available for this camera.")
            return
        if (self._stopping_pipeline is not None
                or self._capture_pipeline is not None
                or self._live_capture_in_flight
                or self._live_capture_probe_id):
            return
        self._resume_when_idle = False
        self._stop_camera(self._on_video_preview_stopped)

    def _on_video_preview_stopped(self, reached_null, error) -> None:
        if not reached_null or self._closed or self._preview_suspended:
            return
        if self.state.mode != "video":
            # The mode was changed while the preview stopped.
            self._start_camera(self.state.source)
            return
        self._start_video_pipeline()

    def _start_video_pipeline(self):
        self._video_path = new_photo_path(suffix=".webm")
        descriptor, filename = tempfile.mkstemp(prefix=".luma-recording-", suffix=".webm", dir=self._video_path.parent)
        os.close(descriptor)
        self._video_temporary = Path(filename)
        try:
            recorder = VideoRecording(self._devices[self.state.source], self.state.zoom,
                                      self._video_temporary, self._video_message, audio=self.state.audio, mirror=self.state.mirror)
            self._recorder = recorder
            self._picture.set_paintable(recorder.sink.get_property("paintable"))
            recorder.start()
        except (RuntimeError, GLib.Error) as error:
            self._finish_video(str(error))
            return
        self.add_css_class("camera-recording")
        self.state.recording = True
        self.state.paused = False
        self._source_picker.set_sensitive(False)
        self._mode_picker.set_sensitive(False)
        self._settings_button.set_sensitive(False)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(False)
        self._capture_button.add_css_class("recording")
        self._picture.set_paintable(recorder.sink.get_property("paintable"))
        self._capture_button.update_property([Gtk.AccessibleProperty.LABEL], ["Stop and keep"])
        self._capture_button.set_tooltip_text("Stop and keep")
        self._status.set_visible(False)
        self._pause_button.set_icon_name("media-playback-pause-symbolic")
        self._pause_button.set_tooltip_text("Pause recording")
        self._video_controls.set_visible(True)
        self._audio_meter.set_visible(self.state.audio)
        self._video_clock_source = GLib.timeout_add(200, self._tick_video)
        self._surface.refresh()
        self._tick_video()

    def _tick_video(self):
        if self._recorder is None or not self.state.recording:
            self._video_clock_source = 0
            return GLib.SOURCE_REMOVE
        self.state.elapsed = self._recorder.elapsed
        self._surface.show_record_time()
        return GLib.SOURCE_CONTINUE

    def _pause_video(self, _button):
        if self._recorder is None:
            return
        self._recorder.set_paused(not self.state.paused)
        self.state.paused = self._recorder.paused
        label = "Resume recording" if self.state.paused else "Pause recording"
        self._pause_button.set_tooltip_text(label)
        self._pause_button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self._pause_button.set_icon_name("media-playback-start-symbolic" if self.state.paused else "media-playback-pause-symbolic")
        self._tick_video()

    def _stop_video(self):
        if self._recorder is None or self._recorder.stopping:
            return
        self._capture_button.set_sensitive(False)
        self._video_controls.set_sensitive(False)
        self._status.set_label("Keeping the take…")
        self._status.set_visible(True)
        try:
            self._recorder.stop()
        except RuntimeError as error:
            self._finish_video(str(error))
            return
        GLib.timeout_add_seconds(10, self._video_stop_timeout, self._recorder)

    def _video_stop_timeout(self, recorder):
        if recorder is self._recorder:
            self._finish_video("Finalizing the take timed out.")
        return GLib.SOURCE_REMOVE

    def _video_message(self, _bus, message, recorder):
        if recorder is not self._recorder:
            return
        if message.type == Gst.MessageType.EOS:
            self._finish_video()
        elif message.type == Gst.MessageType.ERROR:
            error, _debug = message.parse_error()
            self._finish_video(error.message)
        elif message.type == Gst.MessageType.ELEMENT:
            structure = message.get_structure()
            if structure and structure.get_name() == "level":
                peaks = structure.get_value("peak")
                self._audio_meter.set_value(max(0.0, min(1.0, 10 ** (max(peaks) / 20))))

    def _finish_video(self, error=None):
        if self._video_clock_source:
            GLib.source_remove(self._video_clock_source)
            self._video_clock_source = 0
        recorder = self._recorder
        duration = recorder.elapsed if recorder else 0.0
        device = recorder.device if recorder else self._devices[self.state.source]
        thumbnail = None
        if recorder:
            paintable = self._picture.get_paintable()
            if paintable:
                thumbnail = paintable.get_current_image()
            recorder.close()
        self._recorder = None
        self.remove_css_class("camera-recording")
        self.state.recording = False
        self.state.paused = False
        self._capture_button.remove_css_class("recording")
        self._capture_button.set_sensitive(True)
        self._capture_button.update_property([Gtk.AccessibleProperty.LABEL], ["Start recording"])
        self._capture_button.set_tooltip_text("Start recording")
        self._video_controls.set_visible(False)
        self._video_controls.set_sensitive(True)
        self._audio_meter.set_visible(False)
        self._source_picker.set_sensitive(True)
        self._mode_picker.set_sensitive(True)
        self._settings_button.set_sensitive(True)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(True)
        if error is None:
            try:
                with self._video_temporary.open("rb") as stream:
                    os.fsync(stream.fileno())
                if self._video_temporary.stat().st_size == 0:
                    raise OSError("The encoder produced an empty take")
                self._video_path = publish_capture(self._video_temporary, self._video_path)
            except OSError as failure:
                error = str(failure)
        if error:
            if (self._desktop or self.is_active()) and not self._close_after_video:
                self._start_camera(self.state.source)
            dialog = Adw.AlertDialog(heading="The take could not be finalized", body=f"{error} The unfinished take is kept at {self._video_temporary}.")
            dialog.add_response("close", "Close")
            dialog.present(self)
        else:
            path = self._video_path
            if thumbnail is not None:
                self._surface.thumbnail_cache[path] = thumbnail
            shot = SessionShot(path, *self._turned_size(device), duration=duration)
            self.state.roll.insert(0, shot)
            self._last_capture_path = path
            self._last_capture_record = None
            self._last_shot_button.set_sensitive(True)
            self._refresh_session_tray()
            self._update_storage_label()
            future = self._library_executor.submit(self._index_capture, path)
            future.add_done_callback(lambda item: self._capture_indexed(path, item))
            if not self._close_after_video:
                Toast.show(self._surface.host, "Saved to Pictures › Camera")
                if self._desktop or self.is_active():
                    self._start_camera(self.state.source)
        self._surface.refresh()
        if self._close_after_video:
            self.close()

    def _grab_video_still(self, _button):
        if self._recorder is None:
            return
        self._video_still_button.set_sensitive(False)
        future = self._library_executor.submit(self._recorder.grab_jpeg)
        future.add_done_callback(lambda result: GLib.idle_add(self._video_still_ready, result))

    def _video_still_ready(self, future):
        self._video_still_button.set_sensitive(True)
        if self._closed:
            return GLib.SOURCE_REMOVE
        try:
            data = future.result()
        except (RuntimeError, GLib.Error) as error:
            self._show_pipeline_error(str(error))
            return GLib.SOURCE_REMOVE
        self._save_still_sample(None, data, recording_still=True)
        return GLib.SOURCE_REMOVE

    def _update_format_label(self):
        device = self._devices[self.state.source]
        megapixels = device.still_width * device.still_height / 1_000_000
        self._format_label.set_label(f"WebM · {device.preview_width} × {device.preview_height}" if self.state.mode == "video" else f"JPEG · {megapixels:.1f} MP")

    @staticmethod
    def _source_description(device: CameraDevice) -> str:
        if device.location == 'front':
            return 'Front camera'
        if device.location == 'back':
            return 'Rear camera'
        label = device.label
        if "integrated camera" in label.casefold() or "built-in" in label.casefold():
            return "Built-in Camera"
        return label


    @staticmethod
    def _turned_size(device: CameraDevice) -> tuple[int, int]:
        size = device.preview_width, device.preview_height
        return size[::-1] if initial_stream_rotation(device) in (90, 270) else size

    def _configure_crop(self, crop, width, height, aspect=None):
        horizontal, vertical = crop_edges(width, height, self.state.zoom, aspect)
        for name, value in (("left", horizontal), ("right", horizontal), ("top", vertical), ("bottom", vertical)):
            crop.set_property(name, value)


    def _refresh_session_tray(self):
        if hasattr(self, "_surface"):
            self._surface.update_session()


    def _end_capture_feedback(self):
        self._finder_island.remove_css_class("camera-shot-taken")
        return GLib.SOURCE_REMOVE


    def _update_storage_label(self) -> None:
        if self._fixture:
            self._storage_label.set_label("Pictures › Camera")
            return
        try:
            from .user_directories import photos_directory
            pictures = photos_directory()
            free = shutil.disk_usage(pictures if pictures.exists() else Path.home()).free
            label = f"Saves to Photos · this device · {free / (1024 ** 3):.0f} GB free"
        except OSError:
            label = "Saves to Photos · this device"
        self._storage_label.set_label(label)


    def _open_review(self, _button: Gtk.Button | None = None) -> None:
        # v70 keeps the session in the viewfinder instead of a review page.
        if hasattr(self, "_surface"):
            self._surface.update_session()
            self._surface.strip.set_visible(bool(self.state.roll))

    def _back_to_camera(self, _button: Gtk.Button | None = None) -> None:
        self.state.screen = "capture"
        self._camera_stack.set_visible_child_name("camera")
        self._preview_suspended = False
        if (self._desktop or self.is_active()) and self._pipeline is None:
            self._start_camera(self.state.source)

    def _review_favorite_toggled(self, button: Gtk.ToggleButton) -> None:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        record = self._last_capture_record
        if record is None:
            button.set_active(False)
            return
        try:
            library = self._photo_library()
            library.set_favorite(record.id, button.get_active())
            self._last_capture_record = library.asset(record.id)
            for shot in self.state.roll:
                if shot.path == self._last_capture_path:
                    shot.record = self._last_capture_record
        except (KeyError, OSError):
            button.set_active(False)
            self._show_pipeline_error("Photos could not update the favourite state.")

    def _request_delete_review(self, _button: Gtk.Button) -> None:
        if self._fixture:
            return
        path = self._last_capture_path
        if path is None:
            return
        dialog = Adw.AlertDialog(
            heading="Move this photo to Trash?",
            body="The selected copy remains recoverable in Recently Deleted.",
        )
        dialog.add_response("cancel", "Keep")
        dialog.add_response("trash", "Move to Trash")
        dialog.set_response_appearance("trash", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._delete_review_response, path)
        dialog.present(self)

    def _delete_review_response(
        self, _dialog: Adw.AlertDialog, response: str, path: Path
    ) -> None:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        if response != "trash":
            return
        record = self._last_capture_record
        try:
            if record is not None and record.copies:
                library = self._photo_library()
                current = library.asset(record.id)
                selected = next((copy for copy in current.copies if copy.path == path.resolve()), None)
                if selected is None:
                    raise KeyError("The selected capture is no longer in Photos")
                library.trash_copy(selected.id)
            else:
                Gio.File.new_for_path(str(path)).trash(None)
        except (GLib.Error, KeyError, OSError, ValueError) as error:
            self._show_pipeline_error(f"The photo was not moved to Trash: {error}")
            return
        self.state.roll[:] = [shot for shot in self.state.roll if shot.path != path]
        remaining = self.state.roll[0] if self.state.roll else None
        self._last_capture_path = remaining.path if remaining else None
        self._last_capture_record = remaining.record if remaining else None
        self._refresh_session_tray()
        self._back_to_camera()

    def _photo_library(self) -> PhotoLibrary:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        database = default_database_path()
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        ensure_catalog_backup(database, state / "prairie-core/camera/backups")
        return PhotoLibrary(database)

    def _index_capture(self, path: Path) -> PhotoRecord | None:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        library = self._photo_library()
        source = library.ensure_default_source()
        library.scan_source(source.id)
        resolved = path.resolve()
        return next(
            (record for record in library.assets()
             if record.path == resolved or any(copy.path == resolved for copy in record.copies)),
            None,
        )

    def _capture_indexed(self, path: Path, future: Future[PhotoRecord | None]) -> None:
        try:
            record = future.result()
        except BaseException:
            record = None
        GLib.idle_add(self._apply_indexed_capture, path, record)

    def _apply_indexed_capture(
        self, path: Path, record: PhotoRecord | None
    ) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        for shot in self.state.roll:
            if shot.path == path:
                shot.record = record
        if self._last_capture_path != path:
            return GLib.SOURCE_REMOVE
        self._last_capture_record = record
        self._review_note.set_label(
            "In Photos under Today · deleting removes the only known copy"
            if record is not None
            else "Saved on this device · Photos is still indexing this item"
        )
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _set_if_supported(element: Gst.Element, name: str, value: object) -> None:
        if element.find_property(name) is not None:
            element.set_property(name, value)

    def _disconnect_camera(self, detach_paintable: bool = True) -> Gst.Pipeline | None:
        bus = self._bus
        handler_id = self._bus_handler_id
        self._bus = None
        self._bus_handler_id = 0
        if bus is not None:
            try:
                bus.disconnect_by_func(self._on_bus_message)
            except (TypeError, ValueError):
                if handler_id:
                    bus.disconnect(handler_id)
            bus.remove_signal_watch()
        pipeline = self._pipeline
        if pipeline is not None:
            # Keep the sink alive until the worker confirms NULL. In
            # particular, do not ask a Rust PaintableSink for its property
            # while Python is tearing down the last preview references.
            self._stopping_sink = pipeline.get_by_name("viewfinder-sink")
        self._pipeline = None
        self._source = None
        self._crop = None
        if detach_paintable and hasattr(self, "_picture"):
            self._picture.set_paintable(None)
        return pipeline

    def _teardown_pipeline(self, pipeline: Gst.Pipeline | None, callback, *args) -> None:
        """Set a pipeline to NULL off the GTK thread, then report the result."""
        if pipeline is None:
            GLib.idle_add(self._teardown_finished, None, callback, True, None, args)
            return
        self._teardown_pipelines.append(pipeline)

        def worker():
            reached_null = False
            error = None
            try:
                pipeline.set_state(Gst.State.NULL)
                _result, current, pending = pipeline.get_state(TEARDOWN_TIMEOUT_NS)
                reached_null = current == Gst.State.NULL
                if not reached_null:
                    error = (
                        "pipeline did not reach NULL "
                        f"(current={current}, pending={pending})"
                    )
            except Exception as failure:
                error = str(failure) or repr(failure)
            GLib.idle_add(
                self._teardown_finished,
                pipeline,
                callback,
                reached_null,
                error,
                args,
            )

        try:
            self._teardown_executor.submit(worker)
        except Exception as failure:
            GLib.idle_add(
                self._teardown_finished,
                pipeline,
                callback,
                False,
                str(failure) or repr(failure),
                args,
            )

    def _teardown_finished(self, pipeline, callback, reached_null, error, args) -> bool:
        self._teardown_pipelines[:] = [
            item for item in self._teardown_pipelines if item is not pipeline
        ]
        if callback is not None:
            try:
                callback(pipeline, reached_null, error, *args)
            except Exception:
                print(
                    "Prairie Camera teardown callback failed: "
                    + traceback.format_exc(),
                    flush=True,
                )
        self._maybe_resume_when_idle(reached_null)
        self._maybe_finalize_close()
        return GLib.SOURCE_REMOVE

    def _maybe_resume_when_idle(self, reached_null: bool) -> None:
        if not self._resume_when_idle:
            return
        if not reached_null:
            self._resume_when_idle = False
            return
        if (
            self._closed
            or self._close_pending
            or self._preview_suspended
            or self._pipeline is not None
            or self._stopping_pipeline is not None
            or self._capture_pipeline is not None
            or self._teardown_pipelines
            or self._switch_settle_source
            or self._live_capture_in_flight
            or self._capture_retry_source
            or self._timer_source
        ):
            return
        self._resume_when_idle = False
        self._start_camera(self.state.source)

    def _maybe_finalize_close(self) -> None:
        if not self._close_pending or self._close_finalized:
            return
        if self._pipeline is not None:
            self._stop_camera()
            return
        if self._capture_pipeline is not None:
            self._cancel_background_capture()
            return
        stopping = self._stopping_pipeline
        if stopping is not None:
            if not any(item is stopping for item in self._teardown_pipelines):
                self._teardown_pipeline(stopping, self._on_camera_release_done)
            return
        if self._teardown_pipelines:
            return
        self._finalize_close()

    def _finalize_close(self) -> None:
        self._close_pending = False
        self._close_finalized = True
        self._resume_when_idle = False
        portal = self._camera_portal
        self._camera_portal = None
        if portal is not None:
            future = self._camera_discovery_future
            if future and not future.done():
                future.add_done_callback(lambda _result: portal.close())
            else:
                portal.close()
        # A photo that was taken is still written; Python waits for the thread.
        self._encode_executor.shutdown(wait=False)
        self._teardown_executor.shutdown(wait=False, cancel_futures=True)
        self._library_executor.shutdown(wait=False, cancel_futures=True)
        GLib.idle_add(self._complete_close)

    def _complete_close(self) -> bool:
        self.close()
        return GLib.SOURCE_REMOVE

    def _stop_camera(self, callback=None) -> None:
        if callback is not None:
            self._stop_callbacks.append(callback)
        if self._stopping_pipeline is not None:
            return
        pipeline = self._disconnect_camera()
        if pipeline is None:
            callbacks = self._stop_callbacks
            self._stop_callbacks = []
            for item in callbacks:
                item(True, None)
            return
        self._stopping_pipeline = pipeline
        self._teardown_pipeline(pipeline, self._on_stop_camera_done)

    def _on_stop_camera_done(self, pipeline, reached_null, error) -> None:
        if pipeline is self._stopping_pipeline:
            self._stopping_pipeline = None
            self._stopping_sink = None
            self._viewfinder_sink = None
        callbacks = self._stop_callbacks
        self._stop_callbacks = []
        if not reached_null:
            self._show_pipeline_error(f"The camera pipeline did not stop cleanly: {error}")
            self._capture_button.set_sensitive(True)
            self._switch_button.set_sensitive(len(self._devices) > 1)
        for callback in callbacks:
            try:
                callback(reached_null, error)
            except Exception:
                print(
                    "Prairie Camera stop callback failed: "
                    + traceback.format_exc(),
                    flush=True,
                )

    def _start_camera_after_stop(self, index: int, reached_null: bool, error) -> None:
        if not reached_null:
            self._show_pipeline_error(f"The camera pipeline did not stop cleanly: {error}")
            self._capture_button.set_sensitive(True)
            self._switch_button.set_sensitive(len(self._devices) > 1)
            return
        if not self._closed and not self._preview_suspended:
            self._start_camera(index)

    def _start_camera(self, index: int) -> None:
        if getattr(self, "_fixture", None):
            self._show_fixture_camera(index)
            return
        if self._switch_settle_source:
            return
        if self._pipeline is not None or self._stopping_pipeline is not None:
            self._stop_camera(
                lambda reached, error, requested=index: self._start_camera_after_stop(
                    requested, reached, error
                )
            )
            return
        self._start_camera_pipeline(index)

    def _start_camera_pipeline(self, index: int) -> None:
        self._resume_when_idle = False
        self._preview_exposure_ready = False
        self._live_capture_luma_history = []
        self.state.source = index % len(self._devices)
        for lens_index, button in getattr(self, "_lens_buttons", {}).items():
            button.set_active(lens_index == self.state.source)
        device = self._devices[self.state.source]
        self._camera_label.set_label(device.label)
        self._source_label.set_label(self._source_description(device))
        for index, check in self._source_checks.items():
            check.set_visible(index == self.state.source)
        self._update_format_label()
        self._status.set_label(f"Starting {device.label.casefold()} camera…")
        self._status.set_visible(True)

        pipeline = Gst.Pipeline.new("prairie-camera-preview")
        source = create_camera_source(device, "camera-source")
        source_caps = Gst.ElementFactory.make("capsfilter", "sensor-mode-caps")
        decoder = Gst.ElementFactory.make("jpegdec" if device.stream_format == "image/jpeg" else "identity", "preview-decoder")
        rate = Gst.ElementFactory.make("videorate", "viewfinder-rate")
        crop = Gst.ElementFactory.make("videocrop", "preview-crop")
        scale = Gst.ElementFactory.make("videoscale", "preview-scale")
        preview_caps = Gst.ElementFactory.make("capsfilter", "preview-caps")
        flip = Gst.ElementFactory.make("videoflip", "mount-rotation")
        convert = Gst.ElementFactory.make("videoconvert", "preview-convert")
        queue = Gst.ElementFactory.make("queue", "preview-queue")
        sink = Gst.ElementFactory.make("gtk4paintablesink", "viewfinder-sink")
        if None in (
            pipeline,
            source,
            source_caps,
            decoder,
            rate,
            crop,
            scale,
            preview_caps,
            flip,
            queue,
            convert,
            sink,
        ):
            self._show_pipeline_error("The low-latency camera preview components are missing.")
            return

        source_pad = source.get_static_pad("src")
        if source_pad is not None and source_pad.find_property("stream-role") is not None:
            # GstLibcameraStreamRole::Viewfinder. Preview and still capture are
            # intentionally distinct streams even though they use one sensor
            # at a time on the current Simple pipeline.
            source_pad.set_property("stream-role", 3)
        self._set_if_supported(source, "ae-enable", True)
        self._set_if_supported(source, "awb-enable", True)
        self._set_if_supported(source, "af-mode", 2)
        if device.preview_saturation is not None:
            self._set_if_supported(source, "saturation", device.preview_saturation)
        raw_pixel_format = f"format={device.pixel_format}," if device.pixel_format else ""
        requested_caps = (
            f"{device.stream_format},{raw_pixel_format}"
            f"width={device.preview_width},height={device.preview_height},"
            "framerate=30/1"
        )
        if device.managed_stream:
            requested_caps = (
                f"{device.stream_format},{raw_pixel_format}"
                f"width={device.preview_width},height={device.preview_height}"
            )
        source_caps.set_property("caps", Gst.Caps.from_string(requested_caps))
        rate.set_property("drop-only", True)
        self._set_if_supported(rate, "max-rate", device.viewfinder_framerate)
        # Bilinear is materially cleaner than nearest-neighbour when GTK must
        # fit the portrait preview to a high-density phone panel, while the
        # physical FP6 benchmarks keep it within the interactive budget.
        scale.set_property("method", 1)
        viewfinder_caps = (
            f"video/x-raw,{raw_pixel_format}"
            f"width={device.viewfinder_width},height={device.viewfinder_height},"
            f"framerate={device.viewfinder_framerate}/1"
        )
        if device.managed_stream:
            viewfinder_caps = (
                f"video/x-raw,{raw_pixel_format}"
                f"width={device.viewfinder_width},height={device.viewfinder_height}"
            )
        preview_caps.set_property("caps", Gst.Caps.from_string(viewfinder_caps))
        follow_stream_orientation(
            flip, device, lambda: self.state.mirror,
            lambda rotation: setattr(self, "_stream_rotation", rotation))
        queue.set_property("max-size-buffers", 2)
        queue.set_property("max-size-bytes", 0)
        queue.set_property("max-size-time", 0)
        queue.set_property("leaky", 2)
        sink.set_property("sync", False)

        pipeline.add(source)
        pipeline.add(source_caps)
        pipeline.add(decoder)
        pipeline.add(rate)
        self._configure_crop(crop, device.preview_width, device.preview_height)
        self._crop = crop
        pipeline.add(crop)
        pipeline.add(scale)
        pipeline.add(preview_caps)
        pipeline.add(flip)
        pipeline.add(queue)
        pipeline.add(convert)
        pipeline.add(sink)
        if (
            not source.link(source_caps)
            or not source_caps.link(decoder)
            or not decoder.link(rate)
            or not rate.link(crop)
            or not crop.link(scale)
            or not scale.link(preview_caps)
            or not preview_caps.link(flip)
            or not flip.link(queue)
            or not queue.link(convert)
            or not convert.link(sink)
        ):
            self._teardown_pipeline(pipeline, None)
            self._show_pipeline_error("The camera preview pipeline could not be connected.")
            return

        # A live camera pipeline is not required to emit ASYNC_DONE at the
        # point where its first usable buffer reaches the viewfinder.  Key the
        # visible ready state to that buffer instead; otherwise a healthy
        # sensor can remain covered by "Starting camera…" indefinitely.
        sink_pad = sink.get_static_pad("sink")
        if sink_pad is not None:
            sink_pad.add_probe(
                Gst.PadProbeType.BUFFER,
                self._on_first_frame,
                pipeline,
            )

        self._viewfinder_sink = sink
        self._picture.set_paintable(sink.get_property("paintable"))
        self._pipeline = pipeline
        self._source = source
        self._bus = pipeline.get_bus()
        self._bus.add_signal_watch()
        self._bus_handler_id = self._bus.connect("message", self._on_bus_message)
        result = pipeline.set_state(Gst.State.PLAYING)
        if result is Gst.StateChangeReturn.FAILURE:
            self._show_pipeline_error("The camera could not start.")

    def _show_pipeline_error(self, message: str) -> None:
        self._status.set_label(message)
        self._status.set_visible(True)

    def _on_window_activity_changed(
        self,
        _window: Adw.ApplicationWindow,
        _parameter: GObject.ParamSpec,
    ) -> None:
        if getattr(self, '_request_camera_access', None):
            self._begin_camera_access()
        if self.state.recording:
            if not self._desktop and not self.is_active():
                self._stop_video()
            return
        if self.state.screen == "review" or not self._devices or not hasattr(self, "_picture"):
            return
        if not self._desktop and not self.is_active():
            self._preview_suspended = True
            self._resume_when_idle = False
            if self._switch_settle_source:
                GLib.source_remove(self._switch_settle_source)
                self._switch_settle_source = 0
            self._cancel_live_capture("Live capture cancelled by window suspend.")
            # A switch or still capture may have disconnected the ordinary
            # preview already. Cancel every in-flight acquisition path so its
            # delayed release callback cannot start a new CPU-ISP pipeline
            # after Camera has moved to the background.
            pending_index = self._pending_camera_index
            if pending_index is not None:
                self.state.source = pending_index % len(self._devices)
            self._pending_camera_index = None
            # An already-running teardown keeps its identity and callback;
            # its completion path sees _preview_suspended and cannot restart.
            self._cancel_background_capture()
            self._stop_camera()
            self._picture.set_paintable(None)
            self._status.set_label("Camera paused")
            self._status.set_visible(True)
            self._capture_button.set_sensitive(True)
            self._switch_button.set_sensitive(len(self._devices) > 1)
            return

        if not self._preview_suspended:
            return
        self._preview_suspended = False
        if self._pipeline is None and self._devices and not self._closed:
            self._resume_when_idle = True
        if (
            self._devices
            and not self._closed
            and self._pipeline is None
            and self._capture_pipeline is None
            and self._stopping_pipeline is None
            and not self._teardown_pipelines
            and not self._switch_settle_source
            and not self._live_capture_in_flight
            and not self._capture_retry_source
            and not self._timer_source
        ):
            self._resume_when_idle = False
            self._start_camera(self.state.source)

    def _cancel_capture_retry(self) -> None:
        if self._capture_retry_source:
            GLib.source_remove(self._capture_retry_source)
            self._capture_retry_source = 0

    def _cancel_background_capture(self) -> None:
        self._cancel_capture_retry()
        self._source_picker.set_sensitive(True)
        self._settings_button.set_sensitive(True)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(True)
        pipeline = self._capture_pipeline
        bus = self._capture_bus
        handler_id = self._capture_bus_handler_id
        self._capture_bus = None
        self._capture_bus_handler_id = 0
        if bus is not None:
            if handler_id:
                bus.disconnect(handler_id)
            bus.remove_signal_watch()
        self._capture_pipeline = None
        self._capture_device = None
        self._capture_focus_position = None
        self._capture_sample_received = False
        self._capture_pathway = None
        if pipeline is not None and not any(
            item is pipeline for item in self._teardown_pipelines
        ):
            self._teardown_pipeline(pipeline, self._on_background_capture_done)

    def _on_background_capture_done(self, pipeline, reached_null, error) -> None:
        if not reached_null and not self._closed:
            self._show_pipeline_error(f"The capture pipeline did not stop cleanly: {error}")

    def _on_first_frame(
        self,
        _pad: Gst.Pad,
        _info: Gst.PadProbeInfo,
        pipeline: Gst.Pipeline,
    ) -> Gst.PadProbeReturn:
        GLib.idle_add(self._mark_camera_ready, pipeline)
        return Gst.PadProbeReturn.REMOVE

    def _mark_camera_ready(self, pipeline: Gst.Pipeline) -> bool:
        # Ignore a queued callback from a camera that was switched away before
        # GTK's main loop handled its first frame.
        if pipeline is self._pipeline:
            self._status.set_visible(False)
        return GLib.SOURCE_REMOVE

    def _on_bus_message(self, _bus: Gst.Bus, message: Gst.Message) -> None:
        if message.type is Gst.MessageType.ERROR:
            error, _debug = message.parse_error()
            self._show_pipeline_error(error.message)

    def _on_switch_camera(self, _button: Gtk.Button | None = None) -> None:
        if not self._devices:
            return
        self._switch_to_camera((self.state.source + 1) % len(self._devices))

    def _switch_to_camera(self, next_index: int) -> None:
        if getattr(self, "_fixture", None):
            self._fixture.select_camera(next_index)
            self._show_fixture_camera(next_index)
            return
        if self._live_capture_in_flight or self._live_capture_probe_id:
            self._cancel_live_capture("Live capture cancelled by camera switch.")
        if self.state.recording or self._capture_pipeline is not None or self._timer_source:
            return
        if self._stopping_pipeline is not None or self._switch_settle_source:
            return
        if next_index == self.state.source:
            return
        next_device = self._devices[next_index]
        self.state.select_source(self.state.source)
        if hasattr(self, "_zoom_scale"):
            self._zoom_scale.set_value(1.0)
        self._pending_camera_index = next_index
        self._camera_label.set_label(next_device.label)
        self._status.set_label(f"Starting {next_device.label.casefold()} camera…")
        self._status.set_visible(True)
        self._switch_button.set_sensitive(False)
        self._picture.set_paintable(None)

        self._stopping_pipeline = self._disconnect_camera()
        self._switch_wait_count = 0
        if self._stopping_pipeline is None:
            self._finish_camera_switch()
            return
        self._wait_for_camera_release()

    def _wait_for_camera_release(self) -> bool:
        """Start the worker-side NULL wait; never poll on the GTK thread."""
        pipeline = self._stopping_pipeline
        if pipeline is None:
            return GLib.SOURCE_REMOVE
        if any(item is pipeline for item in self._teardown_pipelines):
            return GLib.SOURCE_REMOVE
        self._teardown_pipeline(pipeline, self._on_camera_release_done)
        return GLib.SOURCE_REMOVE

    def _on_camera_release_done(self, pipeline, reached_null, error) -> None:
        if pipeline is not self._stopping_pipeline:
            return
        self._stopping_pipeline = None
        self._stopping_sink = None
        self._viewfinder_sink = None
        if self._closed:
            return
        if not reached_null:
            self._pending_camera_index = None
            self._show_pipeline_error(f"The camera pipeline did not stop cleanly: {error}")
            self._capture_button.set_sensitive(True)
            self._switch_button.set_sensitive(len(self._devices) > 1)
            return
        # A short settle is allowed only after the worker confirmed NULL.
        self._switch_settle_source = GLib.timeout_add(
            50, self._finish_camera_switch_after_settle
        )

    def _finish_camera_switch_after_settle(self) -> bool:
        self._switch_settle_source = 0
        self._finish_camera_switch()
        return GLib.SOURCE_REMOVE

    def _finish_camera_switch(self) -> None:
        index = self._pending_camera_index
        self._pending_camera_index = None
        if index is not None:
            self.state.source = index % len(self._devices)
            if not self._preview_suspended and (self._desktop or self.is_active()):
                self._start_camera(self.state.source)
        self._switch_button.set_sensitive(len(self._devices) > 1)

    def _cancel_live_capture_probe(self) -> None:
        pad = self._live_capture_pad
        probe_id = self._live_capture_probe_id
        self._live_capture_pad = None
        self._live_capture_probe_id = 0
        if pad is not None and probe_id:
            try:
                pad.remove_probe(probe_id)
            except Exception as error:
                print(f"Prairie Camera live-probe removal: {error}", flush=True)

    def _cancel_live_capture(self, reason: str | None = None) -> None:
        self._live_capture_fallback = None
        self._live_capture_fallback_generation = 0
        self._live_capture_frame_count = 0
        taken = self._live_capture_submitted
        self._live_capture_submitted = False
        active = (
            self._live_capture_in_flight
            or self._live_capture_probe_id != 0
            or self._live_capture_timeout_source != 0
        )
        if not active:
            return
        capture_gen = self._live_capture_generation
        snapshot = self._live_capture_snapshot
        self._cancel_live_capture_probe()
        if self._live_capture_timeout_source:
            GLib.source_remove(self._live_capture_timeout_source)
            self._live_capture_timeout_source = 0
        self._live_capture_in_flight = False
        self._live_capture_future = None
        self._live_capture_snapshot = None
        if taken:
            # The person saw the flash: that photo is written whatever comes
            # next, and _on_live_capture_saved() adds it as an older one.
            if not self._closed:
                self._resume_preview_after_capture()
        elif reason and snapshot is not None and not self._closed:
            self._on_live_capture_saved(
                capture_gen,
                None,
                snapshot["post_rot_dims"],
                snapshot["device"],
                reason,
                {"encode_ms": None, "disk_write_ms": None, "cancelled": True},
            )
        # What a worker still sends no longer belongs to the running capture.
        self._live_capture_generation += 1

    def _on_live_capture_timeout(self, capture_gen: int) -> bool:
        if capture_gen != self._live_capture_generation:
            return GLib.SOURCE_REMOVE
        self._live_capture_timeout_source = 0
        if self._live_capture_submitted or self._live_capture_future is not None:
            self._cancel_live_capture_probe()
            self._live_capture_fallback = None
            self._live_capture_fallback_generation = 0
            return GLib.SOURCE_REMOVE
        fallback = self._live_capture_fallback
        snapshot = self._live_capture_snapshot
        pad = self._live_capture_pad
        if (fallback is not None
                and self._live_capture_fallback_generation == capture_gen
                and snapshot is not None and pad is not None
                and self._live_capture_in_flight and not self._closed):
            raw_bytes, src_w, src_h, fmt = fallback
            self._preview_exposure_ready = False
            print(
                f"Prairie Camera live capture timed out; saving fallback frame: "
                f"gen={capture_gen} {src_w}x{src_h} {fmt}",
                flush=True,
            )
            self._on_live_frame_grabbed(
                capture_gen, raw_bytes, src_w, src_h, fmt, snapshot,
                pad, False, True,
            )
        else:
            self._cancel_live_capture("The live capture timed out.")
        return GLib.SOURCE_REMOVE

    def _live_capture_format_supported(self) -> bool:
        if self._pipeline is None:
            return False
        decoder = self._pipeline.get_by_name("preview-decoder")
        pad = decoder.get_static_pad("src") if decoder is not None else None
        caps = pad.get_current_caps() if pad is not None else None
        if caps is None or not caps.get_size():
            return False
        fmt = caps.get_structure(0).get_string("format")
        return fmt in LIVE_PACKED_FORMATS

    def _start_live_capture(self, device: CameraDevice) -> None:
        """Grab one preview frame without changing the running camera pipeline."""
        self._live_capture_generation += 1
        capture_gen = self._live_capture_generation
        self._live_capture_fallback = None
        self._live_capture_fallback_generation = 0
        self._live_capture_frame_count = 0
        self._live_capture_submitted = False
        aspect = self._surface.capture_aspect(device)
        zoom = self.state.zoom
        rotation = self._stream_rotation
        mirror = device.location == "front" and self.state.mirror
        crop_h, crop_v = crop_edges(
            device.still_width, device.still_height, zoom, aspect
        )
        out_w, out_h = output_dimensions(
            device.still_width, device.still_height, aspect
        )
        post_rot_dims = (out_h, out_w) if rotation in (90, 270) else (out_w, out_h)
        snapshot = MappingProxyType({
            "capture_gen": capture_gen,
            "device": device,
            "aspect": aspect,
            "zoom": zoom,
            "rotation": rotation,
            "mirror": mirror,
            "crop_h": crop_h,
            "crop_v": crop_v,
            "out_w": out_w,
            "out_h": out_h,
            "post_rot_dims": post_rot_dims,
        })
        if not self._preview_exposure_ready:
            self._live_capture_luma_history = []
            self._status.set_label("Adjusting exposure…")
            self._status.set_visible(True)
        self._live_capture_snapshot = snapshot
        self._live_capture_in_flight = True
        self._capture_pathway = "live"
        self._capture_device = device
        self._capture_dimensions = post_rot_dims
        self._source_picker.set_sensitive(False)
        self._settings_button.set_sensitive(False)
        self._capture_button.set_sensitive(False)
        self._switch_button.set_sensitive(False)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(False)
        try:
            decoder = self._pipeline.get_by_name("preview-decoder")
            pad = decoder.get_static_pad("src") if decoder is not None else None
            if pad is None:
                raise RuntimeError("The preview decoder has no source pad.")
            # The pipeline is already playing; publish pad identity before the
            # probe can fire on its streaming thread.
            self._live_capture_pad = pad
            probe_id = pad.add_probe(
                Gst.PadProbeType.BUFFER,
                self._on_live_capture_probe,
                (capture_gen, snapshot),
            )
            if not probe_id:
                self._live_capture_pad = None
                raise RuntimeError("The live-frame pad probe could not be attached.")
            self._live_capture_probe_id = probe_id
            self._live_capture_timeout_source = GLib.timeout_add_seconds(
                LIVE_CAPTURE_TIMEOUT_SECONDS,
                self._on_live_capture_timeout,
                capture_gen,
            )
        except Exception as error:
            self._on_live_capture_saved(
                capture_gen,
                None,
                post_rot_dims,
                device,
                str(error),
                {"encode_ms": None, "disk_write_ms": None},
            )
            self._live_capture_generation += 1

    def _live_frame_layout(self, pad: Gst.Pad, buffer: Gst.Buffer):
        """Return packed frame geometry, honoring GstVideo stride/offset."""
        caps = pad.get_current_caps()
        structure = caps.get_structure(0) if caps is not None and caps.get_size() else None
        if structure is None:
            raise RuntimeError("The live preview pad has no negotiated caps.")
        src_w = int(structure.get_value("width"))
        src_h = int(structure.get_value("height"))
        fmt = structure.get_string("format") or "BGRx"
        stride = src_w * 4
        offset = 0
        meta = GstVideo.buffer_get_video_meta(buffer)
        if meta is not None:
            src_w = int(meta.width)
            src_h = int(meta.height)
            stride = int(meta.stride[0])
            offset = int(meta.offset[0])
        if src_w <= 0 or src_h <= 0:
            raise RuntimeError("The live preview returned invalid dimensions.")
        if fmt not in LIVE_PACKED_FORMATS:
            raise RuntimeError(f"Unsupported live preview format: {fmt}")
        row_bytes = src_w * 4
        if stride == 0 or abs(stride) < row_bytes:
            raise RuntimeError("The live preview returned an invalid stride.")
        return src_w, src_h, fmt, stride, offset

    def _copy_live_frame_data(self, data, layout):
        """Copy one mapped frame into tightly packed bytes."""
        src_w, src_h, fmt, stride, offset = layout
        row_bytes = src_w * 4
        if stride == row_bytes and offset == 0 and len(data) >= row_bytes * src_h:
            return bytes(data[:row_bytes * src_h]), src_w, src_h, fmt
        rows = []
        for row in range(src_h):
            start = offset + row * stride
            end = start + row_bytes
            if start < 0 or end > len(data):
                raise RuntimeError("The live preview stride lies outside the buffer.")
            rows.append(bytes(data[start:end]))
        return b"".join(rows), src_w, src_h, fmt

    def _copy_live_frame_buffer(self, pad: Gst.Pad, buffer: Gst.Buffer):
        """Copy a packed four-byte raw frame, honoring GstVideo stride/offset."""
        layout = self._live_frame_layout(pad, buffer)
        src_w, src_h, _fmt, stride, offset = layout
        row_bytes = src_w * 4
        if stride == row_bytes and offset == 0 and buffer.get_size() >= row_bytes * src_h:
            return buffer.extract_dup(0, row_bytes * src_h), src_w, src_h, layout[2]
        mapped = buffer.map(Gst.MapFlags.READ)
        if isinstance(mapped, tuple):
            map_ok, map_info = mapped
            if not map_ok:
                raise RuntimeError("The live preview buffer could not be mapped.")
        else:
            map_info = mapped
            if not map_info:
                raise RuntimeError("The live preview buffer could not be mapped.")
        try:
            return self._copy_live_frame_data(map_info.data, layout)
        finally:
            buffer.unmap(map_info)

    def _live_frame_exposure_converged(
        self,
        raw_bytes: bytes,
        fmt: str,
        src_w: int | None = None,
        src_h: int | None = None,
        stride: int | None = None,
        offset: int = 0,
        capture_gen: int | None = None,
    ) -> bool:
        """Require a non-dark, stable first frame before the first live save."""
        if (capture_gen is not None
                and capture_gen != self._live_capture_generation):
            return False
        if self._preview_exposure_ready:
            return True
        channel_offset = 1 if fmt in ("ARGB", "ABGR", "xRGB", "xBGR") else 0
        if src_w is None:
            src_w = len(raw_bytes) // 4
            src_h = 1
            stride = src_w * 4
        elif src_h is None or stride is None:
            raise RuntimeError("The live preview dimensions are incomplete.")
        row_bytes = src_w * 4
        if src_w <= 0 or src_h <= 0:
            raise RuntimeError("The live preview returned invalid dimensions.")
        if stride == 0 or abs(stride) < row_bytes:
            raise RuntimeError("The live preview returned an invalid stride.")
        total = 0
        count = 0
        for row in range(src_h):
            row_start = offset + row * stride
            row_end = row_start + row_bytes
            if row_start < 0 or row_end > len(raw_bytes):
                raise RuntimeError("The live preview stride lies outside the buffer.")
            for position in range(
                row_start + channel_offset,
                row_end - 2 - channel_offset,
                4 * 32,
            ):
                total += (raw_bytes[position] + raw_bytes[position + 1]
                          + raw_bytes[position + 2])
                count += 1
        if count == 0:
            return False
        if (capture_gen is not None
                and capture_gen != self._live_capture_generation):
            return False
        history = self._live_capture_luma_history
        history.append(total / (count * 3))
        if len(history) > LIVE_EXPOSURE_HISTORY_FRAMES:
            del history[0]
        if (len(history) < LIVE_EXPOSURE_HISTORY_FRAMES
                or min(history) < LIVE_EXPOSURE_MIN_LUMA):
            return False
        mean = sum(history) / len(history)
        tolerance = max(2.0, mean * LIVE_EXPOSURE_STABLE_RATIO)
        if max(history) - min(history) > tolerance:
            return False
        if capture_gen is None:
            self._preview_exposure_ready = True
        return True

    def _on_live_capture_probe(self, pad: Gst.Pad, info: Gst.PadProbeInfo, probe_data):
        capture_gen, snapshot = probe_data
        if (
            capture_gen != self._live_capture_generation
            or not self._live_capture_in_flight
            or self._live_capture_pad is not pad
        ):
            return Gst.PadProbeReturn.REMOVE
        try:
            buffer = info.get_buffer()
            if buffer is None:
                raise RuntimeError("The live preview probe received no buffer.")
            layout = self._live_frame_layout(pad, buffer)
            src_w, src_h, fmt, stride, offset = layout
            mapped = buffer.map(Gst.MapFlags.READ)
            if isinstance(mapped, tuple):
                map_ok, map_info = mapped
                if not map_ok:
                    raise RuntimeError("The live preview buffer could not be mapped.")
            else:
                map_info = mapped
                if not map_info:
                    raise RuntimeError("The live preview buffer could not be mapped.")
            try:
                data = map_info.data
                converged = self._live_frame_exposure_converged(
                    data, fmt, src_w, src_h, stride, offset, capture_gen
                ) or self._live_capture_frame_count + 1 >= STILL_SETTLE_FRAMES
                # The last one: a dark or moving scene never looks settled, and
                # the still pipeline waits for no more frames than this either.
                if not converged:
                    if (capture_gen != self._live_capture_generation
                            or self._live_capture_pad is not pad):
                        return Gst.PadProbeReturn.REMOVE
                    self._live_capture_frame_count += 1
                    # Keep one fallback slot without copying every rejected frame.
                    if (self._live_capture_frame_count == 1
                            or self._live_capture_frame_count % LIVE_CAPTURE_FALLBACK_INTERVAL == 0):
                        candidate = self._copy_live_frame_data(data, layout)
                        self._live_capture_fallback = candidate
                        self._live_capture_fallback_generation = capture_gen
                    return Gst.PadProbeReturn.OK
                raw_bytes, src_w, src_h, fmt = self._copy_live_frame_data(
                    data, layout
                )
                error = None
            finally:
                buffer.unmap(map_info)
        except Exception as failure:
            raw_bytes = None
            src_w = src_h = 0
            fmt = "unknown"
            error = str(failure)
        if (capture_gen != self._live_capture_generation
                or self._live_capture_pad is not pad):
            return Gst.PadProbeReturn.REMOVE
        if error is not None:
            GLib.idle_add(
                self._on_live_capture_probe_error,
                capture_gen,
                pad,
                snapshot,
                error,
            )
        else:
            GLib.idle_add(
                self._on_live_frame_grabbed,
                capture_gen,
                raw_bytes,
                src_w,
                src_h,
                fmt,
                snapshot,
                pad,
                True,
                False,
            )
        return Gst.PadProbeReturn.REMOVE

    def _on_live_capture_probe_error(
        self,
        capture_gen: int,
        pad: Gst.Pad,
        snapshot,
        error: str,
    ) -> bool:
        if (
            self._closed
            or capture_gen != self._live_capture_generation
            or not self._live_capture_in_flight
            or self._live_capture_submitted
            or self._live_capture_pad is not pad
        ):
            return GLib.SOURCE_REMOVE
        self._live_capture_pad = None
        self._live_capture_probe_id = 0
        self._on_live_capture_saved(
            capture_gen,
            None,
            snapshot["post_rot_dims"],
            snapshot["device"],
            error,
            {"encode_ms": None, "disk_write_ms": None},
        )
        return GLib.SOURCE_REMOVE

    def _on_live_frame_grabbed(
        self,
        capture_gen: int,
        raw_bytes: bytes,
        src_w: int,
        src_h: int,
        fmt: str,
        snapshot,
        pad: Gst.Pad | None = None,
        mark_exposure_ready: bool = True,
        remove_probe: bool = False,
    ) -> bool:
        if (
            self._closed
            or capture_gen != self._live_capture_generation
            or not self._live_capture_in_flight
            or self._live_capture_submitted
            or (pad is not None and self._live_capture_pad is not pad)
        ):
            return GLib.SOURCE_REMOVE
        self._live_capture_submitted = True
        self._live_capture_fallback = None
        self._live_capture_fallback_generation = 0
        self._live_capture_frame_count = 0
        if mark_exposure_ready:
            self._preview_exposure_ready = True
        if remove_probe:
            self._cancel_live_capture_probe()
        else:
            self._live_capture_pad = None
            self._live_capture_probe_id = 0
        self._surface.flash_capture()
        print(
            f"Prairie Camera live frame grabbed: gen={capture_gen} "
            f"{src_w}x{src_h} {fmt} bytes={len(raw_bytes)}",
            flush=True,
        )
        try:
            self._live_capture_future = self._encode_executor.submit(
                self._encode_and_save_live_frame,
                capture_gen,
                raw_bytes,
                src_w,
                src_h,
                fmt,
                snapshot,
            )
        except Exception as error:
            self._on_live_capture_saved(
                capture_gen,
                None,
                snapshot["post_rot_dims"],
                snapshot["device"],
                str(error),
                {"encode_ms": None, "disk_write_ms": None},
            )
            self._live_capture_generation += 1
        return GLib.SOURCE_REMOVE

    def _encode_and_save_live_frame(
        self,
        capture_gen: int,
        raw_bytes: bytes,
        src_w: int,
        src_h: int,
        fmt: str,
        snapshot,
    ) -> None:
        """Encode and publish one frame off the GTK main thread."""
        path = None
        temporary = None
        error_text = None
        timings = {
            "encode_ms": None,
            "disk_write_ms": None,
            "live_capture": True,
            "capture_gen": capture_gen,
            "source_width": src_w,
            "source_height": src_h,
            "source_format": fmt,
        }
        enc_pipeline = None
        try:
            appsrc = Gst.ElementFactory.make("appsrc", "live-appsrc")
            crop = Gst.ElementFactory.make("videocrop", "live-crop")
            scale = Gst.ElementFactory.make("videoscale", "live-scale")
            output_caps = Gst.ElementFactory.make("capsfilter", "live-output-caps")
            flip = Gst.ElementFactory.make("videoflip", "live-flip")
            convert = Gst.ElementFactory.make("videoconvert", "live-convert")
            encoder = Gst.ElementFactory.make("jpegenc", "still-jpeg")
            appsink = Gst.ElementFactory.make("appsink", "live-appsink")
            enc_pipeline = Gst.Pipeline.new("prairie-camera-live-encode")
            if None in (appsrc, crop, scale, output_caps, flip, convert, encoder, appsink, enc_pipeline):
                raise RuntimeError("The in-memory JPEG encoder components are missing.")
            appsrc.set_property(
                "caps",
                Gst.Caps.from_string(
                    f"video/x-raw,format={fmt},width={src_w},height={src_h}"
                ),
            )
            appsrc.set_property("format", Gst.Format.TIME)
            appsrc.set_property("is-live", False)
            appsrc.set_property("block", True)
            for name, value in (
                ("left", snapshot["crop_h"]),
                ("right", snapshot["crop_h"]),
                ("top", snapshot["crop_v"]),
                ("bottom", snapshot["crop_v"]),
            ):
                crop.set_property(name, value)
            scale.set_property("method", 1)
            output_caps.set_property(
                "caps",
                Gst.Caps.from_string(
                    f"video/x-raw,format={fmt},"
                    f"width={snapshot['out_w']},height={snapshot['out_h']}"
                ),
            )
            flip.set_property(
                "video-direction",
                video_direction_for_transform(
                    snapshot["rotation"], mirror_horizontal=snapshot["mirror"]
                ),
            )
            encoder.set_property("quality", 95)
            appsink.set_property("sync", False)
            appsink.set_property("max-buffers", 1)
            appsink.set_property("drop", True)
            for element in (appsrc, crop, scale, output_caps, flip, convert, encoder, appsink):
                enc_pipeline.add(element)
            if not all((
                appsrc.link(crop),
                crop.link(scale),
                scale.link(output_caps),
                output_caps.link(flip),
                flip.link(convert),
                convert.link(encoder),
                encoder.link(appsink),
            )):
                raise RuntimeError("The in-memory JPEG encoder could not be connected.")
            result = enc_pipeline.set_state(Gst.State.PLAYING)
            if result is Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("The in-memory JPEG encoder could not start.")
            buffer = Gst.Buffer.new_wrapped(raw_bytes)
            buffer.pts = 0
            buffer.dts = 0
            buffer.duration = Gst.SECOND // 30
            encode_start = time.monotonic()
            pushed = appsrc.emit("push-buffer", buffer)
            if pushed != Gst.FlowReturn.OK:
                raise RuntimeError(f"appsrc push-buffer returned {pushed}.")
            sample = appsink.emit("try-pull-sample", 5 * Gst.SECOND)
            appsrc.emit("end-of-stream")
            if sample is None:
                raise TimeoutError("The in-memory JPEG encoder timed out.")
            encoded = sample.get_buffer()
            if encoded is None:
                raise RuntimeError("The in-memory JPEG encoder returned no buffer.")
            data = encoded.extract_dup(0, encoded.get_size())
            timings["encode_ms"] = (time.monotonic() - encode_start) * 1000.0
            if not data:
                raise RuntimeError("The in-memory JPEG encoder produced an empty file.")
            disk_start = time.monotonic()
            path = new_photo_path()
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".luma-camera-", suffix=".partial", dir=path.parent
            )
            temporary = Path(temporary_name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            path = publish_capture(temporary, path)
            temporary = None
            timings["published"] = True
            if capture_gen != self._live_capture_generation or self._closed:
                timings["cancelled_after_publish"] = True
            timings["disk_write_ms"] = (time.monotonic() - disk_start) * 1000.0
            timings["bytes"] = len(data)
            timings["width"], timings["height"] = snapshot["post_rot_dims"]
        except Exception as failure:
            error_text = str(failure) or repr(failure)
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
                temporary = None
        finally:
            if enc_pipeline is not None:
                try:
                    enc_pipeline.set_state(Gst.State.NULL)
                    enc_pipeline.get_state(Gst.SECOND)
                except Exception as cleanup_error:
                    timings["cleanup_error"] = str(cleanup_error)
        GLib.idle_add(
            self._on_live_capture_saved,
            capture_gen,
            path,
            snapshot["post_rot_dims"],
            snapshot["device"],
            error_text,
            timings,
        )

    def _record_live_capture(
        self, path: Path, post_rot_dims, timings: dict, update_last: bool = True
    ) -> str:
        width, height = post_rot_dims
        if not any(shot.path == path for shot in self.state.roll):
            self.state.roll.insert(0, SessionShot(path, width, height))
            if update_last:
                self._last_capture_path = path
                self._last_capture_record = None
                self._last_shot_button.set_sensitive(True)
            self._refresh_session_tray()
            self._update_storage_label()
            try:
                future = self._library_executor.submit(self._index_capture, path)
                future.add_done_callback(lambda item: self._capture_indexed(path, item))
            except RuntimeError:
                pass
        message = f"Saved {path.name}"
        print(
            f"Prairie Camera capture result: {message}; pathway=live; "
            f"encode_ms={timings.get('encode_ms')}; "
            f"disk_write_ms={timings.get('disk_write_ms')}; "
            f"bytes={timings.get('bytes')}",
            flush=True,
        )
        return message

    def _on_live_capture_saved(
        self,
        capture_gen: int,
        path: Path | None,
        post_rot_dims: tuple[int, int],
        device: CameraDevice,
        error: str | None,
        timings: dict,
    ) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        if capture_gen != self._live_capture_generation:
            # Publication may have completed just before a switch/timeout.
            # Preserve and index that JPEG, but do not touch the newer capture.
            if path is not None and not error:
                self._record_live_capture(
                    path, post_rot_dims, timings, update_last=False
                )
            elif error:
                self._show_pipeline_error(f"The photo was not saved: {error}")
            return GLib.SOURCE_REMOVE
        self._live_capture_fallback = None
        self._live_capture_fallback_generation = 0
        self._live_capture_frame_count = 0
        self._cancel_live_capture_probe()
        if self._live_capture_timeout_source:
            GLib.source_remove(self._live_capture_timeout_source)
            self._live_capture_timeout_source = 0
        self._live_capture_in_flight = False
        self._live_capture_submitted = False
        self._live_capture_future = None
        self._live_capture_snapshot = None
        self._capture_pathway = None
        if error or path is None:
            message = error or "The live capture produced no image."
            print(f"Prairie Camera capture result: {message}; pathway=live", flush=True)
            self._show_pipeline_error(message)
            self._resume_preview_after_capture()
            return GLib.SOURCE_REMOVE
        message = self._record_live_capture(path, post_rot_dims, timings)
        self._status.set_label(message)
        self._status.set_visible(True)
        self._finder_island.add_css_class("camera-shot-taken")
        GLib.timeout_add(60, self._end_capture_feedback)
        self._resume_preview_after_capture()
        return GLib.SOURCE_REMOVE

    def _on_capture(self, _button: Gtk.Button | None = None) -> None:
        if getattr(self, "_fixture", None):
            self._surface.capture_fixture()
            return
        if self._live_capture_in_flight or self._live_capture_probe_id:
            return
        if self._timer_source:
            return
        if self.state.mode == "video":
            if self.state.recording:
                self._stop_video()
            else:
                self._start_video()
            return
        if self.state.screen != "capture" or self._pipeline is None or self._capture_pipeline is not None or self._stopping_pipeline is not None:
            return
        if self.state.timer and self._timer_source == 0:
            self._capture_button.set_sensitive(False)
            self._timer_remaining = self.state.timer
            self._surface.countdown.set_label(str(self._timer_remaining))
            self._surface.countdown.set_visible(True)
            self._timer_source = GLib.timeout_add(1000, self._timer_tick)
            return
        if (
            self._pipeline is None
            or self._capture_pipeline is not None
            or self._stopping_pipeline is not None
        ):
            return

        device = self._devices[self.state.source]
        if (
            device.still_width == device.preview_width
            and device.still_height == device.preview_height
            and self._live_capture_format_supported()
        ):
            self._start_live_capture(device)
            return
        self._capture_pathway = "still"
        self._source_picker.set_sensitive(False)
        self._settings_button.set_sensitive(False)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(False)
        self._capture_device = self._devices[self.state.source]
        self._capture_focus_position = self._capture_device.focus_position
        if (
            self._capture_focus_position is not None
            and self._source is not None
            and self._source.find_property("lens-position") is not None
        ):
            try:
                preview_position = self._source.get_property("lens-position")
            except (TypeError, ValueError):
                preview_position = None
            self._capture_focus_position = still_focus_position(
                preview_position,
                self._capture_focus_position,
            )
        print(
            "Prairie Camera still focus handoff: "
            f"{self._capture_focus_position}",
            flush=True,
        )
        self._cancel_capture_retry()
        self._capture_retry_count = 0
        self._capture_button.set_sensitive(False)
        self._switch_button.set_sensitive(False)
        paintable = self._picture.get_paintable()
        if paintable is not None:
            self._picture.set_paintable(paintable.get_current_image())

        # Keep the high-resolution path's frozen picture intact; only the
        # live path avoids this teardown altogether.
        self._stopping_pipeline = self._disconnect_camera(detach_paintable=False)
        self._switch_wait_count = 0
        if self._stopping_pipeline is None:
            self._start_still_capture()
            return
        self._wait_for_preview_release_for_capture()

    def _timer_tick(self) -> bool:
        self._timer_remaining -= 1
        if self._timer_remaining > 0:
            self._surface.countdown.set_label(str(self._timer_remaining))
            return GLib.SOURCE_CONTINUE
        self._timer_source = 0
        self._capture_button.set_sensitive(True)
        self._surface.countdown.set_visible(False)
        # Bypass the timer branch for this committed countdown only.
        saved = self.state.timer
        self.state.timer = 0
        try:
            self._on_capture()
        finally:
            self.state.timer = saved
        return GLib.SOURCE_REMOVE

    def _wait_for_preview_release_for_capture(self) -> bool:
        pipeline = self._stopping_pipeline
        if pipeline is None:
            return GLib.SOURCE_REMOVE
        if any(item is pipeline for item in self._teardown_pipelines):
            return GLib.SOURCE_REMOVE
        self._teardown_pipeline(pipeline, self._on_preview_release_for_capture_done)
        return GLib.SOURCE_REMOVE

    def _on_preview_release_for_capture_done(self, pipeline, reached_null, error) -> None:
        if pipeline is not self._stopping_pipeline:
            return
        self._stopping_pipeline = None
        self._stopping_sink = None
        self._viewfinder_sink = None
        if not reached_null:
            self._capture_teardown_failed(error)
            return
        # Preserve the existing high-resolution path's settle delay, but only
        # after the worker has confirmed that the old pipeline reached NULL.
        GLib.timeout_add(300, self._settle_and_start_still)

    def _capture_teardown_failed(self, error) -> None:
        message = f"The camera pipeline did not stop cleanly: {error}"
        print(f"Prairie Camera capture result: {message}", flush=True)
        self._resume_preview_after_capture()
        self._show_pipeline_error(message)

    def _settle_and_start_still(self) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        if self._preview_suspended:
            self._resume_preview_after_capture()
            return GLib.SOURCE_REMOVE
        self._start_still_capture()
        return GLib.SOURCE_REMOVE

    def _start_still_capture(self) -> None:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        self._resume_when_idle = False
        device = self._capture_device
        if device is None:
            self._finish_capture("The camera selection was lost.")
            return

        pipeline = Gst.Pipeline.new("prairie-camera-still")
        source = create_camera_source(device, "still-camera-source")
        caps = Gst.ElementFactory.make("capsfilter", "still-caps")
        crop = Gst.ElementFactory.make("videocrop", "still-crop")
        scale = Gst.ElementFactory.make("videoscale", "still-scale")
        output_caps = Gst.ElementFactory.make("capsfilter", "still-output-caps")
        decoder = Gst.ElementFactory.make("jpegdec" if device.stream_format == "image/jpeg" else "identity", "still-decoder")
        counter = Gst.ElementFactory.make("identity", "still-settle-counter")
        valve = Gst.ElementFactory.make("valve", "still-valve")
        flip = Gst.ElementFactory.make("videoflip", "still-mount-rotation")
        convert = Gst.ElementFactory.make("videoconvert", "still-convert")
        encoder = Gst.ElementFactory.make("jpegenc", "still-jpeg")
        sink = Gst.ElementFactory.make("appsink", "still-sink")
        if None in (pipeline, source, caps, decoder, crop, scale, output_caps, counter, valve, flip, convert, encoder, sink):
            self._finish_capture("The high-resolution capture components are missing.")
            return

        source_pad = source.get_static_pad("src")
        if source_pad is not None and source_pad.find_property("stream-role") is not None:
            source_pad.set_property("stream-role", 1)
        self._set_if_supported(source, "ae-enable", True)
        self._set_if_supported(source, "awb-enable", True)
        if self._capture_focus_position is not None:
            self._set_if_supported(source, "af-mode", 0)
            self._set_if_supported(
                source,
                "lens-position",
                self._capture_focus_position,
            )
        raw_pixel_format = f"format={device.pixel_format}," if device.pixel_format else ""
        caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"{device.stream_format},{raw_pixel_format}"
                f"width={device.still_width},height={device.still_height}"
            ),
        )
        aspect = self._surface.capture_aspect(device)
        self._configure_crop(crop, device.still_width, device.still_height, aspect)
        capture_width, capture_height = output_dimensions(device.still_width, device.still_height, aspect)
        output_caps.set_property("caps", Gst.Caps.from_string(
            f"video/x-raw,{raw_pixel_format}width={capture_width},height={capture_height}"))
        valve.set_property("drop", True)
        rotation = initial_stream_rotation(device)
        # videoflip sits AFTER output_caps in the still pipeline: a 90/270
        # rotation swaps the encoded JPEG dimensions relative to the
        # capsfilter. Record the post-rotation dimensions so the session
        # tray matches the saved file.
        if rotation in (90, 270):
            self._capture_dimensions = (capture_height, capture_width)
        else:
            self._capture_dimensions = (capture_width, capture_height)
        follow_stream_orientation(flip, device, lambda: self.state.mirror)
        encoder.set_property("quality", 95)
        sink.set_property("emit-signals", True)
        sink.set_property("sync", False)
        sink.set_property("max-buffers", 1)
        sink.set_property("drop", True)

        for element in (source, caps, decoder, counter, valve, crop, scale, output_caps, flip, convert, encoder, sink):
            pipeline.add(element)
        if not all(
            (
                source.link(caps),
                caps.link(decoder),
                decoder.link(counter),
                counter.link(valve),
                valve.link(crop),
                crop.link(scale),
                scale.link(output_caps),
                output_caps.link(flip),
                flip.link(convert),
                convert.link(encoder),
                encoder.link(sink),
            )
        ):
            self._capture_pipeline = pipeline
            self._finish_capture("The high-resolution capture pipeline could not connect.")
            return

        counter_pad = counter.get_static_pad("src")
        if counter_pad is not None:
            counter_pad.add_probe(
                Gst.PadProbeType.BUFFER,
                self._on_still_settle_frame,
                pipeline,
            )
        sink.connect("new-sample", self._on_still_sample, pipeline)

        self._capture_pipeline = pipeline
        self._capture_bus = pipeline.get_bus()
        self._capture_bus.add_signal_watch()
        self._capture_bus_handler_id = self._capture_bus.connect(
            "message", self._on_still_bus_message, pipeline
        )
        self._capture_frame_count = 0
        self._capture_sample_received = False
        result = pipeline.set_state(Gst.State.PLAYING)
        if result is Gst.StateChangeReturn.FAILURE:
            self._handle_failed_capture(
                pipeline,
                "start failed",
                "The high-resolution camera could not start.",
            )
            return
        GLib.timeout_add_seconds(
            STILL_CAPTURE_TIMEOUT_SECONDS, self._on_capture_timeout, pipeline
        )

    def _handle_failed_capture(
        self, pipeline: Gst.Pipeline, reason: str, final_message: str
    ) -> None:
        if pipeline is not self._capture_pipeline:
            return
        if any(item is pipeline for item in self._teardown_pipelines):
            return
        if self._capture_retry_count >= STILL_CAPTURE_MAX_RETRIES:
            self._finish_capture(final_message)
            return
        self._capture_retry_count += 1
        print(
            f"Prairie Camera still-capture {reason}; "
            f"retry {self._capture_retry_count}/{STILL_CAPTURE_MAX_RETRIES} "
            "after CAMSS settle delay",
            flush=True,
        )
        self._teardown_failed_capture(pipeline, final_message)

    def _teardown_failed_capture(self, pipeline: Gst.Pipeline, final_message: str) -> None:
        """Release a failed still pipeline without resuming the preview."""
        bus = self._capture_bus
        handler_id = self._capture_bus_handler_id
        self._capture_bus = None
        self._capture_bus_handler_id = 0
        if bus is not None:
            if handler_id:
                bus.disconnect(handler_id)
            bus.remove_signal_watch()
        self._teardown_pipeline(
            pipeline, self._on_failed_capture_teardown_done, final_message
        )

    def _on_failed_capture_teardown_done(
        self, pipeline, reached_null, error, final_message
    ) -> None:
        if pipeline is self._capture_pipeline:
            self._capture_pipeline = None
        if not reached_null:
            self._capture_teardown_failed(error)
            return
        if (
            self._capture_device is not None
            and not self._closed
            and not self._preview_suspended
        ):
            self._capture_retry_source = GLib.timeout_add(
                1500, self._retry_still_capture
            )
        else:
            self._finish_capture(final_message)

    def _retry_still_capture(self) -> bool:
        self._capture_retry_source = 0
        if self._capture_device is not None and self._capture_pipeline is None:
            self._start_still_capture()
        else:
            self._maybe_resume_when_idle(True)
        return GLib.SOURCE_REMOVE

    def _on_still_settle_frame(
        self,
        _pad: Gst.Pad,
        _info: Gst.PadProbeInfo,
        pipeline: Gst.Pipeline,
    ) -> Gst.PadProbeReturn:
        self._capture_frame_count += 1
        if self._capture_frame_count < STILL_SETTLE_FRAMES:
            return Gst.PadProbeReturn.OK
        GLib.idle_add(self._open_still_valve, pipeline)
        return Gst.PadProbeReturn.REMOVE

    def _open_still_valve(self, pipeline: Gst.Pipeline) -> bool:
        if pipeline is self._capture_pipeline:
            valve = pipeline.get_by_name("still-valve")
            if valve is not None:
                valve.set_property("drop", False)
        return GLib.SOURCE_REMOVE

    def _on_still_sample(
        self,
        sink: Gst.Element,
        pipeline: Gst.Pipeline,
    ) -> Gst.FlowReturn:
        sample = sink.emit("pull-sample")
        if (
            sample is None
            or pipeline is not self._capture_pipeline
            or self._capture_sample_received
        ):
            return Gst.FlowReturn.OK
        buffer = sample.get_buffer()
        if buffer is None:
            return Gst.FlowReturn.ERROR
        self._capture_sample_received = True
        data = buffer.extract_dup(0, buffer.get_size())
        GLib.idle_add(self._save_still_sample, pipeline, data)
        return Gst.FlowReturn.EOS

    def _save_still_sample(self, pipeline: Gst.Pipeline | None, data: bytes, recording_still: bool = False) -> bool:
        if getattr(self, "_fixture", None):
            self._fixture.require_live_io()
        if not recording_still and pipeline is not self._capture_pipeline:
            return GLib.SOURCE_REMOVE
        temporary: Path | None = None
        try:
            path = new_photo_path()
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".luma-camera-", suffix=".partial", dir=path.parent
            )
            temporary = Path(temporary_name)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            path = publish_capture(temporary, path)
        except OSError as error:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            if recording_still:
                self._show_pipeline_error(f"The photo was not saved: {error.strerror}")
            else:
                self._finish_capture(f"The photo was not saved: {error.strerror}")
            return GLib.SOURCE_REMOVE
        device = self._devices[self.state.source] if recording_still else self._capture_device
        if device is not None:
            width, height = (self._turned_size(device) if recording_still
                             else self._capture_dimensions)
            self.state.roll.insert(0, SessionShot(path, width, height))
            self._refresh_session_tray()
        self._last_capture_path = path
        self._last_capture_record = None
        self._last_shot_button.set_sensitive(True)
        self._update_storage_label()
        future = self._library_executor.submit(self._index_capture, path)
        future.add_done_callback(lambda item: self._capture_indexed(path, item))
        if not recording_still:
            self._finish_capture(f"Saved {path.name}")
        self._surface.flash_capture()
        self._finder_island.add_css_class("camera-shot-taken")
        GLib.timeout_add(60, self._end_capture_feedback)
        return GLib.SOURCE_REMOVE


    def _on_still_bus_message(
        self,
        _bus: Gst.Bus,
        message: Gst.Message,
        pipeline: Gst.Pipeline,
    ) -> None:
        if pipeline is not self._capture_pipeline:
            return
        if message.type is Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            print(
                f"Prairie Camera still-capture error: {error.message}; {debug}",
                flush=True,
            )
            # A not-negotiated error means the PipeWire/media-controller
            # link setup failed (EBUSY from the CAMSS driver while the
            # previous preview session's links are still being released).
            if "not-negotiated" in (debug or ""):
                self._handle_failed_capture(
                    pipeline, "negotiation failed", error.message
                )
                return
            self._finish_capture(error.message)

    def _on_capture_timeout(self, pipeline: Gst.Pipeline) -> bool:
        if pipeline is not self._capture_pipeline or self._capture_sample_received:
            return GLib.SOURCE_REMOVE
        if self._capture_frame_count:
            GLib.timeout_add_seconds(
                STILL_CAPTURE_SLOW_SECONDS - STILL_CAPTURE_TIMEOUT_SECONDS,
                self._on_slow_capture_timeout, pipeline)
        else:
            self._handle_failed_capture(
                pipeline, "timed out", "The high-resolution capture timed out."
            )
        return GLib.SOURCE_REMOVE

    def _on_slow_capture_timeout(self, pipeline: Gst.Pipeline) -> bool:
        if (pipeline is self._capture_pipeline and not self._capture_sample_received
                and not any(item is pipeline for item in self._teardown_pipelines)):
            self._finish_capture("The high-resolution capture timed out.")
        return GLib.SOURCE_REMOVE

    def _finish_capture(self, message: str) -> None:
        self._cancel_capture_retry()
        print(f"Prairie Camera capture result: {message}", flush=True)
        pipeline = self._capture_pipeline
        bus = self._capture_bus
        handler_id = self._capture_bus_handler_id
        self._capture_bus = None
        self._capture_bus_handler_id = 0
        if bus is not None:
            if handler_id:
                bus.disconnect(handler_id)
            bus.remove_signal_watch()
        self._capture_release_count = 0
        self._status.set_label(message)
        self._status.set_visible(True)
        if pipeline is None:
            self._resume_preview_after_capture()
        else:
            self._wait_for_still_release(pipeline)

    def _wait_for_still_release(self, pipeline: Gst.Pipeline) -> bool:
        if any(item is pipeline for item in self._teardown_pipelines):
            return GLib.SOURCE_REMOVE
        self._teardown_pipeline(pipeline, self._on_still_release_done)
        return GLib.SOURCE_REMOVE

    def _on_still_release_done(self, pipeline, reached_null, error) -> None:
        if pipeline is self._capture_pipeline:
            self._capture_pipeline = None
        if not reached_null:
            self._capture_teardown_failed(error)
            return
        self._resume_preview_after_capture()

    def _resume_preview_after_capture(self) -> None:
        self._settings_button.set_sensitive(True)
        self._source_picker.set_sensitive(True)
        if hasattr(self, "_zoom_picker"):
            self._zoom_picker.set_sensitive(True)
        self._capture_pipeline = None
        self._capture_device = None
        self._capture_focus_position = None
        self._capture_pathway = None
        if (
            self._pipeline is None
            and self._stopping_pipeline is None
            and not self._teardown_pipelines
            and not self._closed
            and not self._preview_suspended
            and (self._desktop or self.is_active())
        ):
            self._start_camera(self.state.source)
        self._capture_button.set_sensitive(True)
        self._switch_button.set_sensitive(len(self._devices) > 1)


    def _set_mirror(self, enabled: bool) -> None:
        self.state.mirror = enabled
        if self._fixture or self._pipeline is None:
            return
        flip = self._pipeline.get_by_name("mount-rotation")
        if flip is None:
            return
        device = self._devices[self.state.source]
        flip.set_property("video-direction", video_direction_for_transform(
            self._stream_rotation, mirror_horizontal=device.location == "front" and enabled))

    def _request_refocus(self, x: float, y: float) -> None:
        if self._source is None or self._source.find_property("focus-point-x") is None or self._devices[self.state.source].managed_stream:
            return
        x = min(self._picture.get_width() * .92, max(self._picture.get_width() * .08, x))
        y = min(self._picture.get_height() * .92, max(self._picture.get_height() * .08, y))
        self.state.reticle = (x / self._picture.get_width(), y / self._picture.get_height())
        self._focus_reticle.set_margin_start(max(0, round(x - 36)))
        self._focus_reticle.set_margin_top(max(0, round(y - 36)))
        self._focus_reticle.set_visible(True)
        source = self._source
        if source is not None:
            device = self._devices[self.state.source]
            sensor_x, sensor_y = sensor_point_from_display(
                x,
                y,
                self._picture.get_width(),
                self._picture.get_height(),
                device.rotation,
                front_facing=device.location == "front",
                mirror_horizontal=device.location == "front" and self.state.mirror,
            )
            self._set_if_supported(source, "focus-point-x", sensor_x)
            self._set_if_supported(source, "focus-point-y", sensor_y)
        if source is not None and source.find_property("af-mode") is not None:
            source.set_property("af-mode", 0)
            # Keep Manual visible for several sensor frames. Shorter toggles
            # can be coalesced by libcamerasrc before a request reaches IPA.
            GLib.timeout_add(350, self._resume_continuous_focus)
            GLib.timeout_add(1800, self._resume_center_weighted_metering, source)
        GLib.timeout_add(900, self._hide_focus_reticle)

    def _resume_continuous_focus(self) -> bool:
        if self._source is not None:
            self._source.set_property("af-mode", 2)
        return GLib.SOURCE_REMOVE

    def _resume_center_weighted_metering(self, source: Gst.Element) -> bool:
        if source is self._source:
            self._set_if_supported(source, "ae-metering-mode", 0)
        return GLib.SOURCE_REMOVE

    def _hide_focus_reticle(self) -> bool:
        self._focus_reticle.set_visible(False)
        return GLib.SOURCE_REMOVE

    def do_close_request(self) -> bool:
        if self._close_finalized:
            return False
        if self._close_pending:
            return True
        if self._recorder is not None:
            self._close_after_video = True
            self._stop_video()
            return True
        self._close_pending = True
        self._closed = True
        if self._switch_settle_source:
            GLib.source_remove(self._switch_settle_source)
            self._switch_settle_source = 0
        self._cancel_live_capture()
        self._cancel_capture_retry()
        self._request_camera_access = None
        if hasattr(self, "_surface"):
            self._surface.dispose()
        if self.shell_surface is not None:
            self.shell_surface.clear()
        if self._timer_source:
            GLib.source_remove(self._timer_source)
            self._timer_source = 0
        self._stop_camera()
        self._cancel_background_capture()
        stopping = self._stopping_pipeline
        if stopping is not None and not any(
            item is stopping for item in self._teardown_pipelines
        ):
            self._teardown_pipeline(stopping, self._on_camera_release_done)
        self._maybe_finalize_close()
        # The final teardown callback completes the close on the GTK loop. A
        # camera that never lets go must not keep the window open.
        GLib.timeout_add_seconds(CLOSE_TIMEOUT_SECONDS, self._close_timeout)
        return True

    def _close_timeout(self) -> bool:
        if self._close_pending and not self._close_finalized:
            print("Prairie Camera closes without the camera's answer", flush=True)
            self._finalize_close()
        return GLib.SOURCE_REMOVE


class CameraApplication(Adw.Application):
    def __init__(self) -> None:
        app_id = APP_ID + ".Fixture" if "LUMA_CAMERA_FIXTURE" in os.environ else APP_ID
        super().__init__(application_id=app_id)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        install_appkit()
        install_lumaui()
        _install_camera_theme()
        switch_action = Gio.SimpleAction.new("switch-camera", None)
        switch_action.connect("activate", self._on_switch_action)
        self.add_action(switch_action)
        refocus_action = Gio.SimpleAction.new("refocus", None)
        refocus_action.connect("activate", self._on_refocus_action)
        self.add_action(refocus_action)
        capture_action = Gio.SimpleAction.new("capture", None)
        capture_action.connect("activate", self._on_capture_action)
        self.add_action(capture_action)
        grid_action = Gio.SimpleAction.new("grid", None)
        grid_action.connect("activate", self._on_grid_action)
        self.add_action(grid_action)
        open_photos = Gio.SimpleAction.new("open-photos", None)
        open_photos.connect("activate", self._on_open_photos)
        self.add_action(open_photos)
        darkroom = Gio.SimpleAction.new("darkroom", None)
        darkroom.connect("activate", self._on_darkroom)
        self.add_action(darkroom)
        share = Gio.SimpleAction.new("share", None)
        # There is no freedesktop general Share portal in the deployed FP6
        # portal set. Keep the action explicitly disabled rather than silently
        # turning Share into Open With or fabricating success.
        share.set_enabled(False)
        self.add_action(share)
        self.set_accels_for_action("app.capture", ["space", "Return"])

    def _on_switch_action(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        window = self.props.active_window
        if isinstance(window, CameraWindow):
            window._on_switch_camera()

    def _on_refocus_action(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        window = self.props.active_window
        if isinstance(window, CameraWindow) and hasattr(window, "_picture"):
            window._request_refocus(
                window._picture.get_width() / 2,
                window._picture.get_height() / 2,
            )

    def _on_capture_action(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        window = self.props.active_window
        if isinstance(window, CameraWindow):
            window._on_capture()

    def _on_grid_action(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        window = self.props.active_window
        if isinstance(window, CameraWindow) and hasattr(window, "_surface"):
            window._surface.grid()

    def _on_open_photos(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        import os

        window = self.props.active_window
        if getattr(window, "_fixture", None):
            from luma_appkit import Toast
            Toast.show(window._surface.host, "Sample captures stay in this preview", kind="notified")
            return
        if not isinstance(window, CameraWindow):
            return
        if os.environ.get("LUMA_CAMERA_PRIVATE_PREVIEW") == "1":
            from luma_appkit import Toast
            Toast.show(window._surface.host, "Captures stay in private review storage", kind="notified")
            return
        from luma_appkit.application_directory import launch
        files = ([Gio.File.new_for_path(str(window._last_capture_path))]
                 if window._last_capture_path is not None else [])
        launch("org.projectluma.Photos.desktop", files,
               callback=lambda opened, error: None if opened else
               window._show_pipeline_error(f"Photos did not open: {error}"))

    def _on_darkroom(
        self,
        _action: Gio.SimpleAction,
        _parameter: GLib.Variant | None,
    ) -> None:
        import os

        if (getattr(self.props.active_window, "_fixture", None) or
                os.environ.get("LUMA_CAMERA_PRIVATE_PREVIEW") == "1"):
            return
        window = self.props.active_window
        if not isinstance(window, CameraWindow) or window._last_capture_path is None:
            return
        from luma_appkit.application_directory import launch
        def finished(opened, error):
            if opened:
                return
            dialog = Adw.AlertDialog(heading="Darkroom did not open",
                                    body=f"{error}. The original photo remains unchanged in Photos.")
            dialog.add_response("close", "Close")
            dialog.present(window)
        launch("org.projectluma.Darkroom.desktop",
               [Gio.File.new_for_path(str(window._last_capture_path))], callback=finished)

    def do_activate(self) -> None:
        window = self.props.active_window or CameraWindow(self)
        window.present()


def main() -> int:
    return CameraApplication().run([])


if __name__ == "__main__":
    raise SystemExit(main())
