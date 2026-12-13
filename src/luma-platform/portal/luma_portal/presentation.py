# SPDX-License-Identifier: Apache-2.0
"""The presentation as portal settings (ADR-058).

A sandboxed application cannot see org.project_luma.ShellState1 without a
talk-name, so it never learned that the session is in Tablet or Mobile, nor
how tall the Shell's status and gesture bars are. This answers
org.freedesktop.impl.portal.Settings for one namespace,
`org.projectluma.presentation`, which xdg-desktop-portal merges with the GNOME
and GTK backends' namespaces (gnome-portals.conf lists luma first for
Settings; luma answers nothing outside its namespace).

Keys (all read-only, emitted with SettingChanged when they change):

  mode            s  desktop | tablet | mobile | tv  (the effective experience)
  presentation    s  desktop | tablet | mobile       (under a TV posture)
  status-height   u  the Shell's status bar, logical px (0 on the desktop)
  gesture-height  u  the Shell's gesture bar, logical px (0 on the desktop)
  touchscreen     b  only while the Shell knows
  client-fullscreen  b  full screen on a tablet or phone is the application's
                     own request (the Shell maximizes other windows); absent
                     from a Shell that makes every window full screen there
  desktop-outputs as connectors of displays in the Desktop form while the mode
                     is tablet; a window there takes that form, whatever `mode`
                     says (only with a Shell that reports them)

The host state comes from ShellState1 (Presentation, Posture,
InputCapabilities, DesktopOutputs) and from the bar heights the Shell writes to
$XDG_RUNTIME_DIR/luma-shell/bars.json. Without ShellState1 the namespace is
empty and applications keep their own fallbacks.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

from gi.repository import Gio, GLib

LOGGER = logging.getLogger("luma-portal")

NAMESPACE = "org.projectluma.presentation"
SHELL_STATE = "org.project_luma.ShellState1"
SHELL_STATE_PATH = "/org/project_luma/ShellState1"
NOT_FOUND = "org.freedesktop.portal.Error.NotFound"
#: How long a ReadAll waits for ShellState1 before answering with what it has.
READY_TIMEOUT_MS = 1500

PRESENTATIONS = frozenset({"desktop", "tablet", "mobile"})

INTERFACE = """
<node>
  <interface name='org.freedesktop.impl.portal.Settings'>
    <method name='ReadAll'>
      <arg type='as' name='namespaces' direction='in'/>
      <arg type='a{sa{sv}}' name='value' direction='out'/>
    </method>
    <method name='Read'>
      <arg type='s' name='namespace' direction='in'/>
      <arg type='s' name='key' direction='in'/>
      <arg type='v' name='value' direction='out'/>
    </method>
    <signal name='SettingChanged'>
      <arg type='s' name='namespace'/>
      <arg type='s' name='key'/>
      <arg type='v' name='value'/>
    </signal>
    <property name='version' type='u' access='read'/>
  </interface>
</node>
"""


def bars_path(environment: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environment is None else environment
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "luma-shell" / "bars.json"


def read_bars(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == 1 else None


def _height(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0


def presentation_settings(shell: Mapping[str, Any] | None,
                          bars: Mapping[str, Any] | None) -> dict[str, GLib.Variant]:
    """The namespace's keys from ShellState1's properties and bars.json.

    `shell` maps property names to unpacked values; None or no valid
    Presentation means the Shell's state is unknown, and nothing is claimed.
    """
    presentation = (shell or {}).get("Presentation")
    if presentation not in PRESENTATIONS:
        return {}
    mode = "tv" if shell.get("Posture") == "tv" else presentation
    status = gesture = 0
    # The Shell publishes 0/0 on the desktop; a file left from another mode
    # (the Shell writes it on change only) must not inset a desktop window.
    if presentation != "desktop" and bars is not None:
        status, gesture = _height(bars.get("top")), _height(bars.get("bottom"))
    # Insertion order is emission order: insets and input before the mode,
    # so a reader that relayouts on `mode` already has the new insets.
    settings = {
        "status-height": GLib.Variant("u", status),
        "gesture-height": GLib.Variant("u", gesture),
    }
    capabilities = shell.get("InputCapabilities")
    touch = capabilities.get("touchscreen") if isinstance(capabilities, Mapping) else None
    if isinstance(touch, bool):
        settings["touchscreen"] = GLib.Variant("b", touch)
    client = (bars or {}).get("clientFullscreen")
    if isinstance(client, bool):
        settings["client-fullscreen"] = GLib.Variant("b", client)
    outputs = shell.get("DesktopOutputs")
    if isinstance(outputs, list):
        settings["desktop-outputs"] = GLib.Variant("as", [name for name in outputs if isinstance(name, str)])
    settings["presentation"] = GLib.Variant("s", presentation)
    settings["mode"] = GLib.Variant("s", mode)
    return settings


def namespace_requested(patterns: list[str]) -> bool:
    """ReadAll's filter: empty (or an empty string) is everything; a trailing
    `*` is a prefix glob, as the portal documents."""
    if not patterns or "" in patterns:
        return True
    for pattern in patterns:
        if pattern == NAMESPACE or (pattern.endswith("*") and NAMESPACE.startswith(pattern[:-1])):
            return True
    return False


class PresentationSettings:
    """org.freedesktop.impl.portal.Settings for org.projectluma.presentation."""

    def __init__(self, connection, object_path: str, *, bars: Path | None = None,
                 watch: bool = True) -> None:
        self._connection = connection
        self._path = object_path
        self._bars_path = bars if bars is not None else bars_path()
        self._shell: dict[str, Any] | None = None
        self._bars = read_bars(self._bars_path)
        self._settings: dict[str, GLib.Variant] = {}
        self._ready = not watch
        #: Calls that arrived before ShellState1 answered (activation races).
        self._waiting: list[Any] = []
        self._proxy = None
        self._monitor = None
        node = Gio.DBusNodeInfo.new_for_xml(INTERFACE)
        connection.register_object(object_path, node.interfaces[0], self._call, self._get, None)
        if watch:
            self._watch()

    # -- Host state -------------------------------------------------------

    def _watch(self) -> None:
        try:
            self._monitor = Gio.File.new_for_path(str(self._bars_path)).monitor_file(
                Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", self._bars_changed)
        except GLib.Error as error:
            LOGGER.warning("cannot watch %s: %s", self._bars_path, error.message)
        Gio.DBusProxy.new(self._connection, Gio.DBusProxyFlags.NONE, None, SHELL_STATE,
                          SHELL_STATE_PATH, SHELL_STATE, None, self._proxy_ready)
        GLib.timeout_add(READY_TIMEOUT_MS, self._give_up_waiting)

    def _proxy_ready(self, _source, result) -> None:
        try:
            self._proxy = Gio.DBusProxy.new_finish(result)
        except GLib.Error as error:
            LOGGER.warning("no shell state: %s", error.message)
        else:
            self._proxy.connect("g-properties-changed", lambda *_a: self._shell_changed())
            self._proxy.connect("notify::g-name-owner", lambda *_a: self._shell_changed())
            self._shell_changed()
        self._set_ready()

    def _give_up_waiting(self) -> bool:
        self._set_ready()
        return GLib.SOURCE_REMOVE

    def _set_ready(self) -> None:
        if self._ready:
            return
        self._ready = True
        waiting, self._waiting = self._waiting, []
        for answer in waiting:
            answer()

    def _shell_changed(self) -> None:
        shell = None
        if self._proxy is not None and self._proxy.get_name_owner() is not None:
            shell = {}
            for name in ("Presentation", "Posture", "InputCapabilities", "DesktopOutputs"):
                value = self._proxy.get_cached_property(name)
                if value is not None:
                    shell[name] = value.unpack()
        self.update(shell=shell)

    def _bars_changed(self, _monitor, _file, _other, event) -> None:
        if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                     Gio.FileMonitorEvent.DELETED, Gio.FileMonitorEvent.RENAMED,
                     Gio.FileMonitorEvent.MOVED_IN):
            self.update(bars=read_bars(self._bars_path))

    def update(self, *, shell: Any = ..., bars: Any = ...) -> None:
        """Take new host state and emit SettingChanged for every key that
        changed. A key that disappears is not announced: the portal has no
        removal signal, and readers keep their fallback for it."""
        if shell is not ...:
            self._shell = shell
        if bars is not ...:
            self._bars = bars
        settings = presentation_settings(self._shell, self._bars)
        previous, self._settings = self._settings, settings
        for key, value in settings.items():
            if previous.get(key) is None or not previous[key].equal(value):
                self._connection.emit_signal(
                    None, self._path, "org.freedesktop.impl.portal.Settings", "SettingChanged",
                    GLib.Variant("(ssv)", (NAMESPACE, key, value)))

    @property
    def settings(self) -> dict[str, GLib.Variant]:
        return dict(self._settings)

    # -- Interface --------------------------------------------------------

    def _get(self, _connection, _sender, _path, _interface, prop):
        return GLib.Variant("u", 1) if prop == "version" else None

    def _call(self, _connection, _sender, _path, _interface, method, parameters,
              invocation) -> None:
        if method == "ReadAll":
            (patterns,) = parameters.unpack()
            answer = lambda: self._answer_read_all(invocation, patterns)  # noqa: E731
        elif method == "Read":
            namespace, key = parameters.unpack()
            answer = lambda: self._answer_read(invocation, namespace, key)  # noqa: E731
        else:
            invocation.return_error_literal(
                Gio.dbus_error_quark(), Gio.DBusError.UNKNOWN_METHOD, method)
            return
        if self._ready:
            answer()
        else:
            self._waiting.append(answer)

    def _answer_read(self, invocation, namespace: str, key: str) -> None:
        value = self._settings.get(key) if namespace == NAMESPACE else None
        if value is None:
            invocation.return_dbus_error(NOT_FOUND, "Requested setting not found")
        else:
            invocation.return_value(GLib.Variant("(v)", (value,)))

    def _answer_read_all(self, invocation, patterns: list[str]) -> None:
        result = {}
        if self._settings and namespace_requested(patterns):
            result[NAMESPACE] = self._settings
        invocation.return_value(GLib.Variant("(a{sa{sv}})", (result,)))
