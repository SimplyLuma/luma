# SPDX-License-Identifier: MPL-2.0
"""Mutter DisplayConfig: snapshots, "optimize for the receiver", extend placement, restore.

The layout arithmetic is pure (tested without a compositor). `DisplayConfig`
talks to org.gnome.Mutter.DisplayConfig. Every change luma-cast makes is
applied with the TEMPORARY method, so nothing is written to monitors.xml and
no "Keep these settings?" confirmation appears; the snapshot taken before the
first change is what gets restored.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

TEMPORARY = 1
LAYOUT_LOGICAL = 1
LAYOUT_PHYSICAL = 2


@dataclass
class Mode:
    id: str
    width: int
    height: int
    refresh: float
    preferred_scale: float
    scales: list[float]
    current: bool
    preferred: bool


@dataclass
class Monitor:
    connector: str
    vendor: str
    product: str
    serial: str
    modes: list[Mode]
    builtin: bool
    display_name: str
    virtual: bool = False

    @property
    def identity(self) -> list[str]:
        return [self.connector, self.vendor, self.product, self.serial]

    def current_mode(self) -> Mode | None:
        return next((m for m in self.modes if m.current), None)


@dataclass
class LogicalMonitor:
    x: int
    y: int
    scale: float
    transform: int
    primary: bool
    connectors: list[str]


@dataclass
class State:
    serial: int
    monitors: dict[str, Monitor]
    logical: list[LogicalMonitor]
    layout_mode: int = LAYOUT_LOGICAL
    can_change_layout_mode: bool = False
    global_scale_required: bool = False
    extra: dict = field(default_factory=dict)

    def primary(self) -> LogicalMonitor | None:
        return next((lm for lm in self.logical if lm.primary), self.logical[0] if self.logical else None)

    def logical_for(self, connector: str) -> LogicalMonitor | None:
        return next((lm for lm in self.logical if connector in lm.connectors), None)

    def logical_size(self, lm: LogicalMonitor, mode: Mode | None = None) -> tuple[int, int]:
        monitor = self.monitors[lm.connectors[0]]
        mode = mode or monitor.current_mode()
        if mode is None:
            return (0, 0)
        width, height = mode.width, mode.height
        if lm.transform % 2 == 1:  # 90 / 270 degrees
            width, height = height, width
        if self.layout_mode == LAYOUT_LOGICAL:
            return (round(width / lm.scale), round(height / lm.scale))
        return (width, height)


def parse_state(value) -> State:
    """value: the unpacked (ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv}) reply."""
    serial, monitors_raw, logical_raw, properties = value
    monitors = {}
    for (connector, vendor, product, serial_no), modes_raw, props in monitors_raw:
        modes = []
        for mode_id, width, height, refresh, preferred_scale, scales, mode_props in modes_raw:
            modes.append(Mode(mode_id, width, height, refresh, preferred_scale, list(scales),
                              bool(mode_props.get("is-current", False)),
                              bool(mode_props.get("is-preferred", False))))
        monitors[connector] = Monitor(
            connector, vendor, product, serial_no, modes, bool(props.get("is-builtin", False)),
            str(props.get("display-name", connector)))
    logical = []
    for x, y, scale, transform, primary, members, _props in logical_raw:
        logical.append(LogicalMonitor(x, y, scale, transform, bool(primary), [m[0] for m in members]))
    return State(
        serial, monitors, logical,
        layout_mode=int(properties.get("layout-mode", LAYOUT_LOGICAL)),
        can_change_layout_mode=bool(properties.get("supports-changing-layout-mode", False)),
        global_scale_required=bool(properties.get("global-scale-required", False)))


# -- snapshots ---------------------------------------------------------------------------

def snapshot(state: State, exclude: set[str] | None = None) -> dict:
    """Everything needed to put the displays back exactly, as JSON-able data.

    `exclude` names monitors luma-cast itself created (the extend virtual
    monitor); they are never part of what gets restored.
    """
    exclude = set(exclude or ())
    logical = []
    for lm in state.logical:
        members = []
        for connector in lm.connectors:
            monitor = state.monitors[connector]
            if connector in exclude:
                continue
            mode = monitor.current_mode()
            if mode is None:
                continue
            members.append({"connector": connector, "mode": mode.id, "identity": monitor.identity})
        if members:
            logical.append({"x": lm.x, "y": lm.y, "scale": lm.scale, "transform": lm.transform,
                            "primary": lm.primary, "monitors": members})
    return {"version": 1, "layout-mode": state.layout_mode, "exclude": sorted(exclude),
            "can-change-layout-mode": state.can_change_layout_mode, "logical": logical}


def snapshot_matches(snap: dict, state: State) -> bool:
    """The same physical monitors are connected (a restore would make sense)."""
    exclude = set(snap.get("exclude", []))
    wanted = sorted(tuple(m["identity"]) for lm in snap.get("logical", []) for m in lm["monitors"])
    present = sorted(tuple(m.identity) for c, m in state.monitors.items() if c not in exclude)
    return wanted == present


def excluded_present(snap: dict, state: State) -> bool:
    return any(c in state.monitors for c in snap.get("exclude", []))


def snapshot_equals_state(snap: dict, state: State) -> bool:
    return snapshot(state, set(snap.get("exclude", [])))["logical"] == snap.get("logical")


def apply_arguments_from_snapshot(snap: dict) -> tuple[list, dict]:
    logical = [(lm["x"], lm["y"], lm["scale"], lm["transform"], lm["primary"],
                [(m["connector"], m["mode"], {}) for m in lm["monitors"]])
               for lm in snap["logical"]]
    properties = {}
    if snap.get("can-change-layout-mode"):
        properties["layout-mode"] = snap["layout-mode"]
    return logical, properties


def dumps(snap: dict) -> str:
    return json.dumps(snap, indent=1, sort_keys=True)


# -- optimize for the receiver -----------------------------------------------------------

def choose_mode_for_receiver(monitor: Monitor, receiver_width: int, receiver_height: int) -> Mode | None:
    """The mode that best fills a receiver: same aspect first, then closest size.

    Returns None when no mode is closer in aspect than the current one (nothing
    to gain by changing the laptop).
    """
    if not receiver_width or not receiver_height or not monitor.modes:
        return None
    target_aspect = receiver_width / receiver_height
    current = monitor.current_mode()
    current_refresh = current.refresh if current else 60.0

    def aspect_error(mode: Mode) -> float:
        return abs((mode.width / mode.height) / target_aspect - 1.0)

    def key(mode: Mode):
        error = round(aspect_error(mode), 3)
        exact = error <= 0.012
        area_ratio = (mode.width * mode.height) / (receiver_width * receiver_height)
        # Prefer the receiver's own size, then the largest not above it, then the smallest above.
        size_rank = (0, 0.0) if (mode.width, mode.height) == (receiver_width, receiver_height) else (
            (1, -area_ratio) if area_ratio <= 1.0 else (2, area_ratio))
        refresh_rank = abs(mode.refresh - min(current_refresh, 60.0))
        return (0 if exact else 1, error if not exact else 0.0, size_rank, refresh_rank)

    best = min(monitor.modes, key=key)
    if current is not None and aspect_error(best) >= aspect_error(current) - 0.005:
        return None
    return best


def pick_scale(mode: Mode, old_scale: float, old_mode: Mode | None) -> float:
    """Keep things about the same physical size on the laptop after a mode change."""
    scales = sorted(mode.scales) or [1.0]
    if old_mode is None:
        wanted = mode.preferred_scale or 1.0
    else:
        wanted = old_scale * (mode.width / old_mode.width)
    wanted = max(wanted, 1.0)
    return min(scales, key=lambda s: (abs(s - wanted), -s))


def _layout(state: State, lm: LogicalMonitor, mode_by_connector: dict[str, str], scale: float) -> tuple[int, int]:
    monitor = state.monitors[lm.connectors[0]]
    mode_id = mode_by_connector.get(monitor.connector)
    mode = next((m for m in monitor.modes if m.id == mode_id), None) or monitor.current_mode()
    width, height = (mode.width, mode.height) if mode else (0, 0)
    if lm.transform % 2 == 1:
        width, height = height, width
    if state.layout_mode == LAYOUT_LOGICAL:
        return round(width / scale), round(height / scale)
    return width, height


def optimized_arguments(state: State, connector: str, mode: Mode) -> tuple[list, dict]:
    """ApplyMonitorsConfig arguments with `connector` in `mode`, neighbours kept adjacent."""
    target = state.logical_for(connector)
    if target is None:
        raise ValueError(f"{connector} is not in the current layout")
    monitor = state.monitors[connector]
    old_mode = monitor.current_mode()
    old_w, old_h = state.logical_size(target)
    new_scale = pick_scale(mode, target.scale, old_mode) if state.layout_mode == LAYOUT_LOGICAL else target.scale
    if state.global_scale_required:
        new_scale = target.scale if target.scale in mode.scales else new_scale
    modes = {c: m.current_mode().id for c, m in state.monitors.items() if m.current_mode()}
    for c in target.connectors:
        modes[c] = mode.id
    new_w, new_h = _layout(state, target, modes, new_scale)
    dx, dy = new_w - old_w, new_h - old_h
    logical = []
    for lm in state.logical:
        x, y, scale = lm.x, lm.y, lm.scale
        if lm is target:
            scale = new_scale
        else:
            if x >= target.x + old_w:
                x += dx
            if y >= target.y + old_h:
                y += dy
            if state.global_scale_required:
                scale = new_scale
        members = [(c, modes[c], {}) for c in lm.connectors if c in modes]
        if members:
            logical.append((x, y, scale, lm.transform, lm.primary, members))
    properties = {"layout-mode": state.layout_mode} if state.can_change_layout_mode else {}
    return _normalize_origin(logical), properties


def extend_arguments(state: State, virtual_connector: str) -> tuple[list, dict] | None:
    """Place the virtual monitor to the right of the primary one; shift monitors in the way."""
    virtual = state.monitors.get(virtual_connector)
    primary = state.primary()
    if virtual is None or primary is None or virtual_connector in primary.connectors:
        return None
    vmode = virtual.current_mode() or (virtual.modes[0] if virtual.modes else None)
    if vmode is None:
        return None
    pw, ph = state.logical_size(primary)
    new_x, new_y = primary.x + pw, primary.y
    vwidth = vmode.width if state.layout_mode == LAYOUT_PHYSICAL else vmode.width  # scale 1
    logical = []
    for lm in state.logical:
        if virtual_connector in lm.connectors:
            continue
        x = lm.x + vwidth if lm.x >= new_x else lm.x
        members = [(c, state.monitors[c].current_mode().id, {}) for c in lm.connectors
                   if state.monitors[c].current_mode()]
        logical.append((x, lm.y, lm.scale, lm.transform, lm.primary, members))
    logical.append((new_x, new_y, 1.0, 0, False, [(virtual_connector, vmode.id, {})]))
    properties = {"layout-mode": state.layout_mode} if state.can_change_layout_mode else {}
    return _normalize_origin(logical), properties


def _normalize_origin(logical: list) -> list:
    if not logical:
        return logical
    min_x = min(lm[0] for lm in logical)
    min_y = min(lm[1] for lm in logical)
    return [(x - min_x, y - min_y, *rest) for x, y, *rest in logical]


def letterbox(source_w: int, source_h: int, out_w: int, out_h: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the source fitted inside the output, centred, even sizes."""
    if not source_w or not source_h:
        return (0, 0, out_w, out_h)
    scale = min(out_w / source_w, out_h / source_h)
    w = min(out_w, max(2, int(round(source_w * scale / 2)) * 2))
    h = min(out_h, max(2, int(round(source_h * scale / 2)) * 2))
    return ((out_w - w) // 2, (out_h - h) // 2, w, h)


# -- D-Bus -----------------------------------------------------------------------------------

class DisplayConfig:
    """Synchronous client; calls are short and happen at session start and stop."""

    BUS_NAME = "org.gnome.Mutter.DisplayConfig"
    PATH = "/org/gnome/Mutter/DisplayConfig"

    def __init__(self, connection=None) -> None:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
        self._Gio = Gio
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def _call(self, method, parameters=None, reply_type=None, timeout=10000):
        from gi.repository import GLib
        return self.connection.call_sync(
            self.BUS_NAME, self.PATH, self.BUS_NAME, method, parameters,
            GLib.VariantType.new(reply_type) if reply_type else None,
            self._Gio.DBusCallFlags.NONE, timeout, None)

    def state(self) -> State:
        reply = self._call("GetCurrentState", None,
                           "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})")
        return parse_state(reply.unpack())

    def apply(self, serial: int, logical: list, properties: dict) -> None:
        from gi.repository import GLib
        props = {k: GLib.Variant("u", int(v)) for k, v in properties.items()}
        variant_logical = [(int(x), int(y), float(scale), int(transform), bool(primary),
                            [(c, m, {}) for c, m, _p in members])
                           for x, y, scale, transform, primary, members in logical]
        parameters = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, TEMPORARY, variant_logical, props))
        self._call("ApplyMonitorsConfig", parameters)

    def restore(self, snap: dict) -> bool:
        """Apply a snapshot if the same monitors are present and it differs. True if applied."""
        state = self.state()
        if not snapshot_matches(snap, state) or snapshot_equals_state(snap, state):
            return False
        logical, properties = apply_arguments_from_snapshot(snap)
        self.apply(state.serial, logical, properties)
        return True
