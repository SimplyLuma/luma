#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Read-only probe of a Qualcomm Snapdragon Sensor Core (SSC).

Sends SUID lookups and attribute requests to the SSC QMI service (400) over
QRTR and prints every sensor the DSP has registered. It never enables a sensor
and needs no root: AF_QIPCRTR sockets are open to every user.

    ssc-probe.py                      # find the service, list all sensors
    ssc-probe.py --types accel gyro   # look up specific data types only
"""
import argparse
import select
import socket
import struct
import subprocess
import time

SSC_SERVICE = 400
QMI_REQ, QMI_RESP = 0, 2
SSC_CONTROL = 0x20
SUID_SENSOR = (0xABABABABABABABAB, 0xABABABABABABABAB)
MSG_SUID_REQ, MSG_SUID_EVENT = 512, 768
MSG_ATTR_REQ, MSG_ATTR_EVENT = 1, 128
ATTR_NAME, ATTR_VENDOR, ATTR_TYPE = 0, 1, 2


def varint(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def field(num, wire, val):
    key = varint((num << 3) | wire)
    if wire == 0:
        return key + varint(val)
    if wire == 1:
        return key + struct.pack("<Q", val)
    if wire == 5:
        return key + struct.pack("<I", val)
    return key + varint(len(val)) + val


def read_varint(buf, i):
    v = s = 0
    while True:
        b = buf[i]
        i += 1
        v |= (b & 0x7F) << s
        s += 7
        if not b & 0x80:
            return v, i


def decode(buf):
    i, out = 0, []
    while i < len(buf):
        key, i = read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            v, i = read_varint(buf, i)
        elif wire == 1:
            v, i = struct.unpack_from("<Q", buf, i)[0], i + 8
        elif wire == 5:
            v, i = struct.unpack_from("<I", buf, i)[0], i + 4
        elif wire == 2:
            n, i = read_varint(buf, i)
            v, i = buf[i:i + n], i + n
        else:
            raise ValueError("wire type %d" % wire)
        out.append((num, v))
    return out


def request(uid, msg_id, payload):
    low, high = uid
    return (field(1, 2, field(1, 1, low) + field(2, 1, high))
            + field(2, 5, msg_id)
            + field(3, 2, field(1, 0, 1) + field(2, 0, 0))
            + field(4, 2, field(2, 2, payload)))


def find_service():
    out = subprocess.run(["qrtr-lookup"], capture_output=True, text=True,
                         timeout=10).stdout
    for line in out.splitlines():
        cols = line.split()
        if len(cols) >= 5 and cols[0] == str(SSC_SERVICE):
            return int(cols[3]), int(cols[4])
    return None


class Ssc:
    def __init__(self, node, port):
        self.addr = (node, port)
        self.sock = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
        self.txn = 0

    def send(self, pb):
        self.txn += 1
        tlv = struct.pack("<BHH", 0x01, 2 + len(pb), len(pb)) + pb
        tlv += struct.pack("<BHB", 0x10, 1, 1)  # report type: large
        self.sock.sendto(struct.pack("<BHHH", QMI_REQ, self.txn, SSC_CONTROL,
                                     len(tlv)) + tlv, self.addr)

    def events(self, timeout=4.0):
        """Yield (suid, msg_id, payload) from indications until quiet."""
        end = time.time() + timeout
        while time.time() < end:
            if not select.select([self.sock], [], [], 0.5)[0]:
                continue
            data = self.sock.recv(65536)
            kind, _, _, length = struct.unpack_from("<BHHH", data)
            tlvs, p = {}, 7
            while p < 7 + length:
                t, n = struct.unpack_from("<BH", data, p)
                tlvs[t] = data[p + 3:p + 3 + n]
                p += 3 + n
            if kind == QMI_RESP:
                result, error = struct.unpack_from("<HH", tlvs[2])
                if result:
                    print("QMI error %d" % error)
                continue
            raw = tlvs.get(2, b"")
            if len(raw) >= 4 and struct.unpack_from("<I", raw)[0] == len(raw) - 4:
                pb = raw[4:]
            else:
                pb = raw[2:]
            top = decode(pb)
            uid = dict(decode(next(v for n, v in top if n == 1)))
            for num, ev in top:
                if num == 2:
                    e = dict(decode(ev))
                    yield (uid[1], uid[2]), e.get(1), e.get(3, b"")


def suid_lookup(ssc, types):
    for t in types:
        ssc.send(request(SUID_SENSOR, MSG_SUID_REQ, field(1, 2, t.encode())))
    found = {}
    for _, msg_id, payload in ssc.events():
        if msg_id != MSG_SUID_EVENT:
            continue
        ev = decode(payload)
        dtype = next(v for n, v in ev if n == 1).decode()
        found[dtype] = [(d[1], d[2]) for d in (dict(decode(v)) for n, v in ev if n == 2)]
    return found


def attributes(ssc, uids):
    for uid in uids:
        ssc.send(request(uid, MSG_ATTR_REQ, b""))
    out = {}
    for uid, msg_id, payload in ssc.events():
        if msg_id != MSG_ATTR_EVENT:
            continue
        attrs = {}
        for _, a in decode(payload):
            a = dict(decode(a))
            vals = [v.decode(errors="replace").rstrip("\0")
                    for _, d in decode(a.get(2, b""))
                    for n, v in decode(d) if n == 2]
            attrs[a.get(1, 0)] = ",".join(vals)
        out[uid] = attrs
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--node", type=int)
    ap.add_argument("--port", type=int)
    ap.add_argument("--types", nargs="*",
                    default=["accel", "gyro", "mag", "ambient_light",
                             "proximity", "registry", "device_orient"])
    args = ap.parse_args()
    if args.node is None or args.port is None:
        svc = find_service()
        if not svc:
            raise SystemExit("SSC service %d not on QRTR" % SSC_SERVICE)
        args.node, args.port = svc
    print("SSC service on node %d port %d" % (args.node, args.port))
    ssc = Ssc(args.node, args.port)
    found = suid_lookup(ssc, [""] + args.types)
    for t in args.types:
        print("%-16s %d" % (t, len(found.get(t, []))))
    every = found.get("", [])
    print("registered sensors: %d" % len(every))
    for uid, a in sorted(attributes(ssc, every).items(),
                         key=lambda kv: kv[1].get(ATTR_TYPE, "")):
        print("  %016x%016x  type=%-24s name=%s vendor=%s" % (
            uid[1], uid[0], a.get(ATTR_TYPE), a.get(ATTR_NAME), a.get(ATTR_VENDOR)))


if __name__ == "__main__":
    main()
