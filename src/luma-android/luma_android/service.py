from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .apk import local_android_package_from_uri, supports_content_type
from .appearance import settings as appearance_settings
from .appearance import accessibility_settings, android_settings, surface_treatment
from .appearance import clock_settings, treatment_settings
from .config import device_class, load_runtime_config
from .engine import WaydroidEngine, fp6_gate_closed, host_bars_path, warm_start_wanted
from .activation import activate_for_caller
from .errors import LumaAndroidError
from .installer_activation import launch_installer
from .presentation import SHELL_STATE_NAME, SHELL_STATE_PATH


LAUNCHER_STARTUP_RECONCILE_SECONDS = 5

DISPLAY_CONFIG_NAME = "org.gnome.Mutter.DisplayConfig"
DISPLAY_CONFIG_PATH = "/org/gnome/Mutter/DisplayConfig"
# Mutter's PowerSaveMode: 0 is on; standby, suspend and off are all dark.
DISPLAY_POWER_ON = 0


def container_lifecycle(method: str) -> None:
    """Call Waydroid's public container lifecycle API (Freeze/Unfreeze)."""
    subprocess.run(
        ["gdbus", "call", "--system", "--dest", "id.waydro.Container",
         "--object-path", "/ContainerManager", "--method",
         f"id.waydro.ContainerManager.{method}"],
        check=True, capture_output=True, text=True, timeout=30,
    )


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
        self.clock_settings = clock_settings()
        self.clock_lock = threading.Lock()
        self.clock_pending = False
        self.clock_worker = None
        self.activation_slots = threading.BoundedSemaphore(2)
        self.activation_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="android-activation")
        self.appearance_lock = threading.Lock()
        self.appearance_pending = None
        self.appearance_worker = None
        self.presentation_lock = threading.Lock()
        self.presentation_pending = None
        self.presentation_worker = None
        self.watch_presentation()
        self.screen_lock = threading.Lock()
        self.screen_pending: bool | None = None
        self.screen_worker = None
        self.frozen_for_screen = False
        self.android_settings = android_settings()
        if self.android_settings is not None:
            self.android_settings.connect(
                "changed::screen-off-freeze", self.on_screen_off_freeze_changed)
            # GSettings only reports changes to a key read since connecting.
            self.android_settings.get_boolean("screen-off-freeze")
            self.watch_display_power()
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
        if self.clock_settings is not None:
            self.clock_settings.connect("changed::clock-format", self.on_clock_format_changed)
            # GSettings only reports changes to a key read since connecting.
            self.clock_settings.get_string("clock-format")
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
        # The supervised session waits for a listening compositor itself.
        # A fixed delay can exhaust its restart budget before display startup.
        GLib.idle_add(self.start_warm_session_if_needed)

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

    def watch_display_power(self) -> None:
        try:
            Gio.bus_get_sync(Gio.BusType.SESSION, None).signal_subscribe(
                DISPLAY_CONFIG_NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                DISPLAY_CONFIG_PATH, None, Gio.DBusSignalFlags.NONE,
                self.on_display_power_changed,
            )
        except GLib.Error:
            # Without Mutter's display state there is no screen-off signal;
            # Android simply stays running, as with the option off.
            pass

    def screen_off_freeze_enabled(self) -> bool:
        return bool(self.android_settings is not None
                    and self.android_settings.get_boolean("screen-off-freeze"))

    def on_screen_off_freeze_changed(self, _settings, _key) -> None:
        # Turning the option off must not leave Android frozen. Turning it on
        # takes effect at the next screen-off: the switch is used with the
        # display on.
        if not self.screen_off_freeze_enabled():
            self.queue_screen_state(False)

    def on_display_power_changed(self, _connection, _sender, _path, _interface, _signal,
                                 parameters) -> None:
        _name, changed, _invalidated = parameters.unpack()
        if "PowerSaveMode" not in changed:
            return
        dark = changed["PowerSaveMode"] != DISPLAY_POWER_ON
        if dark and not self.screen_off_freeze_enabled():
            return
        self.queue_screen_state(dark)

    def queue_screen_state(self, dark: bool) -> None:
        # The lifecycle calls block on D-Bus and the container; keep them off
        # the main loop and coalesce quick on/off flips to the latest state.
        with self.screen_lock:
            self.screen_pending = dark
            if self.screen_worker is None:
                self.screen_worker = threading.Thread(
                    target=self.sync_screen_freeze, daemon=True,
                    name="android-screen-freeze")
                self.screen_worker.start()

    def sync_screen_freeze(self) -> None:
        while True:
            with self.screen_lock:
                dark = self.screen_pending
                self.screen_pending = None
                if dark is None:
                    self.screen_worker = None
                    return
            try:
                if dark:
                    self.freeze_for_screen()
                else:
                    self.thaw_after_screen()
            except (LumaAndroidError, OSError, subprocess.SubprocessError) as error:
                logging.warning("Android screen-off freeze: %s", error)

    def freeze_for_screen(self) -> None:
        if self.frozen_for_screen or fp6_gate_closed():
            return
        status = self.engine.status()
        # Only a running runtime: never start a stopped one, and leave a
        # container Waydroid itself froze to Waydroid.
        if (str(status.get("session", "")).upper() != "RUNNING"
                or str(status.get("container", "")).upper() != "RUNNING"):
            return
        container_lifecycle("Freeze")
        self.frozen_for_screen = True

    def thaw_after_screen(self) -> None:
        # Thaw only what this policy froze.
        if not self.frozen_for_screen:
            return
        # Cleared only once Android runs again: a failed thaw is retried at
        # the next screen-on.
        container_lifecycle("Unfreeze")
        self.frozen_for_screen = False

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

    def on_clock_format_changed(self, _settings, _key) -> None:
        with self.clock_lock:
            self.clock_pending = True
            if self.clock_worker is None:
                self.clock_worker = threading.Thread(
                    target=self.sync_clock_format_changes, daemon=True,
                    name="android-clock-format")
                self.clock_worker.start()

    def sync_clock_format_changes(self) -> None:
        while True:
            with self.clock_lock:
                if not self.clock_pending:
                    self.clock_worker = None
                    return
                self.clock_pending = False
            try:
                # Waydroid thaws a frozen Android to change a setting; leave
                # that one asleep, its next launch applies the format.
                if (not fp6_gate_closed()
                        and str(self.engine.status().get("container", "")).upper() == "RUNNING"):
                    self.engine.sync_host_clock_format()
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

    def start_warm_session_if_needed(self) -> bool:
        # Waydroid writes launchers for the image's own apps too, so their
        # presence does not mean the person installed anything: the same test
        # as luma-android-prewarm decides.
        if warm_start_wanted():
            subprocess.Popen(
                [
                    "/usr/bin/systemctl",
                    "--user",
                    "start",
                    "--no-block",
                    "luma-android-session.service",
                ],
                start_new_session=True,
                close_fds=True,
            )
        return False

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

        def complete(value=None, error=None):
            try:
                if error is not None:
                    invocation.return_dbus_error("org.projectluma.Error.Failed", error)
                else:
                    invocation.return_value(None if launch else GLib.Variant("(b)", (value,)))
            finally:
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
