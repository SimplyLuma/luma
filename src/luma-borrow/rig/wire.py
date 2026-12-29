#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The cable between the two VMs of vms.sh, with a delay: wire.py FILE. FILE holds the milliseconds each way and may change.
One UDP packet is one Ethernet frame. (A TCP cable held small frames back for up to 40 ms: Nagle in one of the QEMUs.)
pc 2303 <-> 2305 [wire] 2306 <-> 2304 surface."""
import asyncio, socket, sys

delay = 0.0
async def watch(path):
    global delay
    while True:
        try: delay = float(open(path).read() or 0) / 1000
        except (OSError, ValueError): delay = 0.0
        await asyncio.sleep(.5)

class End(asyncio.DatagramProtocol):
    def __init__(self, to): self.to, self.other = ("127.0.0.1", to), None
    def connection_made(self, t):
        self.t = t
        for o in (socket.SO_SNDBUF, socket.SO_RCVBUF): t.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, o, 4 << 20)
    def datagram_received(self, data, _a):
        o = self.other
        if delay: asyncio.get_running_loop().call_later(delay, o.t.sendto, data, o.to)
        else: o.t.sendto(data, o.to)
    def error_received(self, e): pass

async def main(path):
    loop = asyncio.get_running_loop()
    (_, a), (_, b) = [await loop.create_datagram_endpoint(lambda to=to: End(to), local_addr=("127.0.0.1", at)) for at, to in ((2305, 2303), (2306, 2304))]
    a.other, b.other = b, a; await watch(path)
asyncio.run(main(sys.argv[1]))
