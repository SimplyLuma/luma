#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Stands in for luma-connect-syncd and luma-hop-auth on one of the rig's computers. The offers go through files in
/w/out, as they would through the Hub; the password is a word made for this run."""
import json, os, socket, sys, threading
from pathlib import Path
from gi.repository import Gio, GLib

ME, OUT = sys.argv[1], Path("/w/out")
NAMES = {"pc": "Gaming PC", "surface": "Surface"}
XML = """<node><interface name='org.projectluma.ConnectSync1'>
<method name='GetState'><arg type='s' direction='out'/></method><method name='ListDevices'><arg type='s' direction='out'/></method>
<method name='BorrowPeers'><arg type='s' direction='out'/></method>
<method name='PublishBorrowOffer'><arg type='u' direction='in'/><arg type='ay' direction='in'/><arg type='s' direction='out'/></method>
</interface></node>"""


def members():
    gone = OUT / "removed"
    return [d for d in NAMES if not (gone.exists() and d in gone.read_text().split())]


def call(_c, _s, _p, _i, method, args, inv):
    if method == "PublishBorrowOffer":
        port, key = args.unpack()
        ip = (OUT / f"{ME}.ip").read_text().strip()
        import base64
        (OUT / f"{ME}.offer").write_text(json.dumps({"device": ME, "name": NAMES[ME], "class": "computer", "addresses": [ip], "port": port,
                                                     "key": base64.b64encode(bytes(key)).decode()}))
        value = "ok"
    elif method == "GetState":
        value = json.dumps({"this_device": ME, "device_name": NAMES[ME], "attention": None})
    elif method == "ListDevices":
        value = json.dumps([{"device": d, "state": "member", "this_device": d == ME} for d in members()])
    else:
        value = json.dumps([json.loads((OUT / f"{d}.offer").read_text()) for d in members() if d != ME and (OUT / f"{d}.offer").exists()])
    inv.return_value(GLib.Variant("(s)", (value,)))


def auth():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    s.bind("/tmp/state/auth.sock")
    s.listen(4)
    wrong = 0
    while True:
        c, _ = s.accept()
        head, _, secret = c.recv(4096).partition(b"\n\n")
        ok = secret.decode() == os.environ.get("RIG_PASSWORD", "rig") and head.startswith(b"op=check\n")
        wrong = 0 if ok and wrong < 5 else wrong + 1
        c.send(b"result=locked-out\n" if wrong >= 5 else b"result=ok\n" if ok else b"result=wrong\n")
        c.close()


bus = Gio.bus_get_sync(Gio.BusType.SESSION)
bus.register_object("/org/projectluma/ConnectSync1", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, None, None)
Gio.bus_own_name_on_connection(bus, "org.projectluma.ConnectSync1", 0, None, None)
threading.Thread(target=auth, daemon=True).start()
GLib.MainLoop().run()
