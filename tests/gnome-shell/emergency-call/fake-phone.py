#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A phone's system bus for run.sh: ModemManager with one simulated modem and hostnamed's Chassis. It refuses to run on any bus but run.sh's private one, and
beside any modem device. LOG gets one line per CreateCall, Start and Hangup. Test control:
org.projectluma.TestPhone Set(key, value) on ModemManager's name.
"""
import glob
import os
import sys

from gi.repository import Gio, GLib

LOG, CHASSIS, MODEM = sys.argv[1], sys.argv[2], sys.argv[3] == "modem"
if "/emergency-test." not in os.environ.get("DBUS_SYSTEM_BUS_ADDRESS", ""):
    sys.exit("REFUSED: not the private bus of run.sh")
for pattern in ("/dev/wwan*", "/dev/cdc-wdm*", "/dev/ttyUSB*", "/dev/ttyACM*", "/sys/class/wwan/*"):
    if glob.glob(pattern):
        sys.exit("REFUSED: this machine has a modem")

MM, ROOT = "org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1"
XML = f"""<node>
<interface name="org.freedesktop.DBus.ObjectManager">
 <method name="GetManagedObjects"><arg type="a{{oa{{sa{{sv}}}}}}" direction="out"/></method>
 <signal name="InterfacesAdded"><arg type="o"/><arg type="a{{sa{{sv}}}}"/></signal>
 <signal name="InterfacesRemoved"><arg type="o"/><arg type="as"/></signal></interface>
<interface name="{MM}.Modem"><method name="Enable"><arg type="b" direction="in"/></method>
 <method name="SetPowerState"><arg type="u" direction="in"/></method></interface>
<interface name="{MM}.Modem.Voice">
 <method name="CreateCall"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
 <method name="DeleteCall"><arg type="o" direction="in"/></method></interface>
<interface name="{MM}.Call"><method name="Start"/><method name="Hangup"/>
 <property name="State" type="i" access="read"/><property name="Number" type="s" access="read"/>
 <property name="Direction" type="i" access="read"/>
 <signal name="StateChanged"><arg type="i"/><arg type="i"/><arg type="u"/></signal></interface>
<interface name="org.freedesktop.hostname1"><property name="Chassis" type="s" access="read"/></interface>
<interface name="org.projectluma.TestPhone">
 <method name="Set"><arg type="s" direction="in"/><arg type="i" direction="in"/></method></interface>
</node>"""
IFACES = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(XML).interfaces}
S = GLib.Variant
state = {"modem": 8, "sim": 1, "power": 3, "answer": 1, "deaf": 0, "present": int(MODEM)}
calls, numbers = {}, {}
bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def log(line):
    with open(LOG, "a") as file:
        file.write(line + "\n")


def modem():
    return {MM + ".Modem": {"State": S("i", state["modem"]), "PowerState": S("u", state["power"]),
                            "StateFailedReason": S("u", 0 if state["sim"] else 2),
                            "SignalQuality": S("(ub)", (70, True)),
                            "Sim": S("o", ROOT + "/SIM/0" if state["sim"] else "/")},
            MM + ".Modem.Modem3gpp": {"RegistrationState": S("u", 1 if state["modem"] >= 8 else 0),
                                      "OperatorCode": S("s", "26001" if state["modem"] >= 8 else "")},
            MM + ".Modem.Voice": {"Calls": S("ao", list(calls))}}


def move(path, value):
    if calls.get(path) in {None, 7}:
        return False
    old, calls[path] = calls[path], value
    bus.emit_signal(None, path, MM + ".Call", "StateChanged", S("(iiu)", (old, value, 0)))
    return False


def method(_bus, _sender, path, iface, name, args, answer):
    if name == "GetManagedObjects":
        objects = {ROOT + "/Modem/0": modem()} if state["present"] else {}
        return answer.return_value(S("(a{oa{sa{sv}}})", (objects,)))
    if name == "Set" and iface.endswith("TestPhone"):
        key, value = args.unpack()
        state[key] = value
        if key == "present":
            signal, body = ("InterfacesAdded", S("(oa{sa{sv}})", (ROOT + "/Modem/0", modem()))) if value else \
                ("InterfacesRemoved", S("(oas)", (ROOT + "/Modem/0", list(modem()))))
            bus.emit_signal(None, ROOT, "org.freedesktop.DBus.ObjectManager", signal, body)
    elif name == "CreateCall":
        number = args.unpack()[0]["number"]
        new = f"{ROOT}/Call/{len(calls)}"
        calls[new], numbers[new] = 0, number
        bus.register_object(new, IFACES[MM + ".Call"], method, get, None)
        log(f"create {number}")
        return answer.return_value(S("(o)", (new,)))
    elif name == "Start":
        log(f"start {numbers[path]}")
        calls[path] = 1
        GLib.timeout_add(700, move, path, 2)
        if state["answer"]:
            GLib.timeout_add(1600, move, path, 4)
    elif name == "Hangup":
        log(f"hangup {numbers[path]}")
        if not state["deaf"]:
            GLib.timeout_add(200, move, path, 7)
    elif name in {"Enable", "SetPowerState"}:
        log(f"{name} {args.unpack()[0]}")
        state.update(modem=8 if state["sim"] else state["modem"], power=3)
    answer.return_value(None)


def get(_bus, _sender, path, _iface, name):
    return {"State": lambda: S("i", calls[path]), "Number": lambda: S("s", numbers[path]),
            "Direction": lambda: S("i", 2),
            "Chassis": lambda: S("s", CHASSIS)}[name]()


for path, names in {ROOT: ["org.freedesktop.DBus.ObjectManager", "org.projectluma.TestPhone"],
                    ROOT + "/Modem/0": [MM + ".Modem", MM + ".Modem.Voice"],
                    "/org/freedesktop/hostname1": ["org.freedesktop.hostname1"]}.items():
    for name in names:
        bus.register_object(path, IFACES[name], method, get, None)
for name in (MM, "org.freedesktop.hostname1"):
    if bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                     S("(su)", (name, 4)), None, 0, 3000, None).unpack()[0] != 1:
        sys.exit(f"REFUSED: {name} belongs to somebody else on this bus")
GLib.MainLoop().run()
