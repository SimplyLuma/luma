from __future__ import annotations

import json
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .apk import local_android_package_from_uri, supports_content_type
from .appearance import settings as appearance_settings
from .appearance import accessibility_settings, surface_treatment, treatment_settings
from .config import device_class, load_runtime_config
from .engine import (
    WaydroidEngine, container_service_active, fp6_gate_closed, host_bars_path,
    user_installed_packages,
)
from .idle import android_in_use, background_use
from .activation import activate_for_caller
from .errors import LumaAndroidError
from .installer_activation import launch_installer
from .presentation import SHELL_STATE_NAME, SHELL_STATE_PATH


LAUNCHER_STARTUP_RECONCILE_SECONDS = 5
# The broker is D-Bus activated (and started with the Android session). It
# checks once a minute whether Android is still used, and exits once Android
# has stopped and nothing has asked it for anything for two minutes.
IDLE_CHECK_SECONDS = 60
BROKER_EXIT_AFTER_SECONDS = 120
LOGGER = logging.getLogger(__name__)


INSTALLER_XML = """
<node>
  <interface name="org.projectluma.ApplicationInstaller1">
    <method name="Supports">
      <arg type="s" name="content_type" direction="in"/>
      <arg type="b" name="supported" direction="out"/>
    </method>
    <method name="RequestInstall">
      <arg type="s" name="uri" direction="in"/>
    </method>
  </interface>
</node>
"""

RUNTIME_XML = """
<node>
  <interface name="org.projectluma.Android1">
    <method name="GetStatus"><arg type="s" name="status_json" direction="out"/></method>
    <method name="Launch"><arg type="s" name="package" direction="in"/></method>
    <method name="ActivateExisting">
      <arg type="s" name="package" direction="in"/>
      <arg type="b" name="restored" direction="out"/>
    </method>
    <method name="CloseExisting">
      <arg type="s" name="package" direction="in"/>
      <arg type="b" name="requested" direction="out"/>
    </method>
    <method name="Pause"/>
    <method name="Resume"/>
  </interface>
</node>
"""


class Service:
    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        config = load_runtime_config()
        self.engine = WaydroidEngine(config.engine)
        self.multi_window = config.multi_window
        self.registrations: list[int] = []
        self.connection: Gio.DBusConnection | None = None
        self.launcher_sync_id = 0
        self.launcher_monitor: Gio.FileMonitor | None = None
        self.appearance_settings = appearance_settings()
        self.treatment_settings = treatment_settings()
        self.accessibility_settings = accessibility_settings()
        self.activation_slots = threading.BoundedSemaphore(2)
        self.activation_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="android-activation")
        self.requests_in_flight = 0
        self.use_generation = 0
        self.unused_seconds = 0
        self.broker_idle_seconds = 0
        self.idle_stop_worker: threading.Thread | None = None
        self.appearance_lock = threading.Lock()
        self.appearance_pending = None
        self.appearance_worker = None
        self.presentation_lock = threading.Lock()
        self.presentation_pending = None
        self.presentation_worker = None
        self.watch_presentation()
        self.bars_monitor: Gio.FileMonitor | None = None
        self.bars_lock = threading.Lock()
        self.bars_pending = False
        self.bars_worker = None
        if self.appearance_settings is not None:
            self.appearance_settings.connect("changed::color-scheme", self.on_appearance_changed)
        if self.treatment_settings is not None:
            self.treatment_settings.connect("changed::surface-treatment", self.on_appearance_changed)
            self.treatment_settings.connect("changed::reduce-transparency", self.on_appearance_changed)
        if self.accessibility_settings is not None:
            self.accessibility_settings.connect("changed::high-contrast", self.on_appearance_changed)
        self.engine.synchronize_launchers()
        self.monitor_launchers()
        self.monitor_host_bars()
        # Waydroid may restore its generated launchers after the graphical
        # session target starts us. The directory monitor handles ordinary
        # changes; this bounded post-start pass closes the boot-order window
        # without introducing a resident polling loop.
        self.launcher_sync_id = GLib.timeout_add_seconds(
            LAUNCHER_STARTUP_RECONCILE_SECONDS,
            self.reconcile_launchers,
        )
        # Starting the broker never starts Android: sign-in warmth belongs to
        # luma-android-prewarm.timer, and anything else starts it on use.
        self.idle_check_id = GLib.timeout_add_seconds(IDLE_CHECK_SECONDS, self.on_idle_check)

    def watch_presentation(self) -> None:
        try:
            Gio.bus_get_sync(Gio.BusType.SESSION, None).signal_subscribe(
                SHELL_STATE_NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                SHELL_STATE_PATH, None, Gio.DBusSignalFlags.NONE,
                self.on_presentation_changed,
            )
        except GLib.Error:
            # Without the shell state service the presentation follows the
            # device class, applied on every readiness pass.
            pass

    def on_presentation_changed(self, _connection, _sender, _path, _interface, _signal,
                                parameters) -> None:
        _name, changed, _invalidated = parameters.unpack()
        # TV posture sits above the presentation: on either change, read both
        # live (current_presentation) rather than trusting the presentation.
        if "Presentation" not in changed and "Posture" not in changed:
            return
        presentation = "live"
        with self.presentation_lock:
            self.presentation_pending = presentation
            if self.presentation_worker is None:
                self.presentation_worker = threading.Thread(
                    target=self.sync_presentation_changes, daemon=True,
                    name="android-presentation")
                self.presentation_worker.start()

    def session_running(self) -> bool:
        # The status query activates the container service over D-Bus. Do not
        # ask a runtime the FP6 gate keeps closed: each probe would start it.
        return not fp6_gate_closed() and self.engine.status().get("session") == "RUNNING"

    def sync_presentation_changes(self) -> None:
        # Coalesced like appearance: never wake a stopped runtime for it.
        while True:
            with self.presentation_lock:
                presentation = self.presentation_pending
                self.presentation_pending = None
                if presentation is None:
                    self.presentation_worker = None
                    return
            try:
                if self.session_running():
                    self.engine.sync_presentation_density()
            except (LumaAndroidError, OSError):
                pass

    def on_appearance_changed(self, settings, _key) -> None:
        appearance = surface_treatment()
        with self.appearance_lock:
            self.appearance_pending = appearance
            if self.appearance_worker is None:
                self.appearance_worker = threading.Thread(
                    target=self.sync_appearance_changes, daemon=True,
                    name="android-appearance")
                self.appearance_worker.start()

    def sync_appearance_changes(self) -> None:
        # Coalesce events in the existing broker. Do not wake a stopped runtime
        # or block the session bus while Waydroid processes a property update.
        while True:
            with self.appearance_lock:
                appearance = self.appearance_pending
                self.appearance_pending = None
                if appearance is None:
                    self.appearance_worker = None
                    return
            try:
                if self.session_running():
                    self.engine.sync_host_appearance(appearance)
            except (LumaAndroidError, OSError):
                pass

    def monitor_host_bars(self) -> None:
        # The Shell rewrites its bar heights when they change (a mode switch,
        # Desktop's zero); Android's insets follow while the session runs.
        path = host_bars_path()
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.bars_monitor = Gio.File.new_for_path(str(path)).monitor_file(
                Gio.FileMonitorFlags.NONE, None)
        except (OSError, GLib.Error):
            # Session start still reads the file; only live updates are lost.
            self.bars_monitor = None
            return
        self.bars_monitor.connect("changed", self.on_host_bars_changed)

    def on_host_bars_changed(self, *_args) -> None:
        with self.bars_lock:
            self.bars_pending = True
            if self.bars_worker is None:
                self.bars_worker = threading.Thread(
                    target=self.sync_host_bar_changes, daemon=True,
                    name="android-host-bars")
                self.bars_worker.start()

    def sync_host_bar_changes(self) -> None:
        # One worker coalesces the burst of events an atomic rewrite emits.
        while True:
            with self.bars_lock:
                if not self.bars_pending:
                    self.bars_worker = None
                    return
                self.bars_pending = False
            try:
                if self.session_running():
                    self.engine.sync_host_bar_insets(device_class())
            except (LumaAndroidError, OSError):
                pass

    def monitor_launchers(self) -> None:
        data_root = Path(
            os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
        )
        application_root = data_root / "applications"
        application_root.mkdir(mode=0o755, parents=True, exist_ok=True)
        try:
            self.launcher_monitor = Gio.File.new_for_path(
                str(application_root)
            ).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error:
            # The broker still reconciles at startup and after every supported
            # install. A missing monitor must not make the runtime unavailable.
            self.launcher_monitor = None
            return
        self.launcher_monitor.connect("changed", self.on_launcher_changed)

    def on_launcher_changed(
        self,
        _monitor: Gio.FileMonitor,
        file: Gio.File,
        other_file: Gio.File | None,
        _event: Gio.FileMonitorEvent,
    ) -> None:
        names = {file.get_basename(), other_file.get_basename() if other_file else None}
        if not any(name and name.startswith("waydroid.") and name.endswith(".desktop")
                   for name in names):
            return
        if self.launcher_sync_id:
            GLib.source_remove(self.launcher_sync_id)
        self.launcher_sync_id = GLib.timeout_add(250, self.reconcile_launchers)

    def reconcile_launchers(self) -> bool:
        self.launcher_sync_id = 0
        try:
            self.engine.synchronize_launchers()
        except (LumaAndroidError, OSError, UnicodeError):
            pass
        return GLib.SOURCE_REMOVE

    def busy(self) -> bool:
        return bool(
            self.requests_in_flight
            or self.appearance_worker
            or self.presentation_worker
            or self.bars_worker
            or self.idle_stop_worker
            or self.launcher_sync_id
        )

    def on_idle_check(self) -> bool:
        if container_service_active():
            self.broker_idle_seconds = 0
            self.stop_android_when_unused()
            return GLib.SOURCE_CONTINUE
        self.unused_seconds = 0
        if self.busy():
            self.broker_idle_seconds = 0
            return GLib.SOURCE_CONTINUE
        self.broker_idle_seconds += IDLE_CHECK_SECONDS
        if self.broker_idle_seconds < BROKER_EXIT_AFTER_SECONDS:
            return GLib.SOURCE_CONTINUE
        LOGGER.info("Android is not running; the broker exits until it is asked for again")
        self.loop.quit()
        return GLib.SOURCE_REMOVE

    def stop_android_when_unused(self) -> None:
        if self.idle_stop_worker is not None:
            return  # the last check or stop is still running
        limit = load_runtime_config().stop_after_idle_minutes * 60
        if not limit or self.busy():
            self.unused_seconds = 0
            return
        # Probes run off the main loop: a launch request is never kept
        # waiting behind them.
        self.idle_stop_worker = threading.Thread(
            target=self.check_android_use,
            args=(self.use_generation, self.unused_seconds + IDLE_CHECK_SECONDS, limit),
            daemon=True, name="android-idle-check")
        self.idle_stop_worker.start()

    def check_android_use(self, generation: int, unused: int, limit: int) -> None:
        stop = False
        try:
            if not self.session_running() or android_in_use():
                unused = 0
            elif unused >= limit:
                keeping = background_use(user_installed_packages())
                if keeping is None:
                    LOGGER.info("Android background work could not be read; Android keeps running")
                    unused = 0
                elif keeping:
                    LOGGER.info("Android keeps running for background work of %d app(s)", len(keeping))
                    unused = 0
                else:
                    stop = True
        except Exception:  # never stop Android on an unexpected probe failure
            LOGGER.exception("Android use could not be determined")
            unused = 0
        finally:
            GLib.idle_add(self.idle_check_finished, generation, unused, stop)

    def idle_check_finished(self, generation: int, unused: int, stop: bool) -> bool:
        self.idle_stop_worker = None
        if generation != self.use_generation or self.busy():
            # Something asked for Android while it was checked.
            self.unused_seconds = 0
            return GLib.SOURCE_REMOVE
        self.unused_seconds = 0 if stop else unused
        if stop:
            LOGGER.info("Android was unused for %d minutes; stopping it", unused // 60)
            self.idle_stop_worker = threading.Thread(
                target=self.stop_unused_android, daemon=True, name="android-idle-stop")
            self.idle_stop_worker.start()
        return GLib.SOURCE_REMOVE

    def stop_unused_android(self) -> None:
        try:
            self.engine.stop_session()
        except (LumaAndroidError, OSError) as error:
            LOGGER.warning("Android did not stop when unused: %s", error)
        finally:
            GLib.idle_add(self.idle_stop_finished)

    def idle_stop_finished(self) -> bool:
        self.idle_stop_worker = None
        return GLib.SOURCE_REMOVE

    def on_method_call(
        self,
        connection: Gio.DBusConnection,
        sender: str,
        object_path: str,
        interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        del object_path
        try:
            if interface_name == "org.projectluma.ApplicationInstaller1":
                if method_name == "Supports":
                    content_type = parameters.unpack()[0]
                    invocation.return_value(
                        GLib.Variant("(b)", (supports_content_type(content_type),))
                    )
                    return
                if method_name == "RequestInstall":
                    path = local_android_package_from_uri(parameters.unpack()[0])
                    # The full inspector runs in the installer too. This bounded
                    # preflight prevents bus callers from using activation as a
                    # general-purpose process launcher for arbitrary files.
                    if not path.is_file() or path.is_symlink():
                        raise LumaAndroidError("The package is not a regular local file.")
                    launch_installer(path)
                    invocation.return_value(None)
                    return
            elif interface_name == "org.projectluma.Android1":
                if method_name == "GetStatus":
                    invocation.return_value(
                        GLib.Variant("(s)", (json.dumps(self.engine.status(), sort_keys=True),))
                    )
                    return
                if method_name in {"Launch", "ActivateExisting", "CloseExisting"}:
                    self.request_activation(connection, sender, parameters.unpack()[0],
                                            invocation, launch=method_name == "Launch", close=method_name == "CloseExisting")
                    return
                if method_name == "Pause":
                    self.engine.stop_session()
                    invocation.return_value(None)
                    return
                if method_name == "Resume":
                    self.engine.ensure_ready(self.multi_window, detached=True)
                    invocation.return_value(None)
                    return
            raise LumaAndroidError("Unknown runtime request.")
        except LumaAndroidError as error:
            invocation.return_dbus_error("org.projectluma.Error.Failed", str(error))

    def request_activation(self, connection, sender, package, invocation, *, launch=False, close=False):
        # Reserve before submission: two workers and no unbounded waiting queue.
        if not self.activation_slots.acquire(blocking=False):
            invocation.return_dbus_error("org.projectluma.Error.Busy", "Android is handling another request.")
            return
        self.requests_in_flight += 1
        self.use_generation += 1

        def complete(value=None, error=None):
            try:
                if error is not None:
                    invocation.return_dbus_error("org.projectluma.Error.Failed", error)
                else:
                    invocation.return_value(None if launch else GLib.Variant("(b)", (value,)))
            finally:
                self.requests_in_flight -= 1
                self.activation_slots.release()
            return GLib.SOURCE_REMOVE

        def work():
            try:
                value = activate_for_caller(connection, sender, package, self.engine, launch=launch, close=close)
            except Exception:
                logging.getLogger(__name__).exception("Android host-window request failed")
                # Do not expose process inspection or registry diagnostics over the bus.
                GLib.idle_add(complete, None, "Android could not restore this application.")
            else:
                GLib.idle_add(complete, value)

        try:
            self.activation_workers.submit(work)
        except RuntimeError:
            self.requests_in_flight -= 1
            self.activation_slots.release()
            invocation.return_dbus_error("org.projectluma.Error.Unavailable", "Android is shutting down.")

    def on_bus_acquired(self, connection: Gio.DBusConnection, name: str) -> None:
        del name
        if self.connection is not None:
            return
        self.connection = connection
        for xml, path in (
            (INSTALLER_XML, "/org/projectluma/ApplicationInstaller1"),
            (RUNTIME_XML, "/org/projectluma/Android1"),
        ):
            node = Gio.DBusNodeInfo.new_for_xml(xml)
            registration = connection.register_object(
                path, node.interfaces[0], self.on_method_call, None, None
            )
            self.registrations.append(registration)

    def run(self) -> int:
        owners = [
            Gio.bus_own_name(
                Gio.BusType.SESSION,
                name,
                Gio.BusNameOwnerFlags.NONE,
                self.on_bus_acquired,
                None,
                lambda *_args: self.loop.quit(),
            )
            for name in ("org.projectluma.ApplicationInstaller1", "org.projectluma.Android1")
        ]
        try:
            self.loop.run()
        finally:
            for owner in owners:
                Gio.bus_unown_name(owner)
        return 0


def main() -> int:
    return Service().run()


if __name__ == "__main__":
    raise SystemExit(main())
