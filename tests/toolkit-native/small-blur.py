#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A blur drawn small looks like the large one scaled down, and doesn't cost as much.

GTK draws SVG icon files with cairo. The blur used to be computed in the
drawing's own pixels whatever size the icon had (patch 0020). No display.
"""
import time

import cairo
import gi

gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, Graphene, Gsk  # noqa: E402

SIDE = 1024


def rect(x, y, width, height):
    return Graphene.Rect().init(x, y, width, height)


def colour(text):
    value = Gdk.RGBA()
    assert value.parse(text)
    return value


def draw(node, pixels):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, pixels, pixels)
    context = cairo.Context(surface)
    context.scale(pixels / SIDE, pixels / SIDE)
    started = time.perf_counter()
    node.draw(context)
    surface.flush()
    return bytes(surface.get_data()), time.perf_counter() - started


def scaled_down(data, pixels):
    step = SIDE // pixels
    result = bytearray()
    for y in range(pixels):
        for x in range(pixels):
            for channel in range(4):
                total = sum(data[((y * step + j) * SIDE + x * step + i) * 4 + channel]
                            for j in range(0, step, 4) for i in range(0, step, 4))
                result.append(round(total / (step // 4) ** 2))
    return bytes(result)


for radius in (8, 40, 112):
    shape = Gsk.ContainerNode.new([
        Gsk.ColorNode.new(colour('rgba(20, 60, 200, 0.8)'), rect(256, 192, 448, 384)),
        Gsk.ColorNode.new(colour('white'), rect(384, 512, 192, 256)),
    ])
    node = Gsk.BlurNode.new(shape, radius)
    full, slow = min((draw(node, SIDE) for _ in range(3)), key=lambda run: run[1])
    for pixels in (16, 32, 64):
        small, fast = min((draw(node, pixels) for _ in range(3)), key=lambda run: run[1])
        expected = scaled_down(full, pixels)
        worst = max(abs(a - b) for a, b in zip(small, expected))
        mean = sum(abs(a - b) for a, b in zip(small, expected)) / len(small)
        print(f'radius {radius}, {pixels} px: difference mean {mean:.2f}, worst {worst}; '
              f'{fast * 1000:.2f} ms, full size {slow * 1000:.2f} ms')
        assert mean < 4 and worst < 48, 'the small blur looks different'
        assert fast < slow / 4, 'the blur is still computed at full size'
print('PASS')
