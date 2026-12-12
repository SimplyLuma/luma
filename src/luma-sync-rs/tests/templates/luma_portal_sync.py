# SPDX-License-Identifier: Apache-2.0
#
# A python-dbusmock template that stands in for the org.projectluma.portal.Sync portal (the app side of
# xdg-desktop-portal patch 0006), keeping one in-memory zone store. It answers in the shapes
# luma-connect-syncd's apps_api/dbus.py sends (v_record, v_result, v_lease, v_status), so client libraries can
# be tested without Luma:
#
#   dbus-run-session --config-file=tests/session.conf -- \
#       python3 -m dbusmock --session --template tests/templates/luma_portal_sync.py
#
# Saving a record named "quota" answers org.projectluma.portal.Sync.Error.Quota, and a classes option answers
# NotSupported, as the service does. Reading a record named "slow" takes a second.

import os
import tempfile
import time
import uuid

import dbus
import dbus.service

BUS_NAME = "org.freedesktop.portal.Desktop"
MAIN_OBJ = "/org/freedesktop/portal/desktop"
MAIN_IFACE = "org.projectluma.portal.Sync"
SYSTEM_BUS = False
ERROR = "org.projectluma.portal.Sync.Error"

STORE = {}  # (zone, name) -> {"version", "value", "time_ms", "assets": {name: bytes}}
LEASES = {}  # (zone, name) -> until_ms
SUBSCRIBED = set()  # zones


def load(mock, parameters):
    mock.AddProperty(MAIN_IFACE, "version", dbus.UInt32(1))


def _error(kind, message):
    return dbus.exceptions.DBusException(message, name=f"{ERROR}.{kind}")


def _device():
    return dbus.Dictionary(
        {"handle": "d1", "name": "Test desk", "class": "computer", "mine": dbus.Boolean(True)}, signature="sv"
    )


def _record(zone, name):
    item = STORE.get((zone, name))
    if item is None:
        return dbus.Dictionary(
            {"name": name, "version": "", "value": dbus.ByteArray(b""), "time_ms": dbus.Int64(0),
             "flags": dbus.UInt32(1), "assets": dbus.Array([], signature="a{sv}"),
             "siblings": dbus.Array([], signature="a{sv}")},
            signature="sv",
        )
    assets = [
        dbus.Dictionary({"name": n, "size": dbus.UInt64(len(b)), "flags": dbus.UInt32(2)}, signature="sv")
        for n, b in sorted(item["assets"].items())
    ]
    return dbus.Dictionary(
        {"name": name, "version": item["version"], "value": dbus.ByteArray(item["value"]),
         "time_ms": dbus.Int64(item["time_ms"]), "flags": dbus.UInt32(32), "writer": _device(),
         "assets": dbus.Array(assets, signature="a{sv}"), "siblings": dbus.Array([], signature="a{sv}")},
        signature="sv",
    )


def _result(zone, name, outcome):
    return dbus.Dictionary({"name": name, "outcome": outcome, "record": _record(zone, name)}, signature="sv")


def _write(zone, name, value, assets=None):
    old = STORE.get((zone, name), {})
    STORE[(zone, name)] = {"version": uuid.uuid4().hex, "value": bytes(value), "time_ms": 1765400640000,
                           "assets": dict(old.get("assets", {}), **(assets or {}))}


def _check(options):
    if "classes" in options:
        raise _error("NotSupported", "Limiting a zone to device classes isn't available yet.")


@dbus.service.method(MAIN_IFACE, in_signature="", out_signature="a{sv}")
def GetStatus(self):
    return dbus.Dictionary(
        {"status": "available", "device": _device(), "device_class": "computer",
         "usage": dbus.Dictionary({"record_bytes": dbus.Int64(len(STORE) * 1024), "outbox_bytes": dbus.Int64(0),
                                   "limited_by": ""}, signature="sv"),
         "limits": dbus.Dictionary({"record_bytes": dbus.Int64(100 * 1000 ** 2),
                                    "outbox_bytes": dbus.Int64(64 * 1000 ** 2)}, signature="sv"),
         "labels": dbus.Array(["saves", "counter"], signature="s"),
         "zones": dbus.Dictionary({"saves": "available"}, signature="sv")},
        signature="sv",
    )


@dbus.service.method(MAIN_IFACE, in_signature="as", out_signature="")
def Subscribe(self, zones):
    SUBSCRIBED.update(str(z) for z in zones)


@dbus.service.method("org.projectluma.Test", in_signature="s", out_signature="b")
def Nudge(self, zone):
    """For the tests: sends Changed for a zone somebody subscribed to."""
    if zone in SUBSCRIBED:
        details = dbus.Dictionary({"siblings": dbus.Array(["slot1"], signature="s")}, signature="sv")
        self.EmitSignal(MAIN_IFACE, "Changed", "sa{sv}", [zone, details])
    return zone in SUBSCRIBED


@dbus.service.method(MAIN_IFACE, in_signature="sa(says)a{sv}", out_signature="aa{sv}")
def Save(self, zone, records, options):
    _check(options)
    out = []
    for name, value, base in records:
        if name == "quota":
            raise _error("Quota", "record_bytes: This app's records are using all their space.")
        current = STORE.get((zone, name), {}).get("version", "")
        if base != current and options.get("on_conflict", "keep-both") == "fail":
            out.append(_result(zone, name, "conflict"))
            continue
        _write(zone, name, value)
        out.append(_result(zone, name, "saved" if base == current else "kept-both"))
    return out


@dbus.service.method(MAIN_IFACE, in_signature="sa(ss)a{sv}", out_signature="aa{sv}")
def Delete(self, zone, records, options):
    _check(options)
    out = []
    for name, base in records:
        if STORE.get((zone, name), {}).get("version", "") != base:
            out.append(_result(zone, name, "conflict"))
            continue
        STORE.pop((zone, name), None)
        out.append(_result(zone, name, "saved"))
    return out


@dbus.service.method(MAIN_IFACE, in_signature="ssa{sv}", out_signature="aa{sv}sb")
def FetchChanges(self, zone, token, options):
    _check(options)
    names = sorted(n for z, n in STORE if z == zone)
    limit = int(options.get("limit", 200))
    records = [_record(zone, n) for n in names[:limit]]
    return dbus.Array(records, signature="a{sv}"), "v2.test.1", len(names) > limit


@dbus.service.method(MAIN_IFACE, in_signature="ss", out_signature="ba{sv}")
def Get(self, zone, name):
    if name == "slow":
        time.sleep(1)
    found = (zone, name) in STORE
    return found, _record(zone, name) if found else dbus.Dictionary({}, signature="sv")


@dbus.service.method(MAIN_IFACE, in_signature="ssu", out_signature="aa{sv}s")
def List(self, zone, after, limit):
    names = sorted(n for z, n in STORE if z == zone and n > after)
    return dbus.Array([_record(zone, n) for n in names], signature="a{sv}"), ""


@dbus.service.method(MAIN_IFACE, in_signature="ssshsa{sv}", out_signature="a{sv}")
def PutAsset(self, zone, record, name, fd, base, options):
    _check(options)
    fd = fd.take()
    try:
        data = os.pread(fd, 64 << 20, 0)
    finally:
        os.close(fd)
    item = STORE.get((zone, record))
    if item is None or item["version"] != base:
        return _result(zone, record, "conflict")
    _write(zone, record, item["value"], {name: data})
    return _result(zone, record, "saved")


@dbus.service.method(MAIN_IFACE, in_signature="ssss", out_signature="a{sv}")
def RemoveAsset(self, zone, record, name, base):
    item = STORE.get((zone, record))
    if item is None or item["version"] != base:
        return _result(zone, record, "conflict")
    assets = dict(item["assets"])
    assets.pop(name, None)
    _write(zone, record, item["value"])
    STORE[(zone, record)]["assets"] = assets
    return _result(zone, record, "saved")


@dbus.service.method(MAIN_IFACE, in_signature="ssss", out_signature="sa{sv}")
def OpenAsset(self, zone, record, name, version):
    if name == "remote":
        return "not-here", dbus.Dictionary({"where": "On Living room TV · offline"}, signature="sv")
    data = STORE.get((zone, record), {}).get("assets", {}).get(name)
    if data is None:
        return "gone", dbus.Dictionary({}, signature="sv")
    with tempfile.TemporaryFile() as f:
        f.write(data)
        f.seek(0)
        fd = os.dup(f.fileno())
    return "here", dbus.Dictionary({"fd": dbus.types.UnixFd(fd), "size": dbus.Int64(len(data))}, signature="sv")


def _place(zone, record, name):
    if name == "remote":
        return "not-here", dbus.Dictionary({"where": "On Living room TV · offline"}, signature="sv")
    here = name in STORE.get((zone, record), {}).get("assets", {})
    return "here" if here else "gone", dbus.Dictionary({}, signature="sv")


@dbus.service.method(MAIN_IFACE, in_signature="sss", out_signature="sa{sv}")
def RequestAsset(self, zone, record, name):
    return _place(zone, record, name)


@dbus.service.method(MAIN_IFACE, in_signature="sssb", out_signature="sa{sv}")
def PinAsset(self, zone, record, name, pinned):
    return _place(zone, record, name)


@dbus.service.method(MAIN_IFACE, in_signature="sss", out_signature="sa{sv}")
def EvictAsset(self, zone, record, name):
    return _place(zone, record, name)


def _lease(zone, record):
    until = LEASES.get((zone, record), 0)
    out = {"record": record, "until_ms": dbus.Int64(until), "mine": dbus.Boolean(bool(until)),
           "active": dbus.Boolean(bool(until))}
    if until:
        out["holder"] = _device()
    return dbus.Dictionary(out, signature="sv")


@dbus.service.method(MAIN_IFACE, in_signature="ssub", out_signature="a{sv}")
def Lease(self, zone, record, seconds, take_over):
    LEASES[(zone, record)] = 1765400640000 + seconds * 1000
    return _lease(zone, record)


@dbus.service.method(MAIN_IFACE, in_signature="ss", out_signature="a{sv}")
def Release(self, zone, record):
    LEASES.pop((zone, record), None)
    return _lease(zone, record)


@dbus.service.method(MAIN_IFACE, in_signature="ss", out_signature="a{sv}")
def GetLease(self, zone, record):
    return _lease(zone, record)


@dbus.service.method(MAIN_IFACE, in_signature="sss", out_signature="a{sv}")
def ResolveSiblings(self, zone, record, keep):
    if STORE.get((zone, record), {}).get("version") != keep:
        return _result(zone, record, "conflict")
    return _result(zone, record, "saved")


@dbus.service.method(MAIN_IFACE, in_signature="s", out_signature="")
def DeleteZone(self, zone):
    for key in [k for k in STORE if k[0] == zone]:
        del STORE[key]
