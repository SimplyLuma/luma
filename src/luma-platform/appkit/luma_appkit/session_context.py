# SPDX-License-Identifier: Apache-2.0
"""One asynchronous session context subscription per native application."""
import weakref

from gi.repository import Gdk, Gio, GLib

from .context import AppContext, InputMode, PresentationMode, context_from_session, _set_session_context

_broker = None

PRESENTATION_NAMESPACE = "org.projectluma.presentation"


def session_facts(portal, shell):
    """The session as (mode, capabilities, posture, status, gesture, outputs), or None.

    Sources in order (ADR-058): the Settings portal's
    org.projectluma.presentation keys, which a sandboxed app reads without a
    talk-name; then ShellState1's properties (host apps without the portal);
    None leaves the environment's context. Both arguments map names to
    unpacked values, or are None when the source has not answered.
    """
    portal = portal or {}
    if portal.get("presentation") in {"desktop", "tablet", "mobile"}:
        touch = portal.get("touchscreen")
        if type(touch) is not bool and shell is not None:
            touch = (shell.get("InputCapabilities") or {}).get("touchscreen")
        return (portal["presentation"],
                {"touchscreen": touch} if type(touch) is bool else {},
                portal.get("mode"),
                portal.get("status-height", 0), portal.get("gesture-height", 0),
                portal.get("desktop-outputs") or ())
    if shell is not None and shell.get("Presentation") is not None:
        return (shell["Presentation"], shell.get("InputCapabilities") or {},
                shell.get("Posture"), 0, 0, shell.get("DesktopOutputs") or ())
    return None


def _apply_window_context(window, context):
    """Apply the shared window frame policy without replacing app content.

    TV posture drops the title row (the shell runs the window full screen,
    without chrome) but is not a phone: presentation still decides that.
    """
    window.context = context
    phone = context.presentation is not PresentationMode.WINDOWED
    decorated = not phone and not context.tv
    window.phone_device = phone
    window.set_decorated(decorated)
    window.title_bar.set_visible(decorated)
    window.title_bar.set_can_target(decorated)
    window.identity.set_visible(decorated)
    if window.window_controls is not None:
        window.window_controls.set_visible(decorated)
    window._toolbar_view.set_extend_content_to_top_edge(not decorated)
    # Mobile maximizes an ordinary window into the work area below the Shell's
    # status bar, which reserves that edge: the frame must not reserve it again.
    # Tablet maximizes too, but its work area is the whole screen, under the bar.
    reserved = phone and not context.tv and context.device_class != "tablet" and window.is_maximized()
    for name, enabled in (("lumaui-phone-device", phone),
                          ("lumaui-status-reserved", reserved),
                          # Full screen drops the handheld frame only where it is the app's own request.
                          ("lumaui-client-fullscreen", phone and not context.tv and context.client_fullscreen),
                          # Beside another display the Shell gives a maximized window its whole display:
                          # a shadow would fall on the next one, and put the window there too.
                          ("lumaui-fills-display", bool(context.desktop_outputs) and window.is_maximized()),
                          ("lumaui-tv", context.tv),
                          ("lumaui-tablet-mode", context.device_class == "tablet"),
                          ("luma-touch", context.input_mode is InputMode.TOUCH)):
        (window.add_css_class if enabled else window.remove_css_class)(name)


class WindowOutputs:
    """The displays a window is on, for the form it takes there."""

    def __init__(self, window, changed):
        self._changed = changed
        self._monitors = {}
        self._on = None
        self._surface = None
        self._signals = []
        window.connect("realize", self._realized)
        window.connect("unrealize", self._unrealized)
        if window.get_realized():
            self._realized(window)

    @property
    def connectors(self):
        """The connector of the one it belongs to, or None for a window that
        is about to appear and that the Shell did not open maximized, as it
        does in Tablet.

        A window belongs to one display until it has left it: its shadow, which
        depends on its form, can reach the next one. Between two displays it is
        on neither and keeps the last."""
        # An unplugged display need not be left.
        present = [name for monitor, name in self._monitors.items() if monitor.is_valid()]
        if present and self._on not in present:
            self._on = present[0]
        if self._on is not None:
            return {self._on}
        # No state is no configure yet: nothing is known.
        state = self._surface.get_state() if self._surface is not None else 0
        filled = Gdk.ToplevelState.FULLSCREEN | Gdk.ToplevelState.MAXIMIZED
        return None if state and not state & filled else set()

    def _realized(self, window):
        self._surface = window.get_surface()
        self._signals = [self._surface.connect("enter-monitor", self._entered),
                         self._surface.connect("leave-monitor", self._left),
                         self._surface.connect("notify::state", self._state_changed)]

    def _unrealized(self, _window):
        for identifier in self._signals:
            self._surface.disconnect(identifier)
        self._surface, self._signals = None, []
        self._monitors.clear()
        self._on = None

    def _state_changed(self, *_args):
        if self._on is None:
            self._changed()

    def _entered(self, _surface, monitor):
        self._monitors[monitor] = monitor.get_connector() or ""
        self._moved()

    def _left(self, _surface, monitor):
        self._monitors.pop(monitor, None)
        self._moved()

    def _moved(self):
        before = self._on
        if self.connectors != {before}:
            self._changed()


class SessionContext:
    def __init__(self):
        self.context = AppContext.from_environment()
        self._listeners = []
        self._proxy = None
        self._portal = None
        self._portal_settings = {}
        Gio.DBusProxy.new_for_bus(Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES, None,
            "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Settings", None, self._portal_ready)
        Gio.DBusProxy.new_for_bus(Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
            "org.project_luma.ShellState1", "/org/project_luma/ShellState1",
            "org.project_luma.ShellState1", None, self._ready)

    def watch(self, callback):
        reference = weakref.WeakMethod(callback)
        self._listeners.append(reference)
        callback(self.context)
        def unsubscribe():
            if reference in self._listeners:
                self._listeners.remove(reference)
        return unsubscribe

    def _ready(self, _source, result):
        try:
            self._proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except Exception:
            return  # Standalone apps keep their explicit environment context.
        self._proxy.connect("g-properties-changed", self._changed)
        self._changed()

    def _portal_ready(self, _source, result):
        try:
            self._portal = Gio.DBusProxy.new_for_bus_finish(result)
        except Exception:
            return
        # Subscribe before reading, so a change between the two is not lost.
        self._portal.connect("g-signal", self._portal_signal)
        self._portal.call("ReadAll", GLib.Variant("(as)", ([PRESENTATION_NAMESPACE],)),
                          Gio.DBusCallFlags.NONE, -1, None, self._portal_read)

    def _portal_read(self, proxy, result):
        try:
            (namespaces,) = proxy.call_finish(result).unpack()
        except Exception:
            return  # No portal, or one without Luma's backend: ShellState1 decides.
        keys = namespaces.get(PRESENTATION_NAMESPACE)
        if keys:
            self._portal_settings.update(keys)
            self._changed()

    def _portal_signal(self, _proxy, _sender, signal, parameters):
        if signal != "SettingChanged":
            return
        namespace, key, value = parameters.unpack()
        if namespace == PRESENTATION_NAMESPACE:
            self._portal_settings[key] = value
            self._changed()

    def _shell_properties(self):
        if self._proxy is None:
            return None
        values = {}
        for name in ("Presentation", "InputCapabilities", "Posture", "DesktopOutputs"):
            value = self._proxy.get_cached_property(name)
            if value is not None:
                values[name] = value.unpack()
        return values

    def _changed(self, *_args):
        facts = session_facts(self._portal_settings, self._shell_properties())
        if facts is None:
            return
        mode, capabilities, posture, status, gesture, outputs = facts
        context = context_from_session(self.context, mode, capabilities, posture,
                                       status_height=status, gesture_height=gesture,
                                       client_fullscreen=self._portal_settings.get("client-fullscreen") is True,
                                       desktop_outputs=outputs)
        if context == self.context:
            return
        self.context = context
        _set_session_context(context)
        self._listeners = [item for item in self._listeners if item() is not None]
        for item in self._listeners:
            callback = item()
            if callback is not None:
                callback(context)


def session_context():
    global _broker
    if _broker is None:
        _broker = SessionContext()
    return _broker
