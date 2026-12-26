#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The cable between the two VMs (QEMU's socket netdev is one TCP stream), with a delay: milliseconds for each way in the file `delay`
beside the VMs, read again twice a second. wire.py LISTEN CONNECT DELAYFILE"""
import asyncio, sys

delay = 0.0
async def watch(path):
    global delay
    while True:
        try: delay = float(open(path).read()) / 1000
        except (OSError, ValueError): delay = 0.0
        await asyncio.sleep(.5)

async def way(r, w):
    q, loop = asyncio.Queue(), asyncio.get_running_loop()
    async def out():
        while (item := await q.get()) is not None:
            wait = item[0] - loop.time()
            if wait > 0: await asyncio.sleep(wait)
            w.write(item[1])
        w.close()
    t = asyncio.create_task(out())
    while data := await r.read(65536): q.put_nowait((loop.time() + delay, data))
    q.put_nowait(None); await t

async def main(listen, to, path):
    async def one(r, w):
        a, b = await asyncio.open_connection("127.0.0.1", int(to))
        for s in (w, b): s.get_extra_info("socket").setsockopt(6, 1, 1)
        await asyncio.gather(way(r, b), way(a, w), return_exceptions=True)
    asyncio.create_task(watch(path)); s = await asyncio.start_server(one, "127.0.0.1", int(listen)); await s.serve_forever()
asyncio.run(main(*sys.argv[1:]))
